"""Shared unfiltered per-world snapshot, revision and single-edge SSE cache."""

import asyncio
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from time import time
from uuid import uuid4

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from .hunt_events import HuntEvents, frame
from .hunt_query import _WorldData

_MAX_CACHED_WORLDS = 64
_MAX_CHANGES = 128
_MAX_DELTA_BYTES = 64 * 1024


def _delta(render: Callable[[int, dict], dict] | None, epoch: str, world_id: int, previous: int, revision: int, old: _WorldData, new: _WorldData) -> bytes | None:
    before = {target["id"]: target for target in old.targets}
    upsert = [(render(world_id, target) if render else target) for target in new.targets
              if before.pop(target["id"], None) != target]
    if len(upsert) + len(before) > _MAX_CHANGES:
        return None
    message = frame("delta", epoch=epoch, world_id=world_id, from_revision=previous,
                    revision=revision, now_ms=int(time() * 1000), upsert=upsert,
                    remove=[f"{world_id}:{key}" for key in before] if render else list(before), next_expiry=new.next_expiry,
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


class ClockCache:
    def __init__(self, load: Callable[[Engine, int, int], _WorldData], *,
                 render: Callable[[int, dict], dict] | None = None):
        self.load = load
        self.render = render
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
                raise SQLAlchemyError("Clock catalog changed during load")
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
                    data = await run_in_threadpool(self.load, engine, world, now)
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
                        slot.delta = _delta(self.render, self.epoch, world_id, slot.previous, slot.revision, old, data)
                        if not stream:
                            self.events.changed(world)
                if len(data.targets) <= 2048:
                    slot.data = data
                else:
                    self._evict(world)
                return data, slot.revision
        data = await run_in_threadpool(self.load, engine, world, now)
        self.high_water += 1
        return data, self.high_water


class ClockFeed:
    """A cursor, not a queue: every subscriber reads the same last edge per world."""

    def __init__(self, service: ClockCache, engine: Engine, selected: dict[int, int]):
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
