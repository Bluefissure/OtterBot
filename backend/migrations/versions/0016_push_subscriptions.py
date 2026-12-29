"""One Web Push subscription per browser login."""

import sqlalchemy as sa
from alembic import op

revision = '0016'
down_revision = '0015'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'push_subscriptions',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('session_hash', sa.String(64), sa.ForeignKey('web_sessions.token_hash', ondelete='CASCADE'),
                  nullable=False, unique=True),
        sa.Column('endpoint', sa.String(2048), nullable=False, unique=True),
        sa.Column('p256dh', sa.String(87), nullable=False),
        sa.Column('auth', sa.String(22), nullable=False),
    )


def downgrade() -> None:
    op.drop_table('push_subscriptions')
