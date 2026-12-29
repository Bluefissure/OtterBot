"""Best-effort Web Push fan-out from the existing world invalidation stream."""

import asyncio
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from time import time
from uuid import UUID

from anyio import CapacityLimiter, create_task_group, to_thread
from sqlalchemy import Engine, delete, func, select, update
from sqlalchemy.orm import aliased

from . import push_sender
from .catalog import HuntHistory, Monster, Territory, World
from .hunt_query import HuntFilters, _filter, _populate, _WorldData
from .web_session import PushSubscription, WebSession

logger = logging.getLogger(__name__)
_WINDOW = 60
_PAGE = 64
_WORKERS = 4


@dataclass(slots=True, frozen=True)
class _Report:
    key: str
    killed: int
    title: str
    body: str

    def claimed(self, recent: dict) -> bool:
        return self.key in recent and self.killed <= recent[self.key] + _WINDOW


@dataclass(slots=True)
class _Delivery:
    id: UUID
    since: datetime
    reports: list[_Report]


def _snapshot(engine: Engine, world: int, now: int) -> tuple[int, str, _WorldData] | None:
    # NOTIFY carries a legacy PK. Only the first mapping of each game ID is public.
    earlier = aliased(World)
    catalog = select(World.world_id, World.name).where(
        World.id == world, World.world_id > 0,
        ~select(earlier.id).where(earlier.world_id == World.world_id, earlier.id < World.id).exists(),
    )
    # Use the clock's target/line/source folding, but read only this world's live
    # report window via (world_id, source, time). A maintenance reset is not a kill.
    reports = (
        select(Monster.territory_id, Monster.rank, Monster.name, Monster.cn_name, Monster.info,
               Monster.spawn_cooldown, Monster.pop_cooldown, Territory.name.label('zone'),
               HuntHistory.instance_id, HuntHistory.source, HuntHistory.time.label('killed'))
        .select_from(HuntHistory).join(Monster).join(Territory)
        .where(HuntHistory.world_id == world, HuntHistory.source.in_(('bird', 'sonar', 'manual')),
               HuntHistory.time.between(now - _WINDOW + 1, now))
        .order_by(HuntHistory.time.desc(), Monster.id, HuntHistory.source, HuntHistory.instance_id)
    )
    with engine.connect() as db:
        server = db.execute(catalog).one_or_none()
        if server is None:
            return None
        data = _WorldData(now, None, None, set(), [])
        _populate(data, db.execute(reports))
    return server.world_id, server.name, data


def _pages(engine: Engine, world: int) -> Iterator[list[_Delivery]]:
    now = int(time())
    snapshot = _snapshot(engine, world, now)
    if not snapshot:
        return
    game_id, name, data = snapshot
    if not data.targets:
        return

    # Share the clock filter and formatted reports across devices, even when
    # other selected worlds and favorites differ. Never cache across signals.
    @lru_cache(maxsize=_PAGE)
    def matching(version, source, query) -> list[_Report]:
        filters = HuntFilters(version=version, source=source, query=query)
        targets = _filter({game_id: data}, now, filters)['targets']
        result = []
        for target in targets:
            clocks = target['reports']
            clock = clocks[source] if source else next(iter(clocks.values()))
            line = target['instance']
            key = f"{game_id}:{target['zone']}:{target['name']}:{line if line is not None else 'null'}"
            title = f"{name} · {target['name']} 已触发"
            body = target['zone'] if line is None else f"{target['zone']} · {line} 线"
            result.append(_Report(key, clock['killed'], title, body))
        return result

    sub = PushSubscription
    if engine.dialect.name == 'postgresql':
        # Partial GIN index on active subscriptions.
        subscribed = sub.filters.contains({'world_ids': [game_id]})
    else:
        worlds = func.json_each(sub.filters, '$.world_ids').table_valued('value')
        subscribed = select(worlds.c.value).where(worlds.c.value == game_id).exists()
    cutoff = datetime.fromtimestamp(now, UTC)
    statement = (
        select(sub.id, sub.filters, sub.tracking_since, sub.recent).join(WebSession)
        .where(sub.tracking_since.is_not(None), subscribed, sub.tracking_since < cutoff,
               WebSession.issued_at < cutoff, WebSession.expires_at > func.now())
        .order_by(sub.id).limit(_PAGE)
    )
    after = None
    while time() < now + _WINDOW:
        with engine.connect() as db:
            rows = db.execute(statement if after is None else statement.where(sub.id > after)).all()
        # No connection or open cursor while waiting for bounded worker capacity.
        batch = []
        for row in rows:
            try:
                filters = HuntFilters.model_validate(row.filters)
            except ValueError:
                continue
            if filters.stage or game_id not in filters.world_ids or filters.favorites == []:
                continue
            reports = matching(filters.version, filters.source, filters.query.strip())
            favorites = set(filters.favorites) if filters.favorites is not None else None
            pending = [r for r in reports if (favorites is None or r.key in favorites) and not r.claimed(row.recent)]
            if pending:
                batch.append(_Delivery(row.id, row.tracking_since, pending))
        yield batch
        if len(rows) < _PAGE:
            return
        after = rows[-1].id


def _deliver(engine: Engine, device: _Delivery, report: _Report) -> None:
    if not 0 <= time() - report.killed < _WINDOW:
        return
    at = datetime.fromtimestamp(report.killed, UTC)
    sub = PushSubscription
    # Every process listens. Serialize the claim, not the network request. Resolve
    # credentials only now, after any queueing, and reject revoked or changed rows.
    with engine.begin() as db:
        row = db.execute(select(sub.endpoint, sub.p256dh, sub.auth, sub.recent).join(WebSession).where(
            sub.id == device.id, sub.filters.is_not(None), sub.tracking_since == device.since,
            sub.tracking_since < at, WebSession.issued_at < at, WebSession.expires_at > func.now(),
        ).with_for_update(of=sub)).one_or_none()
        now = time()
        if not row or not 0 <= now - report.killed < _WINDOW or report.claimed(row.recent):
            return
        # The oldest still-fresh kill can overlap a claim another 60s older.
        recent = {k: t for k, t in row.recent.items() if t > now - 2 * _WINDOW}
        recent[report.key] = report.killed
        db.execute(update(sub).where(sub.id == device.id).values(recent=recent))

    status = push_sender.send_hunt(row.endpoint, row.p256dh, row.auth, key=report.key,
                                   killed=report.killed, title=report.title, body=report.body)
    if status in (404, 410):
        with engine.begin() as db:
            db.execute(delete(sub).where(sub.id == device.id))
    elif not 200 <= status < 300:
        logger.warning('Hunt push failed: status=%d', status)


class HuntPush:
    def __init__(self, engine: Engine):
        self.engine = engine
        self._worlds = asyncio.Queue[int](maxsize=128)
        self._pending: set[int] = set()
        self._devices = asyncio.Queue[_Delivery](maxsize=128)

    def invalidate(self, world: int | None) -> None:
        # Called inline before SSE wakeups. Catalog changes and listener resets
        # are not new reports; do not replay history or discard pending worlds.
        if world is None or world in self._pending or self._worlds.full():
            return
        self._pending.add(world)
        self._worlds.put_nowait(world)

    async def run(self) -> None:
        # Do not compete with SSE/session checks for Starlette's thread tokens.
        limiter = CapacityLimiter(_WORKERS + 1)
        async with create_task_group() as group:
            for _ in range(_WORKERS):
                group.start_soon(self._worker, limiter)
            while True:
                world = await self._worlds.get()
                self._pending.remove(world)
                try:
                    pages = _pages(self.engine, world)
                    while (batch := await to_thread.run_sync(next, pages, None, limiter=limiter)) is not None:
                        for device in batch:
                            await self._devices.put(device)
                except Exception as exc:
                    # Database and transport errors can include credentials.
                    logger.warning('Hunt push lookup failed: %s', type(exc).__name__)
                finally:
                    self._worlds.task_done()

    async def _worker(self, limiter: CapacityLimiter) -> None:
        while True:
            device = await self._devices.get()
            try:
                for report in device.reports:
                    try:
                        await to_thread.run_sync(_deliver, self.engine, device, report, limiter=limiter)
                    except Exception as exc:
                        logger.warning('Hunt push failed: %s', type(exc).__name__)
            finally:
                self._devices.task_done()
