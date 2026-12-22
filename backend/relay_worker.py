"""Deliver an official Sonar outbox snapshot to opted-in QQ groups."""

from datetime import datetime
from io import BytesIO
from urllib.request import urlopen

from sqlalchemy import DateTime, Engine, ForeignKey, Index, false, func, literal, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base
from backend.identity import HuntSubscription, OfficialGroup
from backend.relay_store import RelayOutbox
from utils.hunt_relay import official
from utils.hunt_relay.protocol import HuntEvent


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


def _recipients(outbox_id: int, app_id: str, world_id: int, rank: str):
    subscribed = select(HuntSubscription.official_group_id).where(
        HuntSubscription.enabled,
        HuntSubscription.world_id == world_id,
        HuntSubscription.rank.in_((rank, "S")),
    )
    claimed = select(RelayDelivery.official_group_id).where(
        RelayDelivery.outbox_id == outbox_id, ~RelayDelivery.retryable,
    )
    return select(OfficialGroup.id, OfficialGroup.group_openid).where(
        OfficialGroup.app_id == app_id,
        OfficialGroup.id.in_(subscribed),
        OfficialGroup.id.not_in(claimed),
    ).order_by(OfficialGroup.id)


class DeliveryWorker:
    def __init__(self, engine: Engine, *, app_id: str, push) -> None:
        self.engine = engine
        self.app_id = app_id
        self.push = push

    def _markdown(self, event: HuntEvent, payload: dict) -> str:
        url = ("https://api.ffxivsonar.com/render/map?"
               f"mapid={payload['map_id']}&flagx={event.map_x:.1f}&flagy={event.map_y:.1f}")
        with urlopen(url, timeout=15) as response:
            data = response.read()
        with BytesIO(data) as stream:
            image = self.push.image_markdown(stream, url)
        return official.markdown(event, payload["server_name"], payload["name"], payload["territory_name"], image)

    def __call__(self, outbox_id: int) -> None:
        # Serialize redeliveries until the previous worker records the outcome.
        # Claims themselves must commit independently before contacting QQ.
        with self.engine.begin() as lock:
            lock.execute(select(func.pg_advisory_xact_lock(-outbox_id)))
            self._deliver(outbox_id)

    def _deliver(self, outbox_id: int) -> None:
        from backend.relay_queue import MAX_ATTEMPTS
        from qqbot.push_group import PushError

        with self.engine.connect() as db:
            payload = db.execute(select(RelayOutbox.payload).where(RelayOutbox.id == outbox_id)).scalar_one()
            event = HuntEvent(**payload["event"])
            rank = payload["rank"]
            if not official.accepts_event(event) or not official.accepts_rank(rank):
                return
            recipients = _recipients(outbox_id, self.app_id, payload["world_id"], rank)
            groups = db.execute(recipients).all()
        if not groups:
            return

        markdown = self._markdown(event, payload)
        failures = []
        for group_id, openid in groups:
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
                self.push.send(openid, markdown=markdown)
            except Exception as exc:
                # Only a definite rejection can release a claim. Unknown outcomes need review.
                if isinstance(exc, PushError) and not isinstance(exc, TimeoutError) and attempt < MAX_ATTEMPTS:
                    with self.engine.begin() as db:
                        db.execute(update(RelayDelivery).filter_by(**key).values(retryable=True))
                failures.append(exc)
            else:
                with self.engine.begin() as db:
                    db.execute(update(RelayDelivery).filter_by(**key).values(sent_at=func.now()))

        if len(failures) == 1:
            raise failures[0]
        if failures:
            raise ExceptionGroup("Official group deliveries failed", failures)
