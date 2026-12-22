import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import requests

import push_group
from QQBot import QQBot


def _response(status, body):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode("utf-8")
    return response


class PushGroupTests(unittest.TestCase):
    def test_uncertain_send_is_not_a_safe_retry(self):
        push = push_group.GroupPush(self.root)
        self.assertEqual(push.app_id, "123")
        with patch.object(QQBot, "_refresh_token"), patch.object(QQBot, "send_group_message") as send:
            for status in (200, 408, 500):
                send.return_value = _response(status, {})
                with self.subTest(status=status), self.assertRaises(TimeoutError):
                    push.send(push.group_id("test"), text="test")
            send.return_value = _response(403, {"code": 123})
            with self.assertRaises(push_group.PushError) as rejected:
                push.send(push.group_id("test"), text="test")
            self.assertNotIsInstance(rejected.exception, TimeoutError)
            send.side_effect = requests.Timeout()
            with self.assertRaises(TimeoutError):
                push.send(push.group_id("test"), text="test")

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "config.yaml").write_text("app_id: 123\napp_secret: test-secret\n", encoding="utf-8")
        (root / "push_targets.yaml").write_text(
            'groups:\n  test: "0123456789ABCDEF0123456789ABCDEF"\n', encoding="utf-8"
        )
        self.root = root
        self.token = _response(200, {"access_token": "test-token", "expires_in": 60})

    def run_push(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(push_group, "ROOT", self.root), redirect_stdout(stdout), redirect_stderr(stderr):
            status = push_group.main(list(args))
        return status, stdout.getvalue(), stderr.getvalue()

    def test_unknown_alias_does_not_authenticate_or_send(self):
        with patch("requests.post") as post:
            status, _, stderr = self.run_push("--group", "wrong", "--text", "announcement")
        self.assertEqual(status, 1)
        self.assertIn("group_openid", stderr)
        post.assert_not_called()

    def test_rejection_exits_nonzero_with_qq_code(self):
        rejected = _response(400, {"code": 40034105, "message": "proactive push not permitted"})
        with patch("requests.post", side_effect=[self.token, rejected]):
            status, stdout, stderr = self.run_push("--group", "test", "--text", "announcement")
        self.assertEqual((status, stdout), (1, ""))
        self.assertIn("40034105", stderr)

    def test_timeout_is_not_retried(self):
        with patch("requests.post", side_effect=[self.token, requests.ReadTimeout()]) as post:
            status, _, stderr = self.run_push("--group", "test", "--text", "announcement")
        self.assertEqual(status, 1)
        self.assertIn("未重试", stderr)
        self.assertEqual(post.call_count, 2)

    def test_active_markdown_does_not_reuse_a_passive_reply_id(self):
        active = _response(200, {"id": "active-message"})
        group_id = "0123456789ABCDEF0123456789ABCDEF"
        markdown = {"markdown": {"content": "## Announcement"}}
        with patch("requests.post", side_effect=[self.token, active, active]) as post:
            bot = QQBot({"app_id": "123", "app_secret": "test-secret"})
            bot.reply_group_message({"d": {"group_openid": group_id, "id": "passive"}}, markdown=markdown)
            bot.send_group_message(group_id, markdown=markdown)
        passive_payload, active_payload = [call.kwargs["json"] for call in post.call_args_list[1:]]
        self.assertEqual(passive_payload["msg_id"], "passive")
        self.assertEqual(active_payload, {"msg_type": 2, "markdown": {"content": "## Announcement"}})
