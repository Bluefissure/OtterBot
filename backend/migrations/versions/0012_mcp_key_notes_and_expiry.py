"""Private key notes and explicitly non-expiring MCP keys."""

import sqlalchemy as sa
from alembic import op

revision = '0012'
down_revision = '0011'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('mcp_api_keys', sa.Column('note', sa.String(128)))
    op.alter_column('mcp_api_keys', 'expires_at', nullable=True)


def downgrade() -> None:
    # Old deployments cannot represent perpetual keys. Fail closed, never extend access.
    op.execute('UPDATE mcp_api_keys SET expires_at = CURRENT_TIMESTAMP WHERE expires_at IS NULL')
    op.alter_column('mcp_api_keys', 'expires_at', nullable=False)
    op.drop_column('mcp_api_keys', 'note')
