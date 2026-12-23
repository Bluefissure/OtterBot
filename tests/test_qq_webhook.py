import asyncio
import json
import os
import socket
import tempfile
import unittest
from contextlib import asynccontextmanager
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from backend.qq_webhook import Incoming, QQReplies, create_webhook


APP = "12345"
SECRET = "test-key-qq"
KEY = Ed25519PrivateKey.from_private_bytes(b"test-key-qqtest-key-qqtest-key-q")
NOW = 1_800_000_000
GROUP_DATA = {
    "id": "group-msg",
    "group_openid": "group",
    "author": {"id": "other", "member_openid": "member"},
    "content": "  查询  ",
}
GROUP = {"op": 0, "t": "GROUP_AT_MESSAGE_CREATE", "id": "outer-event", "d": GROUP_DATA}
DIRECT = {
    "op": 0,
    "t": "C2C_MESSAGE_CREATE",
    "d": {"id": "direct-msg", "author": {"user_openid": "user"}, "content": "hello"},
}
GROUP_MESSAGE = Incoming(APP, "group", "member", "group-msg", "  查询  ")
DIRECT_MESSAGE = Incoming(APP, None, "user", "direct-msg", "hello")


def signed(body: bytes, timestamp: str = str(NOW)) -> dict[str, str]:
    return {
        "X-Bot-Appid": APP,
        "X-Signature-Timestamp": timestamp,
        "X-Signature-Ed25519": KEY.sign(timestamp.encode() + body).hex(),
    }


class WebhookTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("backend.qq_webhook.time", return_value=NOW))
        self.enterContext(patch.dict(os.environ, OTTERBOT_GROUP_SOCKET=""))
        self.handler = AsyncMock()
        app = create_webhook(APP, SECRET, self.handler)
        self.client = self.enterContext(TestClient(app))

    def post(self, event, timestamp=str(NOW)):
        body = json.dumps(event, ensure_ascii=False, indent=2).encode()
        return self.client.post("/qq", content=body, headers=signed(body, timestamp))

    def test_callback_challenge(self):
        data = {"event_ts": "1725442341", "plain_token": "test-challenge"}
        event = {"op": 13, "d": data}
        for response in (
            self.client.post("/qq", json=event, headers={"X-Bot-Appid": APP}),
            self.post(event, data["event_ts"]),
        ):
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["plain_token"], data["plain_token"])
            signature = bytes.fromhex(response.json()["signature"])
            KEY.public_key().verify(signature, b"1725442341test-challenge")
        self.handler.assert_not_awaited()

    def test_challenge_cannot_sign_dispatches(self):
        for timestamp, token in ((str(NOW), json.dumps(GROUP)), (str(NOW) + '{"op":0}', "abc")):
            event = {"op": 13, "d": {"event_ts": timestamp, "plain_token": token}}
            self.assertEqual(self.client.post("/qq", json=event).status_code, 400)
        self.handler.assert_not_awaited()

    def test_raw_signed_messages_preserve_openids_content_and_passive_id(self):
        for event, expected in ((GROUP, GROUP_MESSAGE), (DIRECT, DIRECT_MESSAGE)):
            response = self.post(event)
            self.assertEqual(response.json(), {"op": 12, "d": 0})
            self.handler.assert_awaited_once_with(expected)
            self.handler.reset_mock()

    def test_only_verified_group_dispatches_reach_private_registry(self):
        group = "A" * 32
        event = {**GROUP, "d": {**GROUP_DATA, "group_openid": group, "owner_union_openid": "untrusted"}}
        path = self.enterContext(tempfile.TemporaryDirectory()) + "/events.sock"
        receiver = self.enterContext(socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM))
        receiver.bind(path)
        receiver.setblocking(False)
        os.environ["OTTERBOT_GROUP_SOCKET"] = path
        body = json.dumps(event).encode()
        for headers in ({}, signed(body, str(NOW - 301)), {**signed(body), "X-Bot-Appid": "other"}):
            self.assertEqual(self.client.post("/qq", content=body, headers=headers).status_code, 401)
        direct = {"author": {"user_openid": "private"}, "id": "dm", "content": "hello", "group_openid": group}
        self.assertEqual(self.post({**DIRECT, "d": direct}).status_code, 200)
        self.assertEqual(self.post({**event, "d": {"group_openid": group}}).status_code, 400)
        with self.assertRaises(BlockingIOError):
            receiver.recv(128)
        self.handler.reset_mock()
        for kind, action in (("GROUP_AT_MESSAGE_CREATE", "+"), ("GROUP_ADD_ROBOT", "+"), ("GROUP_DEL_ROBOT", "-")):
            self.assertEqual(self.post({**event, "t": kind}).json(), {"op": 12, "d": 0})
            self.assertEqual(receiver.recv(128), f"{action}{APP}:{group}".encode())
        self.handler.assert_awaited_once_with(replace(GROUP_MESSAGE, group_id=group))

    def test_wrong_app_missing_bad_or_tampered_signature(self):
        body = json.dumps(GROUP).encode()
        headers = signed(body)
        for invalid in (
            {},
            {**headers, "X-Bot-Appid": "another"},
            {**headers, "X-Signature-Ed25519": "zz" * 64},
            {**headers, "X-Signature-Timestamp": str(NOW + 1)},
            signed(body + b" "),
            signed(body, "not-a-time"),
        ):
            response = self.client.post("/qq", content=body, headers=invalid)
            self.assertEqual(response.status_code, 401)
        self.handler.assert_not_awaited()

    def test_signed_timestamp_window_in_both_directions(self):
        for delta in (-301, 301):
            self.assertEqual(self.post(DIRECT, str(NOW + delta)).status_code, 401)
        self.handler.assert_not_awaited()
        for delta in (-300, 300):
            self.assertEqual(self.post(DIRECT, str(NOW + delta)).status_code, 200)
        self.assertEqual(self.handler.await_count, 2)

    def test_ignore_unrelated_and_media_only_events(self):
        for event in ({"op": 0, "t": "READY"}, {**GROUP, "d": {**GROUP_DATA, "content": ""}}):
            self.assertEqual(self.post(event).json(), {"op": 12, "d": 0})
        self.handler.assert_not_awaited()

    def test_malformed_messages_cannot_fall_back_to_another_identity(self):
        for field in ("group_openid", "author", "id", "content"):
            event = {**GROUP, "d": {**GROUP_DATA, field: None}}
            self.assertEqual(self.post(event).status_code, 400)
        self.assertEqual(self.post({**DIRECT, "d": GROUP_DATA}).status_code, 400)
        self.assertEqual(self.client.post("/qq", content=b"{").status_code, 400)
        self.assertEqual(self.client.post("/qq", content=b"x" * (1024 * 1024 + 1)).status_code, 413)
        self.handler.assert_not_awaited()

    def test_lifespan_and_failed_enqueue_prevents_ack(self):
        events = []

        @asynccontextmanager
        async def lifespan(app):
            events.append("startup")
            yield
            events.append("shutdown")

        async def fail(message):
            events.append(message)
            raise RuntimeError("enqueue failed")

        app = create_webhook(APP, SECRET, fail, lifespan=lifespan)
        with TestClient(app, raise_server_exceptions=False) as client:
            body = json.dumps(DIRECT).encode()
            response = client.post("/qq", content=body, headers=signed(body))
            self.assertEqual(response.status_code, 500)
        self.assertEqual(events, ["startup", DIRECT_MESSAGE, "shutdown"])


class ReplyTests(unittest.IsolatedAsyncioTestCase):
    def replies(self, handler):
        replies = QQReplies(APP, SECRET, transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(replies.aclose)
        return replies

    async def test_concurrent_passive_replies_share_token_and_refresh_before_expiry(self):
        tokens = []
        messages = []

        async def handle(request):
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.url.host, "api.bot.qq.com")
            body = json.loads(request.content)
            if request.url.path == "/app/getAppAccessToken":
                self.assertEqual(body, {"appId": APP, "clientSecret": SECRET})
                self.assertNotIn("Authorization", request.headers)
                await asyncio.sleep(0)
                tokens.append(f"token-{len(tokens)}")
                return httpx.Response(200, json={"access_token": tokens[-1], "expires_in": "7200"})
            messages.append((request.url.path, request.headers["Authorization"], body))
            return httpx.Response(200, json={"id": "receipt"})

        replies = self.replies(handle)
        with patch("backend.qq_webhook.monotonic", return_value=0) as clock:
            await asyncio.gather(replies.send(GROUP_MESSAGE, "答" * 2000), replies.send(DIRECT_MESSAGE, "ok"))
            self.assertEqual(tokens, ["token-0"])
            self.assertCountEqual(messages, [
                ("/v2/groups/group/messages", "QQBot token-0",
                 {"msg_type": 0, "msg_id": "group-msg", "msg_seq": 1, "content": "答" * 1500}),
                ("/v2/users/user/messages", "QQBot token-0",
                 {"msg_type": 0, "msg_id": "direct-msg", "msg_seq": 1, "content": "ok"}),
            ])
            clock.return_value = 7150
            await replies.send(replace(DIRECT_MESSAGE, message_id="next"), "ok")
            self.assertEqual(messages[-1][1], "QQBot token-1")

    async def test_no_retry_after_unknown_outcome_or_error(self):
        attempts = []

        def handle(request):
            if request.url.path == "/app/getAppAccessToken":
                return httpx.Response(200, json={"access_token": "token", "expires_in": 7200})
            attempts.append(json.loads(request.content)["msg_id"])
            if attempts[-1] == "timeout":
                raise httpx.ReadTimeout("unknown outcome")
            if attempts[-1] == "missing-id":
                return httpx.Response(200, json={"code": 500})
            return httpx.Response(503)

        replies = self.replies(handle)
        for message_id, error in (("timeout", httpx.ReadTimeout), ("missing-id", ValueError), ("503", httpx.HTTPStatusError)):
            with self.assertRaises(error):
                await replies.send(replace(GROUP_MESSAGE, message_id=message_id), "reply")
        self.assertEqual(attempts, ["timeout", "missing-id", "503"])

    async def test_token_failure_does_not_post_or_poison_cache(self):
        paths = []

        def handle(request):
            paths.append(request.url.path)
            if len(paths) == 1:
                return httpx.Response(200, json={"code": 400})
            if len(paths) == 2:
                return httpx.Response(200, json={"access_token": "token", "expires_in": 7200})
            return httpx.Response(200, json={"id": "receipt"})

        replies = self.replies(handle)
        with self.assertRaises(ValueError):
            await replies.send(GROUP_MESSAGE, "reply")
        await replies.send(DIRECT_MESSAGE, "reply")
        self.assertEqual(paths, ["/app/getAppAccessToken", "/app/getAppAccessToken", "/v2/users/user/messages"])

    async def test_never_sends_cross_app_or_active_message(self):
        replies = self.replies(lambda request: self.fail("unexpected HTTP request"))
        for incoming in (
            replace(GROUP_MESSAGE, app_id="other"),
            replace(GROUP_MESSAGE, message_id=""),
            replace(GROUP_MESSAGE, group_id=""),
            replace(DIRECT_MESSAGE, user_id=""),
        ):
            with self.assertRaises(ValueError):
                await replies.send(incoming, "text")
        with self.assertRaises(ValueError):
            await replies.send(GROUP_MESSAGE, " ")
