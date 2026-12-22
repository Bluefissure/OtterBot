"""Catalog history identity

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-22 17:24:32.714943
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = '0002'
down_revision: str | Sequence[str] | None = '0001'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('official_groups',
    sa.Column('id', sa.BigInteger(), nullable=False),
    sa.Column('app_id', sa.String(length=64), nullable=False),
    sa.Column('group_openid', sa.String(length=32), nullable=False),
    sa.CheckConstraint("btrim(app_id) <> ''"),
    sa.CheckConstraint("group_openid ~ '^[0-9a-fA-F]{32}$'"),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('app_id', 'group_openid')
    )
    op.create_table('territories',
    sa.Column('id', sa.BigInteger(), autoincrement=False, nullable=False),
    sa.Column('name', sa.String(length=32), nullable=False),
    sa.Column('nickname', sa.Text(), nullable=False),
    sa.Column('weather_rate_id', sa.BigInteger(), nullable=True),
    sa.Column('map_id', sa.Integer(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('users',
    sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('worlds',
    sa.Column('id', sa.BigInteger(), autoincrement=False, nullable=False),
    sa.Column('name', sa.String(length=16), nullable=False),
    sa.Column('csv_name', sa.String(length=16), nullable=True),
    sa.Column('area_id', sa.Integer(), nullable=False),
    sa.Column('group_id', sa.Integer(), nullable=False),
    sa.Column('alter_names', sa.Text(), nullable=False),
    sa.Column('world_id', sa.Integer(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_worlds_name'), 'worlds', ['name'], unique=False)
    op.create_table('hunt_subscriptions',
    sa.Column('official_group_id', sa.BigInteger(), nullable=False),
    sa.Column('world_id', sa.BigInteger(), nullable=False),
    sa.Column('rank', sa.String(length=16), nullable=False),
    sa.Column('enabled', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.ForeignKeyConstraint(['official_group_id'], ['official_groups.id'], ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['world_id'], ['worlds.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('official_group_id', 'world_id', 'rank')
    )
    op.create_table('monsters',
    sa.Column('id', sa.BigInteger(), autoincrement=False, nullable=False),
    sa.Column('name', sa.String(length=32), nullable=False),
    sa.Column('cn_name', sa.String(length=32), nullable=False),
    sa.Column('territory_id', sa.BigInteger(), nullable=False),
    sa.Column('rank', sa.String(length=5), nullable=False),
    sa.Column('spawn_cooldown', sa.Integer(), nullable=False),
    sa.Column('first_spawn_cooldown', sa.Integer(), nullable=False),
    sa.Column('pop_cooldown', sa.Integer(), nullable=False),
    sa.Column('first_pop_cooldown', sa.Integer(), nullable=False),
    sa.Column('info', sa.String(length=128), nullable=False),
    sa.Column('monster_key', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['territory_id'], ['territories.id'], deferrable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('name', deferrable=True)
    )
    op.create_index(op.f('ix_monsters_monster_key'), 'monsters', ['monster_key'], unique=False)
    op.create_table('qq_identities',
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('issuer', sa.String(length=160), nullable=False),
    sa.Column('subject', sa.String(length=128), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=False),
    sa.Column('bound_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("btrim(issuer) <> '' AND btrim(subject) <> ''"),
    sa.CheckConstraint("kind IN ('connect', 'private_bot', 'group_member', 'union')"),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('kind', 'issuer', 'subject'),
    sa.UniqueConstraint('user_id', 'kind', 'issuer')
    )
    op.create_table('hunt_history',
    sa.Column('id', sa.BigInteger(), autoincrement=False, nullable=False),
    sa.Column('world_id', sa.BigInteger(), nullable=True),
    sa.Column('monster_id', sa.BigInteger(), nullable=True),
    sa.Column('instance_id', sa.Integer(), nullable=True),
    sa.Column('source', sa.String(length=16), nullable=False),
    sa.Column('time', sa.BigInteger(), nullable=False),
    sa.CheckConstraint("source <> 'maintain' OR (monster_id IS NULL AND instance_id IS NULL)", name='world_maintenance'),
    sa.CheckConstraint("source IN ('bird', 'sonar', 'manual', 'maintain')", name='public_source'),
    sa.ForeignKeyConstraint(['monster_id'], ['monsters.id'], deferrable=True),
    sa.ForeignKeyConstraint(['world_id'], ['worlds.id'], deferrable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_hunt_history_source_time', 'hunt_history', ['source', 'time'], unique=False)
    op.create_index('ix_hunt_history_world_source_time', 'hunt_history', ['world_id', 'source', 'time'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_hunt_history_world_source_time', table_name='hunt_history')
    op.drop_index('ix_hunt_history_source_time', table_name='hunt_history')
    op.drop_table('hunt_history')
    op.drop_table('qq_identities')
    op.drop_index(op.f('ix_monsters_monster_key'), table_name='monsters')
    op.drop_table('monsters')
    op.drop_table('hunt_subscriptions')
    op.drop_index(op.f('ix_worlds_name'), table_name='worlds')
    op.drop_table('worlds')
    op.drop_table('users')
    op.drop_table('territories')
    op.drop_table('official_groups')
