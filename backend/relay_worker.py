"""Deliver hunt and special FATE alerts to opted-in QQ groups."""

import logging
import re
from contextvars import ContextVar
from datetime import datetime
from io import BytesIO
from time import monotonic, time
from uuid import UUID

from PIL import Image
from sqlalchemy import DateTime, Engine, ForeignKey, Index, false, func, literal, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from backend import push_guard
from backend.catalog import World
from backend.config import bird_map_cache_dir
from backend.database import Base
from backend.fate_catalog import CATALOG
from backend.fate_groups import FateGroupSubscription
from backend.fate_store import FateOccurrence
from backend.hunt_catalog import delivery_worlds
from backend.identity import HuntSubscription, OfficialGroup
from backend.relay_store import RelayOutbox
from utils.hunt_relay import official
from utils.hunt_relay.config import DEFAULT_CATALOG_URL
from utils.hunt_relay.map_image import HuntMapRenderer
from utils.hunt_relay.protocol import HuntEvent


LOGGER = logging.getLogger(__name__)


class RelayDelivery(Base):
    """A stale claim without sent_at needs review, never automatic resending."""

    __tablename__ = "relay_deliveries"
    __table_args__ = (
        Index("ix_relay_deliveries_unconfirmed", "claimed_at", postgresql_where=text("sent_at IS NULL")),
    )

    outbox_id: Mapped[int] = mapped_column(ForeignKey("relay_outbox.id", ondelete="CASCADE"), primary_key=True)
    official_group_id: Mapped[int] = mapped_column(
        ForeignKey("official_groups.id", ondelete="RESTRICT"), primary_key=True
    )
    claimed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(server_default=text("1"))
    retryable: Mapped[bool] = mapped_column(server_default=false())


def _recipients(outbox_id: int, app_id: str, subscribed):
    claimed = select(RelayDelivery.official_group_id).where(
        RelayDelivery.outbox_id == outbox_id, ~RelayDelivery.retryable,
    )
    return select(OfficialGroup.id, OfficialGroup.group_openid).where(
        OfficialGroup.app_id == app_id,
        OfficialGroup.id.in_(subscribed),
        OfficialGroup.id.not_in(claimed),
    ).order_by(OfficialGroup.id)


def _fate_alert(db: Session, payload: dict):
    occurrence = db.get(FateOccurrence, UUID(payload["occurrence_id"]))
    if occurrence is None or occurrence.alerted_at is None:
        return None
    entry = CATALOG.get(occurrence.fate_id)
    if not entry or not entry["final"]:
        return None
    server = db.scalar(select(World.name).where(
        World.world_id == occurrence.world_id, World.id.in_(delivery_worlds()),
    ))
    if not server:
        return None
    # Re-evaluate status, possible late start-time corrections, and the subscription
    # before each claim. Game times have second precision; queued_at also prevents
    # a same-second re-subscription from reviving pending work.
    sub, fate = FateGroupSubscription, FateOccurrence
    subscribed = select(sub.official_group_id).join_from(sub, fate, sub.world_id == fate.world_id).where(
        fate.id == occurrence.id, fate.fate_id == occurrence.fate_id, fate.alerted_at.is_not(None),
        fate.status == "active", fate.ended_at.is_(None),
        fate.progress.is_(None) | (fate.progress < 100),
        fate.ends_at.is_(None) | (func.to_timestamp(fate.ends_at) > func.clock_timestamp()),
        sub.target_id == entry["target_id"],
        sub.subscribed_at <= func.to_timestamp(payload["queued_at"]),
        sub.subscribed_at < func.to_timestamp(fate.first_seen),
        fate.started_at.is_(None) | (sub.subscribed_at < func.to_timestamp(fate.started_at)),
    )
    line = f"分线 {occurrence.instance}" if occurrence.instance else "分线未知"
    location = occurrence.zone or entry["zone"]
    if occurrence.x is not None and occurrence.y is not None:
        location += f" ({occurrence.x:.1f}, {occurrence.y:.1f})"
    progress = "" if occurrence.progress is None else f" · 进度 {occurrence.progress}%"
    markdown = (f"**特殊 FATE · {entry['version']} · {entry['nickname']}**\n{entry['name']}\n"
                f"{server} · {line} · {location}{progress}")
    deadline = occurrence.alerted_at + 60
    if occurrence.ends_at is not None:
        deadline = min(deadline, occurrence.ends_at)
    return subscribed, markdown, deadline


def _download(url: str, deadline: float, timeout: int) -> bytes:
    import requests

    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError
    with requests.get(url, timeout=min(timeout, remaining), verify=True, allow_redirects=False, stream=True) as response:
        response.raise_for_status()
        if not 200 <= response.status_code < 300:
            raise requests.HTTPError("Unexpected map response", response=response)
        with BytesIO() as data:
            for chunk in response.iter_content(65536):
                if monotonic() >= deadline:
                    raise TimeoutError
                if data.tell() + len(chunk) > 8 * 1024 * 1024:
                    raise ValueError("Oversized map asset")
                data.write(chunk)
            return data.getvalue()


class _BirdMaps(HuntMapRenderer):
    # One budget for all assets, including optional marker icons.
    _deadline = ContextVar[float]("bird_map_deadline")

    def render(self, event):
        with self._deadline.set(monotonic() + 15):
            return super().render(event)

    def _download(self, relative):
        return _download(f"{DEFAULT_CATALOG_URL}/{relative}", self._deadline.get(), 5)

    def _save(self, path, data):
        # Catalogs already live in the renderer's TTL cache. Reserve tmpfs for PNGs.
        if path.suffix == ".json":
            return
        with self._lock:
            size = sum(p.stat().st_size for p in self.cache_dir.rglob("*.png"))
            if size + len(data) <= 4 * 1024 * 1024:
                super()._save(path, data)


class DeliveryWorker:
    def __init__(self, engine: Engine, *, app_id: str, push, after_outbox_id: int) -> None:
        self.after_outbox_id = after_outbox_id
        self.engine = engine
        self.app_id = app_id
        self.push = push
        self.bird_maps = _BirdMaps(DEFAULT_CATALOG_URL, bird_map_cache_dir())

    def _markdown(self, event: HuntEvent, payload: dict) -> str:
        import requests
        from qqbot.push_group import PushError

        image = None
        stage = "render" if event.source == "bird" else "download"
        try:
            if event.source == "bird":
                data, _ = self.bird_maps.render(event)
                if not data:
                    raise ValueError("Missing Bird map")
            else:
                url = ("https://api.ffxivsonar.com/render/map?"
                       f"mapid={payload['map_id']}&flagx={event.map_x:.1f}&flagy={event.map_y:.1f}")
                data = _download(url, monotonic() + 15, 15)
            stage = "image_relay"
            with BytesIO(data) as stream:
                image = self.push.image_markdown(stream)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError,
                Image.DecompressionBombError, PushError) as exc:
            # Only map preparation can degrade. Never retry an uncertain QQ send as text.
            status = None
            if isinstance(exc, requests.RequestException) and exc.response is not None:
                status = exc.response.status_code
            elif isinstance(exc, PushError):
                match = re.search(r"HTTP ([1-5][0-9]{2})\b", str(exc))
                status = match[1] if match else None
            LOGGER.warning("Map failure stage=%s status=%s error=%s source=%s",
                           stage, status, type(exc).__name__, event.source)
        return official.markdown(event, payload["server_name"], payload["name"], payload["territory_name"], image)

    def __call__(self, outbox_id: int) -> None:
        if outbox_id <= self.after_outbox_id:
            return
        # Per-recipient claims serialize duplicate attempts without holding
        # an outbox transaction across rate waits or network calls.
        from backend.relay_queue import MAX_ATTEMPTS
        from qqbot.push_group import PushError

        with Session(self.engine) as db:
            payload = db.execute(select(RelayOutbox.payload).where(RelayOutbox.id == outbox_id)).scalar_one()
            queued = payload.get("queued_at")
            now = time()
            if not isinstance(queued, (int, float)) or not 0 <= now - queued < 300:
                return
            event = None
            if payload.get("kind") == "fate":
                alert = _fate_alert(db, payload)
                if alert is None:
                    return
                subscribed, markdown, deadline = alert
                if not 0 < deadline - now <= 60:
                    return
            else:
                deadline = queued + 300
                event = HuntEvent(**payload["event"])
                rank = payload["rank"]
                if not official.accepts_event(event) or not official.accepts_rank(rank):
                    return
                subscribed = select(HuntSubscription.official_group_id).where(
                    HuntSubscription.enabled, HuntSubscription.world_id == payload["world_id"],
                    HuntSubscription.rank.in_((rank, "S")),
                )
            recipients = _recipients(outbox_id, self.app_id, subscribed)
            groups = db.execute(recipients).all()
        if not groups:
            return

        if event is not None:
            markdown = self._markdown(event, payload)
        failures = []
        kind = 'hunt' if event is not None else 'fate'
        for group_id, openid in groups:
            if time() >= deadline or not push_guard.acquire(
                self.engine, kind, "qq", deadline, created_at=queued,
            ):
                break
            key = {"outbox_id": outbox_id, "official_group_id": group_id}
            # Commit before sending: a crash after QQ accepts must not cause a duplicate.
            with self.engine.begin() as db:
                # Re-evaluate opt-in after the network-bound map upload and earlier sends.
                eligible = recipients.where(
                    OfficialGroup.id == group_id, OfficialGroup.group_openid == openid,
                ).exists()
                claim = insert(RelayDelivery).from_select(
                    ["outbox_id", "official_group_id"],
                    select(literal(outbox_id), literal(group_id)).where(eligible),
                ).on_conflict_do_update(
                    index_elements=[RelayDelivery.outbox_id, RelayDelivery.official_group_id],
                    set_={"attempts": RelayDelivery.attempts + 1, "retryable": False, "claimed_at": func.now()},
                    where=RelayDelivery.retryable & (RelayDelivery.attempts < MAX_ATTEMPTS),
                )
                attempt = db.scalar(claim.returning(RelayDelivery.attempts))
                if attempt is None:
                    continue
            try:
                if time() >= deadline:
                    break
                self.push.send(openid, markdown=markdown)
            except Exception as exc:
                status = exc.status if isinstance(exc, PushError) else None
                retry_after = exc.retry_after if isinstance(exc, PushError) else None
                push_guard.result(self.engine, kind, "qq", status, retry_after=retry_after)
                # Only a definite rejection can release a claim. Unknown outcomes need review.
                if isinstance(exc, PushError) and not isinstance(exc, TimeoutError) and attempt < MAX_ATTEMPTS:
                    with self.engine.begin() as db:
                        db.execute(update(RelayDelivery).filter_by(**key).values(retryable=True))
                failures.append(exc)
            else:
                with self.engine.begin() as db:
                    db.execute(update(RelayDelivery).filter_by(**key).values(sent_at=func.now()))
                push_guard.result(self.engine, kind, "qq", 200)

        if len(failures) == 1:
            raise failures[0]
        if failures:
            raise ExceptionGroup("Official group deliveries failed", failures)
