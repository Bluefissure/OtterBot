"""Grandfather existing gallery rows; require review for all subsequent inserts."""

import sqlalchemy as sa
from alembic import op

revision = '0024'
down_revision = '0023'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # PostgreSQL can grandfather existing rows without rewriting the entire gallery.
    postgres = op.get_context().dialect.name == 'postgresql'
    op.add_column('gallery_images', sa.Column('review_status', sa.String(8), nullable=False,
                                              server_default='legacy' if postgres else 'pending'))
    if postgres:
        op.alter_column('gallery_images', 'review_status', server_default='pending')
    else:
        op.execute("UPDATE gallery_images SET review_status = 'legacy'")
    with op.batch_alter_table('gallery_images') as batch:
        batch.add_column(sa.Column('review_version', sa.Integer(), nullable=False, server_default='0'))
        batch.add_column(sa.Column('reviewed_by', sa.Uuid()))
        batch.add_column(sa.Column('reviewed_at', sa.DateTime(timezone=True)))
        batch.add_column(sa.Column('rejection_reason', sa.String(500)))
        batch.create_check_constraint('ck_gallery_review_status',
                                      "review_status IN ('legacy', 'pending', 'approved', 'rejected')")
        batch.create_index('ix_gallery_review_queue', ['review_status', 'created_at', 'id'])
    op.create_table(
        'gallery_review_logs',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('image_id', sa.Integer(), nullable=False),
        sa.Column('owner_id', sa.Uuid()),
        sa.Column('reviewer_id', sa.Uuid(), nullable=False),
        sa.Column('previous_status', sa.String(8), nullable=False),
        sa.Column('new_status', sa.String(8), nullable=False),
        sa.Column('reason', sa.String(500)),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index('ix_gallery_review_history', 'gallery_review_logs', ['image_id', 'id'])
    op.create_table(
        'gallery_upload_bans',
        sa.Column('owner_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('actor_id', sa.Uuid(), nullable=False),
        sa.Column('reason', sa.String(500), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        'gallery_ban_logs',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('owner_id', sa.Uuid(), nullable=False),
        sa.Column('actor_id', sa.Uuid(), nullable=False),
        sa.Column('banned', sa.Boolean(), nullable=False),
        sa.Column('reason', sa.String(500), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table('gallery_ban_logs')
    op.drop_table('gallery_upload_bans')
    op.drop_table('gallery_review_logs')
    with op.batch_alter_table('gallery_images') as batch:
        batch.drop_index('ix_gallery_review_queue')
        batch.drop_constraint('ck_gallery_review_status', type_='check')
        for column in ('rejection_reason', 'reviewed_at', 'reviewed_by', 'review_version', 'review_status'):
            batch.drop_column(column)
