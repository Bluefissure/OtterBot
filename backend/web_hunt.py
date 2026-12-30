"""Authenticated hunt clocks. Only the unfiltered, public world data is shared."""

import asyncio
from collections import OrderedDict
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from time import time
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from .config import web_admin_ids
from .hunt_events import HuntEvents, HuntStream, frame
from .hunt_query import _MAX_WORLDS, HuntFilters, _filter, _load, _target, _WorldData, resolve_worlds
from .web_account import HEADERS, check_login, require_user

router = APIRouter()
_MAX_CACHED_WORLDS = 64
_MAX_CHANGES = 128
_MAX_DELTA_BYTES = 64 * 1024


def _delta(epoch: str, world_id: int, previous: int, revision: int, old: _WorldData, new: _WorldData) -> bytes | None:
    before = {target["id"]: target for target in old.targets}
    upsert = [_target(world_id, target, True) for target in new.targets
              if before.pop(target["id"], None) != target]
    if len(upsert) + len(before) > _MAX_CHANGES:
        return None
    message = frame("delta", epoch=epoch, world_id=world_id, from_revision=previous,
                    revision=revision, now_ms=int(time() * 1000), upsert=upsert,
                    remove=[f"{world_id}:{key}" for key in before], next_expiry=new.next_expiry,
                    maintenance=new.maintenance, versions=sorted(new.versions, reverse=True))
    return message if len(message) <= _MAX_DELTA_BYTES else None


@dataclass(slots=True)
class _Slot:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    data: _WorldData | None = None
    invalidations: int = 0
    revision: int = 0
    previous: int = 0
    delta: bytes | None = None


class _Hunt:
    def __init__(self):
        self.cache: OrderedDict[int, _Slot] = OrderedDict()
        self.events = HuntEvents(self.invalidate)
        self.epoch = uuid4().hex
        self.high_water = 0

    def invalidate(self, world: int | None):
        if world is None:
            self.cache.clear()
            self.epoch = uuid4().hex
        elif slot := self.cache.get(world):
            slot.invalidations += 1

    def _evict(self, world: int):
        del self.cache[world]
        self.events.changed(world)

    async def snapshot(self, engine: Engine, world: int, world_id: int, now: int, *,
                       stream: bool = False) -> tuple[_WorldData, int]:
        # No DB connection or worker is held while waiting for another request.
        epoch = self.epoch
        while self.events.ready.is_set():
            if self.epoch != epoch:
                raise SQLAlchemyError("Hunt catalog changed during load")
            slot = self.cache.get(world)
            if slot is None:
                if len(self.cache) >= _MAX_CACHED_WORLDS:
                    self._evict(next(iter(self.cache)))
                slot = self.cache[world] = _Slot()
            else:
                self.cache.move_to_end(world)
            async with slot.lock:
                if self.cache.get(world) is not slot:
                    continue
                old = slot.data
                if old is not None:
                    now = max(now, old.since)
                    if (not slot.invalidations and (stream or now < old.since + 5)
                            and (old.next_expiry is None or now < old.next_expiry)):
                        return old, slot.revision
                pending = slot.invalidations
                try:
                    data = await run_in_threadpool(_load, engine, world, now)
                except SQLAlchemyError:
                    if self.cache.get(world) is slot:
                        self._evict(world)
                    raise
                # A write committed during the query may not be visible in its
                # repeatable-read transaction. Never publish that intermediate state.
                if self.cache.get(world) is not slot or pending != slot.invalidations:
                    continue
                slot.invalidations = 0
                if (old is None or old.targets != data.targets or old.next_expiry != data.next_expiry
                        or old.maintenance != data.maintenance or old.versions != data.versions):
                    slot.previous = slot.revision
                    slot.revision = (slot.revision or self.high_water) + 1
                    self.high_water = max(self.high_water, slot.revision)
                    if old is not None:
                        slot.delta = _delta(self.epoch, world_id, slot.previous, slot.revision, old, data)
                        if not stream:
                            self.events.changed(world)
                if len(data.targets) <= 2048:
                    slot.data = data
                else:
                    self._evict(world)
                return data, slot.revision
        data = await run_in_threadpool(_load, engine, world, now)
        self.high_water += 1
        return data, self.high_water


class _Feed:
    """A cursor, not a queue: every subscriber reads the same last edge per world."""

    def __init__(self, service: _Hunt, engine: Engine, selected: dict[int, int]):
        self.service = service
        self.engine = engine
        self.selected = selected
        self.epoch = service.epoch
        self.revisions: dict[int, int] = {}

    async def prepare(self):
        for world_id, world in self.selected.items():
            if self.epoch != self.service.epoch:
                return
            _, self.revisions[world_id] = await self.service.snapshot(self.engine, world, world_id, int(time()))
        # A previous world may have changed while another was loading.
        for world_id, world in self.selected.items():
            if (slot := self.service.cache.get(world)) and slot.data is not None:
                self.revisions[world_id] = slot.revision

    def delay(self) -> float | None:
        expiry = None
        for world_id, world in self.selected.items():
            slot = self.service.cache.get(world)
            if (slot is None or slot.data is None or slot.invalidations
                    or slot.revision != self.revisions[world_id]):
                return 0
            deadline = slot.data.next_expiry
            if deadline is not None and (expiry is None or deadline < expiry):
                expiry = deadline
        return None if expiry is None else expiry - time()

    async def changes(self):
        for world_id, world in self.selected.items():
            slot = self.service.cache.get(world)
            if slot is None or slot.data is None or self.epoch != self.service.epoch:
                yield None
                return
            expiry = slot.data.next_expiry
            if slot.invalidations or (expiry is not None and time() >= expiry):
                try:
                    await self.service.snapshot(self.engine, world, world_id, int(time()), stream=True)
                except SQLAlchemyError:
                    yield None
                    return
            previous = self.revisions[world_id]
            if self.service.cache.get(world) is not slot:
                yield None
                return
            if slot.revision != previous:
                self.revisions[world_id] = slot.revision
                yield slot.delta if slot.previous == previous else None


@asynccontextmanager
async def hunt_lifespan(app: FastAPI):
    engine = app.state.engine
    hunt = app.state.hunt = _Hunt()
    async with hunt.events.listen(engine):
        yield


def _worlds(engine: Engine, world_ids: list[int]) -> tuple[dict[int, int], list[dict]]:
    try:
        return resolve_worlds(engine, world_ids)
    except ValueError:
        raise HTTPException(404, "未找到该服务器", headers=HEADERS) from None
    except LookupError:
        raise HTTPException(503, "服务器目录尚未就绪", headers=HEADERS) from None


@router.get("/hunt")
async def hunt(request: Request, response: Response, world_id: int | None = Query(None, gt=0),
               user_id: UUID = Depends(require_user)) -> dict:
    filters = HuntFilters(world_ids=[world_id]) if world_id is not None else HuntFilters()
    return await _snapshot(request, response, filters, user_id)


@router.post("/hunt")
async def filtered_hunt(request: Request, response: Response, filters: HuntFilters,
                        user_id: UUID = Depends(require_user)) -> dict:
    return await _snapshot(request, response, filters, user_id)


async def _snapshot(request: Request, response: Response, filters: HuntFilters, user_id: UUID) -> dict:
    response.headers.update(HEADERS)
    engine = request.app.state.engine
    service: _Hunt | None = getattr(request.app.state, "hunt", None)
    ms = int(time() * 1000)
    now = ms // 1000
    world_ids = filters.world_ids
    v2 = request.headers.get("x-otter-stream") == "2"
    if v2:
        check_login(request)
        filters = HuntFilters()
    epoch = service.epoch if service else (uuid4().hex if v2 else "")
    revisions = {}
    snapshots = {}
    try:
        selected, worlds = await run_in_threadpool(_worlds, engine, world_ids)
        # One cache lock and at most one database connection per request at a time.
        for world_id, world in selected.items():
            if service:
                if service.epoch != epoch:
                    raise HTTPException(503, "服务器目录已变更", headers=HEADERS)
                snapshots[world_id], revisions[world_id] = await service.snapshot(engine, world, world_id, now)
            else:
                snapshots[world_id] = await run_in_threadpool(_load, engine, world, now)
                revisions[world_id] = 1
        if service and service.epoch != epoch:
            raise HTTPException(503, "服务器目录已变更", headers=HEADERS)
    except SQLAlchemyError:
        raise HTTPException(503, "公共狩猎记录暂时不可用", headers=HEADERS) from None
    return {"now": now, "now_ms": ms, "world_id": next(iter(selected)), "world_ids": list(selected),
            "can_test_notifications": str(user_id) in web_admin_ids(),
            **({"epoch": epoch, "revisions": revisions} if v2 else {}),
            "worlds": worlds, **_filter(snapshots, now, filters, identified=v2)}


@router.get("/hunt/events", response_class=HuntStream, status_code=200, dependencies=[Depends(require_user)])
async def events(request: Request, world_id: str = Query(pattern=r"^[0-9]+(,[0-9]+)*$")) -> HuntStream:
    service: _Hunt | None = getattr(request.app.state, "hunt", None)
    if len(request.query_params.multi_items()) != 1:
        raise HTTPException(422, "服务器编号无效", headers=HEADERS)
    try:
        filters = HuntFilters(world_ids=[int(part) for part in world_id.split(",", _MAX_WORLDS)])
    except ValueError:
        raise HTTPException(422, "服务器编号无效", headers=HEADERS) from None
    generation = service.events.generation if service else 0
    try:
        selected, _ = await run_in_threadpool(_worlds, request.app.state.engine, filters.world_ids)
    except SQLAlchemyError:
        raise HTTPException(503, "服务器目录暂时不可用", headers=HEADERS) from None
    if not service:
        raise HTTPException(503, "狩猎通知暂时不可用", headers=HEADERS)
    feed = None
    if request.headers.get("x-otter-stream") == "2":
        service.events.check_available(generation)
        feed = _Feed(service, request.app.state.engine, selected)
        try:
            await feed.prepare()
        except SQLAlchemyError:
            raise HTTPException(503, "公共狩猎记录暂时不可用", headers=HEADERS) from None
    return service.events.subscribe(request, frozenset(selected.values()), generation, feed)
