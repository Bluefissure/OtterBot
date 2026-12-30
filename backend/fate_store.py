"""Persistent FATE occurrences; game world IDs, Unix seconds."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, Index, Text, func, insert, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from backend.database import Base
from backend.fate_catalog import CATALOG
from backend.push_jobs import PushJob


class FateAuditCursor(Base):
    __tablename__ = 'fate_audit_cursor'

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    since: Mapped[int] = mapped_column(BigInteger)
    until: Mapped[int] = mapped_column(BigInteger)
    position: Mapped[int]


class FateOccurrence(Base):
    __tablename__ = 'fate_occurrences'
    __table_args__ = (
        Index('ix_fate_world_last', 'world_id', 'last_seen'),
        Index('ix_fate_world_end', 'world_id', 'fate_id', 'ended_at'),
        Index('ix_fate_alerted', 'alerted_at'),
        Index('ix_fate_line', 'world_id', 'fate_id', 'instance', 'last_seen'),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    world_id: Mapped[int]
    instance: Mapped[int]
    fate_id: Mapped[int]
    first_seen: Mapped[int] = mapped_column(BigInteger)
    last_seen: Mapped[int] = mapped_column(BigInteger)
    started_at: Mapped[int | None] = mapped_column(BigInteger)
    ends_at: Mapped[int | None] = mapped_column(BigInteger)
    ended_at: Mapped[int | None] = mapped_column(BigInteger)
    progress: Mapped[int | None]
    status: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text)
    zone: Mapped[str] = mapped_column(Text)
    x: Mapped[float | None]
    y: Mapped[float | None]
    alerted_at: Mapped[int | None] = mapped_column(BigInteger)
    observation_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)


@dataclass(frozen=True)
class Observation:
    world_id: int
    fate_id: int
    instance: int
    source: str
    first_seen: int
    last_seen: int
    progress: int | None
    x: float | None
    y: float | None
    started_at: int | None = None
    ends_at: int | None = None
    ended_at: int | None = None
    observation_id: int | None = None
    status: str = 'active'


# MQTT has neither a timestamp nor a spawn identifier. Use a bounded interval
# around actual sightings, not the clock's 15-minute stale-display threshold.
_GAP = 3600
_CLOSED = ('completed', 'failed')


def _match(session: Session, report: Observation) -> FateOccurrence | None:
    f = FateOccurrence
    line = select(f).where(f.world_id == report.world_id, f.fate_id == report.fate_id)
    if report.instance:
        line = line.where(f.instance.in_((0, report.instance)))
    if report.observation_id is not None:
        known = session.scalar(line.where(f.observation_id == report.observation_id))
        if known is not None:
            return known

    since = report.started_at or report.first_seen
    until = report.ended_at or report.last_seen
    nearby = (f.last_seen >= since - _GAP) & (f.first_seen <= until + _GAP)
    if report.started_at:
        nearby |= f.started_at == report.started_at
    matches: list[FateOccurrence] = []
    for row in session.scalars(line.where(nearby).order_by(f.last_seen.desc())):
        if report.observation_id and row.observation_id:
            continue
        if report.started_at and row.started_at and report.started_at != row.started_at:
            continue
        if report.started_at and report.started_at > (row.ended_at or row.last_seen):
            continue
        if row.started_at and until < row.started_at:
            continue
        matches.append(row)
    if report.started_at:
        exact = [r for r in matches if r.started_at == report.started_at]
        if exact:
            matches = exact
    # A zero line may be filled in later, but never arbitrarily choose between
    # two instances. An ambiguous live report gets its own reusable zero-line row.
    for candidate in matches:
        if candidate.instance == report.instance:
            return candidate
    return matches[0] if len(matches) == 1 else None


def record(session: Session, report: Observation, *, live: bool) -> FateOccurrence:
    """A shadow/snapshot sighting is not a live claim."""
    item = CATALOG[report.fate_id]
    # Lock absent rows too: the two receivers can see the first report together.
    session.execute(select(func.pg_advisory_xact_lock(report.world_id, -report.fate_id)))
    row = _match(session, report)
    fresh = row is None
    if row is None:
        row = FateOccurrence(world_id=report.world_id, instance=report.instance, fate_id=report.fate_id,
                             source=report.source, zone=item['zone'], first_seen=report.first_seen,
                             last_seen=report.last_seen, status=report.status)
        session.add(row)
    else:
        sources = set(row.source.split(','))
        if report.source not in sources:
            row.source = ','.join(sorted(sources | {report.source}))
        row.first_seen = min(row.first_seen, report.first_seen)
        if not row.instance and report.instance:
            row.instance = report.instance

    if report.observation_id is not None:
        row.observation_id = report.observation_id
    if report.started_at is not None:
        row.started_at = report.started_at
    if report.ends_at is not None and (row.ends_at is None or report.last_seen >= row.last_seen):
        row.ends_at = report.ends_at
    terminal = report.status in _CLOSED
    if row.status == 'completed' and report.status != 'completed':
        terminal = False
    if fresh or row.status not in _CLOSED or terminal:
        if report.x is not None and (row.x is None or report.last_seen >= row.last_seen):
            row.x, row.y = report.x, report.y
        if report.progress is not None and (row.progress is None or report.progress > row.progress):
            row.progress = report.progress
        if terminal:
            if row.ended_at is None or report.observation_id is not None or row.status != report.status:
                row.ended_at = report.ended_at
            row.status = report.status
        elif report.last_seen > row.last_seen or (report.last_seen == row.last_seen and (
                report.status == 'unknown' or row.observation_id is None)):
            row.status = report.status
        row.last_seen = max(row.last_seen, report.last_seen)
    notify = (live and item['final'] and row.alerted_at is None and row.progress != 100
              and report.status == row.status == 'active' and row.ended_at is None
              and (row.ends_at is None or row.ends_at > report.last_seen))
    if notify:
        row.alerted_at = report.last_seen
    elif not fresh and not session.is_modified(row):
        return row
    session.flush()
    if notify:
        from backend.fate_groups import enqueue_fate

        enqueue_fate(session, row)
        at = datetime.fromtimestamp(report.last_seen, UTC)
        # Receivers can insert only these four columns, not read or modify jobs.
        session.execute(insert(Base.metadata.tables[PushJob.__tablename__]).inline().values(
            kind='fate', world_id=row.world_id, available_at=at, expires_at=at + timedelta(seconds=60)))
    session.execute(select(func.pg_notify('otterbot_fate', str(report.world_id))))
    return row
