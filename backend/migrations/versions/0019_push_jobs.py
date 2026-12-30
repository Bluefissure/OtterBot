"""Transactional Web Push wakeups, independent of API process uptime."""

from alembic import op
import sqlalchemy as sa

revision = '0019'
down_revision = '0018'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'push_jobs',
        sa.Column('id', sa.BigInteger(), primary_key=True),
        sa.Column('kind', sa.String(), nullable=False),
        sa.Column('world_id', sa.Integer()),
        sa.Column('subscription_id', sa.Uuid()),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('available_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('published_at', sa.DateTime(timezone=True)),
        sa.Column('claimed_at', sa.DateTime(timezone=True)),
        sa.Column('finished_at', sa.DateTime(timezone=True)),
        sa.CheckConstraint("(kind = 'hunt' AND world_id IS NOT NULL AND subscription_id IS NULL) OR "
                           "(kind = 'test' AND world_id IS NULL AND subscription_id IS NOT NULL)", name='push_job_target'),
    )
    op.create_index('ix_push_jobs_pending', 'push_jobs', ['available_at', 'id'],
                    postgresql_where=sa.text('published_at IS NULL'))
    op.create_index('ix_push_jobs_expiry', 'push_jobs', ['expires_at'])
    # Keep invoker permissions. History timestamps, not the importer clock, determine freshness.
    op.execute("""
        CREATE FUNCTION enqueue_clock_push() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE observed timestamptz := clock_timestamp();
        BEGIN
            IF NEW.time > extract(epoch FROM observed) - 60 AND NEW.time <= extract(epoch FROM observed) THEN
                INSERT INTO push_jobs (kind, world_id, available_at, expires_at)
                VALUES ('hunt', NEW.world_id, observed, to_timestamp(NEW.time) + interval '60 seconds');
            END IF;
            RETURN NULL;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER push_hunt AFTER INSERT OR UPDATE OF time, world_id, monster_id, instance_id, source
        ON hunt_history FOR EACH ROW
        WHEN (NEW.world_id IS NOT NULL AND NEW.monster_id IS NOT NULL AND NEW.source <> 'maintain')
        EXECUTE FUNCTION enqueue_clock_push()
    """)


def downgrade() -> None:
    op.execute('DROP TRIGGER push_hunt ON hunt_history')
    op.execute('DROP FUNCTION enqueue_clock_push()')
    op.drop_table('push_jobs')
