"""Authenticated hunt clocks. Only the unfiltered, public world data is shared."""

import asyncio
from collections import OrderedDict
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from time import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Engine, func, select
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from .catalog import HISTORY_WINDOW_SECONDS, HuntHistory, Monster, Territory, World
from .hunt_catalog import VERSIONS, delivery_worlds
from .hunt_events import HuntEvents, HuntStream
from .web_account import HEADERS, require_user

router = APIRouter(dependencies=[Depends(require_user)])


class HuntFilters(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    world_id: int | None = Field(None, gt=0)
    version: str = ""
    source: Literal["", "bird", "sonar", "manual"] = ""
    stage: Literal["", "active", "cooling"] = ""
    query: str = Field("", max_length=256, pattern=r"^[^\x00]*$")
    favorites: list[Annotated[str, Field(max_length=128, pattern=r"^[^\x00]*$")]] | None = Field(None, max_length=2048)

    @field_validator("version")
    @classmethod
    def known_version(cls, value: str) -> str:
        if value and value not in VERSIONS.values():
            raise ValueError("未知版本")
        return value


@dataclass(slots=True)
class _WorldData:
    since: int
    maintenance: int | None
    next_expiry: int | None
    versions: list[str]
    targets: list[dict]


def _load(engine: Engine, world: int, now: int) -> _WorldData:
    start = now - HISTORY_WINDOW_SECONDS + 1
    history = (
        select(HuntHistory.monster_id, HuntHistory.instance_id, HuntHistory.source,
               func.max(HuntHistory.time).label("killed"))
        .where(HuntHistory.world_id == world, HuntHistory.source.in_(("bird", "sonar", "manual")),
               HuntHistory.time.between(start, now))
        .group_by(HuntHistory.monster_id, HuntHistory.instance_id, HuntHistory.source)
        .subquery()
    )
    latest = history.c
    reports = (
        select(Monster.territory_id, Monster.rank, Monster.name, Monster.cn_name, Monster.info,
               Monster.spawn_cooldown, Monster.pop_cooldown, Monster.first_spawn_cooldown,
               Monster.first_pop_cooldown, Territory.name.label("zone"),
               latest.instance_id, latest.source, latest.killed)
        .join(history, latest.monster_id == Monster.id)
        .join(Territory, Territory.id == Monster.territory_id)
        .order_by(latest.killed.desc(), Monster.id, latest.source)
    )
    # Future-dated reports can enter the window without a new write or a NOTIFY.
    future = select(func.min(HuntHistory.time)).where(
        HuntHistory.world_id == world, HuntHistory.time > now,
    ).scalar_subquery()
    with engine.connect() as db:
        if engine.dialect.name == "postgresql":
            db.execution_options(isolation_level="REPEATABLE READ")
        maintenance, expiry = db.execute(select(func.max(HuntHistory.time), future).where(
            HuntHistory.world_id == world, HuntHistory.source == "maintain", HuntHistory.time.between(start, now),
        )).one()
        if maintenance is not None:
            deadline = maintenance + HISTORY_WINDOW_SECONDS
            if expiry is None or deadline < expiry:
                expiry = deadline
        rows = db.execute(reports).all()

    # First valid report determines display order, metadata and the default clock.
    # Collapse legacy line suffixes and instances 0/1 before deduplicating sources.
    targets: dict[tuple, dict] = {}
    versions = set()
    for row in rows:
        if maintenance is not None and row.killed < maintenance:
            base, spawn, pop = maintenance, row.first_spawn_cooldown, row.first_pop_cooldown
        else:
            base, spawn, pop = row.killed, row.spawn_cooldown, row.pop_cooldown
        if not 0 <= spawn < pop:
            continue
        name = row.cn_name or row.name
        instance = 1 if row.instance_id == 0 else row.instance_id
        if name.endswith(("2", "3")):
            name, instance = name[:-1], int(name[-1])
        key = (row.territory_id, name, instance)
        if key not in targets:
            rank = row.rank.lstrip("0123456789")
            version = VERSIONS.get(row.rank[:len(row.rank) - len(rank)])
            if version:
                versions.add(version)
            targets[key] = dict(name=name, instance=instance, zone=row.zone, rank=rank,
                                info=row.info, version=version, reports={})
        details = targets[key]["reports"]
        if row.source not in details:
            details[row.source] = dict(killed=row.killed, base=base, spawn=base + spawn, pop=base + pop)
            deadline = row.killed + HISTORY_WINDOW_SECONDS
            if expiry is None or deadline < expiry:
                expiry = deadline
    return _WorldData(now, maintenance, expiry, sorted(versions, reverse=True), list(targets.values()))


def _filter(data: _WorldData, world_id: int, now: int, filters: HuntFilters) -> dict:
    term = filters.query.strip().lower()
    favorites = set(filters.favorites) if filters.favorites is not None else None
    targets = []
    active = cooling = 0
    next_transition = None
    for target in data.targets:
        if filters.version and target["version"] != filters.version:
            continue
        if term and term not in f"{target['name']} {target['zone']}".lower():
            continue
        if favorites is not None:
            line = target["instance"] if target["instance"] is not None else "null"
            if f"{world_id}:{target['zone']}:{target['name']}:{line}" not in favorites:
                continue
        reports = target["reports"]
        clock = reports.get(filters.source) if filters.source else next(iter(reports.values()))
        if clock is None:
            continue
        transition = clock["spawn"]
        if transition > now:
            cooling += 1
            if next_transition is None or transition < next_transition:
                next_transition = transition
            if filters.stage == "active":
                continue
        else:
            active += 1
            if filters.stage == "cooling":
                continue
        targets.append(target)
    return {"targets": targets, "versions": data.versions, "total": len(data.targets),
            "counts": [active + cooling, active, cooling], "next_transition": next_transition,
            "next_expiry": data.next_expiry, "maintenance": data.maintenance}


@dataclass(slots=True)
class _Slot:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    data: _WorldData | None = None


class _Hunt:
    def __init__(self):
        self.cache: OrderedDict[int, _Slot] = OrderedDict()
        self.events = HuntEvents(self.invalidate)

    def invalidate(self, world: int | None):
        # Detach in-flight builds too: they must never repopulate a newer slot.
        if world is None:
            self.cache.clear()
        else:
            self.cache.pop(world, None)

    async def snapshot(self, engine: Engine, world: int) -> tuple[int, _WorldData]:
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
                ms = int(time() * 1000)
                now = ms // 1000
                data = slot.data
                if (data is None or not data.since <= now < data.since + 5
                        or (data.next_expiry is not None and now >= data.next_expiry)):
                    data = await run_in_threadpool(_load, engine, world, now)
                    slot.data = data if len(data.targets) <= 2048 else None
                return ms, data
        return await _uncached(engine, world)


async def _uncached(engine: Engine, world: int) -> tuple[int, _WorldData]:
    ms = int(time() * 1000)
    return ms, await run_in_threadpool(_load, engine, world, ms // 1000)


@asynccontextmanager
async def hunt_lifespan(app: FastAPI):
    hunt = app.state.hunt = _Hunt()
    async with hunt.events.listen(app.state.engine):
        yield


def _worlds(engine: Engine, world_id: int | None) -> tuple[int, int, list[dict]]:
    with engine.connect() as db:
        catalog = select(World.id, World.world_id, World.name, World.area_id).where(
            World.id.in_(delivery_worlds())).order_by(World.area_id, World.id)
        worlds = {row.world_id: row for row in db.execute(catalog)}
    if world_id is not None and world_id not in worlds:
        raise HTTPException(404, "未找到该服务器", headers=HEADERS)
    if not worlds:
        raise HTTPException(503, "服务器目录尚未就绪", headers=HEADERS)
    selected = world_id if world_id is not None else (1060 if 1060 in worlds else next(iter(worlds)))
    return selected, worlds[selected].id, [
        {"id": w.world_id, "name": w.name, "area": w.area_id} for w in worlds.values()
    ]


@router.get("/hunt")
async def hunt(request: Request, response: Response, world_id: int | None = Query(None, gt=0)) -> dict:
    return await _snapshot(request, response, HuntFilters(world_id=world_id))


@router.post("/hunt")
async def filtered_hunt(request: Request, response: Response, filters: HuntFilters) -> dict:
    return await _snapshot(request, response, filters)


async def _snapshot(request: Request, response: Response, filters: HuntFilters) -> dict:
    response.headers.update(HEADERS)
    engine = request.app.state.engine
    service: _Hunt | None = getattr(request.app.state, "hunt", None)
    try:
        world_id, world, worlds = await run_in_threadpool(_worlds, engine, filters.world_id)
        ms, data = await (service.snapshot(engine, world) if service else _uncached(engine, world))
    except SQLAlchemyError:
        raise HTTPException(503, "公共狩猎记录暂时不可用", headers=HEADERS) from None
    now = ms // 1000
    return {"now": now, "now_ms": ms, "world_id": world_id, "worlds": worlds,
            **_filter(data, world_id, now, filters)}


@router.get("/hunt/events", response_class=HuntStream, status_code=200)
async def events(request: Request, world_id: int = Query(gt=0)) -> HuntStream:
    service: _Hunt | None = getattr(request.app.state, "hunt", None)
    if len(request.query_params.multi_items()) != 1 or not request.query_params["world_id"].isdecimal():
        raise HTTPException(422, "服务器编号无效", headers=HEADERS)
    generation = service.events.generation if service else 0
    try:
        _, world, _ = await run_in_threadpool(_worlds, request.app.state.engine, world_id)
    except SQLAlchemyError:
        raise HTTPException(503, "服务器目录暂时不可用", headers=HEADERS) from None
    if not service:
        raise HTTPException(503, "狩猎通知暂时不可用", headers=HEADERS)
    return service.events.subscribe(request, world, generation)
