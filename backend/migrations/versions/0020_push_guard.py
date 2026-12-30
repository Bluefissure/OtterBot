"""Shared push admission state and operator history."""

import sqlalchemy as sa
from alembic import op

revision = '0020'
down_revision = '0019'
branch_labels = None
depends_on = None


def upgrade() -> None:
    guard = op.create_table('push_guard',
        sa.Column('scope', sa.Text, primary_key=True),
        sa.Column('paused', sa.Boolean, nullable=False, server_default='false'),
        *(sa.Column(name, sa.Double, nullable=False, server_default='0')
          for name in ('watermark', 'next_at', 'until_at')),
        sa.Column('failures', sa.Integer, nullable=False, server_default='0'),
        *(sa.Column(name, sa.BigInteger, nullable=False, server_default='0')
          for name in ('sent', 'failed', 'expired', 'blocked')),
    )
    scopes = ('all', 'qq', 'web', 'hunt', 'test', 'apple', 'google', 'mozilla')
    op.bulk_insert(guard, [{'scope': scope} for scope in scopes])
    op.create_table('push_guard_audit',
        sa.Column('id', sa.Uuid, primary_key=True), sa.Column('actor', sa.Uuid, nullable=False),
        sa.Column('scope', sa.Text, nullable=False), sa.Column('paused', sa.Boolean, nullable=False),
        sa.Column('at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.clock_timestamp()),
    )
    op.create_index('ix_push_guard_audit_at', 'push_guard_audit', ['at'])


def downgrade() -> None:
    op.drop_table('push_guard_audit')
    op.drop_table('push_guard')
