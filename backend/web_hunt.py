"""Authenticated hunt clocks. Only the unfiltered, public world data is shared."""

import asyncio
from collections import OrderedDict
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from time import time
from uuid import UUID

from anyio import create_task_group
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from .config import web_admin_ids
from .hunt_events import HuntEvents, HuntStream
from .hunt_push import HuntPush
from .push_sender import public_key
from .hunt_query import _MAX_WORLDS, HuntFilters, _filter, _load, _WorldData, resolve_worlds
from .web_account import HEADERS, require_user

router = APIRouter()


@dataclass(slots=True)
class _Slot:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    data: _WorldData | None = None


class _Hunt:
    def __init__(self, push: HuntPush | None = None):
        self.push = push
        self.cache: OrderedDict[int, _Slot] = OrderedDict()
        self.events = HuntEvents(self.invalidate)

    def invalidate(self, world: int | None):
        # Detach in-flight builds too: they must never repopulate a newer slot.
        if world is None:
            self.cache.clear()
        else:
            self.cache.pop(world, None)
        if self.push is not None:
            self.push.invalidate(world)

    async def snapshot(self, engine: Engine, world: int, now: int) -> _WorldData:
        # No DB connection or worker is held while waiting for another request.
        while self.events.ready.is_set():
            slot = self.cache.get(world)
            if slot is None:
                if len(self.cache) >= 64:
                    self.cache.popitem(last=False)
                slot = self.cache[world] = _Slot()
            else:
                self.cache.move_to_end(world)
            async with slot.lock:
                if self.cache.get(world) is not slot:
                    continue
                data = slot.data
                # An earlier multi-world request must not overwrite a newer snapshot.
                if data is not None and now < data.since:
                    break
                if (data is None or now >= data.since + 5
                        or (data.next_expiry is not None and now >= data.next_expiry)):
                    data = await run_in_threadpool(_load, engine, world, now)
                    slot.data = data if len(data.targets) <= 2048 else None
                return data
        return await run_in_threadpool(_load, engine, world, now)


@asynccontextmanager
async def hunt_lifespan(app: FastAPI):
    engine = app.state.engine
    push = HuntPush(engine) if engine.dialect.name == "postgresql" and public_key() else None
    hunt = app.state.hunt = _Hunt(push)
    async with hunt.events.listen(engine), create_task_group() as group:
        if push is not None:
            group.start_soon(push.run)
        try:
            yield
        finally:
            group.cancel_scope.cancel()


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
    snapshots = {}
    try:
        selected, worlds = await run_in_threadpool(_worlds, engine, filters.world_ids)
        # One cache lock and at most one database connection per request at a time.
        for world_id, world in selected.items():
            snapshots[world_id] = await (service.snapshot(engine, world, now) if service
                                         else run_in_threadpool(_load, engine, world, now))
    except SQLAlchemyError:
        raise HTTPException(503, "公共狩猎记录暂时不可用", headers=HEADERS) from None
    return {"now": now, "now_ms": ms, "world_id": next(iter(selected)), "world_ids": list(selected),
            "can_test_notifications": str(user_id) in web_admin_ids(),
            "worlds": worlds, **_filter(snapshots, now, filters)}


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
    return service.events.subscribe(request, frozenset(selected.values()), generation)
