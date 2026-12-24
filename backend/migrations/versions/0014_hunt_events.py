"""Wake hunt clocks after public history or catalog changes commit."""

from alembic import op

revision = '0014'
down_revision = '0013'
branch_labels = None
depends_on = None

_CATALOG = ('worlds', 'territories', 'monsters')


def upgrade() -> None:
    # No extra SELECT privileges for history writers. PostgreSQL folds repeated
    # channel/payload pairs in a transaction and discards them on rollback.
    op.execute("""
        CREATE FUNCTION notify_hunt_change() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_LEVEL = 'STATEMENT' THEN
                PERFORM pg_catalog.pg_notify('otterbot_hunt', '*');
            ELSE
                IF TG_OP <> 'INSERT' AND OLD.world_id IS NOT NULL THEN
                    PERFORM pg_catalog.pg_notify('otterbot_hunt', OLD.world_id::text);
                END IF;
                IF TG_OP <> 'DELETE' AND NEW.world_id IS NOT NULL THEN
                    PERFORM pg_catalog.pg_notify('otterbot_hunt', NEW.world_id::text);
                END IF;
            END IF;
            RETURN NULL;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER hunt_change AFTER INSERT OR UPDATE OR DELETE ON hunt_history
        FOR EACH ROW EXECUTE FUNCTION notify_hunt_change()
    """)
    op.execute("""
        CREATE TRIGGER hunt_reset AFTER TRUNCATE ON hunt_history
        FOR EACH STATEMENT EXECUTE FUNCTION notify_hunt_change()
    """)
    for table in _CATALOG:
        op.execute(f"""
            CREATE TRIGGER hunt_change AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION notify_hunt_change()
        """)


def downgrade() -> None:
    for table in _CATALOG:
        op.execute(f'DROP TRIGGER hunt_change ON {table}')
    op.execute('DROP TRIGGER hunt_reset ON hunt_history')
    op.execute('DROP TRIGGER hunt_change ON hunt_history')
    op.execute('DROP FUNCTION notify_hunt_change()')
