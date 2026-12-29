import asyncio
import multiprocessing
import os
import unittest
from datetime import UTC, datetime
from tempfile import TemporaryDirectory
from threading import Event
from time import time
from unittest.mock import ThreadingMock, patch
from uuid import uuid4

from anyio import create_task_group
from sqlalchemy import MetaData, UniqueConstraint, create_engine, delete, insert, select, update
from sqlalchemy.exc import SQLAlchemyError
from starlette.requests import Request

from backend import hunt_push, push_sender
from backend.catalog import HuntHistory, Monster, Territory, World
from backend.config import Settings
from backend.database import Base, make_engine
from backend.hunt_events import HuntEvents
from backend.identity import User
from backend.web_session import PushSubscription, WebSession

KEY = '1044:叹息海:沉思之物:1'


def _compete(schema, device, now, barrier, attempts):
    # Each API process has a separate engine and sees the same committed NOTIFY.
    engine = make_engine(Settings()).execution_options(schema_translate_map={None: schema})
    try:
        with patch.object(hunt_push, 'time', return_value=now), \
                patch.object(push_sender, 'send_hunt', return_value=201) as send:
            with engine.connect():
                barrier.wait(timeout=5)
            hunt_push._deliver(engine, device, device.reports[0])
            with attempts.get_lock():
                attempts.value += send.call_count
    finally:
        engine.dispose()


class HuntPushTests(unittest.TestCase):
    def database(self):
        directory = self.enterContext(TemporaryDirectory())
        return create_engine(f'sqlite:///{directory}/push.db')

    def setUp(self):
        self.now = int(time())
        self.clock = self.enterContext(patch.object(hunt_push, 'time', return_value=self.now))
        self.send = self.enterContext(patch.object(push_sender, 'send_hunt', ThreadingMock(return_value=201)))
        self.engine = self.database()
        self.addCleanup(self.engine.dispose)
        tables = MetaData()
        for model in (World, Territory, Monster, HuntHistory, User, WebSession, PushSubscription):
            table = Base.metadata.tables[model.__tablename__].to_metadata(tables)
            for constraint in table.constraints:
                if isinstance(constraint, UniqueConstraint):
                    constraint.deferrable = None
        tables.create_all(self.engine)
        self.user = uuid4()
        self.event_id = 0
        with self.engine.begin() as db:
            db.execute(insert(User).values(id=self.user))
            db.execute(insert(World).values(area_id=1, group_id=1, alter_names='[]'), [
                dict(id=7, name='幻影群岛', world_id=1044), dict(id=8, name='重复', world_id=1044),
                dict(id=9, name='其他', world_id=7),
            ])
            db.execute(insert(Territory).values(id=3, name='叹息海', nickname='', map_id=1))
            db.execute(insert(Monster).values(
                territory_id=3, info='', rank='90S', spawn_cooldown=60, first_spawn_cooldown=10,
                first_pop_cooldown=20, monster_key=10620,
            ), [
                dict(id=1, name='Think', cn_name='沉思之物', pop_cooldown=120),
                dict(id=2, name='Think2', cn_name='沉思之物2', pop_cooldown=120),
                dict(id=3, name='Other', cn_name='无效', pop_cooldown=60),
            ])

    def at(self, offset):
        return datetime.fromtimestamp(self.now + offset, UTC)

    def subscribe(self, name, *, worlds=(1044,), since=-180, issued=-180, expired=False, recent=None, **filters):
        with self.engine.begin() as db:
            db.execute(insert(WebSession).values(token_hash=name, user_id=self.user, issued_at=self.at(issued),
                                                 expires_at=self.at(-30 if expired else 3600)))
            db.execute(insert(PushSubscription).values(
                id=uuid4(), session_hash=name, endpoint=name, p256dh='p', auth='a', recent=recent or {},
                filters=None if since is None else dict(world_ids=list(worlds), **filters),
                tracking_since=None if since is None else self.at(since),
            ))

    def report(self, offset=0, *, world=7, source='bird', monster=1, line=0):
        self.event_id += 1
        with self.engine.begin() as db:
            db.execute(insert(HuntHistory).values(id=self.event_id, world_id=world, monster_id=monster,
                                                 instance_id=line, source=source, time=self.now + offset))

    def devices(self, world=7):
        return [device for page in hunt_push._pages(self.engine, world) for device in page]

    def deliver(self, devices=None):
        for device in self.devices() if devices is None else devices:
            for report in device.reports:
                hunt_push._deliver(self.engine, device, report)

    def test_clock_normalization_filters_and_world_mapping(self):
        self.report(-3, source='sonar', line=1)
        self.report(-1)
        self.report(monster=2, source='manual')
        self.report(line=None)
        self.report(monster=3)
        self.report(world=8)
        self.report(world=9)
        self.subscribe('first', worlds=(7, 1044), favorites=[KEY])
        self.subscribe('second', query=' 叹息 ', version='6.0', source='sonar')
        self.subscribe('third', source='manual')
        self.subscribe('fourth', favorites=[KEY[:-1] + 'null'])
        self.subscribe('no stars', favorites=[])
        self.subscribe('no match', query='别处')
        self.subscribe('wrong version', version='7.0')
        self.subscribe('wrong world', worlds=(7,))
        self.subscribe('invalid', source='invalid')
        self.assertFalse(self.devices(8))
        self.deliver()
        calls = {c.args[0]: c.kwargs for c in self.send.call_args_list}
        self.assertEqual(self.send.call_count, 4)
        self.assertEqual(calls['first'], dict(key=KEY, killed=self.now - 1, title='幻影群岛 · 沉思之物 已触发',
                                              body='叹息海 · 1 线'))
        self.assertEqual(calls['second']['killed'], self.now - 3)
        self.assertEqual(calls['third']['key'], KEY[:-1] + '2')
        self.assertEqual(calls['fourth']['key'], KEY[:-1] + 'null')

    def test_shared_clock_and_filters_across_keyset_pages(self):
        self.report()
        for n in range(7):
            self.subscribe(str(n), favorites=[KEY, str(n)])
        with patch.object(hunt_push, '_PAGE', 2), patch.object(hunt_push, '_populate', wraps=hunt_push._populate) as load, \
                patch.object(hunt_push, '_filter', wraps=hunt_push._filter) as match:
            self.deliver()
        self.assertEqual({c.args[0] for c in self.send.call_args_list}, {str(n) for n in range(7)})
        self.assertEqual(load.call_count, 1)
        self.assertEqual(match.call_count, 1)

    def test_time_window_maintenance_and_opt_in_boundaries(self):
        self.report(-60)
        self.report(1)
        self.report(source='maintain', monster=None, line=None)
        self.subscribe('active', since=-59.1)
        self.subscribe('legacy', since=None)
        self.subscribe('expired', expired=True)
        self.subscribe('too late', since=-58)
        self.subscribe('same second', since=-59)
        self.subscribe('later session', issued=-58)
        self.assertFalse(self.devices())
        self.report(-59)
        jobs = self.devices()
        self.deliver(jobs)
        self.send.assert_called_once_with('active', 'p', 'a', key=KEY, killed=self.now - 59,
                                          title='幻影群岛 · 沉思之物 已触发', body='叹息海 · 1 线')
        self.subscribe('queued')
        queued = self.devices()
        self.clock.return_value += 1
        self.deliver(queued)
        self.assertEqual(self.send.call_count, 1)

    def test_rechecks_session_filters_and_unsubscribe_after_queueing(self):
        self.report()
        for name in ('logout', 'expired', 'changed', 'unsubscribed', 'disabled', 'live'):
            self.subscribe(name)
        jobs = self.devices()
        self.assertEqual(len(jobs), 6)
        sub = PushSubscription
        with self.engine.begin() as db:
            db.execute(delete(WebSession).where(WebSession.token_hash == 'logout'))
            db.execute(update(WebSession).where(WebSession.token_hash == 'expired').values(expires_at=self.at(-1)))
            db.execute(update(sub).where(sub.endpoint == 'changed').values(
                filters={'world_ids': [7]}, tracking_since=self.at(1)))
            db.execute(update(sub).where(sub.endpoint == 'disabled').values(filters=None, tracking_since=None))
            db.execute(delete(sub).where(sub.endpoint == 'unsubscribed'))
        self.deliver(jobs)
        self.assertEqual([c.args[0] for c in self.send.call_args_list], ['live'])

    def test_inclusive_cross_source_dedupe_prunes_only_expired_claims(self):
        self.subscribe('device', recent={'old': self.now - 120, 'keep': self.now - 119})
        self.report()
        self.deliver()
        with self.engine.connect() as db:
            self.assertEqual(db.scalar(select(PushSubscription.recent)), {KEY: self.now, 'keep': self.now - 119})
        for seconds in (1, 60, 61):
            self.clock.return_value = self.now + seconds
            self.report(seconds, source='sonar', line=1)
            self.deliver()
        self.assertEqual([c.kwargs['killed'] for c in self.send.call_args_list], [self.now, self.now + 61])

    def test_only_permanent_failures_delete_the_stale_binding(self):
        self.report()
        for status in (0, 404, 410, 429, 503):
            self.subscribe(str(status))
        self.send.side_effect = lambda endpoint, *args, **kwargs: int(endpoint)
        with self.assertLogs(hunt_push.logger, 'WARNING'):
            self.deliver()
        with self.engine.connect() as db:
            self.assertEqual(set(db.scalars(select(PushSubscription.endpoint))), {'0', '429', '503'})

    def test_coalescing_catalog_and_failure_isolation(self):
        self.report()
        self.subscribe('device')
        self.send.side_effect = [OSError('private capability'), 201]

        async def exercise():
            service = hunt_push.HuntPush(self.engine)
            async with asyncio.timeout(4), create_task_group() as group:
                group.start_soon(service.run)
                with patch.object(self.engine, 'connect', side_effect=SQLAlchemyError('private query')) as connect:
                    for _ in range(500):
                        service.invalidate(7)
                    service.invalidate(None)
                    await service._worlds.join()
                    self.assertEqual(connect.call_count, 1)
                service.invalidate(None)
                await service._worlds.join()
                await service._devices.join()
                self.send.assert_not_called()
                for line in (1, 2):
                    if line == 2:
                        self.report(line=2)
                    service.invalidate(7)
                    await service._worlds.join()
                    await service._devices.join()
                group.cancel_scope.cancel()

        with self.assertLogs(hunt_push.logger, 'WARNING') as logs:
            asyncio.run(exercise())
        self.assertNotIn('private', str(logs.output))
        self.assertEqual([c.kwargs['key'] for c in self.send.call_args_list], [KEY, KEY[:-1] + '2'])

    def test_slow_device_does_not_block_sse_or_other_devices(self):
        self.report()
        self.subscribe('slow')
        self.subscribe('fast')

        async def exercise():
            loop = asyncio.get_running_loop()
            slow, fast = asyncio.Event(), asyncio.Event()
            release, finished = Event(), Event()

            def send(endpoint, *args, **kwargs):
                if endpoint == 'slow':
                    loop.call_soon_threadsafe(slow.set)
                    release.wait(3)
                    finished.set()
                else:
                    loop.call_soon_threadsafe(fast.set)
                return 201

            self.send.side_effect = send
            service = hunt_push.HuntPush(self.engine)
            events = HuntEvents(service.invalidate)
            events.ready.set()
            request = Request({'type': 'http'})
            stream = events.subscribe(request, frozenset({7}), events.generation)
            messages = stream._messages(request, events.generation)
            async with asyncio.timeout(4), create_task_group() as group:
                group.start_soon(service.run)
                try:
                    self.assertIn(b'event: ready', await anext(messages))
                    events.notify('7')
                    await slow.wait()
                    await fast.wait()
                    self.assertIn(b'event: update', await anext(messages))
                    self.assertFalse(finished.is_set())
                finally:
                    release.set()
                    group.cancel_scope.cancel()
            for world in range(1000):
                events.notify(str(world))
            self.assertLess(service._worlds.qsize(), 1000)
            self.assertTrue(stream.signal.is_set())

        asyncio.run(exercise())


@unittest.skipUnless(os.getenv('OTTERBOT_TEST_POSTGRES') == '1', 'isolated PostgreSQL required')
class HuntPushPostgresTests(HuntPushTests):
    def database(self):
        engine = make_engine(Settings())
        self.addCleanup(engine.dispose)
        self.schema = schema = 'hunt_push_' + uuid4().hex
        with engine.begin() as db:
            db.exec_driver_sql(f'CREATE SCHEMA {schema}')

        @self.addCleanup
        def cleanup():
            with engine.begin() as db:
                db.exec_driver_sql(f'DROP SCHEMA {schema} CASCADE')

        return engine.execution_options(schema_translate_map={None: schema})

    def test_two_processes_claim_once(self):
        self.report()
        self.subscribe('device')
        device, = self.devices()
        context = multiprocessing.get_context('spawn')
        barrier, attempts = context.Barrier(2), context.Value('i', 0)
        processes = [context.Process(target=_compete, args=(self.schema, device, self.now, barrier, attempts))
                     for _ in range(2)]
        for process in processes:
            process.start()
        for process in processes:
            process.join(10)
            if process.is_alive():
                process.terminate()
                process.join(2)
            self.assertEqual(process.exitcode, 0)
        self.assertEqual(attempts.value, 1)
        self.assertFalse(self.devices())
