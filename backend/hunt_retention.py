"""Expire PostgreSQL hunt history on startup and hourly thereafter."""

import logging
import time

import psycopg

from backend.catalog import HISTORY_WINDOW_SECONDS
from backend.config import Settings


_LOG = logging.getLogger(__name__)
_BATCH = 1000


def expire(db: psycopg.Connection, now: int) -> int | None:
    """Use a dedicated autocommit connection so each batch releases its row locks."""
    if not db.autocommit:
        raise ValueError('Retention requires autocommit')
    # Share the legacy importer's advisory key, including across batch commits.
    if not next(db.execute('SELECT pg_try_advisory_lock(583195720)'))[0]:
        return None
    try:
        cutoff = now - HISTORY_WINDOW_SECONDS
        deleted = 0
        # Equality on the leading column of ix_hunt_history_source_time.
        for source in ('bird', 'sonar', 'manual', 'maintain'):
            while True:
                result = db.execute('''
                    DELETE FROM hunt_history WHERE id IN (
                        SELECT id FROM hunt_history
                        WHERE source = %s AND time <= %s
                        ORDER BY time LIMIT %s FOR UPDATE SKIP LOCKED
                    )''', (source, cutoff, _BATCH))
                deleted += result.rowcount
                if result.rowcount < _BATCH:
                    break
        return deleted
    finally:
        db.execute('SELECT pg_advisory_unlock(583195720)')


def expire_push_jobs(db: psycopg.Connection) -> int:
    """Run even without the optional Web Push overlay; never delete delivery claims."""
    if not db.autocommit:
        raise ValueError('Retention requires autocommit')
    removed = 0
    while True:
        result = db.execute('''
            DELETE FROM push_jobs WHERE id IN (
                SELECT id FROM push_jobs WHERE expires_at < now() - interval '1 day'
                ORDER BY expires_at LIMIT %s
            )''', (_BATCH,))
        removed += result.rowcount
        if result.rowcount < _BATCH:
            return removed


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    cfg = Settings()
    while True:
        try:
            with psycopg.connect(
                host=cfg.postgres_host, port=cfg.postgres_port, dbname=cfg.postgres_db,
                user=cfg.postgres_user, password=cfg.postgres_password.get_secret_value(),
                connect_timeout=5, autocommit=True, options='-c lock_timeout=1s -c statement_timeout=15s',
            ) as db:
                count = expire(db, int(time.time()))
                if count is not None:
                    _LOG.info('Expired %d Web Push jobs', expire_push_jobs(db))
        except psycopg.Error as exc:
            _LOG.error('Hunt retention failed (%s); retrying in one minute', type(exc).__name__)
            time.sleep(60)
            continue
        if count is None:
            _LOG.info('Importer or another retention worker active; retrying in one minute')
            time.sleep(60)
        else:
            _LOG.info('Expired %d hunt history rows', count)
            time.sleep(3600)


if __name__ == '__main__':
    main()
