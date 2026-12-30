import asyncio
import unittest
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert
from sqlalchemy.pool import StaticPool

from backend import traffic
from backend.database import Base
from backend.email_auth import digest
from backend.hunt_events import HuntEvents
from backend.identity import User
from backend.web_account import SESSION, require_user
from backend.web_session import WebSession


class TrafficTests(unittest.TestCase):
    def setUp(self):
        self.state = traffic._Traffic('enforce')
        self.enterContext(patch.object(traffic, '_traffic', self.state))
        self.clock = self.enterContext(patch.object(traffic, 'monotonic', return_value=59.2))
        self.user = uuid4()

    def app(self):
        engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
        self.addCleanup(engine.dispose)
        for model in (User, WebSession):
            Base.metadata.tables[model.__tablename__].create(engine)
        with engine.begin() as db:
            db.execute(insert(User).values(id=self.user))
            db.execute(insert(WebSession).values(token_hash=digest('valid'), user_id=self.user,
                                                 expires_at=datetime.now(UTC) + timedelta(hours=1)))
        app = FastAPI()
        app.state.engine = engine
        app.add_middleware(traffic.TrafficMiddleware)
        return app

    def test_query_account_and_retry(self):
        app = self.app()

        @app.post('/api/hunt', dependencies=[Depends(require_user)])
        def view(body: dict):
            return body['view']

        with TestClient(app) as client:
            client.cookies.set(SESSION, 'valid')
            for _ in range(60):
                self.assertEqual(client.post('/api/hunt', json={'view': 'query'}).status_code, 200)
            response = client.post('/api/hunt', json={'view': 'query'})
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response.headers['retry-after'], '1')
            self.assertEqual(traffic.snapshot()['categories']['query'], dict(requests=61, exceeded=1, blocked=1))
            self.clock.return_value = 60
            self.assertEqual(client.post('/api/hunt', json={'view': 'query'}).status_code, 429)
            self.clock.return_value = 60.2
            self.assertEqual(client.post('/api/hunt', json={'view': 'query'}).status_code, 200)
            self.assertEqual(client.post('/api/hunt', json={'view': 'query'}).status_code, 429)

    def test_public_and_exclusions(self):
        app = self.app()
        with TestClient(app) as client:
            for path in ('/health/live', '/api/mcp', '/mcp', '/assets/x', '/api/account/email/login',
                         '/api/push/test', '/api/push/filters', '/api/push/subscribe'):
                client.post(path)
            self.assertEqual(traffic.snapshot()['requests'], 0)
            for i in range(120):
                client.get('/api/quest/search', headers={'X-Forwarded-For': str(i)})
            response = client.get('/api/quest/search')
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response.headers['retry-after'], '1')
            self.assertNotEqual(client.get('/api/quest/2').status_code, 429)
            self.assertNotIn('testclient', str(traffic.snapshot()))

    def test_account_and_ip_budgets(self):
        for path, method, account, peer in [('/api/hunt', 'POST', 60, 300),
                                            ('/api/account/groups', 'GET', 12, 60),
                                            ('/api/account/groups/1/subscriptions', 'PUT', 10, 50),
                                            ('/api/image', 'POST', 10, 50), ('/api/quest/1', 'GET', 0, 240)]:
            category = traffic._category(path, method)
            assert category is not None
            self.clock.return_value += 60
            for i in range(peer):
                visit = traffic._Visit(category, 1)
                visit.begin()
                if i < account:
                    visit.authenticate(self.user)
                elif i == account and account:
                    with self.assertRaises(HTTPException):
                        visit.authenticate(self.user)
            with self.assertRaises(HTTPException):
                traffic._Visit(category, 1).begin()

    def test_observe_global_and_bounded_overflow(self):
        self.state.mode = 'observe'
        for i in range(5001):
            traffic._Visit('write', i).begin()
        self.assertEqual(traffic.snapshot()['exceeded'], 1)
        self.assertEqual(traffic.snapshot()['blocked'], 0)
        self.state.mode = 'enforce'
        self.state.buckets.clear()
        with patch.object(traffic, '_MAX_KEYS', 3):
            for i in range(52):
                traffic._Visit('write', i).begin()
            with self.assertRaises(HTTPException):
                traffic._Visit('write', 53).begin()
            self.assertEqual(len(self.state.buckets), 4)
            self.clock.return_value += 60
            traffic._Visit('write', 53).begin()

    def test_reserved_admin_capacity(self):
        app = self.app()

        @app.get('/api/admin/protection', dependencies=[Depends(require_user)])
        def control():
            return traffic.snapshot()['categories']['admin']['requests']

        with TestClient(app) as client:
            client.cookies.set(SESSION, 'valid')
            with patch.object(traffic, 'web_admin_ids', return_value=()):
                self.assertEqual(client.get('/api/admin/protection').json(), 0)
            self.assertFalse(self.state.admin_buckets)
            with patch.object(traffic, 'web_admin_ids', return_value=(str(self.user),)):
                self.assertEqual(client.get('/api/admin/protection').json(), 1)
            self.assertEqual(len(self.state.admin_buckets), 3)

    def test_escalation_expiry_and_admin_release(self):
        self.clock.return_value = 0
        actor = uuid4()

        def burst(seconds):
            for _ in range(10):
                traffic._Visit('write', 1).authenticate(self.user)
            for attempt in range(5):
                with self.assertRaises(HTTPException) as raised:
                    traffic._Visit('write', 1).authenticate(self.user)
                assert raised.exception.headers is not None
                self.assertEqual(raised.exception.headers['Retry-After'], str(seconds if attempt == 4 else 6))

        burst(300)
        first = traffic.snapshot()['cooldowns'][0]
        self.assertEqual(first['remaining_seconds'], 300)
        self.assertNotIn(str(self.user), str(first))
        self.assertEqual(traffic._category('/api/admin/protection/release', 'POST'), 'admin')
        traffic._Visit('admin', 1).authenticate(self.user)
        traffic._Visit('write', 1).authenticate(actor)
        self.clock.return_value = 299
        with self.assertRaises(HTTPException) as raised:
            traffic._Visit('write', 2).authenticate(self.user)
        assert raised.exception.headers is not None
        self.assertEqual(raised.exception.headers['Retry-After'], '1')
        self.clock.return_value = 300
        self.assertFalse(traffic.release(first['id'], actor))
        burst(1800)
        current = traffic.snapshot()['cooldowns'][0]
        self.assertFalse(traffic.release(first['id'], actor))
        self.assertTrue(traffic.release(current['id'], actor))
        self.assertFalse(traffic.release(current['id'], actor))
        report = traffic.snapshot()
        self.assertEqual(report['cooldown_count'], 0)
        self.assertEqual(report['releases'][0]['id'], current['id'])
        self.assertNotIn(str(actor), str(report))
        burst(300)
        self.clock.return_value += 4000
        burst(300)

    def test_bounded_audit(self):
        self.state.mode = 'observe'
        ids = []
        for _ in range(21):
            for _ in range(15):
                traffic._Visit('write', 1).authenticate(self.user)
            current = traffic.snapshot()['cooldowns'][0]['id']
            ids.append(current)
            self.assertTrue(traffic.release(current, self.user))
        self.assertEqual([entry['id'] for entry in traffic.snapshot()['releases']], ids[:0:-1])

    def test_observe_does_not_block_or_escalate_peer(self):
        self.state.mode = 'observe'
        for _ in range(70):
            visit = traffic._Visit('write', 1)
            visit.begin()
            visit.authenticate(self.user)
        report = traffic.snapshot()
        self.assertEqual(report['blocked'], 0)
        self.assertEqual(report['exceeded'], 60)
        self.assertEqual(report['cooldown_count'], 1)
        self.assertEqual(report['cooldowns'][0]['category'], 'write')

    def test_peer_concurrency_heartbeat_and_reconnect(self):
        visits = []
        for _ in range(100):
            visit = traffic._Visit('sse', 1)
            visit.begin()
            visit.authenticate(uuid4())
            visits.append(visit)
        with self.assertRaises(HTTPException):
            traffic._Visit('sse', 1).authenticate(uuid4())
        for visit in visits:
            visit.close()
        for _ in range(20):
            visit = traffic._Visit('sse', 1)
            visit.begin()
            for _ in range(3):
                visit.authenticate(self.user)
            visit.close()
        with self.assertRaises(HTTPException):
            traffic._Visit('sse', 1).authenticate(self.user)
        self.assertFalse(self.state.active)

    def test_shared_streams(self):
        app = self.app()
        hub = HuntEvents(self.fail)

        @app.get('/api/hunt/events', dependencies=[Depends(require_user)])
        async def events(request: Request):
            hub.ready.set()
            return hub.subscribe(request, frozenset({1}), hub.generation)

        @asynccontextmanager
        async def stream(expected, login=digest('push-login:valid')):
            output = asyncio.Queue()
            disconnect = asyncio.Event()

            async def receive():
                await disconnect.wait()
                return {'type': 'http.disconnect'}

            headers = [(b'cookie', f'{SESSION}=valid'.encode())]
            if login:
                headers.append((b'x-otter-login', login.encode()))
            scope = dict(type='http', method='GET', path='/api/hunt/events', query_string=b'', headers=headers)
            task = asyncio.create_task(app(scope, receive, output.put))
            try:
                self.assertEqual((await output.get())['status'], expected)
                yield
            finally:
                disconnect.set()
                await task

        async def exercise():
            async with asyncio.timeout(5):
                async with AsyncExitStack() as stack:
                    async with stream(401, 'stale'):
                        pass
                    for _ in range(8):
                        await stack.enter_async_context(stream(200))
                    async with stream(429):
                        self.assertEqual(traffic.snapshot()['connections'], 8)
                self.assertEqual(traffic.snapshot()['connections'], 0)
                async with stream(200, None):
                    self.assertEqual(traffic.snapshot()['connections'], 1)
                self.assertFalse(self.state.active)
                self.assertFalse(hub.clients)

        asyncio.run(exercise())
