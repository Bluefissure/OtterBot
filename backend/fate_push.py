"""Fan out live final battles; never replay an attempted browser/occurrence pair."""

from concurrent.futures import ThreadPoolExecutor
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from time import time
from uuid import UUID

from sqlalchemy import Engine, delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from . import push_guard, push_sender
from .push_fanout import dispatch_page
from .catalog import World
from .fate_catalog import CATALOG
from .fate_query import FateFilters, eligible, matches
from .fate_store import FateOccurrence as Occurrence
from .web_session import FatePushClaim as Claim, PushSubscription as Device, WebSession

logger = logging.getLogger(__name__)
_WINDOW = 60
_PAGE = 64


@dataclass(frozen=True, slots=True)
class _Delivery:
    device: UUID
    since: datetime
    occurrence: UUID
    world: str
    endpoint: str
    alerted: int
    deadline: int


def _pages(engine: Engine, worlds: list[int] | None) -> Iterator[list[_Delivery]]:
    now = int(time())
    if worlds is None:
        # Startup or LISTEN recovery: use the alert index, not all historic worlds.
        with engine.connect() as db:
            worlds = list(db.scalars(select(Occurrence.world_id).distinct().where(Occurrence.alerted_at > now - _WINDOW)))
    if not worlds:
        return
    for row in eligible(engine, worlds, now - _WINDOW):
        world = row['world_id']
        with engine.connect() as db:
            name = db.scalar(select(World.name).where(World.world_id == world).order_by(World.id).limit(1))
        if not name:
            continue
        if engine.dialect.name == 'postgresql':
            subscribed = Device.fate_filters.contains({'world_ids': [world]})
        else:
            ids = func.json_each(Device.fate_filters, '$.world_ids').table_valued('value')
            subscribed = select(ids.c.value).where(ids.c.value == world).exists()
        start = min(row['started_at'] or row['first_seen'], row['first_seen'], row['alerted_at'])
        cutoff = datetime.fromtimestamp(start, UTC)
        claimed = select(Claim.subscription_id).where(
            Claim.subscription_id == Device.id, Claim.occurrence_id == row['id'],
        ).exists()
        statement = select(Device.id, Device.fate_filters, Device.fate_tracking_since, Device.endpoint).join(WebSession).where(
            Device.fate_tracking_since.is_not(None), subscribed, Device.fate_tracking_since < cutoff,
            WebSession.issued_at < cutoff, WebSession.expires_at > func.now(), ~claimed,
        ).order_by(Device.id).limit(_PAGE)
        after = None
        while time() < row['alerted_at'] + _WINDOW:
            with engine.connect() as db:
                devices = db.execute(statement if after is None else statement.where(Device.id > after)).all()
            batch = []
            for device in devices:
                try:
                    filters = FateFilters.model_validate(device.fate_filters)
                except ValueError:
                    continue
                if matches(filters, CATALOG[row['fate_id']], row['zone']):
                    batch.append(_Delivery(device.id, device.fate_tracking_since, row['id'], name,
                                           device.endpoint, row['alerted_at'], min(row['alerted_at'] + _WINDOW,
                                           row['ends_at'] or row['last_seen'] + 900)))
            yield batch
            if len(devices) < _PAGE:
                break
            after = devices[-1].id


def _deliver(engine: Engine, job: _Delivery) -> None:
    if time() >= job.deadline or not push_guard.acquire(
            engine, 'fate', job.endpoint, job.deadline, created_at=job.alerted):
        return
    # Resolve both sides again after queueing: logout, edits, a late start timestamp
    # or a completion can invalidate an otherwise fresh report.
    with engine.begin() as db:
        device = db.execute(select(Device.endpoint, Device.p256dh, Device.auth, Device.fate_filters,
                                   WebSession.issued_at).join(WebSession).where(
            Device.id == job.device, Device.endpoint == job.endpoint, Device.fate_tracking_since == job.since, Device.fate_filters.is_not(None),
            WebSession.expires_at > func.now(),
        ).with_for_update(of=Device)).one_or_none()
        if not device:
            return
        row = db.execute(select(Occurrence.__table__).where(Occurrence.id == job.occurrence)).one_or_none()
        now = time()
        if (not row or row.alerted_at is None or not 0 <= now - row.alerted_at < _WINDOW
                or row.status != 'active' or row.ended_at is not None or (row.ends_at or row.last_seen + 900) <= now
                or (row.progress is not None and row.progress >= 100)):
            return
        start = min(row.started_at or row.first_seen, row.first_seen, row.alerted_at)
        cutoff = datetime.fromtimestamp(start, UTC)
        if job.since.tzinfo is None:  # SQLite stores UTC without an offset.
            cutoff = cutoff.replace(tzinfo=None)
        if max(job.since, device.issued_at) >= cutoff:
            return
        entry = CATALOG.get(row.fate_id)
        filters = FateFilters.model_validate(device.fate_filters)
        if (not entry or not entry['final'] or row.world_id not in filters.world_ids
                or not matches(filters, entry, row.zone)):
            return
        # Commit before network I/O. A transport error can mean the provider accepted it.
        insert = pg_insert if engine.dialect.name == 'postgresql' else sqlite_insert
        claim = insert(Claim).values(subscription_id=job.device, occurrence_id=job.occurrence).on_conflict_do_nothing()
        if db.scalar(claim.returning(Claim.occurrence_id)) is None:
            return

    line = f'{row.instance} 线' if row.instance else '分线未知'
    title = f"{job.world} · {entry['version']} {entry['nickname']}"
    body = f"{entry['name']} · {row.zone or entry['zone']} · {line}"
    if row.x is not None and row.y is not None:
        body += f' · X:{row.x:.1f} Y:{row.y:.1f}'
    if time() >= job.deadline:
        return
    try:
        status = push_sender.send_fate(device.endpoint, device.p256dh, device.auth, key=str(job.occurrence),
                                       alerted=row.alerted_at, ends_at=row.ends_at, title=title, body=body,
                                       subscription=str(job.device))
    except Exception:
        status = 0  # Keep the committed claim when the provider outcome is unknown.
    push_guard.result(engine, 'fate', device.endpoint, status or None)
    if status in (404, 410):
        with engine.begin() as db:
            db.execute(delete(Device).where(Device.id == job.device))
    elif not 200 <= status < 300:
        logger.warning('FATE push failed: status=%d', status)


def dispatch(engine: Engine, world: int, pool: ThreadPoolExecutor) -> None:
    for batch in _pages(engine, [world]):
        dispatch_page(engine, pool, batch, _deliver)
