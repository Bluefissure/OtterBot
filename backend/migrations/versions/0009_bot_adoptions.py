"""Store account-owned OneBot applications separately from verified publication."""

import sqlalchemy as sa
from alembic import op

revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'bot_adoptions',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('owner_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('user_id', sa.String(20), nullable=False),
        sa.Column('name', sa.String(64), nullable=False),
        sa.Column('auto_accept_friend', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('auto_accept_invite', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('public', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('verified', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('owner_id', 'user_id'),
    )
    op.create_index('uq_bot_adoptions_verified', 'bot_adoptions', ['user_id'],
                    unique=True, postgresql_where=sa.text('verified'))


def downgrade() -> None:
    op.drop_table('bot_adoptions')
