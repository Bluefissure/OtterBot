import asyncio
import io
import json
import os
import socket
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout, suppress
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx
from sqlalchemy import event, insert, select, update

from backend import group_registry as registry
from backend.catalog import World
from backend.config import Settings
from backend.database import Base, make_engine
from backend.identity import HuntSubscription, OfficialGroup, QQIdentity
from qqbot.consts import ClientState
from qqbot.group_event import offer_group_event
from qqbot.QQBot import QQBot

APP = '12345'
ISSUER = '9876'
GROUP = 'AB' * 16
SECOND = 'cd' * 16
EVENT = {'op': 0, 't': 'GROUP_AT_MESSAGE_CREATE', 'd': {
    'group_openid': GROUP, 'owner_union_openid': 'fake', 'id': 'private-message',
    'author': {'member_openid': 'member', 'union_openid': 'sender'}, 'content': SECOND,
}}


class EventTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'events.sock'
        self.enterContext(patch.dict(os.environ, OTTERBOT_GROUP_SOCKET=str(self.path)))

    def test_private_directory_and_exclusive_receiver(self):
        self.path.parent.chmod(0o755)
        with self.assertRaises(ValueError), registry._receiver(self.path):
            self.fail('insecure socket')
        self.path.parent.chmod(0o700)
        with registry._receiver(self.path) as receiver:
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
            with self.assertRaises(BlockingIOError), registry._receiver(self.path):
                self.fail('a second worker took over')
            offer_group_event(APP, EVENT)
            self.assertEqual(receiver.recv(128), f'+{APP}:{GROUP}'.encode())
        self.assertFalse(self.path.exists())

    def test_legacy_authenticated_dispatch_never_waits_for_registry_or_sends_chat_data(self):
        with patch.object(QQBot, '_refresh_token'):
            bot = QQBot({'app_id': APP})
        replies = []
        bot._subscribe('GROUP_AT_MESSAGE_CREATE', replies.append)
        with registry._receiver(self.path) as receiver:
            asyncio.run(bot.handle(EVENT))  # before the authenticated READY
            bot._state = ClientState.READY
            asyncio.run(bot.handle({**EVENT, 't': 'C2C_MESSAGE_CREATE'}))
            asyncio.run(bot.handle({**EVENT, 'd': {'group_openid': '123456'}}))
            with self.assertRaises(BlockingIOError):
                receiver.recv(128)
            asyncio.run(bot.handle(EVENT))
            self.assertEqual(receiver.recv(128), f'+{APP}:{GROUP}'.encode())
            replies.clear()
            with patch.object(socket.socket, 'sendto', side_effect=BlockingIOError):
                asyncio.run(bot.handle(EVENT))
        asyncio.run(bot.handle(EVENT))  # worker offline
        self.assertEqual(replies, [EVENT, EVENT])


@unittest.skipUnless(os.getenv('OTTERBOT_TEST_POSTGRES') == '1', 'isolated PostgreSQL required')
class RegistryTests(unittest.TestCase):
    def setUp(self):
        engine = self.engine = make_engine(Settings())
        self.addCleanup(engine.dispose)
        schema = 'registry_' + uuid4().hex
        with engine.begin() as db:
            db.exec_driver_sql(f'CREATE SCHEMA {schema}')

        @self.addCleanup
        def cleanup():
            with engine.begin() as db:
                db.exec_driver_sql(f'DROP SCHEMA {schema} CASCADE')

        @event.listens_for(engine, 'begin')
        def scope(db):
            db.exec_driver_sql(f'SET LOCAL search_path TO {schema}')

        Base.metadata.create_all(engine)
        self.enterContext(patch.dict(os.environ, QQ_APP_ID=APP, QQ_APP_SECRET='synthetic-secret',
                                     OTTERBOT_GROUP_UNION_ISSUER=ISSUER))
        self.enterContext(patch.object(registry, 'make_engine', return_value=engine))
        self.enterContext(patch.object(registry, '_INTERVAL', 0))
        self.calls = []
        self.token_requests = 0
        self.answer = httpx.Response(200, json={'group_openid': GROUP, 'owner_union_openid': 'actual-owner'})
        client = httpx.AsyncClient
        self.enterContext(patch('backend.qq_group_info.httpx.AsyncClient', lambda **kwargs: client(
            transport=httpx.MockTransport(self.qq), **kwargs)))

    def qq(self, req):
        if req.url.path == '/app/getAppAccessToken':
            self.assertEqual(req.method, 'POST')
            self.token_requests += 1
            return httpx.Response(200, json={'access_token': 'synthetic-token'})
        self.assertEqual(req.method, 'GET')
        self.assertEqual(req.headers['authorization'], 'QQBot synthetic-token')
        self.calls.append(req.url.path)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def cli(self, command, data='', status=0):
        with patch('sys.argv', ['registry', command]), patch('sys.stdin', io.StringIO(data)), \
                redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(registry.main(), status)
        for private in (GROUP, SECOND, APP, ISSUER, 'owner', 'synthetic', 'private'):
            self.assertNotIn(private, out.getvalue() + err.getvalue())
        return json.loads(out.getvalue()) if out.getvalue() else None

    def stored(self):
        with self.engine.connect() as db:
            return db.execute(select(OfficialGroup.id, OfficialGroup.union_issuer, OfficialGroup.owner_union_openid,
                                     OfficialGroup.union_group_openid).where(OfficialGroup.app_id == APP)).one_or_none()

    def test_import_prevalidates_all_input_and_never_takes_owner_or_issuer_from_input(self):
        for data in ('', '123456\n', f'{GROUP}\n{SECOND} owner\n', f'{GROUP}\n\n', f'{GROUP}:private'):
            self.cli('import', data, status=2)
        self.cli(GROUP, status=2)
        with patch.dict(os.environ, OTTERBOT_GROUP_UNION_ISSUER=''):
            self.cli('import', GROUP, status=2)
        self.assertEqual(self.token_requests, 0)
        self.assertIsNone(self.stored())

    def test_import_and_transfer_retain_subscription_and_scope_refresh_to_the_bot(self):
        data = self.cli('import', f'{GROUP}\n{GROUP}\n{SECOND}\n', status=1)
        self.assertEqual(data, {'verified': 1, 'revoked': 0, 'unavailable': 1})
        self.assertEqual(self.calls, [f'/v2/groups/{g}/info' for g in (GROUP, SECOND)])
        self.assertEqual(self.token_requests, 1)
        key, issuer, owner, _ = self.stored()
        self.assertEqual((issuer, owner), (ISSUER, 'actual-owner'))
        with self.engine.begin() as db:
            db.execute(insert(World).values(id=1, name='测试', world_id=22, area_id=1, group_id=1, alter_names='[]'))
            db.execute(insert(HuntSubscription).values(official_group_id=key, world_id=1, rank='S', enabled=True))
            db.execute(update(OfficialGroup).values(union_group_openid='old-scoped-group'))
            db.execute(insert(OfficialGroup).values(app_id='other-bot', group_openid=GROUP,
                       owner_union_openid='unrelated', union_issuer=ISSUER))
        self.cli('import', GROUP)
        self.answer = httpx.Response(200, json={'group_openid': GROUP, 'owner_union_openid': 'new-owner'})
        self.cli('refresh')
        self.assertEqual(self.stored(), (key, ISSUER, 'new-owner', 'old-scoped-group'))
        self.assertEqual(len(self.calls), 4)
        self.answer = httpx.Response(403, json={'code': 11253, 'message': 'private'})
        self.assertEqual(self.cli('refresh', status=1)['revoked'], 1)
        self.assertEqual(self.stored(), (key, ISSUER, None, 'old-scoped-group'))
        with self.engine.connect() as db:
            self.assertEqual(db.scalar(select(OfficialGroup.owner_union_openid).where(
                OfficialGroup.app_id == 'other-bot')), 'unrelated')
            self.assertEqual(db.execute(select(HuntSubscription.official_group_id, HuntSubscription.enabled)).one(),
                             (key, True))
            self.assertIsNone(db.scalar(select(QQIdentity.user_id)))
        self.answer = httpx.Response(200, json={'group_openid': GROUP, 'owner_union_openid': 'confirmed'})
        with patch.dict(os.environ, OTTERBOT_GROUP_UNION_ISSUER='new-scope'):
            self.cli('refresh')
        self.assertEqual(self.stored(), (key, 'new-scope', 'confirmed', None))

    def test_transient_errors_do_not_replace_owner_but_confirmed_loss_revokes(self):
        self.cli('import', GROUP)
        original = self.stored()
        for bad in (httpx.ReadTimeout('private'), httpx.Response(429), httpx.Response(500),
                    httpx.Response(200, json={'group_openid': SECOND, 'owner_union_openid': 'wrong'})):
            self.answer = bad
            self.assertEqual(self.cli('refresh', status=1)['unavailable'], 1)
            self.assertEqual(self.stored(), original)
        for bad in (httpx.Response(404), httpx.Response(200, json={'code': 11253}),
                    httpx.Response(200, json={'group_openid': GROUP, 'owner_openid': 'local-owner'}),
                    httpx.Response(200, json={'group_openid': GROUP, 'owner_union_openid': 'bad\x00data'})):
            self.answer = bad
            self.assertEqual(self.cli('refresh', status=1)['revoked'], 1)
            self.assertIsNone(self.stored().owner_union_openid)
            self.answer = httpx.Response(200, json={'group_openid': GROUP, 'owner_union_openid': 'actual-owner'})
            self.cli('refresh')
            self.assertEqual(self.stored(), original)

    def test_local_events_deduplicate_revoke_without_lookup_and_recheck_after_rejoin(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'events.sock'
        self.enterContext(patch.dict(os.environ, OTTERBOT_GROUP_SOCKET=str(path)))

        async def exercise():
            results = asyncio.Queue()

            class Observed(registry.Registry):
                async def check(self, group, *, removed=False):
                    status = await super().check(group, removed=removed)
                    results.put_nowait((group, status))
                    return status

            worker = Observed(self.engine, APP, 'synthetic-secret', ISSUER)
            async with worker.clients, asyncio.timeout(5):
                task = asyncio.create_task(registry.listen(worker, path))
                try:
                    await asyncio.sleep(0)
                    offer_group_event('other-bot', {**EVENT, 'd': {'group_openid': SECOND}})
                    for _ in range(3):
                        offer_group_event(APP, EVENT)
                    self.assertEqual(await results.get(), (GROUP, 'verified'))
                    self.assertEqual(self.stored().owner_union_openid, 'actual-owner')
                    offer_group_event(APP, EVENT)
                    offer_group_event(APP, {**EVENT, 't': 'GROUP_DEL_ROBOT'})
                    self.assertEqual(await results.get(), (GROUP, 'revoked'))
                    self.assertIsNone(self.stored().owner_union_openid)
                    self.assertEqual(self.calls, [f'/v2/groups/{GROUP}/info'])
                    self.answer = httpx.Response(200, json={'group_openid': GROUP, 'owner_union_openid': 'new-owner'})
                    offer_group_event(APP, {**EVENT, 't': 'GROUP_ADD_ROBOT'})
                    self.assertEqual(await results.get(), (GROUP, 'verified'))
                    self.assertEqual(self.stored().owner_union_openid, 'new-owner')
                finally:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task

        asyncio.run(exercise())
        self.assertEqual(self.token_requests, 1)
        self.assertFalse(path.exists())
