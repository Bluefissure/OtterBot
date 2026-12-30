"""Opt-in FATE tracking and durable per-browser occurrence claims."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = '0023'
down_revision = '0022'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('push_subscriptions', sa.Column('fate_filters', JSONB().with_variant(sa.JSON(), 'sqlite')))
    op.add_column('push_subscriptions', sa.Column('fate_tracking_since', sa.DateTime(timezone=True)))
    if op.get_context().dialect.name == 'postgresql':
        op.create_index('ix_push_fate_worlds', 'push_subscriptions', ['fate_filters'], postgresql_using='gin',
                        postgresql_ops={'fate_filters': 'jsonb_path_ops'},
                        postgresql_where=sa.text('fate_tracking_since IS NOT NULL'))
    op.create_table(
        'fate_push_claims',
        sa.Column('subscription_id', sa.Uuid(), sa.ForeignKey('push_subscriptions.id', ondelete='CASCADE'),
                  primary_key=True),
        sa.Column('occurrence_id', sa.Uuid(), primary_key=True),
        sa.Column('claimed_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('CURRENT_TIMESTAMP')),
    )


def downgrade() -> None:
    op.drop_table('fate_push_claims')
    if op.get_context().dialect.name == 'postgresql':
        op.drop_index('ix_push_fate_worlds', table_name='push_subscriptions')
    op.drop_column('push_subscriptions', 'fate_tracking_since')
    op.drop_column('push_subscriptions', 'fate_filters')
