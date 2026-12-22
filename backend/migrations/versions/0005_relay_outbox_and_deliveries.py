"""Relay outbox and deliveries

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-22 18:12:12.863350
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0005'
down_revision: str | Sequence[str] | None = '0004'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("CREATE SEQUENCE hunt_history_relay_id_seq AS bigint INCREMENT BY -1 MAXVALUE -1 START WITH -1")
    # A downgrade preserves history, so never recycle its negative IDs on re-upgrade.
    op.execute("""
        SELECT setval('hunt_history_relay_id_seq', coalesce(min(id) - 1, -1), false)
        FROM hunt_history WHERE id < 0
    """)
    op.create_table('relay_dedup',
    sa.Column('key', sa.Text(), nullable=False),
    sa.Column('claimed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('key')
    )
    op.create_table('relay_outbox',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_relay_outbox_pending', 'relay_outbox', ['id'], unique=False, postgresql_where=sa.text('published_at IS NULL'))
    op.create_table('relay_deliveries',
    sa.Column('outbox_id', sa.BigInteger(), nullable=False),
    sa.Column('official_group_id', sa.BigInteger(), nullable=False),
    sa.Column('claimed_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('sent_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('attempts', sa.Integer(), server_default=sa.text('1'), nullable=False),
    sa.Column('retryable', sa.Boolean(), server_default=sa.false(), nullable=False),
    sa.ForeignKeyConstraint(['official_group_id'], ['official_groups.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['outbox_id'], ['relay_outbox.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('outbox_id', 'official_group_id')
    )
    op.create_index('ix_relay_deliveries_unconfirmed', 'relay_deliveries', ['claimed_at'], unique=False, postgresql_where=sa.text('sent_at IS NULL'))


def downgrade() -> None:
    op.execute("DROP SEQUENCE hunt_history_relay_id_seq")
    op.drop_index('ix_relay_deliveries_unconfirmed', table_name='relay_deliveries', postgresql_where=sa.text('sent_at IS NULL'))
    op.drop_table('relay_deliveries')
    op.drop_index('ix_relay_outbox_pending', table_name='relay_outbox', postgresql_where=sa.text('published_at IS NULL'))
    op.drop_table('relay_outbox')
    op.drop_table('relay_dedup')
