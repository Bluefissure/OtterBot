"""Read-only public hunt clocks for MCP, keyed by game world ID."""

from time import time

from sqlalchemy import Engine, case, func, select

from backend.catalog import HISTORY_WINDOW_SECONDS, HuntHistory, Monster, Territory, World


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
