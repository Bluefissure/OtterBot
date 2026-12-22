"""Public hunt clock snapshots. Only catalog data and public events are read."""

from time import time

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import Connection, func, select
from sqlalchemy.exc import SQLAlchemyError

from .catalog import HuntHistory, Monster, Territory, World
from .hunt_query import PUBLIC_WINDOW_SECONDS

router = APIRouter()
# The catalog stores expansion level caps as rank prefixes, e.g. 90S.
VERSIONS = {"50": "2.0", "60": "3.0", "70": "4.0", "80": "5.0", "90": "6.0", "100": "7.0"}


def _targets(db: Connection, world: int, now: int, maintenance: int | None) -> list[dict]:
    latest = (
        select(
            HuntHistory.monster_id, HuntHistory.instance_id, HuntHistory.source,
            func.max(HuntHistory.time).label("killed"),
        )
        .where(
            HuntHistory.world_id == world,
            HuntHistory.source.in_(("bird", "sonar", "manual")),
            HuntHistory.time > now - PUBLIC_WINDOW_SECONDS,
        )
        .group_by(HuntHistory.monster_id, HuntHistory.instance_id, HuntHistory.source)
        .subquery()
    )
    statement = (
        select(Monster, Territory.name.label("zone"), latest.c.instance_id,
               latest.c.source, latest.c.killed)
        .join(latest, latest.c.monster_id == Monster.id)
        .join(Territory, Territory.id == Monster.territory_id)
        .order_by(latest.c.killed.desc(), Monster.id, latest.c.source)
    )
    targets: dict[tuple, dict] = {}
    for row in db.execute(statement).mappings():
        name = row["cn_name"] or row["name"]
        instance = row["instance_id"]
        # Older catalog entries encode the instance in the name. A relay can
        # report the same line under the unsuffixed entry and an instance ID.
        if name.endswith(("2", "3")):
            name, instance = name[:-1], int(name[-1])
        elif instance == 0:
            instance = 1
        key = (row["territory_id"], name, instance)
        if key in targets and row["source"] in targets[key]["reports"]:
            continue
        killed = row["killed"]
        base = maintenance if maintenance is not None and maintenance > killed else killed
        reset = base > killed
        spawn = row["first_spawn_cooldown"] if reset else row["spawn_cooldown"]
        pop = row["first_pop_cooldown"] if reset else row["pop_cooldown"]
        if not 0 <= spawn < pop:
            continue
        if key not in targets:
            rank = row["rank"].lstrip("0123456789")
            level = row["rank"].removesuffix(rank)
            targets[key] = {
                "name": name, "instance": instance, "zone": row["zone"],
                "rank": rank, "info": row["info"], "version": VERSIONS.get(level),
                "reports": {},
            }
        targets[key]["reports"][row["source"]] = {
            "killed": killed, "base": base, "spawn": base + spawn, "pop": base + pop,
        }
    return list(targets.values())


@router.get("/hunt")
def hunt(request: Request, world_id: int | None = Query(None, gt=0)) -> dict:
    now = int(time())
    try:
        with request.app.state.engine.connect() as db:
            # Like relay_store, prefer the first catalog row for duplicate game IDs.
            worlds = {}
            for row in db.execute(select(World.id, World.world_id, World.name, World.area_id)
                                  .where(World.world_id > 0).order_by(World.area_id, World.id)):
                if row.world_id not in worlds or row.id < worlds[row.world_id].id:
                    worlds[row.world_id] = row
            if world_id is not None and world_id not in worlds:
                raise HTTPException(404, "未找到该服务器")
            if not worlds:
                raise HTTPException(503, "服务器目录尚未就绪")
            if world_id is None:
                world_id = 1044 if 1044 in worlds else next(iter(worlds))
            world = worlds[world_id].id
            maintenance = db.scalar(select(func.max(HuntHistory.time)).where(
                HuntHistory.world_id == world, HuntHistory.source == "maintain",
            ))
            return {
                "now": now, "world_id": world_id, "maintenance": maintenance,
                "worlds": [{"id": w.world_id, "name": w.name, "area": w.area_id}
                           for w in worlds.values()],
                "targets": _targets(db, world, now, maintenance),
            }
    except SQLAlchemyError:
        raise HTTPException(503, "公共狩猎记录暂时不可用") from None
