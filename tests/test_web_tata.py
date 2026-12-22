import io
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, insert
from sqlalchemy.pool import StaticPool

from backend.adoption import BotAdoption, main
from backend.config import Settings
from backend.database import Base, make_engine
from backend.identity import User
from backend.web_account import SESSION
from backend.web_session import WebSession
from backend.web_tata import router


POSTGRES = os.getenv("OTTERBOT_TEST_POSTGRES") == "1"
MINE = "/api/tata/adoptions"
ORIGIN = "https://testserver"


class DirectoryTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(router, prefix="/api")
        if POSTGRES:
            self.engine = make_engine(Settings())
            self.addCleanup(self.engine.dispose)
            schema = f"adoption_{uuid4().hex}"
            with self.engine.begin() as db:
                db.exec_driver_sql(f"CREATE SCHEMA {schema}")

            @self.addCleanup
            def drop():
                with self.engine.begin() as db:
                    db.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")

            @event.listens_for(self.engine, "begin")
            def scope(db):
                db.exec_driver_sql(f"SET LOCAL search_path TO {schema}")
        else:
            self.engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
            self.addCleanup(self.engine.dispose)
        app.state.engine = self.engine
        for model in (User, WebSession, BotAdoption):
            Base.metadata.tables[model.__tablename__].create(self.engine)
        self.client = self.enterContext(TestClient(app, base_url=ORIGIN))
        self.file = Path(self.enterContext(TemporaryDirectory())) / "directory.json"
        self.enterContext(patch.dict(os.environ, OTTERBOT_PUBLIC_BOTS_FILE=str(self.file), OTTERBOT_WEB_ORIGIN=ORIGIN))
        self.bot = {
            "name": "公开獭獭", "user_id": "10003",
            "auto_accept_friend": False, "auto_accept_invite": True,
        }

    def test_empty_directory_without_file(self):
        del os.environ["OTTERBOT_PUBLIC_BOTS_FILE"]
        result = self.client.get("/api/tata")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json(), [])

    def login(self):
        owner = uuid4()
        token = uuid4().hex
        with self.engine.begin() as db:
            db.execute(insert(User).values(id=owner))
            db.execute(insert(WebSession).values(
                user_id=owner, token_hash=sha256(token.encode()).hexdigest(),
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            ))
        self.client.cookies.set(SESSION, token)
        self.client.headers["origin"] = ORIGIN
        return token

    def review(self, command, request_id, expected=0):
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main([command, request_id], engine=self.engine), expected)

    def test_owner_and_origin_required_on_all_mutations(self):
        data = self.bot | {"public": True}
        prefs = {k: v for k, v in data.items() if k != "user_id"}
        path = f"{MINE}/{uuid4()}"
        self.assertEqual(self.client.get(MINE).status_code, 401)
        self.client.headers["origin"] = ORIGIN
        for method, url, payload in (("POST", MINE, data), ("PUT", path, prefs), ("DELETE", path, None)):
            self.assertEqual(self.client.request(method, url, json=payload).status_code, 401)
        self.login()
        for method, url, payload in (("POST", MINE, data), ("PUT", path, prefs), ("DELETE", path, None)):
            self.assertEqual(self.client.request(
                method, url, headers={"origin": "https://other.invalid"}, json=payload,
            ).status_code, 403)
        for extra in ({"owner_id": str(uuid4())}, {"verified": True}, {"public": 1}, {"user_id": "1000"},
                      {"user_id": "2854203480"}, {"name": "  "}, {"name": "a\x00b"},
                      {"access_token": "not-for-display"}, {"api_post_url": "https://not-for-display.invalid"}):
            with self.subTest(field=next(iter(extra))):
                result = self.client.post(MINE, json=data | extra)
                self.assertEqual(result.status_code, 422)
                self.assertNotIn("not-for-display", result.text)
        self.assertEqual(self.client.get(MINE).json(), [])

    def test_review_visibility_edits_revocation_and_withdrawal(self):
        del os.environ["OTTERBOT_PUBLIC_BOTS_FILE"]
        self.login()
        result = self.client.post(MINE, json=self.bot | {"public": False})
        self.assertEqual(result.status_code, 201)
        self.assertEqual(result.headers["cache-control"], "private, no-store")
        first = result.json()
        self.assertEqual(first, self.bot | {"public": False, "verified": False, "id": first["id"]})
        path = f"{MINE}/{first['id']}"
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["list"], engine=self.engine), 0)
        self.assertEqual(json.loads(output.getvalue())[0]["id"], first["id"])
        self.review("verify", first["id"])
        self.assertEqual(self.client.get("/api/tata").json(), [])
        prefs = {k: v for k, v in self.bot.items() if k != "user_id"} | {"public": True}
        self.assertTrue(self.client.put(path, json=prefs).json()["verified"])
        self.assertEqual(self.client.get("/api/tata").json(), [self.bot])
        self.assertEqual(self.client.put(path, json=prefs | {"user_id": "55555"}).status_code, 422)
        self.assertEqual(self.client.put(path, json=prefs | {"verified": True}).status_code, 422)
        self.client.put(path, json=prefs | {"public": False})
        self.assertEqual(self.client.get("/api/tata").json(), [])
        changed = self.client.put(path, json=prefs | {"name": "更新昵称"}).json()
        self.assertFalse(changed["verified"])
        self.assertEqual(self.client.get("/api/tata").json(), [])
        self.assertEqual(self.client.delete(path).status_code, 404)
        self.review("verify", first["id"], 1)
        self.review("verify", changed["id"])
        self.assertEqual(self.client.get("/api/tata").json(), [self.bot | {"name": "更新昵称"}])
        self.review("revoke", changed["id"])
        self.assertEqual(self.client.get("/api/tata").json(), [])
        current, = self.client.get(MINE).json()
        self.review("verify", current["id"])
        self.assertEqual(self.client.delete(f"{MINE}/{current['id']}").status_code, 204)
        self.assertEqual(self.client.get(MINE).json(), [])
        self.assertEqual(self.client.get("/api/tata").json(), [])

    def test_pending_claim_cannot_reserve_take_over_or_disclose_another_account(self):
        del os.environ["OTTERBOT_PUBLIC_BOTS_FILE"]
        self.login()
        claim = self.client.post(MINE, json=self.bot | {"public": True, "name": "他人申请"}).json()
        self.assertEqual(self.client.get("/api/tata").json(), [])
        owner = self.login()
        self.assertEqual(self.client.get(MINE).json(), [])
        data = self.bot | {"public": True}
        bot = self.client.post(MINE, json=data).json()
        self.review("verify", bot["id"])
        self.review("verify", claim["id"], 1)
        self.login()
        path = f"{MINE}/{bot['id']}"
        self.assertEqual(self.client.get(MINE).json(), [])
        prefs = {k: v for k, v in data.items() if k != "user_id"}
        self.assertEqual(self.client.put(path, json=prefs | {"name": "被篡改"}).status_code, 404)
        self.assertEqual(self.client.delete(path).status_code, 404)
        self.assertEqual(self.client.get("/api/tata").json(), [self.bot])
        self.client.cookies.set(SESSION, owner)
        self.assertEqual(self.client.post(MINE, json=data).status_code, 409)
        self.assertEqual(self.client.post(MINE, json=data | {"user_id": "10004"}).status_code, 201)
        self.assertEqual(self.client.post(MINE, json=data | {"user_id": "10005"}).status_code, 409)
        self.assertEqual(self.client.delete(path).status_code, 204)
        self.assertEqual(self.client.get("/api/tata").json(), [])

    @unittest.skipUnless(POSTGRES, "requires PostgreSQL row locking")
    def test_parallel_applications_cannot_exceed_two_per_owner(self):
        self.login()
        data = self.bot | {"public": False}
        self.assertEqual(self.client.post(MINE, json=data).status_code, 201)
        ready = Barrier(2, timeout=5)

        def apply(number):
            ready.wait()
            return self.client.post(MINE, json=data | {"user_id": number}).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(apply, ("10004", "10005")), [201, 409])
        self.assertEqual(len(self.client.get(MINE).json()), 2)

    def test_existing_directory_is_not_overwritten_by_an_application(self):
        self.file.write_text(json.dumps([self.bot | {"public": True}]), encoding="utf-8")
        self.login()
        duplicate = self.client.post(MINE, json=self.bot | {"name": "其他昵称", "public": False}).json()
        self.review("verify", duplicate["id"], 1)
        other = self.bot | {"user_id": "10004"}
        request = self.client.post(MINE, json=other | {"public": True}).json()
        self.review("verify", request["id"])
        self.assertEqual(self.client.get("/api/tata").json(), [self.bot, other])
        prefs = {k: v for k, v in other.items() if k != "user_id"}
        result = self.client.put(f"{MINE}/{request['id']}", json=prefs | {"auto_accept_friend": True, "public": True})
        self.assertFalse(result.json()["verified"])
        self.assertEqual(self.client.get("/api/tata").json(), [self.bot])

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
