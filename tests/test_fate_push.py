import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from tempfile import TemporaryDirectory
from threading import Barrier
from time import time
from unittest.mock import Mock, patch
from uuid import uuid4

from sqlalchemy import create_engine, delete, insert, select, update

from backend import fate_push, push_sender
from backend.catalog import World
from backend.config import Settings
from backend.database import Base, make_engine
from backend.fate_store import FateOccurrence as Occurrence
from backend.identity import User
from backend.web_session import FatePushClaim, PushSubscription as Device, WebSession


class FatePushTests(unittest.TestCase):
    def database(self):
        directory = self.enterContext(TemporaryDirectory())
        return create_engine(f'sqlite:///{directory}/push.db')

    def setUp(self):
        self.enterContext(patch('backend.push_guard.acquire', return_value=True))
        self.enterContext(patch('backend.push_guard.result'))
        self.now = int(time())
        self.clock = self.enterContext(patch.object(fate_push, 'time', return_value=self.now))
        self.enterContext(patch('backend.fate_query.time', return_value=self.now))
        self.send = self.enterContext(patch.object(push_sender, 'send_fate', Mock(return_value=201)))
        self.engine = self.database()
        self.addCleanup(self.engine.dispose)
        self.user = uuid4()
        with self.engine.begin() as db:
            for model in (World, User, WebSession, Device, FatePushClaim, Occurrence):
                Base.metadata.tables[model.__tablename__].create(db)
            db.execute(insert(User).values(id=self.user))
            db.execute(insert(World).values(area_id=1, group_id=1, alter_names='[]'), [
                dict(id=7, name='甲', world_id=1044), dict(id=8, name='重复', world_id=1044),
                dict(id=1044, name='乙', world_id=1060),
            ])

    def at(self, offset):
        return datetime.fromtimestamp(self.now + offset, UTC)

    def subscribe(self, name, *, worlds=(1044,), since=-90, issued=-180, expires=3600, **filters):
        with self.engine.begin() as db:
            db.execute(insert(WebSession).values(token_hash=name, user_id=self.user, issued_at=self.at(issued),
                                                 expires_at=self.at(expires)))
            db.execute(insert(Device).values(
                id=uuid4(), session_hash=name, endpoint=name, p256dh='public', auth='auth',
                filters={'world_ids': [1044]}, tracking_since=self.at(-600),
                fate_filters=None if since is None else dict(world_ids=list(worlds), **filters),
                fate_tracking_since=None if since is None else self.at(since),
            ))

    def report(self, fate_id=506, age=1, **edits):
        row = dict(id=uuid4(), world_id=1044, instance=2, fate_id=fate_id, first_seen=self.now - age,
                   last_seen=self.now - age, alerted_at=self.now - age, status='active', progress=99,
                   source='bird', zone='', x=3.5, y=8.2)
        with self.engine.begin() as db:
            db.execute(insert(Occurrence).values(**(row | edits)))
        return row['id']

    def jobs(self, worlds=(1044,)):
        return [d for page in fate_push._pages(self.engine, None if worlds is None else list(worlds)) for d in page]

    def deliver(self, jobs):
        for job in jobs:
            fate_push._deliver(self.engine, job)

    def test_final_only_and_shared_filter_semantics(self):
        first = self.report()
        self.report(505)
        self.report(902)
        self.report(506, age=60)
        self.report(506, age=-1)
        self.report(506, status='completed', ended_at=self.now)
        self.report(506, ends_at=self.now)
        self.report(506, alerted_at=None, source='history')
        self.report(506, progress=100)
        self.report(506, world_id=1060)
        self.subscribe('legacy', since=None)
        self.subscribe('matching', worlds=(1060, 1044), target_ids=[505], version='2.0', query=' 受伤 ')
        self.subscribe('zone', query='库尔')
        self.subscribe('nickname', query='贝希摩斯')
        self.subscribe('other', worlds=(1060,))
        self.subscribe('none', target_ids=[])
        self.subscribe('invalid', target_ids=[506])
        self.subscribe('wrong', version='6.0')
        self.assertFalse(self.jobs([7]))
        with patch.object(fate_push, '_PAGE', 2):
            self.deliver(self.jobs())
        calls = {c.args[0]: c.kwargs for c in self.send.call_args_list}
        self.assertEqual(set(calls), {'matching', 'zone', 'nickname'})
        self.assertEqual(self.send.call_count, 3)
        with self.engine.connect() as db:
            subscription = db.scalar(select(Device.id).where(Device.endpoint == 'matching'))
        self.assertEqual(calls['matching'], dict(subscription=str(subscription), key=str(first), alerted=self.now - 1, ends_at=None,
                                                title='甲 · 2.0 贝希摩斯',
                                                body='受伤的魔兽——贝希摩斯 · 库尔札斯中央高地 · 2 线 · X:3.5 Y:8.2'))

    def test_start_and_login_boundaries_and_recheck_after_queueing(self):
        self.report(started_at=self.now - 50)
        self.subscribe('late', since=-49)
        self.subscribe('same', since=-50)
        self.subscribe('late-session', issued=-50)
        self.subscribe('expired', expires=-5)
        for name in ('live', 'off', 'changed', 'logout', 'expire', 'removed'):
            self.subscribe(name, since=-50.1)
        jobs = self.jobs()
        self.assertEqual(len(jobs), 6)
        with self.engine.begin() as db:
            db.execute(update(Device).where(Device.endpoint == 'off').values(fate_filters=None, fate_tracking_since=None))
            db.execute(update(Device).where(Device.endpoint == 'changed').values(fate_tracking_since=self.at(-1)))
            db.execute(delete(WebSession).where(WebSession.token_hash == 'logout'))
            db.execute(update(WebSession).where(WebSession.token_hash == 'expire').values(expires_at=self.at(-1)))
            db.execute(delete(Device).where(Device.endpoint == 'removed'))
        self.deliver(jobs)
        self.assertEqual([c.args[0] for c in self.send.call_args_list], ['live'])

    def test_late_completion_earlier_start_expiry_and_unknown_results(self):
        self.subscribe('a')
        done, late, first = self.report(), self.report(), self.report(instance=0, x=None)
        queued = self.jobs(None)
        with self.engine.begin() as db:
            db.execute(update(Occurrence).where(Occurrence.id == done).values(status='completed', ended_at=self.now))
            db.execute(update(Occurrence).where(Occurrence.id == late).values(started_at=self.now - 100))
        self.send.return_value = 0
        with self.assertLogs(fate_push.logger, 'WARNING'):
            self.deliver(queued)
            self.deliver(queued)
        self.assertEqual(self.send.call_count, 1)
        self.assertIn('分线未知', self.send.call_args.kwargs['body'])
        with self.engine.begin() as db:
            db.execute(update(Occurrence).where(Occurrence.id == first).values(progress=70, last_seen=self.now))
        self.assertFalse(self.jobs(None))
        self.report()
        queued = self.jobs()
        self.clock.return_value = self.now + 59
        self.deliver(queued)
        self.assertEqual(self.send.call_count, 1)

    def test_only_permanent_failure_invalidates_device(self):
        self.report()
        for status in (404, 410, 429, 503):
            self.subscribe(str(status))
        self.send.side_effect = lambda endpoint, *args, **kwargs: int(endpoint)
        with self.assertLogs(fate_push.logger, 'WARNING'):
            self.deliver(self.jobs())
        with self.engine.connect() as db:
            self.assertEqual(set(db.scalars(select(Device.endpoint))), {'429', '503'})
        self.assertFalse(self.jobs())

    def test_restart_and_progress_signals_do_not_repeat(self):
        self.subscribe('active')
        first = self.report()

        with ThreadPoolExecutor(max_workers=2) as pool:
            fate_push.dispatch(self.engine, 1044, pool)
            self.assertEqual(self.send.call_args.kwargs['key'], str(first))
            self.report(instance=3)
            fate_push.dispatch(self.engine, 1044, pool)
            self.report(instance=4)
            fate_push.dispatch(self.engine, 1044, pool)
            fate_push.dispatch(self.engine, 1044, pool)
        self.assertEqual(self.send.call_count, 3)
        self.assertFalse(self.jobs(None))


@unittest.skipUnless(os.getenv('OTTERBOT_TEST_POSTGRES') == '1', 'isolated PostgreSQL required')
class FatePushPostgresTests(FatePushTests):
    def database(self):
        engine = make_engine(Settings())
        self.addCleanup(engine.dispose)
        schema = 'fate_push_' + uuid4().hex
        with engine.begin() as db:
            db.exec_driver_sql(f'CREATE SCHEMA {schema}')
            db.exec_driver_sql("SET TIME ZONE 'Asia/Shanghai'")

        @self.addCleanup
        def cleanup():
            with engine.begin() as db:
                db.exec_driver_sql(f'DROP SCHEMA {schema} CASCADE')

        return engine.execution_options(schema_translate_map={None: schema})

    def test_parallel_claims_only_send_once(self):
        self.subscribe('parallel')
        self.report()
        job, = self.jobs()
        barrier = Barrier(2, timeout=2)

        def compete():
            barrier.wait()
            fate_push._deliver(self.engine, job)

        with ThreadPoolExecutor(max_workers=2) as pool:
            attempts = [pool.submit(compete) for _ in range(2)]
            for attempt in attempts:
                attempt.result(timeout=4)
        self.assertEqual(self.send.call_count, 1)
        self.assertFalse(self.jobs(None))
