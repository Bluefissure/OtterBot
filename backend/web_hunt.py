"""Authenticated hunt clocks. Only the unfiltered, public world data is shared."""

from contextlib import asynccontextmanager
from time import time
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from .config import web_admin_ids
from .clock_feed import ClockCache, ClockFeed
from .hunt_events import HuntStream
from .hunt_query import _MAX_WORLDS, HuntFilters, _filter, _load, _target, _WorldData, resolve_worlds
from .web_account import HEADERS, check_login, require_user

router = APIRouter()


class _Hunt(ClockCache):
    def __init__(self):
        super().__init__(lambda engine, world, now: _load(engine, world, now),
                         render=lambda world, row: _target(world, row, True))


@asynccontextmanager
async def hunt_lifespan(app: FastAPI):
    engine = app.state.engine
    hunt = app.state.hunt = _Hunt()
    from .fate_query import load_clock
    app.state.fate = ClockCache(load_clock)
    fate = app.state.fate_events = app.state.fate.events
    async with hunt.events.listen(engine, fate):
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
        feed = ClockFeed(service, request.app.state.engine, selected)
        try:
            await feed.prepare()
        except SQLAlchemyError:
            raise HTTPException(503, "公共狩猎记录暂时不可用", headers=HEADERS) from None
    return service.events.subscribe(request, frozenset(selected.values()), generation, feed)
