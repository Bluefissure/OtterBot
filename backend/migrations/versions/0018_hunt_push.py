"""Opt-in hunt tracking for existing browser subscriptions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = '0018'
down_revision = '0017'
branch_labels = None
depends_on = None


def upgrade() -> None:
    data = JSONB().with_variant(sa.JSON(), 'sqlite')
    op.add_column('push_subscriptions', sa.Column('filters', data))
    op.add_column('push_subscriptions', sa.Column('tracking_since', sa.DateTime(timezone=True)))
    op.add_column('push_subscriptions', sa.Column('recent', data, nullable=False, server_default=sa.text("'{}'")))
    if op.get_context().dialect.name == 'postgresql':
        op.create_index('ix_push_tracking_worlds', 'push_subscriptions', ['filters'], postgresql_using='gin',
                        postgresql_ops={'filters': 'jsonb_path_ops'},
                        postgresql_where=sa.text('tracking_since IS NOT NULL'))


def downgrade() -> None:
    if op.get_context().dialect.name == 'postgresql':
        op.drop_index('ix_push_tracking_worlds', table_name='push_subscriptions')
    op.drop_column('push_subscriptions', 'recent')
    op.drop_column('push_subscriptions', 'tracking_since')
    op.drop_column('push_subscriptions', 'filters')
