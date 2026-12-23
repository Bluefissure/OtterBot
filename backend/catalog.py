"""Legacy game catalog and public hunt history, in import dependency order."""

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base

HISTORY_WINDOW_SECONDS = 7 * 86400


class World(Base):
    __tablename__ = "worlds"

    # Legacy foreign keys reference Server.id, not the game's worldId.
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(16), index=True)
    csv_name: Mapped[str | None] = mapped_column(String(16))
    area_id: Mapped[int]
    group_id: Mapped[int]
    alter_names: Mapped[str] = mapped_column(Text)
    world_id: Mapped[int]


class Territory(Base):
    __tablename__ = "territories"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(32))
    nickname: Mapped[str] = mapped_column(Text)
    weather_rate_id: Mapped[int | None] = mapped_column(BigInteger)
    map_id: Mapped[int]


class Monster(Base):
    __tablename__ = "monsters"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    __table_args__ = (UniqueConstraint("name", deferrable=True),)
    name: Mapped[str] = mapped_column(String(32))
    cn_name: Mapped[str] = mapped_column(String(32))
    territory_id: Mapped[int] = mapped_column(ForeignKey("territories.id", deferrable=True))
    rank: Mapped[str] = mapped_column(String(5))
    spawn_cooldown: Mapped[int]
    first_spawn_cooldown: Mapped[int]
    pop_cooldown: Mapped[int]
    first_pop_cooldown: Mapped[int]
    info: Mapped[str] = mapped_column(String(128))
    monster_key: Mapped[int] = mapped_column(index=True)


class HuntHistory(Base):
    __tablename__ = "hunt_history"
    __table_args__ = (
        CheckConstraint("source IN ('bird', 'sonar', 'manual', 'maintain')", name="public_source"),
        CheckConstraint(
            "source <> 'maintain' OR (monster_id IS NULL AND instance_id IS NULL)",
            name="world_maintenance",
        ),
        Index("ix_hunt_history_source_time", "source", "time"),
        Index("ix_hunt_history_world_source_time", "world_id", "source", "time"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    world_id: Mapped[int | None] = mapped_column(ForeignKey("worlds.id", deferrable=True))
    monster_id: Mapped[int | None] = mapped_column(ForeignKey("monsters.id", deferrable=True))
    instance_id: Mapped[int | None]
    source: Mapped[str] = mapped_column(String(16))
    time: Mapped[int] = mapped_column(BigInteger)


# The importer supplies the same (cutoff, now] bounds for every public source.
SOURCES = (
    (
        Base.metadata.tables[World.__tablename__],
        """SELECT w.id AS id, w.name AS name, w.csv_name AS csv_name,
                  w.areaId AS area_id, w.groupId AS group_id,
                  w.alter_names AS alter_names, w.worldId AS world_id
           FROM ffxivbot_server AS w""",
    ),
    (
        Base.metadata.tables[Territory.__tablename__],
        """SELECT t.id AS id, t.name AS name, t.nickname AS nickname,
                  t.weather_rate_id AS weather_rate_id, t.mapid AS map_id
           FROM ffxivbot_territory AS t""",
    ),
    (
        Base.metadata.tables[Monster.__tablename__],
        """SELECT m.id AS id, m.name AS name, m.cn_name AS cn_name,
                  m.territory_id AS territory_id, m.`rank` AS `rank`,
                  m.spawn_cooldown AS spawn_cooldown,
                  m.first_spawn_cooldown AS first_spawn_cooldown,
                  m.pop_cooldown AS pop_cooldown,
                  m.first_pop_cooldown AS first_pop_cooldown,
                  m.info AS info, m.`key` AS monster_key
           FROM ffxivbot_monster AS m""",
    ),
    (
        Base.metadata.tables[HuntHistory.__tablename__],
        """SELECT h.id AS id, h.server_id AS world_id,
                  CASE WHEN h.log_type <> 'maintain' THEN h.monster_id END AS monster_id,
                  CASE WHEN h.log_type <> 'maintain' THEN h.instance_id END AS instance_id,
                  h.log_type AS source, h.`time` AS `time`
           FROM ffxivbot_huntlog AS h
           WHERE h.`time` > %s AND h.`time` <= %s
             AND BINARY(h.log_type) IN ('bird', 'sonar', 'manual', 'maintain')""",
    ),
)
