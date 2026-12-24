import asyncio
import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

import httpx

from backend.qq_group_info import GroupUnavailable, WebGroupClient, main


class WebTokenTests(unittest.IsolatedAsyncioTestCase):
    group = 'a' * 32

    async def asyncSetUp(self):
        self.posts = self.gets = 0
        self.lifetime = '100'
        self.status = 200
        self.http = await self.enterAsyncContext(httpx.AsyncClient(
            base_url='https://api.bot.qq.com', transport=httpx.MockTransport(self.respond)))
        self.client = WebGroupClient(self.http, 'app', 'secret')
        self.enterContext(patch('backend.qq_group_info._pace', new=asyncio_sleep_zero))
        self.clock = self.enterContext(patch('backend.qq_group_info.monotonic', return_value=0))

    async def respond(self, request):
        if request.method == 'POST':
            self.posts += 1
            self.assertNotIn('authorization', request.headers)
            await asyncio.sleep(0)
            return httpx.Response(200, json={'access_token': str(self.posts), 'expires_in': self.lifetime})
        self.gets += 1
        if self.status == 401 and request.headers['authorization'] == 'QQBot 1':
            await asyncio.sleep(0)
            return httpx.Response(401)
        return httpx.Response(200 if self.status == 401 else self.status,
                              json={'group_openid': self.group, 'owner_union_openid': str(self.gets)})

    async def test_concurrent_refresh_expiry_and_delayed_401(self):
        async def burst():
            return await asyncio.gather(*(self.client.info(self.group) for _ in range(8)))

        results = await burst()
        self.assertEqual({r.union_owner for r in results}, {str(i) for i in range(1, 9)})
        self.assertEqual((self.posts, self.gets), (1, 8))
        self.status = 401
        await burst()
        self.assertEqual((self.posts, self.gets), (2, 24))
        self.clock.return_value = 89
        await self.client.info(self.group)
        self.assertEqual(self.posts, 2)
        self.clock.return_value = 90
        await burst()
        self.assertEqual((self.posts, self.gets), (3, 33))

    async def test_failed_refresh_is_shared_and_recoverable(self):
        self.lifetime = 'invalid'
        replies = await asyncio.gather(*(self.client.info(self.group) for _ in range(8)), return_exceptions=True)
        self.assertTrue(all(isinstance(reply, GroupUnavailable) for reply in replies))
        self.assertEqual((self.posts, self.gets), (1, 0))
        self.lifetime = '100'
        self.assertEqual((await self.client.info(self.group)).union_owner, '1')
        self.assertEqual((self.posts, self.gets), (2, 1))

    async def test_invalid_expiry_and_non_auth_errors(self):
        for value in (None, 0, -1, 'nan', True, 1.5):
            self.lifetime = value
            with self.assertRaises(GroupUnavailable):
                await self.client.info(self.group)
        self.assertEqual(self.gets, 0)
        self.lifetime = 60
        for status in (403, 429, 500):
            self.status = status
            with self.assertRaises(GroupUnavailable):
                await self.client.info(self.group)
        self.assertEqual((self.posts, self.gets), (7, 3))

    async def test_repeated_401_retries_once_then_discards_token(self):
        def reject(request):
            if request.method == 'GET':
                return httpx.Response(401)
            return self.respond(request)

        async with httpx.AsyncClient(base_url='https://api.bot.qq.com', transport=httpx.MockTransport(reject)) as http:
            client = WebGroupClient(http, 'app', 'secret')
            with self.assertRaises(GroupUnavailable):
                await client.info(self.group)
            self.assertEqual(self.posts, 2)
            with self.assertRaises(GroupUnavailable):
                await client.info(self.group)
            self.assertEqual(self.posts, 4)


async def asyncio_sleep_zero():
    await asyncio.sleep(0)


class GroupProbeTests(unittest.TestCase):
    def test_single_read_and_redacted_result(self):
        group = 'A' * 32
        self.enterContext(patch.dict(os.environ, QQ_APP_ID='synthetic-app', QQ_APP_SECRET='synthetic-secret',
                                     QQ_TEST_GROUP_OPENID=group))
        owner = {'group_openid': group, 'owner_openid': 'private', 'group_name': 'not for output'}
        for status, data, code, direct, union in (
            (200, owner | {'owner_union_openid': 'protected'}, None, True, True),
            (403, {'code': 11253, 'message': 'private error'}, 11253, False, False),
            (200, {'code': 11253}, 11253, False, False),
            (200, owner, None, True, False),
            (200, {'group_openid': 'B' * 32, 'owner_union_openid': 'protected'}, None, False, False),
        ):
            calls = []

            def respond(request):
                calls.append((request.method, request.url.path))
                if request.method == 'POST':
                    return httpx.Response(200, json={'access_token': 'synthetic-token'})
                return httpx.Response(status, json=data)

            out, err = io.StringIO(), io.StringIO()
            client = httpx.AsyncClient(transport=httpx.MockTransport(respond), base_url='https://api.bot.qq.com')
            with patch('backend.qq_group_info.httpx.AsyncClient', return_value=client), redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(main(), 0 if union else 1)
            self.assertEqual(calls, [('POST', '/app/getAppAccessToken'), ('GET', f'/v2/groups/{group}/info')])
            self.assertEqual(err.getvalue(), '')
            self.assertEqual(json.loads(out.getvalue()), {'http': status, 'code': code,
                             'owner_openid_present': direct, 'owner_union_openid_present': union})

    def test_missing_context_does_not_fetch_a_token(self):
        with patch.dict(os.environ, QQ_TEST_GROUP_OPENID=''), patch('backend.qq_group_info.httpx.AsyncClient') as client:
            with redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(), 1)
            client.assert_not_called()
            self.assertIsNone(json.loads(out.getvalue())['http'])
