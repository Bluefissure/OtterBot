"""Special FATE occurrences, separate from S-rank history."""

from alembic import op
import sqlalchemy as sa

revision = '0021'
down_revision = '0020'
branch_labels = None
depends_on = None


def _jobs(fate: bool) -> None:
    if op.get_context().dialect.name != 'postgresql':
        return
    kinds = "'hunt', 'fate'" if fate else "'hunt'"
    op.drop_constraint('push_job_target', 'push_jobs', type_='check')
    op.create_check_constraint('push_job_target', 'push_jobs',
        f"(kind IN ({kinds}) AND world_id IS NOT NULL AND subscription_id IS NULL) OR "
        "(kind = 'test' AND world_id IS NULL AND subscription_id IS NOT NULL)")
    if fate:
        op.execute("INSERT INTO push_guard (scope) VALUES ('fate')")
    else:
        op.execute("DELETE FROM push_guard WHERE scope = 'fate'")


def upgrade() -> None:
    _jobs(True)
    op.create_table(
        'fate_audit_cursor',
        sa.Column('id', sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column('since', sa.BigInteger(), nullable=False),
        sa.Column('until', sa.BigInteger(), nullable=False),
        sa.Column('position', sa.Integer(), nullable=False),
    )
    op.create_table(
        'fate_occurrences',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('world_id', sa.Integer(), nullable=False),
        sa.Column('instance', sa.Integer(), nullable=False),
        sa.Column('fate_id', sa.Integer(), nullable=False),
        sa.Column('first_seen', sa.BigInteger(), nullable=False),
        sa.Column('last_seen', sa.BigInteger(), nullable=False),
        sa.Column('started_at', sa.BigInteger()),
        sa.Column('ends_at', sa.BigInteger()),
        sa.Column('ended_at', sa.BigInteger()),
        sa.Column('progress', sa.Integer()),
        sa.Column('status', sa.Text(), nullable=False),
        sa.Column('source', sa.Text(), nullable=False),
        sa.Column('zone', sa.Text(), nullable=False),
        sa.Column('x', sa.Float()), sa.Column('y', sa.Float()),
        sa.Column('alerted_at', sa.BigInteger()),
        sa.Column('observation_id', sa.BigInteger(), unique=True),
    )
    for name, fields in (
        ('world_last', ['world_id', 'last_seen']),
        ('world_end', ['world_id', 'fate_id', 'ended_at']),
        ('alerted', ['alerted_at']),
        ('line', ['world_id', 'fate_id', 'instance', 'last_seen']),
    ):
        op.create_index('ix_fate_' + name, 'fate_occurrences', fields)


def downgrade() -> None:
    # Do not silently drop queued jobs on rollback; the constraint rejects undrained jobs.
    _jobs(False)
    op.drop_table('fate_audit_cursor')
    op.drop_table('fate_occurrences')
