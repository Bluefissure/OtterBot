"""Allow explicit quest, hunt clock and gallery grants without granting access."""

from alembic import op

revision = '0015'
down_revision = '0014'
branch_labels = None
depends_on = None

_PREVIOUS = ('hunt_history', 'world_search', 'weather_forecast', 'fishing_windows',
             'ocean_fishing', 'item_search', 'market_price')
_ADDED = ('quest_search', 'quest_detail', 'quest_graph', 'quest_path', 'hunt_clock',
          'hunt_monster_search', 'gallery_search', 'gallery_random', 'gallery_image')


def _allow(tools: tuple[str, ...]) -> None:
    name = 'mcp_permissions_tool_check'
    op.drop_constraint(name, 'mcp_permissions', type_='check')
    op.create_check_constraint(name, 'mcp_permissions', f'tool IN {tools}')


def upgrade() -> None:
    _allow(_PREVIOUS + _ADDED)


def downgrade() -> None:
    op.execute(f'DELETE FROM mcp_permissions WHERE tool IN {_ADDED}')
    _allow(_PREVIOUS)
