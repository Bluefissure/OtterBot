import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

import httpx

from backend.qq_group_info import main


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
