import os
import unittest

import psycopg

from backend.config import Settings
from backend.hunt_retention import expire


@unittest.skipUnless(os.getenv('OTTERBOT_TEST_POSTGRES') == '1', 'isolated PostgreSQL required')
class RetentionTests(unittest.TestCase):
    def connect(self):
        cfg = Settings()
        return self.enterContext(psycopg.connect(
            host=cfg.postgres_host, port=cfg.postgres_port, dbname=cfg.postgres_db,
            user=cfg.postgres_user, password=cfg.postgres_password.get_secret_value(),
            connect_timeout=5, autocommit=True,
        ))

    def test_cutoff_all_sources_multiple_batches_and_replay(self):
        db = self.connect()
        db.execute('CREATE TEMP TABLE hunt_history (id bigint PRIMARY KEY, source text, time bigint)')
        db.execute("""INSERT INTO hunt_history VALUES
            (1,'bird',395200), (-2,'sonar',395199), (3,'maintain',395200), (-4,'manual',395200),
            (5,'maintain',395201), (-6,'bird',1000000), (7,'manual',1000001)""")
        db.execute("INSERT INTO hunt_history SELECT i,'bird',1 FROM generate_series(10,2010) i")
        other = self.connect()
        with other.transaction():
            other.execute('SELECT pg_advisory_xact_lock(583195720)')
            self.assertIsNone(expire(db, 1000000))
        self.assertEqual(expire(db, 1000000), 2005)
        self.assertEqual(expire(db, 1000000), 0)
        self.assertEqual(db.execute('SELECT id FROM hunt_history ORDER BY id').fetchall(), [(-6,), (5,), (7,)])
        self.assertEqual(expire(db, 1000001), 1)
