import os
import unittest
from base64 import urlsafe_b64encode
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from importlib import import_module
from unittest.mock import ANY, patch
from uuid import UUID, uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert, select, update
from sqlalchemy.pool import StaticPool

from backend import push_guard, push_sender, push_test, web_account, web_push
from backend.push_jobs import PushJob
from backend.catalog import World
from backend.config import Settings
from backend.database import Base, make_engine
from backend.email_auth import digest
from backend.identity import User
from backend.main import validation_error
from backend.web_session import FatePushClaim, PushSubscription, RateLimit, WebSession

ORIGIN = 'https://admin.test'
ENDPOINT = 'https://web.push.apple.com/' + 'a' * 48
FILTERS = {'world_ids': [1060]}


class PushTests(unittest.TestCase):
    def setUp(self):
        self.settings = Settings() if os.getenv('OTTERBOT_TEST_POSTGRES') == '1' else None
        self.admin = uuid4()
        self.enterContext(patch.dict(os.environ, clear=True, OTTERBOT_WEB_ORIGIN=ORIGIN,
                                     OTTERBOT_ADMIN_USER_IDS=str(self.admin)))
        self.key = self.enterContext(patch.object(push_sender, 'public_key', return_value='public'))
        self.send = self.enterContext(patch.object(push_sender, 'send_test', return_value=201))
        self.acquire = self.enterContext(patch.object(push_guard, 'acquire', return_value=True))
        self.result = self.enterContext(patch.object(push_guard, 'result'))
        point = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        self.keys = {'p256dh': urlsafe_b64encode(point).decode().rstrip('='), 'auth': 'A' * 22}
        self.body = {'endpoint': ENDPOINT, 'keys': self.keys}
        self.engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as db:
            db.exec_driver_sql('PRAGMA foreign_keys = ON')
            for model in (User, WebSession, RateLimit, PushSubscription, FatePushClaim, World, PushJob):
                Base.metadata.tables[model.__tablename__].create(db)
            for catalog_id, game_id in ((1, 1060), (2, 1044), (3, 1060)):
                db.execute(insert(World).values(id=catalog_id, world_id=game_id, name='服务器',
                                                area_id=1, group_id=1, alter_names=''))
            user = uuid4()
            db.execute(insert(User), [{'id': self.admin}, {'id': user}])
            for token, owner in (('first', self.admin), ('second', self.admin), ('regular', user)):
                db.execute(insert(WebSession).values(token_hash=digest(token), user_id=owner,
                                                     expires_at=datetime.now(UTC) + timedelta(hours=1)))
        app = FastAPI()
        app.exception_handler(RequestValidationError)(validation_error)
        app.include_router(web_push.router, prefix='/api')
        app.include_router(web_account.router, prefix='/api')
        app.state.engine = self.engine
        self.client = self.enterContext(TestClient(app, base_url=ORIGIN, headers={'Origin': ORIGIN}))
        self.client.cookies.set(web_account.SESSION, 'first')

    def post(self, action, body, status, **kwargs):
        response = self.client.post('/api/push/' + action, json=body, **kwargs)
        self.assertEqual(response.status_code, status)
        self.assertIn('no-store', response.headers['cache-control'])
        return response

    def subscribe(self):
        data = self.post('subscribe', self.body, 200).json()
        self.assertEqual(set(data), {'id'})
        return data

    def state(self):
        response = self.client.get('/api/push/key')
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response.headers['cache-control'])
        return response.json()

    def assertState(self, expected):
        state = self.state()
        login = state.pop('login')
        self.assertNotIn(login, (self.client.cookies[web_account.SESSION], digest(self.client.cookies[web_account.SESSION])))
        self.assertGreater(state.pop('now'), 0)
        self.assertEqual(state, {'fate_filters': None, **expected})

    def test_origin_login_and_configuration(self):
        target = {'id': str(uuid4())}
        actions = {'subscribe': self.body | {'filters': FILTERS}, 'unsubscribe': target,
                   'filters': target | {'filters': FILTERS}, 'test': target | {'delay': 0}}
        for action, body in actions.items():
            self.post(action, body, 403, headers={'Origin': 'https://other.test'})
        self.assertState({'publicKey': 'public', 'id': None, 'filters': None})
        self.key.return_value = None
        self.assertState({'publicKey': None, 'id': None, 'filters': None})
        for action in ('subscribe', 'filters', 'test'):
            self.post(action, actions[action], 503)
        self.client.cookies.clear()
        response = self.client.get('/api/push/key')
        self.assertEqual(response.status_code, 401)
        self.assertIn('no-store', response.headers['cache-control'])
        for action, body in actions.items():
            self.post(action, body, 401)

    def test_regular_user_opt_in_and_private_state(self):
        self.client.cookies.set(web_account.SESSION, 'regular')
        self.post('subscribe', self.body, 403)
        self.post('subscribe', self.body | {'filters': None}, 422)
        target = self.post('subscribe', self.body | {'filters': FILTERS}, 200).json()
        self.assertEqual(set(target), {'id'})
        self.assertState({'publicKey': 'public', **target, 'filters': FILTERS})
        self.post('test', target | {'delay': 0}, 403)
        self.send.assert_not_called()
        self.client.cookies.set(web_account.SESSION, 'first')
        self.assertState({'publicKey': 'public', 'id': None, 'filters': None})
        self.post('filters', target | {'filters': None}, 404)
        self.post('test', target | {'delay': 0}, 404)
        self.post('unsubscribe', target, 204)
        self.post('subscribe', self.body | target | {'filters': FILTERS}, 422)
        wrong = self.body | {'keys': self.keys | {'auth': 'B' * 21 + 'A'}, 'filters': FILTERS}
        conflict = self.post('subscribe', wrong, 409)
        self.assertNotIn(ENDPOINT, conflict.text)
        self.assertNotIn(self.keys['p256dh'], conflict.text)
        self.post('subscribe', self.body, 409)
        self.client.cookies.set(web_account.SESSION, 'regular')
        self.key.return_value = None
        self.assertState({'publicKey': None, **target, 'filters': FILTERS})
        for _ in range(2):
            self.post('filters', target | {'filters': None}, 204)
        self.assertState({'publicKey': None, **target, 'filters': None})
        self.post('unsubscribe', target, 204)
        self.assertIsNone(self.state()['id'])

    def test_explicit_valid_hunt_scope(self):
        target = self.subscribe()
        for invalid in ({}, {'world_id': 1060}, {'world_ids': []}, {'world_ids': [1]}, {'world_ids': [True]},
                        {'world_ids': [2**80]}, {'world_ids': [1060, 1060]}, {'world_ids': [1060, 8888]},
                        FILTERS | {'stage': ''}, FILTERS | {'stage': 'active'}, FILTERS | {'version': 'invalid'},
                        FILTERS | {'source': 'maintain'}, FILTERS | {'favorites': [123]},
                        FILTERS | {'query': 'x' * 257}, FILTERS | {'query': 'a\x00b'}, FILTERS | {'secret': 'x'}):
            with self.subTest(invalid=invalid):
                self.post('subscribe', self.body | {'filters': invalid}, 422)
                self.post('filters', target | {'filters': invalid}, 422)
        self.assertState({'publicKey': 'public', **target, 'filters': None})

    def test_opt_in_and_changes_only_reset_tracking_on_real_changes(self):
        target = self.subscribe()
        self.assertIsNone(self.state()['filters'])
        scope = {'world_ids': [1044, 1060], 'query': '沉思', 'favorites': [], 'version': '7.0', 'source': 'bird'}
        self.post('filters', target | {'filters': scope}, 204)
        self.assertEqual(self.state()['filters'], scope)
        recent = {'1060:zone:name:1': 123}
        past = datetime(2024, 1, 1)
        with self.engine.begin() as db:
            self.assertIsNotNone(db.scalar(select(PushSubscription.tracking_since)))
            db.execute(update(PushSubscription).values(recent=recent, tracking_since=past))
        equivalent = scope | {'world_ids': [1060, 1044], 'query': ' 沉思 '}
        self.post('filters', target | {'filters': equivalent}, 204)
        self.assertEqual(self.post('subscribe', self.body | {'filters': equivalent}, 200).json(), target)
        self.assertEqual(self.subscribe(), target)
        self.post('subscribe', self.body | {'endpoint': ENDPOINT + 'b'}, 409)
        with self.engine.connect() as db:
            self.assertEqual(db.scalar(select(PushSubscription.tracking_since)), past)
        self.assertEqual(self.state()['filters'], scope)
        changed = FILTERS | {'favorites': ['b', 'a', 'b'], 'version': '', 'query': '', 'source': ''}
        self.assertEqual(self.post('subscribe', self.body | {'filters': changed}, 200).json(), target)
        self.assertEqual(self.state()['filters'], FILTERS | {'favorites': ['a', 'b']})
        with self.engine.connect() as db:
            since = db.scalar(select(PushSubscription.tracking_since))
            assert since is not None
            self.assertGreater(since, past)
            self.assertEqual(db.scalar(select(PushSubscription.recent)), recent)
        self.post('filters', target | {'filters': None}, 204)
        with self.engine.connect() as db:
            self.assertEqual(db.scalar(select(PushSubscription.recent).where(
                PushSubscription.filters.is_(None), PushSubscription.tracking_since.is_(None))), recent)
        self.post('test', target | {'delay': 15}, 202)

    def test_write_budgets_spare_retries_and_opt_out(self):
        for i in range(8):
            self.post('subscribe', self.body | {'endpoint': ENDPOINT + str(i), 'filters': FILTERS}, 200)
        self.post('subscribe', self.body | {'filters': FILTERS}, 429)
        target = self.post('subscribe', self.body | {'endpoint': ENDPOINT + '7', 'filters': FILTERS}, 200).json()
        for i in range(30):
            self.post('filters', target | {'filters': FILTERS | {'query': str(i)}}, 204)
        change = target | {'filters': FILTERS | {'query': '29'}}
        self.post('filters', change, 204)
        self.post('filters', target | {'filters': FILTERS}, 429)
        self.post('subscribe', self.body | {'endpoint': ENDPOINT + '7', 'filters': FILTERS}, 429)
        self.assertEqual(self.state()['filters'], change['filters'])
        self.post('filters', target | {'filters': None}, 204)
        self.post('unsubscribe', target, 204)

    def test_filter_budget_is_shared_across_logins_but_not_users(self):
        first = self.post('subscribe', self.body | {'filters': FILTERS}, 200).json()
        self.post('filters', first | {'filters': FILTERS | {'query': '甲'}}, 204)
        with self.engine.begin() as db:
            db.execute(update(RateLimit).where(
                RateLimit.key == digest('push-filters:target:' + str(self.admin)),
            ).values(hits=30))
        self.client.cookies.set(web_account.SESSION, 'second')
        other = self.body | {'endpoint': ENDPOINT + 'b', 'filters': FILTERS}
        second = self.post('subscribe', other, 200).json()
        self.post('filters', second | {'filters': FILTERS | {'query': '乙'}}, 429)
        self.client.cookies.set(web_account.SESSION, 'regular')
        third = self.post('subscribe', other | {'endpoint': ENDPOINT + 'c'}, 200).json()
        self.post('filters', third | {'filters': FILTERS | {'query': '丙'}}, 204)
        self.client.cookies.set(web_account.SESSION, 'first')
        self.assertState({'publicKey': 'public', **first, 'filters': FILTERS | {'query': '甲'}})

    def test_upgrade_keeps_old_device_inactive_and_preserves_login(self):
        target = self.subscribe()
        migration = import_module('backend.migrations.versions.0018_hunt_push')
        with self.engine.begin() as db, Operations.context(MigrationContext.configure(db)):
            migration.downgrade()
            migration.upgrade()
            self.assertEqual(db.scalar(select(PushSubscription.recent)), {})
            self.assertIsNone(db.scalar(select(PushSubscription.tracking_since)))
        self.assertState({'publicKey': 'public', **target, 'filters': None})
        self.post('filters', target | {'filters': FILTERS}, 204)
        self.assertEqual(self.state()['filters'], FILTERS)

    def test_login_race(self):
        login = self.state()['login']
        self.client.cookies.set(web_account.SESSION, 'regular')
        self.assertNotEqual(login, self.state()['login'])
        body = self.body | {'filters': FILTERS}
        self.post('subscribe', body | {'login': login}, 409)
        self.assertIsNone(self.state()['id'])
        self.post('subscribe', body | {'login': self.state()['login']}, 200)

    def enqueue(self, target, delay=0):
        self.post('test', target | {'delay': delay}, 202)
        with self.engine.connect() as db:
            return db.execute(select(PushJob.id).order_by(PushJob.id.desc()).limit(1)).scalar_one()

    @unittest.skipUnless(os.getenv('OTTERBOT_TEST_POSTGRES') == '1', 'isolated PostgreSQL required')
    def test_concurrent_device_limit_and_claim(self):
        assert self.settings is not None
        engine = make_engine(self.settings)
        self.addCleanup(engine.dispose)
        schema = 'device_' + uuid4().hex
        with engine.begin() as db:
            db.exec_driver_sql(f'CREATE SCHEMA {schema}')

        @self.addCleanup
        def cleanup():
            with engine.begin() as db:
                db.exec_driver_sql(f'DROP SCHEMA {schema} CASCADE')

        isolated = engine.execution_options(schema_translate_map={None: schema})
        with isolated.begin() as db:
            for model in (User, WebSession, RateLimit, PushSubscription, PushJob):
                Base.metadata.tables[model.__tablename__].create(db)
            db.execute(insert(User).values(id=self.admin))
            for i in range(6):
                db.execute(insert(WebSession).values(token_hash=digest(str(i)), user_id=self.admin,
                                                     expires_at=datetime.now(UTC) + timedelta(hours=1)))
        app = FastAPI()
        app.include_router(web_push.router, prefix='/api')
        app.state.engine = isolated

        def register(i):
            with TestClient(app, base_url=ORIGIN, headers={'Origin': ORIGIN}) as client:
                client.cookies.set(web_account.SESSION, str(i))
                response = client.post('/api/push/subscribe', json=self.body | {'endpoint': ENDPOINT + str(i)})
                if response.status_code == 200:
                    self.assertEqual(client.post('/api/push/test', json=response.json() | {'delay': 0}).status_code, 202)
                return response.status_code

        with ThreadPoolExecutor(6) as pool:
            self.assertEqual(sorted(pool.map(register, range(6))), [200] * 5 + [409])
            with isolated.connect() as db:
                job = db.execute(select(PushJob.id).limit(1)).scalar_one()
            list(pool.map(lambda _: push_test.dispatch(isolated, job), range(6)))
        self.send.assert_called_once()

    def test_device_limit_spares_renewal_rebinding_and_unsubscribe(self):
        with self.engine.begin() as db:
            for i in range(6):
                db.execute(insert(WebSession).values(token_hash=digest(str(i)), user_id=self.admin,
                                                     expires_at=datetime.now(UTC) + timedelta(hours=1)))
        for i in range(5):
            self.client.cookies.set(web_account.SESSION, str(i))
            self.body['endpoint'] = ENDPOINT + str(i)
            self.subscribe()
        self.assertEqual(self.subscribe()['id'], self.state()['id'])
        self.client.cookies.set(web_account.SESSION, '5')
        self.post('subscribe', self.body | {'endpoint': ENDPOINT}, 409)
        self.subscribe()
        self.body['endpoint'] = ENDPOINT
        target = self.subscribe()
        self.post('unsubscribe', target, 204)
        self.client.cookies.set(web_account.SESSION, 'first')
        self.subscribe()

    def test_due_expiry_guard_and_revocation_during_wait(self):
        target = self.subscribe()
        job = self.enqueue(target, 15)
        push_test.dispatch(self.engine, job)
        with self.engine.begin() as db:
            past = datetime.now(UTC) - timedelta(minutes=1)
            db.execute(update(PushJob).values(available_at=past, expires_at=past))
        push_test.dispatch(self.engine, job)
        self.acquire.assert_not_called()
        job = self.enqueue(target)
        self.acquire.return_value = False
        push_test.dispatch(self.engine, job)
        self.acquire.assert_called_once_with(self.engine, 'test', ENDPOINT, ANY, created_at=ANY)
        self.send.assert_not_called()
        self.acquire.side_effect = lambda *a, **kw: bool(self.post('unsubscribe', target, 204))
        push_test.dispatch(self.engine, job)
        self.send.assert_not_called()
        self.result.assert_not_called()

    def test_upgrade_hunt_only_is_never_fate_consent(self):
        target = self.post('subscribe', self.body | {'filters': FILTERS}, 200).json()
        migration = import_module('backend.migrations.versions.0023_fate_push')
        with self.engine.begin() as db, Operations.context(MigrationContext.configure(db)):
            migration.downgrade()
            migration.upgrade()
            self.assertIsNone(db.scalar(select(PushSubscription.fate_tracking_since)))
            self.assertIsNotNone(db.scalar(select(PushSubscription.tracking_since)))
            db.execute(insert(FatePushClaim).values(subscription_id=UUID(target['id']), occurrence_id=uuid4()))
        self.assertState({'publicKey': 'public', **target, 'filters': FILTERS})
        self.post('unsubscribe', target, 204)
        with self.engine.connect() as db:
            self.assertIsNone(db.scalar(select(FatePushClaim.subscription_id)))

    def test_independent_scopes_and_legacy_clients(self):
        self.client.cookies.set(web_account.SESSION, 'regular')
        fate = {'world_ids': [1044, 1060], 'target_ids': [505, 902], 'query': '魔兽', 'version': '2.0'}
        target = self.post('subscribe', self.body | {'fate_filters': fate}, 200).json()
        self.post('test', target | {'delay': 0}, 403)
        self.assertState({'publicKey': 'public', **target, 'filters': None, 'fate_filters': fate})
        past = datetime(2024, 1, 1)
        with self.engine.begin() as db:
            db.execute(update(PushSubscription).values(fate_tracking_since=past))
        equivalent = fate | {'world_ids': [1060, 1044], 'target_ids': [902, 505], 'query': ' 魔兽 '}
        self.post('filters', target | {'fate_filters': equivalent}, 204)
        self.assertEqual(self.post('subscribe', self.body | {'filters': FILTERS}, 200).json(), target)
        self.post('unsubscribe', target, 409)
        self.post('filters', target | {'filters': None, 'remove_if_idle': True}, 204)
        self.post('filters', target | {'filters': FILTERS, 'if_active': True}, 409)
        self.assertState({'publicKey': 'public', **target, 'filters': None, 'fate_filters': fate})
        with self.engine.connect() as db:
            self.assertEqual(db.scalar(select(PushSubscription.fate_tracking_since)), past)
        changed = self.body | {'endpoint': ENDPOINT + 'b', 'filters': FILTERS}
        new = self.post('subscribe', changed, 200).json()
        self.assertNotEqual(new, target)
        self.post('unsubscribe', target, 409)
        self.assertState({'publicKey': 'public', **new, 'filters': FILTERS, 'fate_filters': fate})
        self.key.return_value = None
        self.post('filters', new | {'fate_filters': None, 'remove_if_idle': True}, 204)
        self.assertState({'publicKey': None, **new, 'filters': FILTERS})
        self.post('filters', new | {'filters': None, 'remove_if_idle': True}, 204)
        self.assertIsNone(self.state()['id'])

    def test_both_modes_atomic_rebind_and_login_race(self):
        login = self.state()['login']
        self.client.cookies.set(web_account.SESSION, 'regular')
        self.assertNotEqual(login, self.state()['login'])
        both = self.body | {'filters': FILTERS, 'fate_filters': {'world_ids': [1044]}}
        self.post('subscribe', both | {'login': login}, 409)
        self.post('subscribe', both | {'fate_filters': {'world_ids': [42]}}, 422)
        self.assertIsNone(self.state()['id'])
        target = self.post('subscribe', both | {'login': self.state()['login']}, 200).json()
        self.post('filters', target | {'filters': {'world_ids': [1044]}, 'fate_filters': {'world_ids': [42]}}, 422)
        self.assertEqual(self.state()['filters'], FILTERS)
        self.post('filters', target | {'filters': None, 'fate_filters': None, 'remove_if_idle': True}, 204)
        self.assertIsNone(self.state()['id'])
        old = self.post('subscribe', both, 200).json()
        self.client.cookies.set(web_account.SESSION, 'first')
        self.post('subscribe', self.body, 409)
        self.post('filters', old | {'fate_filters': None}, 404)
        new = self.post('subscribe', self.body | {'filters': FILTERS}, 200).json()
        self.assertState({'publicKey': 'public', **new, 'filters': FILTERS})
        self.client.cookies.set(web_account.SESSION, 'regular')
        self.assertIsNone(self.state()['id'])

    def test_explicit_fate_scope_and_admin_test_isolation(self):
        target = self.subscribe()
        self.post('filters', target, 422)
        for invalid in ({}, {'world_ids': []}, {'world_ids': [True]}, {'world_ids': [7]}, FILTERS | {'view': 'history'},
                        FILTERS | {'version': 'latest'}, FILTERS | {'target_ids': [506]}, FILTERS | {'query': 'a\x00b'},
                        FILTERS | {'target_ids': [505, 505]}, FILTERS | {'target_ids': [False]}):
            with self.subTest(invalid=invalid):
                self.post('subscribe', self.body | {'fate_filters': invalid}, 422)
                self.post('filters', target | {'fate_filters': invalid}, 422)
        self.post('subscribe', self.body | {'fate_filters': None}, 422)
        self.post('filters', target | {'fate_filters': FILTERS}, 204)
        self.post('subscribe', self.body | {'endpoint': ENDPOINT + 'b'}, 409)
        self.assertEqual(self.subscribe(), target)
        self.assertEqual(self.state()['fate_filters'], FILTERS)
        self.post('filters', target | {'fate_filters': None, 'remove_if_idle': True}, 204)
        self.post('test', target | {'delay': 15}, 202)
        self.post('unsubscribe', target, 204)

    def test_validation_and_fixed_payload(self):
        self.post('subscribe', self.body | {'endpoint': 'https://other.test/private'}, 422)
        result = self.post('subscribe', self.body | {'keys': self.keys | {'auth': 'secret'}}, 422)
        self.assertNotIn('secret', result.text)
        target = self.subscribe()
        for delay in (False, 0.0, '15', 1, -1, 61):
            self.post('test', target | {'delay': delay}, 422)
        self.post('test', target | {'delay': 0, 'payload': 'private'}, 422)
        job = self.enqueue(target)
        self.send.assert_not_called()
        push_test.dispatch(self.engine, job)
        push_test.dispatch(self.engine, job)
        self.send.assert_called_once_with(ENDPOINT, self.keys['p256dh'], self.keys['auth'], deadline=ANY)
        self.result.assert_called_once_with(self.engine, 'test', ENDPOINT, 201)

    def test_session_binding_rotation_and_logout(self):
        first = self.subscribe()
        self.assertEqual(self.subscribe(), first)
        self.client.cookies.set(web_account.SESSION, 'second')
        self.post('test', first | {'delay': 0}, 404)
        self.post('filters', first | {'filters': FILTERS}, 404)
        self.post('unsubscribe', first, 204)
        with self.engine.connect() as db:
            self.assertEqual(db.scalar(select(PushSubscription.id)), UUID(first['id']))
        second = self.subscribe()
        self.assertNotEqual(first, second)
        self.body['endpoint'] = ENDPOINT + 'b'
        third = self.subscribe()
        self.assertNotEqual(second, third)
        self.post('test', second | {'delay': 15}, 404)
        delayed = self.enqueue(third, 60)
        immediate = self.enqueue(third)
        self.assertEqual(self.client.post('/api/account/logout').status_code, 204)
        with self.engine.connect() as db:
            self.assertIsNone(db.scalar(select(PushSubscription.id)))
        for job in (delayed, immediate):
            push_test.dispatch(self.engine, job)
        self.send.assert_not_called()

    def test_recheck_at_delivery(self):
        target = self.subscribe()
        job = self.enqueue(target)
        with patch.dict(os.environ, OTTERBOT_ADMIN_USER_IDS=''):
            push_test.dispatch(self.engine, job)
        self.post('unsubscribe', target, 204)
        self.post('unsubscribe', target, 204)
        push_test.dispatch(self.engine, job)
        target = self.subscribe()
        job = self.enqueue(target)
        with self.engine.begin() as db:
            db.execute(update(WebSession).values(expires_at=datetime.now(UTC) - timedelta(minutes=1)))
        self.post('test', target | {'delay': 0}, 401)
        self.post('filters', target | {'filters': FILTERS}, 401)
        self.post('subscribe', self.body | {'filters': FILTERS}, 401)
        self.post('unsubscribe', target, 401)
        self.assertEqual(self.client.get('/api/push/key').status_code, 401)
        push_test.dispatch(self.engine, job)
        self.send.assert_not_called()

    def test_only_permanent_failures_remove_subscription(self):
        for status in (0, 302, 429, 500, 404, 410):
            target = self.subscribe()
            self.send.return_value = status
            job = self.enqueue(target)
            with self.assertLogs(push_test.logger, 'WARNING') as logs:
                push_test.dispatch(self.engine, job)
            self.result.assert_called_with(self.engine, 'test', ENDPOINT, status or None)
            self.assertEqual(logs.output, [f'WARNING:backend.push_test:Push test failed: status={status}'])
            with self.engine.connect() as db:
                expected = None if status in (404, 410) else UUID(target['id'])
                self.assertEqual(db.scalar(select(PushSubscription.id)), expected)

    def test_delayed_budget_survives_rebinding(self):
        target = self.subscribe()
        for delay in (15, 60) * 4:
            self.post('test', target | {'delay': delay}, 202)
        self.client.cookies.set(web_account.SESSION, 'second')
        self.post('test', self.subscribe() | {'delay': 15}, 429)
        self.doCleanups()
        self.send.assert_not_called()
