"""Explicit group subscriptions use game world IDs, not the hunt mirror's keys."""

from datetime import datetime
from time import time

from sqlalchemy import DateTime, ForeignKey, Index, func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from backend.database import Base
from backend.fate_catalog import CATALOG
from backend.fate_store import FateOccurrence
from backend.identity import OfficialGroup


class FateGroupSubscription(Base):
    __tablename__ = 'fate_group_subscriptions'
    __table_args__ = (Index('ix_fate_groups_target', 'world_id', 'target_id', 'subscribed_at'),)

    official_group_id: Mapped[int] = mapped_column(
        ForeignKey(OfficialGroup.id, ondelete='RESTRICT'), primary_key=True)
    world_id: Mapped[int] = mapped_column(primary_key=True)
    target_id: Mapped[int] = mapped_column(primary_key=True)
    subscribed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


def enqueue_fate(session: Session, occurrence: FateOccurrence) -> None:
    """Called only by the live receiver, in the same transaction as the alert."""
    from backend.relay_store import RelayDedup, RelayOutbox

    entry = CATALOG.get(occurrence.fate_id)
    if (not entry or not entry['final'] or occurrence.alerted_at is None
            or occurrence.status != 'active' or occurrence.ended_at is not None
            or (occurrence.progress is not None and occurrence.progress >= 100)):
        return
    # Unlike the hunt cooldown, this key never expires. One outbox ID per occurrence
    # makes the delivery ledger's (outbox_id, official_group_id) the durable claim.
    claim = insert(RelayDedup).values(key=f'official:fate:{occurrence.id}').on_conflict_do_nothing()
    if session.scalar(claim.returning(RelayDedup.key)) is not None:
        session.add(RelayOutbox(payload={
            'kind': 'fate', 'occurrence_id': str(occurrence.id), 'queued_at': time(),
        }))
