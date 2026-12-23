"""Versioned game sheets, independent of the legacy catalog."""

import sqlalchemy as sa
from alembic import op

revision = '0013'
down_revision = '0012'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'game_version',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column('version', sa.Text(), nullable=False),
        sa.Column('digest', sa.String(64), nullable=False),
        sa.Column('revision', sa.BigInteger(), nullable=False),
        sa.CheckConstraint('id = 1'),
        sa.CheckConstraint('revision > 0'),
    )
    op.create_table(
        'game_quest',
        sa.Column('id', sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('language_names', sa.JSON(), nullable=False),
        sa.Column('quest_type', sa.Integer(), nullable=False),
        sa.Column('is_deprecated', sa.Boolean(), nullable=False),
        sa.Column('level', sa.Integer()),
        sa.Column('issuer_id', sa.BigInteger()),
        sa.Column('issuer_location_id', sa.BigInteger()),
        sa.Column('previous_quest_join', sa.Integer()),
        sa.Column('name_override', sa.Text(), nullable=False),
        sa.Column('aliases', sa.JSON(), nullable=False),
        sa.Column('endpoint', sa.Boolean(), nullable=False),
        sa.Column('endpoint_desc', sa.Text(), nullable=False),
        sa.Column('wiki', sa.Text(), nullable=False),
        sa.Column('tooltip', sa.JSON(), nullable=False),
        sa.Column('icons', sa.JSON(), nullable=False),
    )
    op.create_table(
        'game_quest_edge',
        sa.Column('quest_id', sa.BigInteger(), sa.ForeignKey('game_quest.id'), primary_key=True),
        sa.Column('prerequisite_id', sa.BigInteger(), sa.ForeignKey('game_quest.id'), primary_key=True),
        sa.Column('position', sa.Integer(), nullable=False),
    )
    op.create_index('ix_game_quest_edge_prerequisite_id', 'game_quest_edge', ['prerequisite_id'])
    op.create_table(
        'game_weather',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column('name', sa.Text(), nullable=False),
    )
    op.create_index('ix_game_weather_name', 'game_weather', ['name'])
    op.create_table(
        'game_weather_rate',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=False),
    )
    op.create_table(
        'game_weather_rate_entry',
        sa.Column('rate_id', sa.Integer(), sa.ForeignKey('game_weather_rate.id'), primary_key=True),
        sa.Column('position', sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column('weather_id', sa.Integer(), sa.ForeignKey('game_weather.id'), nullable=False),
        sa.Column('weight', sa.Integer(), nullable=False),
        sa.CheckConstraint('position >= 0'),
        sa.CheckConstraint('weight BETWEEN 1 AND 100'),
    )
    op.create_table(
        'game_weather_zone',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column('name', sa.Text(), nullable=False),
        sa.Column('map_id', sa.Integer(), nullable=False),
        sa.Column('rate_id', sa.Integer(), sa.ForeignKey('game_weather_rate.id'), nullable=False),
        sa.Column('override_rate_id', sa.Integer(), sa.ForeignKey('game_weather_rate.id')),
    )
    op.create_index('ix_game_weather_zone_name', 'game_weather_zone', ['name'])
    op.create_table(
        'game_weather_alias',
        sa.Column('name', sa.Text(), primary_key=True),
        sa.Column('zone_id', sa.Integer(), sa.ForeignKey('game_weather_zone.id'), nullable=False),
    )


def downgrade() -> None:
    op.drop_table('game_weather_alias')
    op.drop_table('game_weather_zone')
    op.drop_table('game_weather_rate_entry')
    op.drop_table('game_weather_rate')
    op.drop_table('game_weather')
    op.drop_table('game_quest_edge')
    op.drop_table('game_quest')
    op.drop_table('game_version')
