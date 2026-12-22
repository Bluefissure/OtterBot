"""Reserve optional third-party QQ number metadata outside the identity store."""

from alembic import op
import sqlalchemy as sa

revision = '0004'
down_revision = '0003'


def upgrade() -> None:
    op.create_table(
        'qq_number_records',
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('qq_number', sa.String(20), nullable=False),
    )


def downgrade() -> None:
    op.drop_table('qq_number_records')
