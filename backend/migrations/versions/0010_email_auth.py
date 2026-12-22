"""Verified email login and expiring authentication state."""

import sqlalchemy as sa
from alembic import op

revision = '0010'
down_revision = '0009'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'email_credentials',
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('email', sa.String(254), unique=True, nullable=False),
        sa.Column('password_hash', sa.String(255), nullable=False),
    )
    for table, field in [('email_challenges', sa.Column('code_hash', sa.String(64), nullable=False)),
                         ('account_rate_limits', sa.Column('hits', sa.Integer(), nullable=False))]:
        op.create_table(table, sa.Column('key', sa.String(64), primary_key=True), field,
                        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False))
        op.create_index(f'ix_{table}_expires_at', table, ['expires_at'])


def downgrade() -> None:
    op.drop_table('account_rate_limits')
    op.drop_table('email_challenges')
    op.drop_table('email_credentials')
