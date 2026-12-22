import os
import unittest
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, insert, update
from sqlalchemy.pool import StaticPool

from backend import identity, web_developer
from backend.config import Settings
from backend.database import Base, make_engine
from backend.mcp_registry import MCPAPIKey, MCPClient, MCPPermission, authenticate
from backend.web_account import require_origin, require_user


POSTGRES = os.getenv('OTTERBOT_TEST_POSTGRES') == '1'


class DeveloperTests(unittest.TestCase):
    def setUp(self):
        self.user = uuid4()
        self.app = FastAPI()
        self.app.include_router(web_developer.router)
        self.app.dependency_overrides[require_user] = lambda: self.user
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.body = {'name': 'Library', 'description': 'Search books', 'client_type': 'agent'}

    def database(self):
        if POSTGRES:
            engine = make_engine(Settings())
            self.addCleanup(engine.dispose)
            schema = f'developer_{uuid4().hex}'
            with engine.begin() as db:
                db.exec_driver_sql(f'CREATE SCHEMA {schema}')

            @self.addCleanup
            def drop():
                with engine.begin() as db:
                    db.exec_driver_sql(f'DROP SCHEMA {schema} CASCADE')

            @event.listens_for(engine, 'begin')
            def scope(db):
                db.exec_driver_sql(f'SET LOCAL search_path TO {schema}')

            Base.metadata.create_all(engine)
            with engine.begin() as db:
                db.execute(insert(identity.User).values(id=self.user))
        else:
            engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
            self.addCleanup(engine.dispose)

            @event.listens_for(engine, 'connect')
            def functions(db, _):
                db.create_function('gen_random_uuid', 0, lambda: uuid4().hex)
                db.create_function('btrim', 1, lambda s: s.strip() if s else s)
                db.create_function('octet_length', 1, len)

            for model in (MCPClient, MCPPermission, MCPAPIKey):
                Base.metadata.tables[model.__tablename__].create(engine)
        self.app.state.engine = engine
        self.app.dependency_overrides[require_origin] = lambda: None
        return engine

    def test_no_self_approval(self):
        self.assertEqual(self.client.post('/developer', json=self.body).status_code, 403)
        self.app.dependency_overrides[require_origin] = lambda: None
        for extra in ({'tier': 'internal'}, {'status': 'active'}, {'client_type': 'official'},
                      {'owner_id': str(uuid4())}, {'tools': ['market_price']}, {'name': '  '}):
            with self.subTest(extra=extra):
                self.assertEqual(self.client.post('/developer', json=self.body | extra).status_code, 422)

    def test_owner_boundaries(self):
        engine = self.database()
        app_id = self.client.post('/developer', json=self.body).json()['id']
        path = f'/developer/{app_id}'
        entry, = self.client.get('/developer').json()['apps']
        self.assertEqual((entry['status'], entry['tier'], entry['tools']), ('pending', 'standard', []))
        self.assertEqual(self.client.post(path + '/keys', json={}).status_code, 409)
        with engine.begin() as db:
            from datetime import datetime, timedelta, timezone
            key_id = db.scalar(insert(MCPAPIKey).values(
                client_id=UUID(app_id), prefix='test', token_hash=os.urandom(32),
                expires_at=datetime.now(timezone.utc) + timedelta(days=1),
            ).returning(MCPAPIKey.id))
        owner, self.user = self.user, uuid4()
        self.assertEqual(self.client.get('/developer').json()['apps'], [])
        for suffix in ('/keys', '/disable', f'/keys/{key_id}/rotate', f'/keys/{key_id}/revoke'):
            self.assertEqual(self.client.post(path + suffix, json={}).status_code, 404)
        self.user = owner
        self.assertEqual(self.client.post(path + f'/keys/{key_id}/revoke').status_code, 200)
        self.assertEqual(self.client.post(path + '/disable').status_code, 200)
        entry, = self.client.get('/developer').json()['apps']
        self.assertEqual(entry['status'], 'disabled')
        self.assertTrue(entry['keys'][0]['revoked_at'])
        self.assertNotIn('token_hash', entry['keys'][0])

    @unittest.skipUnless(POSTGRES, 'PostgreSQL timestamp arithmetic')
    def test_rotation_and_grants(self):
        engine = self.database()
        app_id = UUID(self.client.post('/developer', json=self.body).json()['id'])
        path = f'/developer/{app_id}/keys'
        with engine.begin() as db:
            db.execute(update(MCPClient).where(MCPClient.id == app_id).values(status='active'))
            db.execute(insert(MCPPermission).values(client_id=app_id, tool='item_search'))
        issued = self.client.post(path, json={'ttl_days': 7})
        self.assertEqual(issued.headers['cache-control'], 'no-store')
        old = issued.json()
        new = self.client.post(f"{path}/{old['id']}/rotate", json={}).json()
        principal = authenticate(engine, new['token'])
        assert principal is not None
        self.assertEqual(principal.tools, {'item_search'})
        listing = self.client.get('/developer')
        self.assertNotIn(new['token'], listing.text)
        keys = listing.json()['apps'][0]['keys']
        self.assertLess(next(k['expires_at'] for k in keys if k['id'] == old['id']), old['expires_at'])
        self.client.post(f"{path}/{new['id']}/revoke")
        self.assertIsNone(authenticate(engine, new['token']))
