import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.web_tata import router


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(router, prefix="/api")
        self.client = self.enterContext(TestClient(app))
        self.file = Path(self.enterContext(TemporaryDirectory())) / "directory.json"
        self.enterContext(patch.dict(os.environ, OTTERBOT_PUBLIC_BOTS_FILE=str(self.file)))
        self.bot = {
            "name": "公开獭獭", "user_id": "10003",
            "auto_accept_friend": False, "auto_accept_invite": True,
        }

    def test_no_source_does_not_require_database_or_list_mcp_clients(self):
        del os.environ["OTTERBOT_PUBLIC_BOTS_FILE"]
        result = self.client.get("/api/tata")
        self.assertEqual(result.status_code, 200)
        self.assertIsNone(result.json())

    def test_explicit_public_only_and_output_allowlist(self):
        entries = [
            {**self.bot, "public": True, "private_field": "not for publication"},
            {**self.bot, "user_id": "10004", "public": False},
            {**self.bot, "user_id": "10005", "public": "true"},
            {**self.bot, "user_id": "10006", "public": 1},
            {**self.bot, "user_id": "10007"},
        ]
        self.file.write_text(json.dumps(entries), encoding="utf-8")
        result = self.client.get("/api/tata")
        self.assertEqual(result.headers["cache-control"], "no-store")
        self.assertEqual(result.json(), [self.bot])
        entries[0]["public"] = False
        self.file.write_text(json.dumps(entries), encoding="utf-8")
        self.assertEqual(self.client.get("/api/tata").json(), [])

    def test_invalid_public_source_fails_closed_without_leaking_contents(self):
        self.assertEqual(self.client.get("/api/tata").status_code, 503)
        public = {**self.bot, "public": True}
        for data in ("{", "{}", json.dumps([public, public]),
                     json.dumps([{**public, "user_id": "not-an-account"}]),
                     json.dumps([{**public, "auto_accept_friend": "yes"}])):
            with self.subTest(data=data):
                self.file.write_text(data, encoding="utf-8")
                result = self.client.get("/api/tata")
                self.assertEqual(result.status_code, 503)
                self.assertEqual(result.json(), {"detail": "Community directory unavailable"})
