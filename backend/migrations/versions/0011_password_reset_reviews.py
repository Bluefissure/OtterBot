"""Record manual password recovery decisions separately from expiring codes."""

import sqlalchemy as sa
from alembic import op

revision = '0011'
down_revision = '0010'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'password_reset_reviews',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('user_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='SET NULL')),
        sa.Column('reviewer', sa.String(64), nullable=False),
        sa.Column('issued_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('failed_attempts', sa.Integer(), nullable=False),
        sa.Column('outcome', sa.String(16)),
        sa.Column('closed_at', sa.DateTime(timezone=True)),
    )
    op.create_index('uq_open_password_review', 'password_reset_reviews', ['user_id'], unique=True,
                    postgresql_where=sa.text('outcome IS NULL'), sqlite_where=sa.text('outcome IS NULL'))


def downgrade() -> None:
    op.drop_table('password_reset_reviews')
