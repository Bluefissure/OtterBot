"""Read-only public hunt clocks for MCP, keyed by game world ID."""

from dataclasses import dataclass
from itertools import groupby
from time import time
from typing import Annotated, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, field_validator, model_validator

from sqlalchemy import Engine, case, func, or_, select

from backend.catalog import HISTORY_WINDOW_SECONDS, HuntHistory, Monster, Territory, World
from .hunt_catalog import VERSIONS, delivery_worlds


def hunt_history(engine: Engine, world_id: int, limit: int = 20) -> list[dict]:
    """Return the newest effective kills, with Unix timestamps in seconds."""
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit must be an integer from 1 to 50")

    now = time()
    window = HuntHistory.time.between(int(now) - HISTORY_WINDOW_SECONDS + 1, int(now))
    instance = case((HuntHistory.instance_id == 0, 1), else_=HuntHistory.instance_id)
    latest = (
        select(
            World.name.label("world"), HuntHistory.monster_id, instance.label("instance"),
            func.max(HuntHistory.time).label("killed"),
        )
        .join(World, World.id == HuntHistory.world_id)
        .where(
            World.world_id == world_id,
            HuntHistory.source.in_(("bird", "sonar", "manual")),
            window,
        )
        .group_by(World.name, HuntHistory.monster_id, instance)
        .subquery()
    )
    maintenance = (
        select(World.name.label("world"), func.max(HuntHistory.time).label("at"))
        .join(World, World.id == HuntHistory.world_id)
        .where(World.world_id == world_id, HuntHistory.source == "maintain", window)
        .group_by(World.name)
        .subquery()
    )
    # Maintenance resets existing clocks; it never brings expired kills back into view.
    reset = maintenance.c.at > latest.c.killed
    base = func.greatest(latest.c.killed, maintenance.c.at)
    spawn = case((reset, Monster.first_spawn_cooldown), else_=Monster.spawn_cooldown)
    pop = case((reset, Monster.first_pop_cooldown), else_=Monster.pop_cooldown)
    statement = (
        select(
            latest.c.world, Monster.cn_name.label("monster"), latest.c.instance,
            Territory.name.label("territory"), Monster.rank, Monster.info,
            base.label("kill_timestamp"), (base + spawn).label("next_spawn_timestamp"),
            (base + pop).label("next_pop_timestamp"), (base + spawn >= now).label("in_cooldown"),
        )
        .select_from(latest)
        .outerjoin(maintenance, maintenance.c.world == latest.c.world)
        .join(Monster, Monster.id == latest.c.monster_id)
        .join(Territory, Territory.id == Monster.territory_id)
        .where(pop != 0, pop != spawn)
        .order_by(base.desc(), latest.c.world, Monster.cn_name, latest.c.instance.nulls_first(), Monster.id)
        .limit(limit)
    )
    with engine.connect() as db:
        rows = [dict(row) for row in db.execute(statement).mappings()]

    # Legacy names can already encode the instance, overriding the recorded number.
    for row in rows:
        suffix = row["monster"][-1:]
        if suffix in ("2", "3"):
            if row["instance"] != int(suffix):
                row["instance"] = suffix
        elif row["instance"] in (2, 3):
            row["monster"] += str(row["instance"])
    return rows


_MAX_WORLDS = 64


class HuntFilters(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    # Omission selects the catalog default; an explicit empty list is invalid.
    world_ids: list[PositiveInt] = Field(default_factory=list, min_length=1, max_length=_MAX_WORLDS)
    version: str = ""
    source: Literal["", "bird", "sonar", "manual"] = ""
    stage: Literal["", "active", "cooling"] = ""
    query: str = Field("", max_length=256, pattern=r"^[^\x00]*$")
    favorites: list[Annotated[str, Field(max_length=128, pattern=r"^[^\x00]*$")]] | None = Field(None, max_length=2048)

    @model_validator(mode="before")
    @classmethod
    def legacy_world(cls, value: object) -> object:
        if isinstance(value, dict) and "world_id" in value and "world_ids" not in value:
            value = value.copy()
            world_id = value.pop("world_id")
            if world_id is not None:
                value["world_ids"] = [world_id]
        return value

    @field_validator("world_ids")
    @classmethod
    def unique_worlds(cls, value: list[int]) -> list[int]:
        if len(set(value)) != len(value):
            raise ValueError("服务器编号重复")
        return value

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
    versions: set[str]
    targets: list[dict]


def _load(engine: Engine, world: int, now: int) -> _WorldData:
    return _load_worlds(engine, [world], now)[world]


def _load_worlds(engine: Engine, worlds: list[int], now: int) -> dict[int, _WorldData]:
    start = now - HISTORY_WINDOW_SECONDS + 1
    history = (
        select(HuntHistory.world_id, HuntHistory.monster_id, HuntHistory.instance_id, HuntHistory.source,
               func.max(HuntHistory.time).label("killed"))
        .where(HuntHistory.world_id.in_(worlds), HuntHistory.source.in_(("bird", "sonar", "manual")),
               HuntHistory.time.between(start, now))
        .group_by(HuntHistory.world_id, HuntHistory.monster_id, HuntHistory.instance_id, HuntHistory.source)
        .subquery()
    )
    latest = history.c
    # Legacy line aliases and explicit instances fold into the same clock.
    # Pick its ID from the catalog, not whichever source reported most recently.
    name = func.coalesce(func.nullif(Monster.cn_name, ""), Monster.name)
    base = case((func.substr(name, func.length(name), 1).in_(("2", "3")), func.substr(name, 1, func.length(name) - 1)),
                else_=name)
    identities = select(
        Monster.id, func.min(Monster.id).over(partition_by=(Monster.territory_id, base)).label("monster_id"),
    ).subquery()
    reports = (
        select(identities.c.monster_id, Monster.territory_id, Monster.rank, Monster.name, Monster.cn_name, Monster.info,
               Monster.spawn_cooldown, Monster.pop_cooldown, Monster.first_spawn_cooldown,
               Monster.first_pop_cooldown, Territory.name.label("zone"),
               latest.world_id, latest.instance_id, latest.source, latest.killed)
        .select_from(Monster)
        .join(history, latest.monster_id == Monster.id)
        .join(identities, identities.c.id == Monster.id)
        .join(Territory, Territory.id == Monster.territory_id)
        .order_by(latest.world_id, latest.killed.desc(), Monster.id, latest.source, latest.instance_id)
    )
    # Future-dated reports can enter the window without a new write or a NOTIFY.
    future = HuntHistory.time > now
    reset = (HuntHistory.source == "maintain") & HuntHistory.time.between(start, now)
    deadlines = (
        select(HuntHistory.world_id, func.max(HuntHistory.time).filter(reset),
               func.min(HuntHistory.time).filter(future))
        .where(HuntHistory.world_id.in_(worlds), reset | future)
        .group_by(HuntHistory.world_id)
    )
    snapshots = {world: _WorldData(now, None, None, set(), []) for world in worlds}
    with engine.connect() as db:
        if engine.dialect.name == "postgresql":
            db.execution_options(isolation_level="REPEATABLE READ")
        for world, maintenance, expiry in db.execute(deadlines):
            data = snapshots[cast(int, world)]  # IN (selected worlds) excludes NULL.
            data.maintenance = maintenance
            if maintenance is not None:
                deadline = maintenance + HISTORY_WINDOW_SECONDS
                if expiry is None or deadline < expiry:
                    expiry = deadline
            data.next_expiry = expiry
        for world, rows in groupby(db.execute(reports), key=lambda row: row.world_id):
            _populate(snapshots[world], rows, identify=True)
    return snapshots


def _populate(data: _WorldData, rows, *, identify: bool = False) -> None:
    maintenance, expiry = data.maintenance, data.next_expiry

    # First valid report determines display order, metadata and the default clock.
    # Collapse legacy line suffixes and instances 0/1 before deduplicating sources.
    targets: dict[tuple, dict] = {}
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
                data.versions.add(version)
            targets[key] = dict(name=name, instance=instance, zone=row.zone, rank=rank,
                                info=row.info, version=version, reports={})
            if identify:
                targets[key]["id"] = f"{row.monster_id}:{instance if instance is not None else 'null'}"
        details = targets[key]["reports"]
        if row.source not in details:
            details[row.source] = dict(killed=row.killed, base=base, spawn=base + spawn, pop=base + pop)
            deadline = row.killed + HISTORY_WINDOW_SECONDS
            if expiry is None or deadline < expiry:
                expiry = deadline
    data.next_expiry = expiry
    data.targets.extend(targets.values())


def _target(world_id: int, target: dict, identified: bool) -> dict:
    item = {**target, "world_id": world_id}
    if identified:
        item["id"] = f"{world_id}:{target['id']}"
    else:
        item.pop("id", None)
    return item


def _filter(snapshots: dict[int, _WorldData], now: int, filters: HuntFilters, *, offset: int = 0,
            limit: int | None = None, identified: bool = False) -> dict:
    term = filters.query.strip().lower()
    favorites = set(filters.favorites) if filters.favorites is not None else None
    targets = []
    versions = set()
    matched = 0
    total = active = cooling = 0
    next_transition = next_expiry = None
    for world_id, data in snapshots.items():
        total += len(data.targets)
        versions.update(data.versions)
        if data.next_expiry is not None and (next_expiry is None or data.next_expiry < next_expiry):
            next_expiry = data.next_expiry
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
            matched += 1
            if matched > offset and (limit is None or len(targets) < limit):
                targets.append(_target(world_id, target, identified))
    maintenance = next(iter(snapshots.values())).maintenance if len(snapshots) == 1 else None
    return {**({"matched": matched} if limit is not None else {}), "targets": targets, "versions": sorted(versions, reverse=True), "total": total,
            "counts": [active + cooling, active, cooling], "next_transition": next_transition,
            "next_expiry": next_expiry, "maintenance": maintenance}


def resolve_worlds(engine: Engine, world_ids: list[int]) -> tuple[dict[int, int], list[dict]]:
    with engine.connect() as db:
        catalog = select(World.id, World.world_id, World.name, World.area_id).where(
            World.id.in_(delivery_worlds())).order_by(World.area_id, World.id)
        worlds = {row.world_id: row for row in db.execute(catalog)}
    if any(world_id not in worlds for world_id in world_ids):
        raise ValueError("未找到该服务器")
    if not worlds:
        raise LookupError("服务器目录尚未就绪")
    if not world_ids:
        world_ids = [1060 if 1060 in worlds else next(iter(worlds))]
    return {world_id: worlds[world_id].id for world_id in world_ids}, [
        {"id": w.world_id, "name": w.name, "area": w.area_id} for w in worlds.values()
    ]


def clock_page(engine: Engine, filters: HuntFilters, offset: int, limit: int) -> dict:
    selected, worlds = resolve_worlds(engine, filters.world_ids)
    now = int(time())
    loaded = _load_worlds(engine, list(selected.values()), now)
    snapshots = {wid: loaded[key] for wid, key in selected.items()}
    result = _filter(snapshots, now, filters, offset=offset, limit=limit)
    end = offset + len(result["targets"])
    return {
        **result, "now": now, "offset": offset,
        "next_offset": end if end < result["matched"] else None,
        "worlds": [{**world, "maintenance": snapshots[world["id"]].maintenance}
                   for world in worlds if world["id"] in snapshots],
    }


def monster_page(engine: Engine, query: str, offset: int, limit: int) -> dict:
    statement = (
        select(Monster.id, Monster.name, Monster.cn_name, Territory.name.label("zone"),
               Monster.rank, Monster.info, Monster.spawn_cooldown, Monster.pop_cooldown,
               Monster.first_spawn_cooldown, Monster.first_pop_cooldown)
        .join(Territory, Territory.id == Monster.territory_id)
        .order_by(Monster.id).offset(offset).limit(limit + 1)
    )
    term = query.strip().lower()
    if term:
        statement = statement.where(or_(*(
            func.lower(column).contains(term, autoescape=True)
            for column in (Monster.name, Monster.cn_name, Territory.name)
        )))
    with engine.connect() as db:
        rows = db.execute(statement).mappings().all()
    monsters = []
    for row in rows[:limit]:
        rank = row["rank"].lstrip("0123456789")
        level = row["rank"].removesuffix(rank)
        monsters.append({**row, "level": int(level) if level else None,
                         "rank": rank, "version": VERSIONS.get(level)})
    return {"monsters": monsters, "offset": offset,
            "next_offset": offset + limit if len(rows) > limit else None}
