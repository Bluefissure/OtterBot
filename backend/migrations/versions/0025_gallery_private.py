"""Private gallery submissions and durable publication claims."""

import sqlalchemy as sa
from alembic import op

revision = '0025'
down_revision = '0024'
branch_labels = None
depends_on = None


def _statuses(length: int) -> None:
    with op.batch_alter_table('gallery_review_logs') as batch:
        for field in ('previous_status', 'new_status'):
            batch.alter_column(field, type_=sa.String(length))


def upgrade() -> None:
    with op.batch_alter_table('gallery_images') as batch:
        batch.drop_constraint('ck_gallery_review_status', type_='check')
        batch.alter_column('url', existing_type=sa.String(1024), nullable=True)
        batch.alter_column('review_status', type_=sa.String(12))
        batch.add_column(sa.Column('width', sa.Integer()))
        batch.add_column(sa.Column('height', sa.Integer()))
        batch.add_column(sa.Column('frame_count', sa.Integer(), nullable=False, server_default='1'))
        batch.add_column(sa.Column('duration_ms', sa.Integer(), nullable=False, server_default='0'))
        batch.create_check_constraint('ck_gallery_review_status',
            "review_status IN ('legacy','pending','publishing','failed','approved','rejected','expired')")
    _statuses(12)
    op.create_table(
        'gallery_pending_files',
        sa.Column('image_id', sa.Integer(), sa.ForeignKey('gallery_images.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('content', sa.LargeBinary(), nullable=False),
        sa.Column('size_bytes', sa.Integer(), nullable=False),
        sa.Column('sha256', sa.String(64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('claim_token', sa.Uuid()),
        sa.Column('claimed_at', sa.DateTime(timezone=True)),
        sa.Column('error', sa.String(500)),
        sa.CheckConstraint('size_bytes = length(content) AND size_bytes BETWEEN 1 AND 8388608',
                           name='ck_gallery_pending_size'),
    )
    op.create_table(
        'gallery_upload_attempts',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('owner_id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index('ix_gallery_attempt_owner_time', 'gallery_upload_attempts', ['owner_id', 'created_at'])
    op.create_index('ix_gallery_upload_attempts_created_at', 'gallery_upload_attempts', ['created_at'])


def downgrade() -> None:
    # Refuse instead of deleting private submissions or silently truncating publication history.
    if not op.get_context().as_sql:
        if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM gallery_images WHERE url IS NULL) "
                                        "OR EXISTS (SELECT 1 FROM gallery_review_logs "
                                        "WHERE previous_status='publishing' OR new_status='publishing')")):
            raise RuntimeError('Private gallery data requires a 0025 backup; cannot downgrade in place')
    op.drop_table('gallery_upload_attempts')
    op.drop_table('gallery_pending_files')
    _statuses(8)
    with op.batch_alter_table('gallery_images') as batch:
        batch.drop_constraint('ck_gallery_review_status', type_='check')
        for field in ('width', 'height', 'frame_count', 'duration_ms'):
            batch.drop_column(field)
        batch.alter_column('url', existing_type=sa.String(1024), nullable=False)
        batch.alter_column('review_status', type_=sa.String(8))
        batch.create_check_constraint('ck_gallery_review_status',
                                      "review_status IN ('legacy','pending','approved','rejected')")
