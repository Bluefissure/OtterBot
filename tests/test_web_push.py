import os
import unittest
from base64 import urlsafe_b64encode
from datetime import UTC, datetime, timedelta
from unittest.mock import ThreadingMock, patch
from uuid import UUID, uuid4

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert, select, update
from sqlalchemy.pool import StaticPool

from backend import push_sender, web_account, web_push
from backend.database import Base
from backend.email_auth import digest
from backend.identity import User
from backend.main import validation_error
from backend.web_session import PushSubscription, RateLimit, WebSession

ORIGIN = 'https://admin.test'
ENDPOINT = 'https://web.push.apple.com/' + 'a' * 48


class PushTests(unittest.TestCase):
    def setUp(self):
        self.admin = uuid4()
        self.enterContext(patch.dict(os.environ, clear=True, OTTERBOT_WEB_ORIGIN=ORIGIN,
                                     OTTERBOT_ADMIN_USER_IDS=str(self.admin)))
        self.key = self.enterContext(patch.object(push_sender, 'public_key', return_value='public'))
        self.send = self.enterContext(patch.object(push_sender, 'send_test', ThreadingMock(return_value=201, timeout=2)))
        point = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        self.keys = {'p256dh': urlsafe_b64encode(point).decode().rstrip('='), 'auth': 'A' * 22}
        self.body = {'endpoint': ENDPOINT, 'keys': self.keys}
        self.engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as db:
            db.exec_driver_sql('PRAGMA foreign_keys = ON')
            for model in (User, WebSession, RateLimit, PushSubscription):
                Base.metadata.tables[model.__tablename__].create(db)
            db.execute(insert(User).values(id=self.admin))
            for token in ('first', 'second'):
                db.execute(insert(WebSession).values(token_hash=digest(token), user_id=self.admin,
                                                     expires_at=datetime.now(UTC) + timedelta(hours=1)))
        app = FastAPI(lifespan=web_push.push_lifespan)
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

    def test_admin_origin_and_configuration(self):
        actions = {'subscribe': self.body, 'unsubscribe': {'id': str(uuid4())}, 'test': {'id': str(uuid4()), 'delay': 0}}
        for action, body in actions.items():
            self.post(action, body, 403, headers={'Origin': 'https://other.test'})
        self.assertEqual(self.client.get('/api/push/key').json(), {'publicKey': 'public'})
        self.key.return_value = None
        self.assertEqual(self.client.get('/api/push/key').json(), {'publicKey': None})
        self.post('subscribe', self.body, 503)
        self.post('test', actions['test'], 503)
        os.environ['OTTERBOT_ADMIN_USER_IDS'] = ''
        for status in (403, 401):
            response = self.client.get('/api/push/key')
            self.assertEqual(response.status_code, status)
            self.assertIn('no-store', response.headers['cache-control'])
            for action, body in actions.items():
                self.post(action, body, status)
            self.client.cookies.clear()

    def test_validation_and_fixed_payload(self):
        self.post('subscribe', self.body | {'endpoint': 'https://other.test/private'}, 422)
        result = self.post('subscribe', self.body | {'keys': self.keys | {'auth': 'secret'}}, 422)
        self.assertNotIn('secret', result.text)
        target = self.subscribe()
        for delay in (False, 0.0, '15', 1, -1, 61):
            self.post('test', target | {'delay': delay}, 422)
        self.post('test', target | {'delay': 0, 'payload': 'private'}, 422)
        self.post('test', target | {'delay': 0}, 202)
        self.send.wait_until_called()
        self.send.assert_called_once_with(ENDPOINT, self.keys['p256dh'], self.keys['auth'])

    def test_session_binding_rotation_and_logout(self):
        first = self.subscribe()
        self.assertEqual(self.subscribe(), first)
        self.client.cookies.set(web_account.SESSION, 'second')
        self.post('test', first | {'delay': 0}, 404)
        self.post('unsubscribe', first, 204)
        with self.engine.connect() as db:
            self.assertEqual(db.scalar(select(PushSubscription.id)), UUID(first['id']))
        second = self.subscribe()
        self.assertNotEqual(first, second)
        self.body['endpoint'] = ENDPOINT + 'b'
        third = self.subscribe()
        self.assertNotEqual(second, third)
        self.post('test', second | {'delay': 15}, 404)
        self.post('test', third | {'delay': 60}, 202)
        self.assertEqual(self.client.post('/api/account/logout').status_code, 204)
        with self.engine.connect() as db:
            self.assertIsNone(db.scalar(select(PushSubscription.id)))
        for target in (first, second, third):
            web_push._deliver(self.engine, UUID(target['id']))
        self.send.assert_not_called()

    def test_recheck_at_delivery(self):
        target = self.subscribe()
        subscription_id = UUID(target['id'])
        with patch.dict(os.environ, OTTERBOT_ADMIN_USER_IDS=''):
            web_push._deliver(self.engine, subscription_id)
        self.post('unsubscribe', target, 204)
        self.post('unsubscribe', target, 204)
        web_push._deliver(self.engine, subscription_id)
        target = self.subscribe()
        with self.engine.begin() as db:
            db.execute(update(WebSession).values(expires_at=datetime.now(UTC) - timedelta(minutes=1)))
        self.post('test', target | {'delay': 0}, 401)
        web_push._deliver(self.engine, UUID(target['id']))
        self.send.assert_not_called()

    def test_only_permanent_failures_remove_subscription(self):
        for status in (0, 302, 429, 500, 404, 410):
            target = self.subscribe()
            self.send.return_value = status
            with self.assertLogs(web_push.logger, 'WARNING') as logs:
                web_push._deliver(self.engine, UUID(target['id']))
            self.assertEqual(logs.output, [f'WARNING:backend.web_push:Push test failed: status={status}'])
            with self.engine.connect() as db:
                expected = None if status in (404, 410) else UUID(target['id'])
                self.assertEqual(db.scalar(select(PushSubscription.id)), expected)

    def test_delayed_budget_survives_rebinding_and_shutdown_cancels(self):
        target = self.subscribe()
        for delay in (15, 60) * 4:
            self.post('test', target | {'delay': delay}, 202)
        self.client.cookies.set(web_account.SESSION, 'second')
        self.post('test', self.subscribe() | {'delay': 15}, 429)
        self.doCleanups()
        self.send.assert_not_called()
