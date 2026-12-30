import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from importlib import import_module
from time import time
from unittest.mock import Mock, patch
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from pika.exceptions import UnroutableError
from sqlalchemy import create_engine, insert, select, update
from sqlalchemy.schema import CreateSchema, DropSchema

from backend import push_guard, push_queue, push_sender, relay_queue
from backend.catalog import HuntHistory, Monster, Territory, World
from backend.config import Settings
from backend.database import Base
from backend.hunt_retention import expire_push_jobs
from backend.identity import User
from backend.push_jobs import PushJob, enqueue_test, stats
from backend.fate_store import FateOccurrence
from backend.web_session import FatePushClaim, PushSubscription, WebSession


@unittest.skipUnless(os.getenv('OTTERBOT_TEST_POSTGRES') == '1', 'Requires isolated PostgreSQL')
class PushQueueTests(unittest.TestCase):
    def setUp(self):
        schema = 'push_queue_' + uuid4().hex
        self.engine = create_engine(Settings().database_url, connect_args={'options': f'-c search_path={schema}'})
        self.addCleanup(self.engine.dispose)
        self.pool = self.enterContext(ThreadPoolExecutor(max_workers=2))
        self.admin, self.device = uuid4(), uuid4()
        self.enterContext(patch.dict(os.environ, OTTERBOT_ADMIN_USER_IDS=str(self.admin)))
        self.hunt = self.enterContext(patch.object(push_sender, 'send_hunt', return_value=201))
        self.test_notice = self.enterContext(patch.object(push_sender, 'send_test', return_value=201))
        with self.engine.begin() as db:
            db.execute(CreateSchema(schema))
            models = (World, Territory, Monster, HuntHistory, User, WebSession, PushSubscription)
            Base.metadata.create_all(db, tables=[Base.metadata.tables[m.__tablename__] for m in models])
            with Operations.context(MigrationContext.configure(db)):
                import_module('backend.migrations.versions.0019_push_jobs').upgrade()
                import_module('backend.migrations.versions.0020_push_guard').upgrade()
        self.addCleanup(self.drop_schema, schema)
        with self.engine.begin() as db:
            early = datetime.now(UTC) - timedelta(minutes=10)
            db.execute(insert(World).values(id=7, world_id=1044, name='测试服', area_id=1, group_id=1, alter_names='[]'))
            db.execute(insert(Territory).values(id=3, name='叹息海', nickname='', map_id=1))
            db.execute(insert(Monster).values(id=1, territory_id=3, info='', rank='90S', spawn_cooldown=60,
                first_spawn_cooldown=10, first_pop_cooldown=20, monster_key=10620, name='Think', cn_name='沉思之物',
                pop_cooldown=120))
            db.execute(insert(User).values(id=self.admin))
            db.execute(insert(WebSession).values(token_hash='session', user_id=self.admin, issued_at=early,
                                                 expires_at=early + timedelta(days=1)))
            filters = {'world_ids': [1044]}
            db.execute(insert(PushSubscription).values(id=self.device, session_hash='session', p256dh='p', auth='a',
                endpoint='https://fcm.googleapis.com/wp/test', filters=filters, tracking_since=early))

    def drop_schema(self, schema):
        with self.engine.begin() as db:
            db.execute(DropSchema(schema, cascade=True))

    def events(self, db):
        now = int(time()) - 1
        db.execute(insert(HuntHistory).values(id=-1, world_id=7, source='bird', time=now, monster_id=1, instance_id=1))
        enqueue_test(db, self.device, 0)

    def test_fate_queue_uses_live_lane_guard_and_persistent_claim(self):
        with self.engine.begin() as db:
            with Operations.context(MigrationContext.configure(db)):
                import_module('backend.migrations.versions.0021_fate_occurrences').upgrade()
            Base.metadata.tables[FatePushClaim.__tablename__].create(db)
            now = datetime.now(UTC)
            stamp = int(now.timestamp()) - 1
            db.execute(update(PushSubscription).values(fate_filters={'world_ids': [1044]},
                                                       fate_tracking_since=now - timedelta(minutes=5)))
            db.execute(insert(FateOccurrence).values(world_id=1044, fate_id=506, instance=2, source='bird',
                zone='测试', first_seen=stamp, last_seen=stamp, alerted_at=stamp, status='active', progress=99))
            db.execute(insert(PushJob).values(kind='fate', world_id=1044, available_at=now,
                expires_at=now + timedelta(seconds=50)), [{}, {}])
            jobs = db.scalars(select(PushJob.id)).all()
        self.assertEqual(len(jobs), 2)
        with patch.object(push_sender, 'send_fate', return_value=201) as send:
            for job in jobs:
                push_queue.deliver(self.engine, job, tests=False, pool=self.pool)
            send.assert_called_once()
            self.assertEqual(send.call_args.kwargs['subscription'], str(self.device))
            self.hunt.assert_not_called()
            self.test_notice.assert_not_called()

    def test_rollback_backfill_and_delayed_test(self):
        with self.engine.connect() as db:
            self.events(db)
            self.assertEqual(stats(self.engine)['pending'], 0)
            db.rollback()
        with self.engine.begin() as db:
            db.execute(insert(HuntHistory).values(id=-1, world_id=7, source='manual', time=int(time()) - 61,
                                                monster_id=1, instance_id=1))
            db.execute(insert(HuntHistory).values(id=-2, world_id=7, source='maintain', time=int(time())))
            enqueue_test(db, self.device, 60)
            self.assertEqual(db.scalars(select(PushJob.kind)).all(), ['test'])
        self.assertIsNone(push_queue.publish_one(self.engine, Mock()))
        with self.engine.begin() as db:
            db.execute(update(HuntHistory).where(HuntHistory.id == -1).values(time=int(time()) - 1))
        self.assertEqual(stats(self.engine)['pending'], 1)

    def test_expired_unknown_and_wrong_lane(self):
        now = datetime.now(UTC)
        with self.engine.begin() as db:
            enqueue_test(db, self.device, 0)
            job = db.scalars(select(PushJob.id)).one()
        with self.assertRaises(ValueError):
            push_queue.deliver(self.engine, job, tests=False, pool=self.pool)
        with self.engine.begin() as db:
            db.execute(update(PushJob).values(expires_at=now - timedelta(days=2)))
        push_queue.deliver(self.engine, job, tests=True, pool=self.pool)
        self.assertEqual(stats(self.engine)['expired'], 1)
        self.assertIsNone(push_queue.publish_one(self.engine, Mock()))
        with self.engine.connect().execution_options(isolation_level='AUTOCOMMIT') as db:
            connection = db.connection.driver_connection
            assert connection is not None
            self.assertEqual(expire_push_jobs(connection), 1)
        push_queue.deliver(self.engine, job, tests=True, pool=self.pool)
        self.assertEqual(stats(self.engine)['expired'], 0)
        self.test_notice.assert_not_called()

    def test_pause_resume_never_replays_queued_events(self):
        with self.engine.begin() as db:
            self.events(db)
            jobs = db.execute(select(PushJob.id, PushJob.kind)).all()
        push_guard.set_paused(self.engine, 'web', True, self.admin)
        push_guard.set_paused(self.engine, 'web', False, self.admin)
        for job, kind in jobs:
            push_queue.deliver(self.engine, job, tests=kind == 'test', pool=self.pool)
        for send in (self.hunt, self.test_notice):
            send.assert_not_called()

    @unittest.skipUnless(os.getenv('OTTERBOT_TEST_AMQP_URL'), 'Requires isolated RabbitMQ')
    def test_commit_confirm_and_duplicate_delivery_across_distinct_queues(self):
        live = 'otterbot.test.webpush.' + uuid4().hex
        test = live + '.test'
        with self.engine.begin() as db:
            self.events(db)
            jobs = {kind: job for job, kind in db.execute(select(PushJob.id, PushJob.kind))}
        url = os.environ['OTTERBOT_TEST_AMQP_URL']
        channel = self.enterContext(relay_queue._channel(url, live, test))
        for name in (live, test):
            self.addCleanup(channel.queue_delete, queue=name + '.dead')
            self.addCleanup(channel.queue_delete, queue=name)
        with self.assertRaises(UnroutableError):
            push_queue.publish_one(self.engine, channel, live=live + '.missing', test=test + '.missing')
        self.assertEqual(stats(self.engine)['pending'], 2)
        for _ in range(2):
            self.assertIsNotNone(push_queue.publish_one(self.engine, channel, live=live, test=test))
        self.assertEqual(stats(self.engine)['pending'], 0)
        self.assertEqual(stats(self.engine)['in_flight'], 2)
        for name, expected in ((live, {jobs['hunt']}), (test, {jobs['test']})):
            seen = set()
            for _ in expected:
                method, props, body = channel.basic_get(queue=name, auto_ack=False)
                assert method is not None and props and body and props.expiration is not None
                self.assertTrue(body.isdigit())
                self.assertLessEqual(int(props.expiration), 60000)
                seen.add(int(body))
                for _ in range(2):
                    push_queue.deliver(self.engine, int(body), tests=name == test, pool=self.pool)
                assert method.delivery_tag is not None
                channel.basic_ack(method.delivery_tag)
            self.assertEqual(seen, expected)
        self.assertEqual(stats(self.engine)['in_flight'], 0)
        for send in (self.hunt, self.test_notice):
            send.assert_called_once()
