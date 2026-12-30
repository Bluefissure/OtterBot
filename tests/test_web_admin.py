import os
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, insert

from backend import identity, push_guard, push_jobs, traffic, web_admin
from backend.config import Settings
from backend.database import Base, make_engine
from backend.mcp_registry import (
    MCPAPIKey, MCPClient, MCPPermission, MCPUsageLog, TOOL_COSTS, authenticate, token_hash,
)
from backend.web_account import require_user


class AdminTests(unittest.TestCase):
    def setUp(self):
        self.admin = uuid4()
        self.owner = uuid4()
        self.app = FastAPI()
        self.app.include_router(web_admin.router, prefix='/api')
        self.app.dependency_overrides[require_user] = lambda: self.admin
        self.client = TestClient(self.app, headers={'Origin': 'https://admin.test'})
        self.addCleanup(self.client.close)
        self.enterContext(patch('backend.web_account.web_origin', return_value='https://admin.test'))
        self.roles = self.enterContext(patch.object(web_admin, 'web_admin_ids', return_value=[str(self.admin)]))
        self.apps = '/api/admin/apps'
        self.client_id = uuid4()
        self.path = f'{self.apps}/{self.client_id}'
        self.grants = {'tools': ['item_search'], 'expected_tools': []}

    def test_access_and_origin(self):
        routes = [('/approve', self.grants), ('/permissions', self.grants), ('/reject', {}), ('/disable', {})]
        for action, body in routes:
            response = self.client.post(self.path + action, json=body, headers={'Origin': 'https://other.test'})
            self.assertEqual(response.status_code, 403)
        self.roles.return_value = [str(self.owner)]
        for code in (403, 401):
            for url in (self.apps, self.path + '/usage'):
                response = self.client.get(url)
                self.assertEqual(response.status_code, code)
                self.assertIn('no-store', response.headers['Cache-Control'])
            for action, body in routes:
                self.assertEqual(self.client.post(self.path + action, json=body).status_code, code)
            self.app.dependency_overrides.clear()

    def test_protection_access_and_scope(self):
        path = '/api/admin/protection'
        change = {'scope': 'web', 'paused': True}
        self.assertEqual(self.client.post(path, json=change, headers={'Origin': 'https://other.test'}).status_code, 403)
        for invalid in ({'scope': 'test'}, {'scope': 'apple'}, {'paused': 'false'}, {'actor': str(self.owner)}):
            self.assertEqual(self.client.post(path, json=change | invalid).status_code, 422)
        self.roles.return_value = []
        for status in (403, 401):
            self.assertEqual(self.client.get(path).status_code, status)
            self.assertEqual(self.client.post(path, json=change).status_code, status)
            self.app.dependency_overrides.clear()

    def test_release_cooldown(self):
        self.enterContext(patch.object(traffic, '_traffic', traffic._Traffic('observe')))
        self.enterContext(patch.object(traffic, 'monotonic', return_value=90.0))
        for _ in range(17):
            traffic._Visit('group', 1).authenticate(self.owner)
        cooldown = traffic.snapshot()['cooldowns'][0]
        path = '/api/admin/protection/release'
        body = {'id': cooldown['id']}
        self.assertEqual(self.client.post(path, json=body, headers={'Origin': 'https://other.test'}).status_code, 403)
        self.assertEqual(self.client.post(path, json={'id': str(self.owner)}).status_code, 422)
        self.roles.return_value = []
        self.assertEqual(self.client.post(path, json=body).status_code, 403)
        self.roles.return_value = [str(self.admin)]
        self.assertEqual(self.client.post(path, json=body).status_code, 204)
        self.assertEqual(self.client.post(path, json=body).status_code, 409)
        snapshot = traffic.snapshot()
        self.assertEqual(snapshot['cooldown_count'], 0)
        self.assertEqual([row['id'] for row in snapshot['releases']], [cooldown['id']])
        self.assertNotIn(str(self.admin), str(snapshot))
        self.assertNotIn(str(self.owner), str(snapshot))

    def test_validation(self):
        for query in ('?page=0', '?status=rejected', '?page=999999999999999999999'):
            self.assertEqual(self.client.get(self.apps + query).status_code, 422)
        for field in ('tools', 'expected_tools'):
            for tools in (['item_search', 'item_search'], [' item_search'], ['unknown']):
                body = {**self.grants, field: tools}
                self.assertEqual(self.client.post(self.path + '/approve', json=body).status_code, 422)
        self.assertEqual(self.client.post(self.path + '/permissions', json={'tools': []}).status_code, 422)
        self.assertEqual(self.client.post(self.path + '/disable', json=self.grants).status_code, 422)

    def database(self):
        if os.getenv('OTTERBOT_TEST_POSTGRES') != '1':
            self.skipTest('requires isolated PostgreSQL')
        engine = make_engine(Settings())
        self.addCleanup(engine.dispose)
        schema = f'admin_{uuid4().hex}'
        with engine.begin() as db:
            db.exec_driver_sql(f'CREATE SCHEMA {schema}')

        @self.addCleanup
        def drop():
            with engine.begin() as db:
                db.exec_driver_sql(f'DROP SCHEMA {schema} CASCADE')

        @event.listens_for(engine, 'begin')
        def scope(db):
            db.exec_driver_sql(f'SET LOCAL search_path TO {schema}')

        Base.metadata.create_all(engine, tables=[Base.metadata.tables[model.__tablename__] for model in (
            identity.User, MCPClient, MCPPermission, MCPAPIKey, MCPUsageLog,
        )])
        with engine.begin() as db:
            db.execute(insert(identity.User).values(id=self.owner))
            db.execute(insert(MCPClient).values(id=self.client_id, owner_id=self.owner, name='Review', client_type='agent'))
        self.app.state.engine = engine
        return engine

    def test_protection_audit_and_snapshot(self):
        engine = self.database()
        Base.metadata.create_all(engine, tables=[*push_guard.tables, Base.metadata.tables[push_jobs.PushJob.__tablename__]])
        path = '/api/admin/protection'
        for paused in (True, False):
            change = {'scope': 'web', 'paused': paused}
            self.assertEqual(self.client.post(path, json=change).status_code, 204)
            response = self.client.get(path)
            self.assertIn('no-store', response.headers['Cache-Control'])
            data = response.json()
            guard = data['guard']
            self.assertEqual(next(s['paused'] for s in guard['scopes'] if s['scope'] == 'web'), paused)
            latest = guard['audit'][0]
            self.assertEqual((latest['scope'], latest['paused'], latest['actor']), ('web', paused, self.admin.hex[:8] + '…'))
            self.assertNotIn(str(self.admin), response.text)
            self.assertEqual(data['queue'], {'pending': 0, 'expired': 0, 'oldest_seconds': 0,
                                             'in_flight': 0, 'in_flight_seconds': 0})
            self.assertIn('connections', data['traffic'])

    def test_published_jobs_include_processing_until_finished_or_expired(self):
        engine = self.database()
        Base.metadata.create_all(engine, tables=[*push_guard.tables, Base.metadata.tables[push_jobs.PushJob.__tablename__]])
        now = datetime.now(UTC)
        with engine.begin() as db:
            for age, claimed, finished, expired in (
                (5, False, False, False), (15, True, False, False),
                (30, True, True, False), (40, True, False, True),
            ):
                db.execute(insert(push_jobs.PushJob).values(
                    kind='test', subscription_id=uuid4(), available_at=now - timedelta(seconds=50),
                    published_at=now - timedelta(seconds=age), claimed_at=now if claimed else None,
                    finished_at=now if finished else None, expires_at=now + timedelta(seconds=-1 if expired else 60),
                ))
        queue = self.client.get('/api/admin/protection').json()['queue']
        self.assertEqual(queue['pending'], 0)
        self.assertEqual(queue['in_flight'], 2)
        self.assertGreaterEqual(queue['in_flight_seconds'], 15)
        self.assertLessEqual(queue['in_flight_seconds'], 15 + int((datetime.now(UTC) - now).total_seconds()))

    def test_review_and_revocation(self):
        engine = self.database()
        token = 'mcp_' + 'a' * 43
        with engine.begin() as db:
            db.execute(insert(MCPPermission).values(client_id=self.client_id, tool='world_search'))
            db.execute(insert(MCPAPIKey).values(client_id=self.client_id, token_hash=token_hash(token), prefix=token[:12]))
        for action, body in (('disable', {}), ('approve', self.grants), ('permissions', self.grants)):
            self.assertEqual(self.client.post(f'{self.path}/{action}', json=body).status_code, 409)
        pending = self.client.get(self.apps).json()['apps'][0]
        self.assertEqual((pending['status'], pending['tools']), ('pending', ['world_search']))
        body = dict(self.grants, expected_tools=['world_search'])
        response = self.client.post(self.path + '/approve', json=body)
        self.assertEqual(response.status_code, 204)
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertIsNotNone(self.client.get(self.apps + '?status=active').json()['apps'][0]['approved_at'])
        for action, data in (('reject', {}), ('approve', body), ('permissions', self.grants)):
            self.assertEqual(self.client.post(f'{self.path}/{action}', json=data).status_code, 409)
        principal = authenticate(engine, token)
        assert principal is not None
        self.assertEqual(principal.tools, {'item_search'})
        clear = {'tools': [], 'expected_tools': ['item_search']}
        self.assertEqual(self.client.post(self.path + '/permissions', json=clear).status_code, 204)
        principal = authenticate(engine, token)
        assert principal is not None
        self.assertEqual(principal.tools, set())
        self.assertEqual(self.client.post(self.path + '/disable', json={}).status_code, 204)
        self.assertIsNone(authenticate(engine, token))
        self.assertEqual(self.client.post(self.path + '/permissions', json=self.grants).status_code, 409)

    def test_rejection_and_missing(self):
        self.database()
        missing = f'{self.apps}/{uuid4()}'
        self.assertEqual(self.client.get(missing + '/usage').status_code, 404)
        self.assertEqual(self.client.post(missing + '/reject', json={}).status_code, 404)
        self.assertEqual(self.client.post(self.path + '/reject', json={}).status_code, 204)
        self.assertEqual(self.client.post(self.path + '/approve', json=self.grants).status_code, 409)
        self.assertEqual(self.client.get(self.apps + '?status=disabled').json()['apps'][0]['id'], str(self.client_id))

    def test_pagination_and_privacy(self):
        engine = self.database()
        others = [uuid4() for _ in range(21)]
        with engine.begin() as db:
            db.execute(insert(MCPClient), [dict(id=i, owner_id=self.owner, name='Other', client_type='agent',
                                                status='active') for i in others])
            db.execute(insert(MCPUsageLog), [dict(client_id=self.client_id, tool='item_search', status='ok', elapsed_ms=i)
                                             for i in range(21)])
            db.execute(insert(MCPUsageLog).values(client_id=others[0], tool='unknown', status='error', elapsed_ms=99))
        response = self.client.get(self.apps + '?status=active')
        self.assertIn('no-store', response.headers['Cache-Control'])
        first = response.json()
        last = self.client.get(self.apps + '?status=active&page=2').json()
        self.assertTrue(first['has_more'])
        self.assertFalse(last['has_more'])
        self.assertEqual(first['tool_names'], list(TOOL_COSTS))
        self.assertEqual(set(first['apps'][0]), {'id', 'name', 'owner_id', 'description', 'external_app_id',
                                                'created_at', 'approved_at', 'status', 'tools'})
        self.assertEqual([row['id'] for row in first['apps'] + last['apps']], sorted(map(str, others), reverse=True))
        usage = self.client.get(self.path + '/usage').json()
        self.assertTrue(usage['has_more'])
        self.assertEqual(set(usage['items'][0]), {'tool', 'status', 'created_at', 'elapsed_ms'})
        self.assertEqual([row['elapsed_ms'] for row in usage['items']], list(range(20, 0, -1)))
        tail = self.client.get(self.path + '/usage?page=2').json()
        self.assertFalse(tail['has_more'])
        self.assertEqual([row['elapsed_ms'] for row in tail['items']], [0])
        self.roles.return_value = []
        self.assertEqual(self.client.get(self.apps).status_code, 403)
