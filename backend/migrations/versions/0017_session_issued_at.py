"""Keep the authentication time independent of the sliding session expiry."""

import sqlalchemy as sa
from alembic import op

revision = '0017'
down_revision = '0016'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('web_sessions', sa.Column('issued_at', sa.DateTime(timezone=True), nullable=False,
                                           server_default=sa.text('CURRENT_TIMESTAMP')))
    # Every existing session was issued with a fixed seven-day lifetime.
    op.execute("UPDATE web_sessions SET issued_at = expires_at - INTERVAL '168 hours'")


def downgrade() -> None:
    # Old versions infer recent authentication from the remaining lifetime.
    op.execute("UPDATE web_sessions SET expires_at = LEAST(expires_at, issued_at + INTERVAL '168 hours')")
    op.drop_column('web_sessions', 'issued_at')
