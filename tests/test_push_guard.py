import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from time import monotonic, time
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import update
from sqlalchemy.schema import CreateSchema, DropSchema

from backend import push_guard as guard
from backend.config import Settings
from backend.database import Base, make_engine

APPLE = 'https://web.push.apple.com/a'
GOOGLE = 'https://fcm.googleapis.com/wp/b'
MOZILLA = 'https://updates.push.services.mozilla.com/wpush/v2/c'


@unittest.skipUnless(os.getenv('OTTERBOT_TEST_POSTGRES') == '1', 'Requires isolated PostgreSQL')
class GuardTests(unittest.TestCase):
    def setUp(self):
        engine = make_engine(Settings())
        self.addCleanup(engine.dispose)
        self.schema = 'guard_' + uuid4().hex
        self.engine = engine.execution_options(schema_translate_map={None: self.schema})
        with engine.begin() as db:
            db.execute(CreateSchema(self.schema))
        self.addCleanup(self.drop)
        Base.metadata.create_all(self.engine, tables=guard.tables)

    def drop(self):
        with self.engine.begin() as db:
            db.execute(DropSchema(self.schema, cascade=True))

    def admit(self, endpoint=APPLE, kind='hunt', created=None):
        return guard.acquire(self.engine, kind, endpoint, time() + 5, created_at=created or time())

    def test_migration(self):
        version = import_module('backend.migrations.versions.0020_push_guard')
        Base.metadata.drop_all(self.engine, tables=guard.tables)
        with self.engine.begin() as db, Operations.context(MigrationContext.configure(db)):
            version.upgrade()
        self.assertTrue(self.admit())
        with self.engine.begin() as db, Operations.context(MigrationContext.configure(db)):
            version.downgrade()

    def test_pause_watermark_and_audit(self):
        actor = uuid4()
        for scope, endpoint, kind in [('web', APPLE, 'test'), ('all', 'qq', 'hunt'), ('fate', 'qq', 'fate'),
                                      ('hunt', GOOGLE, 'hunt'), ('web', MOZILLA, 'hunt'), ('qq', 'qq', 'test')]:
            guard.set_paused(self.engine, scope, True, actor)
            created = time()
            self.assertFalse(self.admit(endpoint, kind))
            guard.set_paused(self.engine, scope, False, actor)
            self.assertFalse(self.admit(endpoint, kind, created))
            self.assertTrue(self.admit(endpoint, kind))
        audit = guard.snapshot(self.engine)['audit']
        self.assertEqual(len(audit), 12)
        self.assertEqual(audit[0]['actor'], str(actor))
        self.assertFalse(audit[0]['paused'])
        with self.assertRaises(ValueError):
            guard.set_paused(self.engine, 'apple', True, actor)

    def test_provider_isolation_retry_after_and_probe(self):
        self.assertTrue(self.admit())
        guard.result(self.engine, 'hunt', APPLE, 429, retry_after=50)
        guard.result(self.engine, 'hunt', APPLE, 201)  # late result cannot reopen
        self.assertFalse(self.admit(APPLE, 'test'))
        self.assertTrue(self.admit(GOOGLE))
        self.assertTrue(self.admit(MOZILLA))
        for _ in range(4):
            guard.result(self.engine, 'hunt', MOZILLA, 410)
        self.assertTrue(self.admit(MOZILLA))
        rows = {r['scope']: r for r in guard.snapshot(self.engine)['scopes']}
        self.assertGreaterEqual(rows['apple']['cooldown_seconds'], 49)
        self.assertEqual(rows['web']['failed'], 5)
        state = guard.tables[0]
        with self.engine.begin() as db:
            db.execute(update(state).where(state.c.scope == 'apple').values(until_at=1, next_at=0))
        self.assertTrue(self.admit())
        with ThreadPoolExecutor(1) as pool:
            self.assertFalse(pool.submit(self.admit).result(timeout=2))
        guard.result(self.engine, 'hunt', APPLE, 200)
        self.assertTrue(self.admit())

    def test_cross_kind_budget_expiration_and_outage(self):
        start = monotonic()
        with ThreadPoolExecutor(3) as pool:
            self.assertEqual(list(pool.map(lambda k: self.admit('qq', k), ('hunt', 'test', 'hunt'))), [True] * 3)
        self.assertGreaterEqual(monotonic() - start, 0.39)
        self.assertFalse(guard.acquire(self.engine, 'hunt', 'qq', time() - 1))
        self.assertFalse(guard.acquire(self.engine, 'hunt', 'qq', time() + 0.01))
        for status in (None, 503, None):
            guard.result(self.engine, 'hunt', 'qq', status)
        self.assertFalse(self.admit('qq', 'test'))
        self.assertTrue(self.admit())
        rows = {r['scope']: r for r in guard.snapshot(self.engine)['scopes']}
        self.assertEqual(rows['qq']['expired'], 2)
        self.assertGreater(rows['qq']['cooldown_seconds'], 0)
