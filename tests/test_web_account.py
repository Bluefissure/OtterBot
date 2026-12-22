import os
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.identity import QQIdentity, User
from backend.web_account import SESSION, router
from backend.web_session import WebSession

ORIGIN = 'https://account.test'
HEADERS = {'Origin': ORIGIN}


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, OTTERBOT_WEB_ORIGIN=ORIGIN,
                                     OTTERBOT_QQ_CONNECT_APP_ID='42', OTTERBOT_QQ_CONNECT_APP_SECRET='test'))
        app = FastAPI()
        app.include_router(router, prefix='/api')
        engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
        self.addCleanup(engine.dispose)
        with engine.connect() as conn:
            driver = conn.connection.driver_connection
            assert driver is not None
            driver.create_function('btrim', 1, str.strip)
            for table in (User, QQIdentity, WebSession):
                table.metadata.tables[table.__tablename__].create(conn)
            conn.commit()
        self.engine = app.state.engine = engine
        self.client = self.enterContext(TestClient(app, base_url=ORIGIN + '/api/account/', follow_redirects=False))

    def authorize(self, subject='verified', issuer='42'):
        login = self.client.get('login')
        query = parse_qs(urlsplit(login.headers['location']).query)
        self.assertEqual(query['redirect_uri'], [ORIGIN + '/api/account/callback'])
        with patch('backend.web_account.httpx.Client') as client, patch('backend.web_account.HTTPSConnection') as qq:
            client.return_value.__enter__.return_value.post.return_value.raise_for_status.return_value.json.return_value = {'access_token': 'only-on-server'}
            response = qq.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = f'{{"client_id":"{issuer}","openid":"{subject}"}}'.encode()
            params = {'code': 'one-time', 'state': query['state'][0]}
            result = self.client.get('callback', params=params)
            self.assertEqual(self.client.get('callback', params=params).headers['location'], '/account/?error=state')
            return result

    def test_provider_and_state(self):
        self.assertEqual(self.client.get('me').status_code, 401)
        self.assertEqual(self.client.get('callback?code=x&state=y').headers['location'], '/account/?error=state')
        self.assertEqual(self.authorize(issuer='43').headers['location'], '/account/?error=provider')
        self.assertEqual(self.client.get('me').status_code, 401)
        os.environ['OTTERBOT_QQ_CONNECT_APP_SECRET'] = ''
        self.assertFalse(self.client.get('status').json()['login_available'])
        self.assertEqual(self.client.get('login').status_code, 503)

    def test_rotation_origin_and_expiry(self):
        result = self.authorize()
        self.assertEqual(result.headers['location'], '/account/')
        cookie = next(c for c in result.headers.get_list('set-cookie') if c.startswith(SESSION))
        for flag in ('HttpOnly', 'Secure', 'SameSite=lax', 'Path=/'):
            self.assertIn(flag, cookie)
        user = self.client.get('me').json()['id']
        previous = self.client.cookies[SESSION]
        self.authorize()
        self.assertEqual(self.client.get('me').json()['id'], user)
        self.assertNotEqual(self.client.cookies[SESSION], previous)
        for headers in ({}, {'Origin': 'https://evil.test'}):
            self.assertEqual(self.client.post('logout', headers=headers).status_code, 403)
        with Session(self.engine) as db:
            row = db.scalars(select(WebSession)).one()
            self.assertNotEqual(row.token_hash, self.client.cookies[SESSION])
            db.execute(update(WebSession).values(expires_at=datetime.now(UTC) - timedelta(seconds=5)))
            db.commit()
        self.assertEqual(self.client.get('me').status_code, 401)

    def test_unlink_scoping_and_logout(self):
        self.authorize()
        me = self.client.get('me').json()
        self.assertEqual(self.client.post('unlink', headers=HEADERS, json=me['bindings'][0]).status_code, 422)
        with Session(self.engine) as db:
            db.add(QQIdentity(kind='private_bot', issuer='bot', subject='verified', user_id=UUID(me['id'])))
            db.commit()
        binding = next(b for b in self.client.get('me').json()['bindings'] if b['kind'] == 'private_bot')
        self.assertEqual(self.client.post('logout', headers=HEADERS).status_code, 204)
        self.authorize('other')
        self.assertEqual(self.client.post('unlink', headers=HEADERS, json=binding).status_code, 409)
        self.authorize()
        self.assertEqual(self.client.post('unlink', headers=HEADERS, json=binding).status_code, 204)
        self.assertEqual(self.client.get('me').json()['bindings'], me['bindings'])
        self.assertEqual(self.client.post('logout?everywhere=true', headers=HEADERS).status_code, 204)
        self.assertEqual(self.client.get('me').status_code, 401)
