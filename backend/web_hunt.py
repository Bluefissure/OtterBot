"""Authenticated hunt clock snapshots from catalog data and public events."""

from time import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Connection, String, and_, case, cast, func, literal, or_, select
from sqlalchemy.exc import SQLAlchemyError

from .catalog import HISTORY_WINDOW_SECONDS, HuntHistory, Monster, Territory, World
from .hunt_catalog import VERSIONS, delivery_worlds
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


def _reports(world: int, now: int, maintenance: int | None, source: str):
    history = (
        select(HuntHistory.monster_id, HuntHistory.instance_id, HuntHistory.source,
               func.max(HuntHistory.time).label("killed"))
        .where(HuntHistory.world_id == world, HuntHistory.source.in_(("bird", "sonar", "manual")),
               HuntHistory.time.between(now - HISTORY_WINDOW_SECONDS + 1, now))
        .group_by(HuntHistory.monster_id, HuntHistory.instance_id, HuntHistory.source)
        .subquery()
    )
    latest = history.c
    # Normalize legacy name suffixes before selecting one report per line and source.
    name = func.coalesce(func.nullif(Monster.cn_name, ""), Monster.name)
    suffix = func.substr(name, func.length(name), 1)
    line = suffix.in_(("2", "3"))
    reset = latest.killed < (maintenance if maintenance is not None else now - HISTORY_WINDOW_SECONDS)
    spawn = case((reset, Monster.first_spawn_cooldown), else_=Monster.spawn_cooldown)
    pop = case((reset, Monster.first_pop_cooldown), else_=Monster.pop_cooldown)
    base = case((reset, maintenance), else_=latest.killed)
    rows = (
        select(Monster.id, Monster.territory_id, Monster.rank, Territory.name.label("zone"),
               case((line, func.substr(name, 1, func.length(name) - 1)), else_=name).label("name"),
               case((suffix == "2", 2), (suffix == "3", 3), (latest.instance_id == 0, 1),
                    else_=latest.instance_id).label("instance"),
               latest.source, latest.killed, base.label("base"), (base + spawn).label("spawn"),
               (base + pop).label("pop"))
        .join(history, latest.monster_id == Monster.id)
        .join(Territory, Territory.id == Monster.territory_id)
        .where(spawn >= 0, spawn < pop).subquery().c
    )
    key = (rows.territory_id, rows.name, rows.instance)
    order = (rows.killed.desc(), rows.id, rows.source)
    # Source chooses the clock, not which reports the expanded details can show.
    clock = rows.spawn
    clock_order = order
    if source:
        selected = rows.source == source
        clock = case((selected, rows.spawn))
        clock_order = (selected.desc(), *order)
    return select(
        *rows, func.row_number().over(partition_by=key, order_by=order).label("position"),
        func.row_number().over(partition_by=(*key, rows.source), order_by=order).label("per_source"),
        func.first_value(rows.rank).over(partition_by=key, order_by=order).label("target_rank"),
        func.first_value(clock).over(partition_by=key, order_by=clock_order).label("transition"),
    ).subquery()


def _targets(db: Connection, world: int, world_id: int, now: int, maintenance: int | None, filters: HuntFilters):
    reports = _reports(world, now, maintenance, filters.source)
    r = reports.c
    rank = func.ltrim(r.target_rank, "0123456789")
    level = func.substr(r.target_rank, 1, func.length(r.target_rank) - func.length(rank))
    version = case(VERSIONS, value=level)
    matched = r.transition.is_not(None)
    if filters.version:
        matched = and_(matched, version == filters.version)
    if term := filters.query.strip().lower():
        matched = and_(matched, func.lower(r.name + literal(" ") + r.zone).contains(term, autoescape=True))
    if filters.favorites is not None:
        key = (literal(f"{world_id}:") + r.zone + ":" + r.name + ":" +
               func.coalesce(cast(r.instance, String), "null"))
        matched = and_(matched, key.in_(filters.favorites))
    visible = matched
    if filters.stage:
        visible = and_(matched, r.transition > now if filters.stage == "cooling" else r.transition <= now)
    # One metadata row per target keeps the world options and pre-stage counts independent.
    # Additional source rows and trigger details are only fetched for visible targets.
    statement = (
        select(r.territory_id, r.name, r.zone, r.instance, r.position, r.source, r.killed, r.base,
               r.spawn, r.pop, r.transition, version.label("version"), rank.label("rank"), Monster.info,
               matched.label("matched"), visible.label("visible"))
        .select_from(reports).outerjoin(Monster, and_(r.id == Monster.id, r.position == 1, visible))
        .where(r.per_source == 1, or_(r.position == 1, visible))
        .order_by(r.killed.desc(), r.id, r.source)
    )
    targets: dict[tuple, dict] = {}
    versions = set()
    total = active = cooling = 0
    next_transition = None
    for row in db.execute(statement).mappings():
        if row["position"] == 1:
            total += 1
            if row["version"]:
                versions.add(row["version"])
            if row["matched"]:
                transition = row["transition"]
                if transition > now:
                    cooling += 1
                    if next_transition is None or transition < next_transition:
                        next_transition = transition
                else:
                    active += 1
        if not row["visible"]:
            continue
        key = (row["territory_id"], row["name"], row["instance"])
        if row["position"] == 1:
            targets[key] = {k: row[k] for k in ("name", "instance", "zone", "rank", "info", "version")}
            targets[key]["reports"] = {}
        targets[key]["reports"][row["source"]] = {k: row[k] for k in ("killed", "base", "spawn", "pop")}
    return {"targets": list(targets.values()), "versions": sorted(versions, reverse=True), "total": total,
            "counts": [active + cooling, active, cooling], "next_transition": next_transition}


@router.get("/hunt")
def hunt(request: Request, response: Response, world_id: int | None = Query(None, gt=0)) -> dict:
    return _snapshot(request, response, HuntFilters(world_id=world_id))


@router.post("/hunt")
def filtered_hunt(request: Request, response: Response, filters: HuntFilters) -> dict:
    return _snapshot(request, response, filters)


def _snapshot(request: Request, response: Response, filters: HuntFilters) -> dict:
    response.headers.update(HEADERS)
    now = int(time())
    world_id = filters.world_id
    try:
        with request.app.state.engine.connect() as db:
            catalog = select(World.id, World.world_id, World.name, World.area_id).where(
                World.id.in_(delivery_worlds())).order_by(World.area_id, World.id)
            worlds = {row.world_id: row for row in db.execute(catalog)}
            if world_id is not None and world_id not in worlds:
                raise HTTPException(404, "未找到该服务器", headers=HEADERS)
            if not worlds:
                raise HTTPException(503, "服务器目录尚未就绪", headers=HEADERS)
            if world_id is None:
                world_id = 1060 if 1060 in worlds else next(iter(worlds))
            world = worlds[world_id].id
            maintenance = db.scalar(select(func.max(HuntHistory.time)).where(
                HuntHistory.world_id == world, HuntHistory.source == "maintain",
                HuntHistory.time.between(now - HISTORY_WINDOW_SECONDS + 1, now),
            ))
            return {
                "now": now, "world_id": world_id, "maintenance": maintenance,
                "worlds": [{"id": w.world_id, "name": w.name, "area": w.area_id}
                           for w in worlds.values()],
                **_targets(db, world, world_id, now, maintenance, filters),
            }
    except SQLAlchemyError:
        raise HTTPException(503, "公共狩猎记录暂时不可用", headers=HEADERS) from None
