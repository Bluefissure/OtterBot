"""Resolve relay events and atomically record history and official push work."""

from dataclasses import asdict
from datetime import datetime, timedelta
from time import time

from sqlalchemy import BigInteger, DateTime, Engine, Index, Sequence, Text, extract, func, select, text
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from backend.catalog import HuntHistory, Monster, Territory, World
from backend.database import Base, session_scope
from backend.fate_catalog import CATALOG
from backend.fate_store import Observation, record
from utils.hunt_relay.official import accepts_event, accepts_rank
from utils.hunt_relay.protocol import FateEvent, HuntEvent
from utils.hunt_relay.special_fates import FATE_NAMES, SPECIAL_FATES


# Positive IDs belong to the legacy importer. Keep its explicit-ID mapping intact.
HUNT_HISTORY_RELAY_ID = Sequence(
    "hunt_history_relay_id_seq", metadata=Base.metadata, data_type=BigInteger(),
    start=-1, increment=-1, maxvalue=-1,
)


class RelayDedup(Base):
    __tablename__ = "relay_dedup"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    claimed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RelayOutbox(Base):
    __tablename__ = "relay_outbox"
    __table_args__ = (
        Index("ix_relay_outbox_pending", "id", postgresql_where=text("published_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    payload: Mapped[dict] = mapped_column(JSONB)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


def _claim(session: Session, key: str) -> bool:
    # The unique key serializes concurrent arrivals. Duplicates never extend the window.
    claim = insert(RelayDedup).values(key=key)
    statement = claim.on_conflict_do_update(
        index_elements=[RelayDedup.key],
        set_={"claimed_at": claim.excluded.claimed_at},
        where=RelayDedup.claimed_at <= claim.excluded.claimed_at - timedelta(seconds=3600),
    ).returning(RelayDedup.key)
    return session.scalar(statement) is not None


def _fate_summary(event: HuntEvent, server_name: str) -> str:
    if event.source == "bird":
        if event.target_id not in SPECIAL_FATES:
            return f"Skipping unknown Bird FATE {event.target_id}"
        rank, name = SPECIAL_FATES[event.target_id]
        name = f"{rank} {name}"
    else:
        name = FATE_NAMES.get(event.target_id, f"Unknown_Fate: {event.target_id}")
    return f"{event.source} FATE {event.relay_key} {server_name}/{name} zone={event.zone_id}"


class RelayStore:
    def __init__(self, engine: Engine, *, shadow: bool = True):
        self.engine = engine
        self.shadow = shadow

    def __call__(self, event: HuntEvent) -> str:
        with session_scope(self.engine) as session:
            # Neither game ID is unique in the mirror. Django's first() orders by PK.
            world = session.execute(
                select(World.id, World.name).where(World.world_id == event.world_id)
                .order_by(World.id).limit(1)
            ).one_or_none()
            if world is None:
                return f"Skipping unknown world {event.world_id}"
            world_id, server_name = world
            if event.kind == "fate":
                if event.target_id in CATALOG:
                    now = int(time())
                    progress = event.progress if isinstance(event, FateEvent) else None
                    completed = progress == 100
                    record(session, Observation(
                        event.world_id, event.target_id, event.instance_id, event.source,
                        now, now, progress, event.map_x, event.map_y,
                        status="completed" if completed else "active", ended_at=now if completed else None,
                    ), live=not self.shadow)
                return _fate_summary(event, server_name)

            monster = session.execute(
                select(Monster.id, Monster.cn_name, Monster.name, Monster.rank,
                       Territory.name, Territory.map_id)
                .join(Territory).where(Monster.monster_key == event.target_id)
                .order_by(Monster.id).limit(1)
            ).one_or_none()
            if monster is None:
                return f"Skipping unknown monster {event.target_id}"
            monster_id, cn_name, name, rank, territory_name, map_id = monster
            name = cn_name or name
            key = event.relay_key
            history = "duplicate"
            if _claim(session, f"history:{event.source}:{key}"):
                session.execute(insert(HuntHistory).values(
                    id=HUNT_HISTORY_RELAY_ID.next_value(), world_id=world_id, monster_id=monster_id,
                    instance_id=event.instance_id, source=event.source,
                    time=func.floor(extract("epoch", func.now())),
                ))
                history = "recorded"

            # An earlier partial-health or shadow sighting must not suppress a live push.
            outbox = "shadow" if self.shadow else "ineligible"
            if not self.shadow and accepts_event(event) and accepts_rank(rank):
                outbox = "duplicate"
                # Shared by Bird and Sonar. Keep the deployed key so existing claims
                # and a still-running Sonar receiver arbitrate the same one-hour window.
                if _claim(session, f"official:sonar:{key}"):
                    session.add(RelayOutbox(payload={
                        "queued_at": time(),
                        "world_id": world_id, "rank": rank, "event": asdict(event),
                        "server_name": server_name, "name": name,
                        "territory_name": territory_name, "map_id": map_id,
                    }))
                    outbox = "queued"
            return (f"{event.source} hunt {key} {server_name}/{name} "
                    f"history={history} outbox={outbox}")
