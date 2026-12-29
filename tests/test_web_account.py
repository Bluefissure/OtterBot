import hmac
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
from backend.password_reset import issue
from backend.web_account import SESSION, router
from backend.web_session import Challenge, EmailCredential, PasswordResetReview, RateLimit, WebSession

ORIGIN = 'https://v2.xn--v9x.net'
LEGACY = 'https://xn--v9x.net/api/qqcallback'
BRIDGE = {'OTTERBOT_QQ_CONNECT_REDIRECT_URI': LEGACY, 'OTTERBOT_QQ_BRIDGE_SECRET': 'synthetic-key-' * 3}
HEADERS = {'Origin': ORIGIN}


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, clear=True, OTTERBOT_WEB_ORIGIN=ORIGIN,
                                     OTTERBOT_QQ_CONNECT_APP_ID='42', OTTERBOT_QQ_CONNECT_APP_SECRET='test'))
        self.enterContext(patch.dict(os.environ, OTTERBOT_SMTP_HOST='smtp.invalid', OTTERBOT_SMTP_PORT='465',
                                     OTTERBOT_SMTP_TLS='ssl', OTTERBOT_SMTP_FROM='noreply@example.com',
                                     OTTERBOT_SMTP_USERNAME='test', OTTERBOT_SMTP_PASSWORD='test'))
        self.delivery = self.enterContext(patch('backend.email_auth.deliver'))
        app = FastAPI()
        app.include_router(router, prefix='/api')
        engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
        self.addCleanup(engine.dispose)
        with engine.connect() as conn:
            driver = conn.connection.driver_connection
            assert driver is not None
            driver.create_function('btrim', 1, str.strip)
            for table in (User, QQIdentity, WebSession, EmailCredential, Challenge, RateLimit, PasswordResetReview):
                table.metadata.tables[table.__tablename__].create(conn)
            conn.commit()
        self.engine = app.state.engine = engine
        self.client = self.enterContext(TestClient(app, base_url=ORIGIN + '/api/account/', follow_redirects=False))

    def authorize(self, subject='verified', issuer='42', url=None, *, redirect=ORIGIN + '/api/account/callback'):
        if not url:
            url = self.client.get('login').headers['location']
        query = parse_qs(urlsplit(url).query)
        self.assertEqual(query['redirect_uri'], [redirect])
        state = query['state'][0]
        if redirect == LEGACY:
            self.assertRegex(state, r'^v2\.[0-9]{10}\.[0-9a-f]{64}\.[0-9a-f]{64}$')
            payload, signature = state.rsplit('.', 1)
            key = BRIDGE['OTTERBOT_QQ_BRIDGE_SECRET'].encode('ascii')
            self.assertEqual(signature, hmac.new(key, payload.encode('ascii'), 'sha256').hexdigest())
        else:
            self.assertRegex(state, r'^[0-9a-f]{64}$')
        with patch('backend.web_account.httpx.Client') as client, patch('backend.web_account.HTTPSConnection') as qq:
            client.return_value.__enter__.return_value.post.return_value.raise_for_status.return_value.json.return_value = {'access_token': 'only-on-server'}
            response = qq.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = f'{{"client_id":"{issuer}","openid":"{subject}"}}'.encode()
            params = {'code': 'one-time', 'state': query['state'][0]}
            result = self.client.get('callback', params=params)
            post = client.return_value.__enter__.return_value.post
            if not result.headers['location'].endswith('error=state'):
                self.assertEqual(post.call_args.kwargs['data']['redirect_uri'], redirect)
            else:
                post.assert_not_called()
            self.assertEqual(self.client.get('callback', params=params).headers['location'], '/account/?error=state')
            return result

    def post(self, endpoint, **body):
        return self.client.post(endpoint, headers=HEADERS, json=body)

    def challenge(self, purpose='register', email='Me@example.com'):
        payload = dict(purpose=purpose, email=email)
        result = self.post('email/request', **payload)
        self.assertEqual(result.status_code, 204)
        self.assertEqual(self.delivery.call_args.args[:2], (email.lower(), purpose))
        return dict(**payload, code=self.delivery.call_args.args[2], password='long-test-password')

    def register(self):
        data = self.challenge()
        self.assertEqual(self.post('email/verify', **data).status_code, 204)
        login = dict(email=data['email'].lower(), password=data['password'])
        self.assertEqual(self.post('email/login', **login).status_code, 204)
        return login

    def test_email_proof_and_expiry(self):
        data = self.challenge()
        self.assertEqual(self.post('email/login', email=data['email'], password=data['password']).status_code, 401)
        self.assertEqual(self.post('email/verify', **(data | {'purpose': 'reset'})).status_code, 422)
        self.assertEqual(self.post('email/reset', **data).status_code, 400)
        self.assertEqual(self.post('email/verify', **(data | {'password': 'short'})).status_code, 422)
        with Session(self.engine) as db:
            db.execute(update(Challenge).values(expires_at=datetime.now(UTC) - timedelta(minutes=1)))
            db.commit()
        self.assertEqual(self.post('email/verify', **data).status_code, 400)

    def test_admin_entry_tracks_current_session_and_configuration(self):
        self.register()
        user_id = self.client.get('me').json()['id']
        for configured, expected in [(str(UUID(int=1)), False), (user_id, True), ('', False)]:
            with patch.dict(os.environ, OTTERBOT_ADMIN_USER_IDS=configured):
                result = self.client.get('me')
                self.assertIs(result.json()['is_admin'], expected)
                self.assertIn('no-store', result.headers['cache-control'])

    def test_password_reset_and_replay(self):
        login = self.register()
        me = self.client.get('me').json()
        self.assertEqual(me['email'], login['email'])
        os.environ['OTTERBOT_SMTP_HOST'] = ''
        old = self.client.cookies[SESSION]
        code = issue(self.engine, login['email'], 'operator')
        data = dict(email=login['email'], code=code, password='another-test-password')
        self.assertEqual(self.client.post('email/reset', json=data).status_code, 403)
        self.assertEqual(self.post('email/reset', **data).status_code, 204)
        self.assertEqual(self.post('email/reset', **data).status_code, 400)
        self.assertEqual(self.client.get('me', headers={'Cookie': f'{SESSION}={old}'}).status_code, 401)
        self.assertEqual(self.post('email/login', **login).status_code, 401)
        login['password'] = data['password']
        self.assertEqual(self.post('email/login', **login).status_code, 204)
        self.assertEqual(self.client.get('me').json()['id'], me['id'])
        with Session(self.engine) as db:
            review = db.scalars(select(PasswordResetReview)).one()
            self.assertEqual((review.reviewer, review.outcome, review.user_id), ('operator', 'used', UUID(me['id'])))
            self.assertIsNotNone(review.closed_at)
            self.assertIsNone(db.scalar(select(Challenge)))

    def test_manual_reset_locked_expired_or_replaced(self):
        login = self.register()
        email = login['email']
        with self.assertRaises(ValueError):
            issue(self.engine, 'unknown@example.com', 'operator')
        first = issue(self.engine, email, 'operator')
        second = issue(self.engine, email, 'operator')
        self.assertEqual(self.post('email/reset', **login, code=first).status_code, 400)
        for _ in range(4):
            self.assertEqual(self.post('email/reset', **login, code='x' * 16).status_code, 400)
        self.assertEqual(self.post('email/reset', **login, code=second).status_code, 400)
        third = issue(self.engine, email, 'operator')
        with Session(self.engine) as db:
            db.execute(update(Challenge).values(expires_at=datetime.now(UTC) - timedelta(seconds=30)))
            db.commit()
        self.assertEqual(self.post('email/reset', **login, code=third).status_code, 400)
        self.assertEqual(self.client.get('me').status_code, 200)
        with Session(self.engine) as db:
            self.assertCountEqual(db.scalars(select(PasswordResetReview.outcome)), ['locked', 'superseded', 'expired'])

    def test_optional_login_settings(self):
        with patch.dict(os.environ, clear=True):
            self.assertEqual(self.client.get('status').json(), {
                'login_available': False, 'email_available': False, 'email_verification_available': False,
            })
            self.assertEqual(self.client.get('login').status_code, 503)
            self.assertEqual(self.post('logout').status_code, 403)
        for port in ('0', '65536', '000465', '４６５', ' 465', '465 '):
            with self.subTest(port=port), patch.dict(os.environ, OTTERBOT_SMTP_PORT=port):
                self.assertFalse(self.client.get('status').json()['email_verification_available'])
        for port in ('1', '00465', '65535'):
            with self.subTest(port=port), patch.dict(os.environ, OTTERBOT_SMTP_PORT=port, OTTERBOT_SMTP_TLS='starttls'):
                self.assertTrue(self.client.get('status').json()['email_verification_available'])

    def test_no_smtp_login_only(self):
        login = self.register()
        self.post('logout')
        os.environ['OTTERBOT_SMTP_TLS'] = 'off'
        self.delivery.reset_mock()
        status = self.client.get('status').json()
        self.assertTrue(status['email_available'])
        self.assertFalse(status['email_verification_available'])
        self.assertEqual(self.post('email/login', **login).status_code, 204)
        for purpose in ('register', 'attach'):
            self.assertEqual(self.post('email/request', email=f'{purpose}@example.com', purpose=purpose).status_code, 503)
        self.delivery.assert_not_called()

    def test_email_limits_and_origin(self):
        body = dict(email='unknown@example.com', purpose='register')
        self.assertEqual(self.client.post('email/request', json=body).status_code, 403)
        self.assertEqual(self.post('email/request', **body).status_code, 204)
        self.assertEqual(self.post('email/request', **body).status_code, 429)
        self.delivery.assert_called_once()
        self.assertEqual(self.post('email/request', email='someone@example.com', purpose='reset').status_code, 422)
        self.delivery.assert_called_once()
        for expected in [401] * 8 + [429]:
            self.assertEqual(self.post('email/login', email=body['email'], password='wrong').status_code, expected)

    def test_qq_attach_email_and_last_login(self):
        self.authorize()
        user = self.client.get('me').json()['id']
        self.assertEqual(self.post('qq/unlink', password='whatever').status_code, 409)
        data = self.challenge('attach')
        self.authorize('other')
        self.assertEqual(self.post('email/verify', **data).status_code, 400)
        self.authorize()
        with Session(self.engine) as db:
            db.execute(update(RateLimit).values(expires_at=datetime.now(UTC) - timedelta(minutes=1)))
            db.commit()
        data = self.challenge('attach')
        self.assertEqual(self.post('email/verify', **data).status_code, 204)
        self.assertEqual(self.post('email/login', email=data['email'], password=data['password']).status_code, 204)
        self.assertEqual(self.client.get('me').json()['id'], user)
        self.assertEqual(self.post('qq/unlink', password=data['password']).status_code, 200)
        self.assertEqual(self.client.get('me').json()['bindings'], [])

    def test_qq_bind_ownership_and_session(self):
        self.authorize()
        self.post('logout')
        login = self.register()
        user = self.client.get('me').json()['id']
        self.assertEqual(self.post('qq/bind', password='wrong').status_code, 401)
        def start():
            return self.post('qq/bind', password=login['password']).json()['url']
        self.assertEqual(self.authorize(url=start()).headers['location'], '/account/?error=conflict')
        self.assertEqual(self.client.get('me').json()['id'], user)
        url = start()
        self.post('email/login', **login)
        self.assertEqual(self.authorize('free', url=url).headers['location'], '/account/?error=state')
        self.assertEqual(self.authorize('free', url=start()).headers['location'], '/account/')
        self.post('logout')
        self.authorize('free')
        self.assertEqual(self.client.get('me').json()['id'], user)

    def test_email_does_not_merge_qq_accounts(self):
        login = self.register()
        self.authorize()
        original = self.client.get('me').json()['id']
        with Session(self.engine) as db:
            db.execute(update(RateLimit).values(expires_at=datetime.now(UTC) - timedelta(minutes=1)))
            db.commit()
        self.delivery.reset_mock()
        self.assertEqual(self.post('email/request', email=login['email'], purpose='attach').status_code, 204)
        self.delivery.assert_not_called()
        self.assertIsNone(self.client.get('me').json()['email'])
        self.assertEqual(self.post('email/login', **login).status_code, 204)
        self.assertNotEqual(self.client.get('me').json()['id'], original)

    def test_qq_requires_recent_login_and_unexpired_bind(self):
        self.authorize()
        with Session(self.engine) as db:
            db.execute(update(WebSession).values(issued_at=datetime.now(UTC) - timedelta(days=6),
                                                 expires_at=datetime.now(UTC) + timedelta(days=1)))
            db.commit()
        self.assertEqual(self.client.post('renew', headers=HEADERS).status_code, 204)
        self.assertEqual(self.post('email/request', email='test@example.com', purpose='attach').status_code, 403)
        self.post('logout')
        login = self.register()
        url = self.post('qq/bind', password=login['password']).json()['url']
        with Session(self.engine) as db:
            db.execute(update(Challenge).values(expires_at=datetime.now(UTC) - timedelta(minutes=1)))
            db.commit()
        self.assertEqual(self.authorize('free', url=url).headers['location'], '/account/?error=state')
        self.assertEqual(self.client.get('me').json()['bindings'], [])

    def test_session_slides_without_replacing_login(self):
        response = self.authorize()
        self.assertIn('Max-Age=2592000', response.headers['set-cookie'])
        token = self.client.cookies[SESSION]
        self.assertNotIn('set-cookie', self.client.post('renew', headers=HEADERS).headers)
        now = datetime.now(UTC)
        # A migrated, still-valid seven-day login gets the new limit on first use.
        with Session(self.engine) as db, db.begin():
            db.execute(update(WebSession).values(issued_at=now - timedelta(days=5), expires_at=now + timedelta(days=2)))
        self.assertEqual(self.client.post('renew').status_code, 403)
        renewed = self.client.post('renew', headers=HEADERS)
        self.assertEqual(renewed.status_code, 204)
        self.assertIn('Max-Age=2592000', renewed.headers['set-cookie'])
        self.assertEqual(self.client.cookies[SESSION], token)
        info = self.client.get('me')
        self.assertNotIn('set-cookie', info.headers)
        self.assertGreaterEqual(datetime.fromisoformat(info.json()['expires_at']), now + timedelta(days=30))
        self.post('logout')
        self.client.cookies.set(SESSION, token, domain='v2.xn--v9x.net', path='/')
        self.assertEqual(self.client.post('renew', headers=HEADERS).status_code, 401)

    def test_session_absolute_limit_and_expiry(self):
        self.authorize()
        now = datetime.now(UTC)
        with Session(self.engine) as db, db.begin():
            db.execute(update(WebSession).values(issued_at=now - timedelta(days=179), expires_at=now + timedelta(hours=5)))
        result = self.client.get('me')
        end = datetime.fromisoformat(result.json()['expires_at'])
        self.assertEqual(end, now + timedelta(days=1))
        self.assertRegex(result.headers['set-cookie'], r'Max-Age=86[0-4][0-9]{2};')
        self.assertNotIn('set-cookie', self.client.post('renew', headers=HEADERS).headers)
        with Session(self.engine) as db, db.begin():
            db.execute(update(WebSession).values(expires_at=now - timedelta(seconds=1)))
        expired = self.client.post('renew', headers=HEADERS)
        self.assertEqual(expired.status_code, 401)
        self.assertNotIn('set-cookie', expired.headers)
        self.assertEqual(self.client.get('me').status_code, 401)

    def test_bridge_login_and_binding(self):
        self.enterContext(patch.dict(os.environ, BRIDGE))
        self.assertTrue(self.client.get('status').json()['login_available'])
        self.assertEqual(self.authorize(redirect=LEGACY).headers['location'], '/account/')
        self.post('logout')
        login = self.register()
        user = self.client.get('me').json()['id']
        url = self.post('qq/bind', password=login['password']).json()['url']
        self.assertEqual(self.authorize('new', url=url, redirect=LEGACY).headers['location'], '/account/')
        self.post('logout')
        self.authorize('new', redirect=LEGACY)
        self.assertEqual(self.client.get('me').json()['id'], user)

    def test_bridge_rejects_partial_or_invalid_configuration(self):
        for invalid in [
            {'OTTERBOT_QQ_CONNECT_REDIRECT_URI': ''}, {'OTTERBOT_QQ_CONNECT_REDIRECT_URI': LEGACY + '/'},
            {'OTTERBOT_QQ_BRIDGE_SECRET': ''}, {'OTTERBOT_QQ_BRIDGE_SECRET': 'a' * 31},
            {'OTTERBOT_QQ_BRIDGE_SECRET': '密' * 32}, {'OTTERBOT_QQ_BRIDGE_SECRET': ' ' * 32},
            {'OTTERBOT_QQ_CONNECT_APP_SECRET': BRIDGE['OTTERBOT_QQ_BRIDGE_SECRET']},
            {'OTTERBOT_WEB_ORIGIN': 'https://elsewhere.test'},
        ]:
            with patch.dict(os.environ, BRIDGE | invalid):
                self.assertFalse(self.client.get('status').json()['login_available'])
                self.assertEqual(self.client.get('login').status_code, 503)

    def test_bridge_signature_expiry_cancellation_and_duplicates(self):
        self.enterContext(patch.dict(os.environ, BRIDGE))
        clock = self.enterContext(patch('backend.web_account.time'))
        provider = self.enterContext(patch('backend.web_account._openid'))
        for case, age in [('cancel', 0), ('cancel', 300), ('expired', 301), ('future', -1),
                          ('signature', 0), ('raw', 0), ('code', 0), ('state', 0), ('downgrade', 0)]:
            clock.return_value = 1800000000
            auth = self.client.get('login')
            state = parse_qs(urlsplit(auth.headers['location']).query)['state'][0]
            clock.return_value += age
            if case == 'signature':
                state = state[:-1] + ('a' if state[-1] != 'a' else 'b')
            elif case in ('raw', 'downgrade'):
                state = state.split('.')[2]
            params = [('state', state)]
            if case != 'cancel':
                params.append(('code', 'synthetic'))
            if case in ('code', 'state'):
                params.insert(0, (case, 'duplicate'))
            with patch.dict(os.environ, {k: '' for k in BRIDGE} if case == 'downgrade' else {}):
                result = self.client.get('callback', params=tuple(params))
            error = 'cancelled' if case == 'cancel' else 'state'
            self.assertEqual(result.headers['location'], '/account/?error=' + error, case)
            for response in (auth, result):
                self.assertIn('no-store', response.headers['cache-control'])
                self.assertEqual(response.headers['referrer-policy'], 'no-referrer')
        provider.assert_not_called()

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
