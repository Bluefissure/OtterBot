import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import requests
from PIL import Image

import push_group
from QQBot import QQBot


def _response(status, body):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode("utf-8")
    return response


class PushGroupTests(unittest.TestCase):
    def test_environment_only_without_file_fallback(self):
        env = dict(QQ_APP_ID="synthetic", QQ_APP_SECRET="test", QBOT_RELAY_URL="https://example.invalid",
                   QBOT_RELAY_TOKEN="synthetic")
        with patch.dict(os.environ, env, clear=True), patch.object(push_group, "_read_config") as read, \
                patch.object(push_group, "dotenv_values") as dotenv, patch.object(push_group, "QQBot") as bot:
            push = push_group.GroupPush(environment=True)
            self.assertEqual(push.app_id, "synthetic")
            bot.return_value.send_group_message.return_value = _response(200, {"id": "accepted"})
            self.assertEqual(push.send("a" * 32, markdown="map"), "accepted")
            bot.assert_called_once_with({"app_id": "synthetic", "app_secret": "test"})
            for key in env:
                with patch.dict(os.environ, {key: ""}), self.assertRaises(push_group.PushError):
                    push_group.GroupPush(environment=True)
            del os.environ["QBOT_RELAY_TOKEN"]
            with self.assertRaises(push_group.PushError):
                push.image_markdown(io.BytesIO())
            read.assert_not_called()
            dotenv.assert_not_called()

    def test_explicit_cli_image_link_still_uses_redirect(self):
        image = self.root / "sample.png"
        Image.new("RGB", (2, 1)).save(image)
        filename = "a" * 64 + ".png"
        with patch.dict(os.environ, QBOT_RELAY_TOKEN="synthetic"), patch("requests.Session") as session, \
                patch.object(QQBot, "_refresh_token"), patch.object(QQBot, "send_group_message") as send:
            relay = session.return_value.__enter__.return_value
            relay.get.return_value = _response(307, {})
            relay.post.return_value = _response(200, {"file": filename})
            send.return_value = _response(200, {"id": "accepted"})
            result, _, _ = self.run_push("--group", "test", "--image", str(image), "--link", "https://example.invalid/")
            self.assertEqual(result, 0)
            destination = "https://relay.invalid/redirect?url=https%3A%2F%2Fexample.invalid%2F"
            self.assertEqual(relay.get.call_args.args[0], destination)
            self.assertEqual(send.call_args.kwargs["markdown"]["markdown"]["content"],
                             f"[![图片 #2px #1px](https://relay.invalid/image?file={filename})]({destination})")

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
            send.return_value = _response(429, {})
            send.return_value.headers["Retry-After"] = "27"
            with self.assertRaises(push_group.PushError) as limited:
                push.send(push.group_id("test"), text="test")
            self.assertEqual((limited.exception.status, limited.exception.retry_after), (429, 27))
            send.side_effect = requests.Timeout()
            with self.assertRaises(TimeoutError):
                push.send(push.group_id("test"), text="test")

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        (root / "config.yaml").write_text("app_id: 123\napp_secret: test-secret\n", encoding="utf-8")
        (root / "push_targets.yaml").write_text(
            'relay_url: https://relay.invalid\ngroups:\n  test: "0123456789ABCDEF0123456789ABCDEF"\n', encoding="utf-8"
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
