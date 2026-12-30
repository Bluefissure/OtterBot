"""Explicit QQ group opt-ins for special FATE targets."""

import sqlalchemy as sa
from alembic import op

revision = '0022'
down_revision = '0021'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'fate_group_subscriptions',
        sa.Column('official_group_id', sa.BigInteger(), nullable=False),
        sa.Column('world_id', sa.Integer(), nullable=False),
        sa.Column('target_id', sa.Integer(), nullable=False),
        sa.Column('subscribed_at', sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text('clock_timestamp()')),
        sa.ForeignKeyConstraint(['official_group_id'], ['official_groups.id'], ondelete='RESTRICT'),
        sa.PrimaryKeyConstraint('official_group_id', 'world_id', 'target_id'),
    )
    op.create_index('ix_fate_groups_target', 'fate_group_subscriptions',
                    ['world_id', 'target_id', 'subscribed_at'])


def downgrade() -> None:
    op.drop_table('fate_group_subscriptions')
