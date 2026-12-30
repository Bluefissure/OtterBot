"""Durable wakeups, not message contents. The API never needs a broker connection."""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, Connection, DateTime, Engine, Index, Integer, func, insert, select, text
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


class PushJob(Base):
    __tablename__ = 'push_jobs'
    __table_args__ = (
        CheckConstraint("(kind IN ('hunt', 'fate') AND world_id IS NOT NULL AND subscription_id IS NULL) OR "
                        "(kind = 'test' AND world_id IS NULL AND subscription_id IS NOT NULL)", name='push_job_target'),
        Index('ix_push_jobs_pending', 'available_at', 'id', postgresql_where=text('published_at IS NULL')),
        Index('ix_push_jobs_expiry', 'expires_at'),
    )

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, 'sqlite'), primary_key=True)
    kind: Mapped[str]
    world_id: Mapped[int | None]
    subscription_id: Mapped[UUID | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


def enqueue_test(db: Connection, subscription_id: UUID, delay: int) -> None:
    now = datetime.now(UTC)
    due = now + timedelta(seconds=delay)
    db.execute(insert(PushJob).values(kind='test', subscription_id=subscription_id, created_at=now,
                                     available_at=due, expires_at=due + timedelta(seconds=60)))


def stats(engine: Engine) -> dict:
    now = datetime.now(UTC)
    with engine.connect() as db:
        count, oldest, expired = db.execute(select(
            func.count().filter(PushJob.expires_at > now),
            func.min(PushJob.available_at).filter(PushJob.expires_at > now),
            func.count().filter(PushJob.expires_at <= now),
        ).where(PushJob.published_at.is_(None), PushJob.available_at <= now)).one()
        in_flight, published = db.execute(select(func.count(), func.min(PushJob.published_at)).where(
            PushJob.published_at.is_not(None), PushJob.finished_at.is_(None), PushJob.expires_at > now,
        )).one()

    def age(stamp: datetime | None) -> int:
        if stamp is None:
            return 0
        return max(0, int((now - (stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC))).total_seconds()))

    return {'pending': count, 'oldest_seconds': age(oldest), 'expired': expired,
            'in_flight': in_flight, 'in_flight_seconds': age(published)}
