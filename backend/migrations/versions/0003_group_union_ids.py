"""Add optional, issuer-scoped QQ group and owner identifiers."""

from alembic import op
import sqlalchemy as sa

revision = '0003'
down_revision = '0002'


def upgrade() -> None:
    op.add_column('official_groups', sa.Column('union_issuer', sa.String(160)))
    op.add_column('official_groups', sa.Column('union_group_openid', sa.String(128)))
    op.add_column('official_groups', sa.Column('owner_union_openid', sa.String(128)))
    op.create_check_constraint(
        'group_union_scope', 'official_groups',
        "(union_group_openid IS NULL AND owner_union_openid IS NULL) OR "
        "(union_issuer IS NOT NULL AND btrim(union_issuer) <> '')",
    )
    op.create_check_constraint(
        'group_union_nonempty', 'official_groups',
        "btrim(union_group_openid) <> '' AND btrim(owner_union_openid) <> ''",
    )
    for index, column in [('ix_groups_union', 'union_group_openid'),
                          ('ix_groups_owner_union', 'owner_union_openid')]:
        op.create_index(index, 'official_groups', [column, 'union_issuer'],
                        postgresql_where=sa.text(f'{column} IS NOT NULL'))


def downgrade() -> None:
    op.drop_index('ix_groups_owner_union', table_name='official_groups')
    op.drop_index('ix_groups_union', table_name='official_groups')
    op.drop_constraint('group_union_nonempty', 'official_groups', type_='check')
    op.drop_constraint('group_union_scope', 'official_groups', type_='check')
    for column in ('owner_union_openid', 'union_group_openid', 'union_issuer'):
        op.drop_column('official_groups', column)
