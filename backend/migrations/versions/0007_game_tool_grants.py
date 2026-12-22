"""Allow explicit per-game-tool grants without expanding existing permissions."""

from alembic import op

revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


_TABLE = 'mcp_permissions'
_CHECK = 'mcp_permissions_tool_check'


def upgrade() -> None:
    op.drop_constraint(_CHECK, _TABLE, type_='check')
    op.create_check_constraint(_CHECK, _TABLE, "tool IN ('hunt_history', 'world_search', 'weather_forecast', "
                                              "'fishing_windows', 'ocean_fishing', 'item_search', 'market_price')")


def downgrade() -> None:
    op.execute("DELETE FROM mcp_permissions WHERE tool <> 'hunt_history'")
    op.drop_constraint(_CHECK, _TABLE, type_='check')
    op.create_check_constraint(_CHECK, _TABLE, "tool = 'hunt_history'")
