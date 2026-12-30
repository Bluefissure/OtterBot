import asyncio
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from importlib import import_module
from threading import Event
from time import time
from unittest.mock import patch
from uuid import uuid4

import httpx
import psycopg
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, UniqueConstraint, create_engine, delete, insert, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import StaticPool
from starlette.requests import ClientDisconnect, Request

from backend import hunt_push, push_guard, traffic, web_fate, web_hunt
from backend.catalog import HISTORY_WINDOW_SECONDS, HuntHistory, Monster, Territory, World
from backend.config import Settings
from backend.database import Base, make_engine
from backend.email_auth import digest
from backend.fate_store import FateOccurrence
from backend.identity import User
from backend.web_account import SESSION
from backend.web_hunt import router
from backend.web_session import PushSubscription, WebSession

NOW = 1_800_000_000
V2 = {"X-Otter-Stream": "2"}


async def event(output, name):
    message = await output.get()
    prefix = f"event: {name}\ndata: ".encode()
    body = message["body"]
    assert body.startswith(prefix) and body.endswith(b"\n\n") and body.count(b"\n") == 3, body
    return json.loads(body[len(prefix):])


@asynccontextmanager
async def stream(app, world_id=1044, *, clock='hunt', v2=False, blocked=None):
    """Drive actual ASGI disconnects without buffering a never-ending HTTP response."""
    output = asyncio.Queue()
    disconnected = asyncio.Event()

    async def receive():
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        await output.put(message)
        if blocked and message.get("body", b"").startswith(b"event: delta"):
            await blocked.wait()

    headers = [(b"cookie", f"{SESSION}=valid".encode())]
    if v2:
        headers.extend([(b"x-otter-stream", b"2"), (b"x-otter-login", digest("push-login:valid").encode())])
    scope = {
        "type": "http", "method": "GET", "scheme": "https", "path": f"/api/{clock}/events",
        "query_string": f"world_id={world_id}".encode(), "headers": headers,
        "asgi": {"spec_version": "2.4" if v2 else "2.0"},
    }
    async with asyncio.timeout(6):
        task = asyncio.create_task(app(scope, receive, send))
        try:
            start = await output.get()
            assert start["status"] == 200
            headers = dict(start["headers"])
            assert headers[b"cache-control"] == b"private, no-store"
            assert headers[b"content-type"].startswith(b"text/event-stream")
            if v2:
                yield await event(output, "ready"), output
            else:
                assert (await output.get())["body"] == b"event: ready\ndata: 1\n\n"
                yield output
        finally:
            disconnected.set()
            await task


class WebHuntTests(unittest.TestCase):
    def database(self):
        return create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

    def setUp(self):
        engine = self.database()
        self.addCleanup(engine.dispose)
        tables = MetaData()
        for model in (World, Territory, Monster, HuntHistory, User, WebSession):
            table = Base.metadata.tables[model.__tablename__].to_metadata(tables)
            for constraint in table.constraints:
                if isinstance(constraint, UniqueConstraint):
                    constraint.deferrable = None  # SQLite only defers foreign keys.
        tables.create_all(engine)
        self.engine = engine
        self.app = app = FastAPI()
        app.state.engine = engine
        app.include_router(router, prefix="/api")
        self.client = self.enterContext(TestClient(app, base_url="https://test.invalid"))
        self.client.cookies.set(SESSION, "valid")
        self.enterContext(patch("backend.web_hunt.time", return_value=NOW))
        self.enterContext(patch("backend.clock_feed.time", side_effect=lambda: web_hunt.time()))
        with engine.begin() as db:
            self.user_id = user_id = uuid4()
            db.execute(insert(User).values(id=user_id))
            db.execute(insert(WebSession), [
                dict(token_hash=digest(token), user_id=user_id, expires_at=datetime.now(UTC) + timedelta(days=days))
                for token, days in (("valid", 1), ("expired", -1))
            ])
            db.execute(insert(World).values(area_id=1, group_id=1, alter_names="[]"), [
                dict(id=7, name="幻影群岛", world_id=1044),
                dict(id=1044, name="拉诺西亚", world_id=1042),
            ])
            db.execute(insert(Territory).values(id=3, name="叹息海", nickname="", map_id=1))
            db.execute(insert(Monster).values(
                territory_id=3, info="触发条件", rank="90S", spawn_cooldown=60,
                first_spawn_cooldown=10, first_pop_cooldown=20, monster_key=10620,
            ), [
                dict(id=1, name="Think", cn_name="沉思之物", pop_cooldown=120),
                dict(id=2, name="Think2", cn_name="沉思之物2", pop_cooldown=120),
                dict(id=3, name="Other", cn_name="其他", pop_cooldown=60),
            ])

    def history(self, *events):
        with self.engine.begin() as db:
            db.execute(insert(HuntHistory), [
                dict(id=i, world_id=world, monster_id=monster, instance_id=instance,
                     source=source, time=NOW - age)
                for i, (world, monster, instance, source, age) in enumerate(events, 1)
            ])

    def test_both_routes_require_live_session_on_every_request(self):
        self.history((7, 1, 1, "bird", 120))
        for token in (None, "unknown", "expired", "valid", "revoked"):
            self.client.cookies.clear()
            if token == "revoked":
                with self.engine.begin() as db:
                    db.execute(delete(WebSession))
                self.client.cookies.set(SESSION, "valid")
            elif token:
                self.client.cookies.set(SESSION, token)
            for result in (self.client.get("/api/hunt"), self.client.get("/api/hunt?world_id=1044"),
                           self.client.post("/api/hunt", json={"world_id": 1044, "source": "bird"}),
                           self.client.post("/api/hunt", json={"world_ids": [1042, 1044]})):
                with self.subTest(token=token, method=result.request.method):
                    self.assertEqual(result.headers["cache-control"], "private, no-store")
                    if token == "valid":
                        self.assertEqual(result.status_code, 200)
                        self.assertEqual(result.json()["targets"][0]["name"], "沉思之物")
                    else:
                        self.assertEqual(result.status_code, 401)
                        self.assertEqual(result.json(), {"detail": "请先登录"})

    def test_notification_test_access_is_not_shared_with_world_data(self):
        for admin in (True, False):
            with patch.dict(os.environ, OTTERBOT_ADMIN_USER_IDS=str(self.user_id if admin else uuid4())):
                for result in (self.client.get("/api/hunt"), self.client.post("/api/hunt", json={})):
                    self.assertIs(result.json()["can_test_notifications"], admin)
                    self.assertNotIn(str(self.user_id), result.text)

    def test_default_world_and_explicit_selection(self):
        self.assertEqual(self.client.get("/api/hunt").json()["world_id"], 1044)
        with self.engine.begin() as db:
            db.execute(insert(World).values(
                id=8, name="萌芽池", world_id=1060, area_id=1, group_id=1, alter_names="[]",
            ))
        self.assertEqual(self.client.get("/api/hunt").json()["world_id"], 1060)
        self.assertEqual(self.client.get("/api/hunt?world_id=1044").json()["world_id"], 1044)
        self.assertEqual(self.client.post("/api/hunt", json={}).json()["world_ids"], [1060])
        self.history((7, 1, 1, "bird", 10))
        data = self.client.post("/api/hunt", json={"world_ids": [1044]}).json()
        self.assertEqual(data["world_ids"], [1044])
        self.assertEqual(data["targets"][0]["world_id"], 1044)
        self.assertEqual(data, self.client.get("/api/hunt?world_id=1044").json())
        self.assertEqual(data, self.client.post("/api/hunt", json={"world_id": 1044}).json())

    def test_multiple_worlds_preserve_identity_and_share_filters_and_deadlines(self):
        with self.engine.begin() as db:
            db.execute(update(Monster).where(Monster.id == 3).values(rank="100S", pop_cooldown=120))
        self.history((7, 1, 1, "bird", 30), (7, 1, 1, "manual", -2),
                     (1044, 1, 1, "bird", 90), (1044, None, None, "maintain", 5),
                     (1044, 3, 1, "manual", 120))
        self.app.state.hunt = service = web_hunt._Hunt()
        service.events.ready.set()

        def fetch(**filters):
            return self.client.post("/api/hunt", json={"world_ids": [1042, 1044], **filters}).json()

        data = fetch()
        self.assertEqual((data["world_id"], data["world_ids"]), (1042, [1042, 1044]))
        self.assertEqual([w["id"] for w in data["worlds"]], [1044, 1042])
        self.assertEqual([t["world_id"] for t in data["targets"]], [1042, 1042, 1044])
        self.assertEqual((data["total"], data["counts"]), (3, [3, 0, 3]))
        self.assertIsNone(data["maintenance"])
        self.assertEqual((data["next_expiry"], data["next_transition"]), (NOW + 2, NOW + 5))
        self.assertEqual(data["targets"][0]["reports"]["bird"]["base"], NOW - 5)
        self.assertEqual(data["targets"][-1]["reports"]["bird"]["base"], NOW - 30)
        data = fetch(version="6.0", stage="active")
        self.assertEqual((data["versions"], data["total"]), (["7.0", "6.0"], 3))
        self.assertEqual((data["targets"], data["counts"], data["next_transition"]), ([], [2, 0, 2], NOW + 5))
        data = fetch(favorites=["1044:叹息海:沉思之物:1"])
        self.assertEqual([t["world_id"] for t in data["targets"]], [1044])
        self.assertEqual(data["next_transition"], NOW + 30)
        with patch("backend.web_hunt.time", return_value=NOW + 5.125):
            data = fetch(version="6.0", source="bird")
            self.assertEqual((data["now_ms"], data["counts"]), (NOW * 1000 + 5125, [2, 1, 1]))
        self.assertEqual(fetch()["counts"], [3, 0, 3])

    def test_world_and_latest_per_public_source_and_instance(self):
        self.history(
            (7, 1, 1, "bird", 120), (7, 1, 0, "bird", 80), (7, 1, 1, "manual", 90),
            (7, 1, 2, "sonar", 100), (7, 2, 0, "sonar", 60), (7, 3, 1, "bird", 10),
            (1044, None, None, "maintain", 5),
        )
        data = self.client.get("/api/hunt?world_id=1044").json()
        self.assertIsNone(data["maintenance"])
        second, first = data["targets"]
        self.assertEqual((second["name"], second["zone"], second["version"], second["rank"],
                          second["instance"]), ("沉思之物", "叹息海", "6.0", "S", 2))
        self.assertEqual(second["reports"], {"sonar": dict(
            killed=NOW - 60, base=NOW - 60, spawn=NOW, pop=NOW + 60,
        )})
        self.assertEqual(first["instance"], 1)
        self.assertEqual(first["reports"]["bird"]["killed"], NOW - 80)
        self.assertEqual(first["reports"]["manual"]["killed"], NOW - 90)
        self.assertEqual(self.client.get("/api/hunt?world_id=1042").json()["targets"], [])
        self.assertEqual(self.client.get("/api/hunt?world_id=7").status_code, 404)
        self.assertEqual(self.client.get("/api/hunt?world_id=0").status_code, 422)

    def test_maintenance_only_resets_earlier_unexpired_reports(self):
        self.history(
            (7, 1, 1, "bird", 604800), (7, 1, 1, "sonar", 50),
            (7, 1, 1, "sonar", -1), (7, None, None, "maintain", -1),
            (7, None, None, "maintain", 30), (7, None, None, "maintain", 15),
            (7, 1, 1, "manual", 15),
        )
        data = self.client.get("/api/hunt").json()
        self.assertEqual(data["maintenance"], NOW - 15)
        self.assertEqual(data["targets"][0]["reports"], {
            "sonar": dict(killed=NOW - 50, base=NOW - 15, spawn=NOW - 5, pop=NOW + 5),
            "manual": dict(killed=NOW - 15, base=NOW - 15, spawn=NOW + 45, pop=NOW + 105),
        })

    def test_filters_keep_independent_versions_counts_and_source_details(self):
        with self.engine.begin() as db:
            db.execute(update(Monster).where(Monster.id == 3).values(
                rank="100S", pop_cooldown=120, cn_name="Other%_"))
        self.history((7, 1, 1, "bird", 60), (7, 1, 1, "sonar", 5),
                     (7, 2, 0, "bird", 30), (7, 3, None, "manual", 120))
        def fetch(**filters):
            response = self.client.post("/api/hunt", json={"world_id": 1044, **filters})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.headers["cache-control"], "private, no-store")
            data = response.json()
            self.assertEqual(data["versions"], ["7.0", "6.0"])
            self.assertEqual(data["total"], 3)
            return data

        self.assertEqual(fetch(), self.client.get("/api/hunt").json())
        self.assertEqual(fetch()["counts"], [3, 1, 2])
        data = fetch(version="6.0", source="bird", stage="active", query=" 叹息 ")
        self.assertEqual(data["counts"], [2, 1, 1])
        self.assertEqual(data["next_transition"], NOW + 30)
        target, = data["targets"]
        self.assertEqual(target["instance"], 1)
        self.assertEqual(set(target["reports"]), {"bird", "sonar"})
        self.assertEqual(target["info"], "触发条件")
        data = fetch(favorites=["1044:叹息海:沉思之物:2"], stage="cooling", source="bird")
        self.assertEqual([t["instance"] for t in data["targets"]], [2])
        self.assertEqual(fetch(query="other%_", favorites=["1044:叹息海:Other%_:null"])["counts"], [1, 1, 0])
        self.assertEqual(fetch(query="%")["counts"], [1, 1, 0])
        for filters in (dict(favorites=[]), dict(favorites=["1042:叹息海:沉思之物:1"]),
                        dict(version="5.0"), dict(source="manual", version="6.0")):
            self.assertEqual(fetch(**filters)["counts"], [0, 0, 0])
        self.assertEqual(fetch(stage="active", source="sonar")["targets"], [])

    def test_maintenance_changes_filtered_clock_and_transition(self):
        self.history((7, 1, 0, "bird", 100), (7, None, None, "maintain", 5))
        data = self.client.post("/api/hunt", json={"stage": "active"}).json()
        self.assertEqual((data["counts"], data["targets"], data["next_transition"]), ([1, 0, 1], [], NOW + 5))
        with patch("backend.web_hunt.time", return_value=NOW + 5):
            data = self.client.post("/api/hunt", json={"stage": "active"}).json()
        self.assertEqual(data["counts"], [1, 1, 0])
        self.assertIsNone(data["next_transition"])
        self.assertEqual(data["targets"][0]["reports"]["bird"]["base"], NOW - 5)

    def test_invalid_filters(self):
        for filters in (dict(world_id=0), dict(source="maintain"), dict(stage="unknown"), dict(version="8.0"),
                        dict(query="a" * 257), dict(favorites=["x" * 129]), dict(favorites=["x"] * 2049)):
            self.assertEqual(self.client.post("/api/hunt", json=filters).status_code, 422)
        self.assertEqual(self.client.post("/api/hunt", json={"world_id": 7}).status_code, 404)
        for ids in (None, [], 1044, [True], [0], [-1], [1044.0], ["1044"], [1044, 1044], list(range(1, 66))):
            with self.subTest(ids=ids):
                self.assertEqual(self.client.post("/api/hunt", json={"world_ids": ids}).status_code, 422)
        for world_id in (None, 1044):
            params = {"world_id": world_id, "world_ids": [1044]}
            self.assertEqual(self.client.post("/api/hunt", json=params).status_code, 422)
        for ids in ([1044, 7], list(range(1, 65))):
            self.assertEqual(self.client.post("/api/hunt", json={"world_ids": ids}).status_code, 404)

    def test_public_cache_keeps_filters_and_auth_private_and_recomputes_clocks(self):
        self.history((7, 1, 0, "bird", 59), (7, 1, 0, "manual", 120), (7, 2, 0, "sonar", 20))
        service = self.app.state.hunt = web_hunt._Hunt()
        service.events.ready.set()
        with patch("backend.web_hunt._load", wraps=web_hunt._load) as load:
            def fetch(**filters):
                return self.client.post("/api/hunt", json=filters).json()

            self.assertEqual(fetch(favorites=[])["targets"], [])
            with self.engine.begin() as db:
                other = uuid4()
                db.execute(insert(User).values(id=other))
                db.execute(insert(WebSession).values(
                    token_hash=digest("second"), user_id=other, expires_at=datetime.now(UTC) + timedelta(days=1),
                ))
            self.client.cookies.set(SESSION, "second")
            first = fetch(source="bird", stage="active")
            self.assertEqual((first["counts"], first["next_transition"]), ([1, 0, 1], NOW + 1))
            self.assertEqual(fetch(source="manual")["counts"], [1, 1, 0])
            with patch("backend.web_hunt.time", return_value=NOW + 1.125):
                data = fetch(source="bird", stage="active")
                self.assertEqual((data["now"], data["now_ms"]), (NOW + 1, NOW * 1000 + 1125))
                self.assertEqual(data["counts"], [1, 1, 0])
                self.assertEqual(set(data["targets"][0]["reports"]), {"manual", "bird"})
            self.assertEqual(len(fetch()["targets"]), 2)
            self.assertEqual(load.call_count, 1)
            self.assertEqual(fetch(world_id=1042)["targets"], [])
            self.assertEqual(load.call_count, 2)
            with self.engine.begin() as db:
                db.execute(delete(WebSession))
            self.assertEqual(self.client.get("/api/hunt").status_code, 401)

    def test_expiry_includes_hidden_targets_maintenance_and_future_writes(self):
        self.history((7, 1, 0, "bird", HISTORY_WINDOW_SECONDS - 1),
                     (7, None, None, "maintain", HISTORY_WINDOW_SECONDS - 2),
                     (7, 1, 0, "sonar", -3))
        self.app.state.hunt = service = web_hunt._Hunt()
        service.events.ready.set()
        for offset, total, deadline in ((0, 1, 1), (1, 0, 2), (2, 0, 3), (3, 1, HISTORY_WINDOW_SECONDS + 3)):
            with patch("backend.web_hunt.time", return_value=NOW + offset):
                data = self.client.post("/api/hunt", json={"favorites": []}).json()
                self.assertEqual((data["total"], data["next_expiry"]), (total, NOW + deadline))
                self.assertEqual(data["maintenance"] is None, offset >= 2)

    def test_late_writes_and_catalog_remap_invalidate_even_a_warm_world(self):
        self.app.state.hunt = service = web_hunt._Hunt()
        service.events.ready.set()
        self.assertEqual(self.client.get("/api/hunt").json()["total"], 0)
        self.history((7, 1, 0, "bird", 80))
        service.events.notify("7")
        self.assertEqual(self.client.get("/api/hunt").json()["total"], 1)
        with self.engine.begin() as db:
            db.execute(update(Monster).where(Monster.id == 1).values(cn_name="新名称"))
        service.events.notify("*")
        self.assertEqual(self.client.get("/api/hunt").json()["targets"][0]["name"], "新名称")
        with patch("backend.web_hunt._worlds", side_effect=SQLAlchemyError):
            self.assertEqual(self.client.get("/api/hunt").status_code, 503)
        service.events.ready.clear()
        with self.engine.begin() as db:
            db.execute(delete(HuntHistory))
        self.assertEqual(self.client.get("/api/hunt").json()["total"], 0)

    def test_events_require_login_and_positive_game_world(self):
        operation = self.app.openapi()["paths"]["/api/hunt/events"]["get"]
        self.assertEqual(set(operation["responses"]["200"]["content"]), {"text/event-stream"})
        for query in ("", "world_id=0", "world_id=-1", "world_id=1044.0", "world_id=1044&world_id=1042"):
            self.assertEqual(self.client.get("/api/hunt/events?" + query).status_code, 422)
        self.assertEqual(self.client.get("/api/hunt/events?world_id=7").status_code, 404)
        for value in ("1044,", ",1044", "1044,,1042", "1044,+1042", "1044,0", "1044,1044", "1044,01044",
                      "1044,1042&x=1", ",".join(map(str, range(1, 66)))):
            with self.subTest(value=value):
                self.assertEqual(self.client.get("/api/hunt/events?world_id=" + value).status_code, 422)
        self.assertEqual(self.client.get("/api/hunt/events?world_id=1044,7").status_code, 404)
        self.assertEqual(self.client.get("/api/hunt/events?world_id=1044").status_code, 503)
        self.client.cookies.clear()
        self.assertEqual(self.client.get("/api/hunt/events?world_id=1044").status_code, 401)

    def test_stalled_send_releases_subscription(self):
        async def exercise():
            hub = web_hunt._Hunt().events
            hub.ready.set()
            scope = {"type": "http", "asgi": {"spec_version": "2.4"}}
            response = hub.subscribe(Request(scope), frozenset({7}), hub.generation)

            async def send(message):
                if message["type"] == "http.response.body":
                    await asyncio.Event().wait()

            async def receive():
                await asyncio.Event().wait()
                return {"type": "http.disconnect"}

            async with asyncio.timeout(1):
                with patch("backend.hunt_events._SEND_TIMEOUT", 0.01), self.assertRaises(ClientDisconnect):
                    await response(scope, receive, send)
            self.assertFalse(hub.clients)

        asyncio.run(exercise())

    def test_single_stream_tracks_multiple_catalog_keys(self):
        async def exercise():
            async with web_hunt.hunt_lifespan(self.app):
                hub = self.app.state.hunt.events
                hub.ready.set()
                async with stream(self.app, "1044,1042") as output:
                    self.assertEqual(len(hub.clients), 1)
                    for key in ("7", "1044"):
                        hub.notify(key)
                        self.assertEqual((await output.get())["body"], b"event: update\ndata: 1\n\n")
                    hub.notify("1042")
                    hub.notify("*")
                    self.assertEqual((await output.get())["body"], b"event: update\ndata: 1\n\n")
                    self.assertFalse((await output.get())["more_body"])
                self.assertFalse(hub.clients)

        asyncio.run(exercise())

    def test_events_coalesce_by_world_limit_clients_and_recheck_sessions(self):
        async def exercise():
            async with web_hunt.hunt_lifespan(self.app):
                hub = self.app.state.hunt.events
                hub.ready.set()
                async with stream(self.app) as output, stream(self.app, 1042) as other:
                    with patch("backend.hunt_events._MAX_CLIENTS", 2):
                        self.assertEqual(self.client.get("/api/hunt/events?world_id=1044").status_code, 503)
                    for _ in range(100):
                        hub.notify("7")
                    self.assertEqual((await output.get())["body"], b"event: update\ndata: 1\n\n")
                    self.assertTrue(other.empty())
                    hub.notify("*")
                    self.assertEqual((await output.get())["body"], b"event: update\ndata: 1\n\n")
                    self.assertEqual((await other.get())["body"], b"event: update\ndata: 1\n\n")
                    self.assertFalse((await output.get())["more_body"])
                self.assertFalse(hub.clients)
                async with stream(self.app):
                    pass
                self.assertFalse(hub.clients)
                with patch("backend.hunt_events._HEARTBEAT", 0.05):
                    async with stream(self.app) as output:
                        self.assertEqual((await output.get())["body"], b": keep-alive\n\n")
                        with self.engine.begin() as db:
                            db.execute(delete(WebSession))
                        self.assertEqual((await output.get())["body"], b"event: unauthorized\ndata: 1\n\n")
                        self.assertFalse((await output.get())["more_body"])
                self.assertFalse(hub.clients)

        asyncio.run(exercise())

    def test_v2_snapshot_checks_optional_login_before_catalog_lookup(self):
        login = digest("push-login:valid")
        with patch("backend.web_hunt._worlds", side_effect=AssertionError("unexpected catalog lookup")):
            for values in (["stale"], [login, login], [login, "stale"]):
                headers = [*V2.items(), *(("X-Otter-Login", value) for value in values)]
                response = self.client.post("/api/hunt", json={}, headers=headers)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.headers["cache-control"], "private, no-store")
        for headers in (V2, {**V2, "X-Otter-Login": login}, {"X-Otter-Login": "stale"}):
            response = self.client.post("/api/hunt", json={}, headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual("revisions" in response.json(), "X-Otter-Stream" in headers)

    def test_v2_snapshot_and_shared_delta_follow_external_worlds(self):
        self.history((7, 2, 0, "sonar", 20), (1044, 1, 2, "manual", 90))
        self.app.state.hunt = service = web_hunt._Hunt()
        service.events.ready.set()
        body = {"world_ids": [1044, 1042], "favorites": []}
        legacy = self.client.post("/api/hunt", json=body).json()
        self.assertEqual(legacy["targets"], [])
        self.assertNotIn("epoch", legacy)
        self.assertNotIn("id", self.client.get("/api/hunt").json()["targets"][0])
        initial = self.client.post("/api/hunt", json=body, headers=V2).json()
        first, second = initial["targets"]
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual([first["world_id"], second["world_id"]], [1044, 1042])

        async def exercise():
            async with stream(self.app, "1044,1042", v2=True) as (ready, output), \
                    stream(self.app, v2=True) as (_, other):
                self.assertEqual(ready, dict(protocol=2, epoch=initial["epoch"], revisions=initial["revisions"]))
                with self.engine.begin() as db:
                    db.execute(update(HuntHistory).where(HuntHistory.id == 1).values(
                        monster_id=1, instance_id=2, source="bird", time=NOW - 5))
                with patch("backend.web_hunt._load", wraps=web_hunt._load) as load:
                    for _ in range(100):
                        service.events.notify("7")
                    change = await event(output, "delta")
                    self.assertEqual(change, await event(other, "delta"))
                    self.assertEqual(load.call_count, 1)
                target, = change["upsert"]
                self.assertEqual(target["id"], first["id"])  # Legacy line alias replaced by explicit instance.
                self.assertEqual(target["reports"]["bird"]["killed"], NOW - 5)
                self.assertEqual(change, dict(epoch=initial["epoch"], world_id=1044,
                    from_revision=initial["revisions"]["1044"], revision=change["revision"],
                    now_ms=NOW * 1000, upsert=[target], remove=[], next_expiry=NOW - 5 + HISTORY_WINDOW_SECONDS,
                    maintenance=None, versions=["6.0"]))
                self.assertGreater(change["revision"], change["from_revision"])
                with self.engine.begin() as db:
                    db.execute(delete(HuntHistory).where(HuntHistory.id == 2))
                service.events.notify("1044")
                removed = await event(output, "delta")
                self.assertEqual((removed["world_id"], removed["remove"], removed["upsert"]),
                                 (1042, [second["id"]], []))
                self.assertTrue(other.empty())
                service.events.notify("*")
                await event(output, "reset")
                self.assertFalse((await output.get())["more_body"])
                self.assertNotEqual(service.epoch, initial["epoch"])
            self.assertFalse(service.events.clients)

        asyncio.run(exercise())

    def test_v2_invalidation_during_load_never_publishes_stale_data(self):
        self.app.state.hunt = service = web_hunt._Hunt()
        service.events.ready.set()

        async def exercise():
            loop = asyncio.get_running_loop()
            loaded = asyncio.Event()
            release = Event()
            original = web_hunt._load

            def pause(*args):
                result = original(*args)
                loop.call_soon_threadsafe(loaded.set)
                if not release.wait(3):
                    raise TimeoutError
                return result

            async with stream(self.app, v2=True) as (ready, output):
                with patch("backend.web_hunt._load", side_effect=pause):
                    service.events.notify("7")
                    await loaded.wait()
                    try:
                        self.history((7, 1, 0, "manual", 2))
                        service.events.notify("7")
                    finally:
                        release.set()
                    delta = await event(output, "delta")
                    self.assertEqual(delta["from_revision"], ready["revisions"]["1044"])
                    self.assertEqual(delta["upsert"][0]["reports"]["manual"]["killed"], NOW - 2)

        asyncio.run(exercise())

    def test_v2_expiry_without_notification_and_session_revalidation(self):
        self.history((7, 1, 0, "bird", HISTORY_WINDOW_SECONDS - 1), (7, 1, 2, "manual", -2))
        self.app.state.hunt = service = web_hunt._Hunt()
        service.events.ready.set()
        first, = self.client.post("/api/hunt", json={}, headers=V2).json()["targets"]

        async def exercise():
            with patch("backend.web_hunt.time", return_value=NOW + .95) as clock:
                async with stream(self.app, v2=True) as (_, output):
                    clock.return_value = NOW + 1.95
                    expired = await event(output, "delta")
                    self.assertEqual((expired["remove"], expired["next_expiry"]), ([first["id"]], NOW + 2))
                    clock.return_value = NOW + 2
                    future = await event(output, "delta")
                    self.assertEqual(future["upsert"][0]["instance"], 2)
                    self.assertEqual(future["from_revision"], expired["revision"])
            with patch("backend.hunt_events._HEARTBEAT", .05):
                async with stream(self.app, v2=True) as (_, output):
                    self.assertEqual((await output.get())["body"], b": keep-alive\n\n")
                    with self.engine.begin() as db:
                        db.execute(delete(WebSession))
                    await event(output, "unauthorized")
                    self.assertFalse((await output.get())["more_body"])

        asyncio.run(exercise())

    def test_v2_backpressure_gap_large_change_and_eviction_reset(self):
        self.app.state.hunt = service = web_hunt._Hunt()
        service.events.ready.set()

        async def exercise():
            blocked = asyncio.Event()
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="https://test.invalid",
                                         cookies={SESSION: "valid"}, headers=V2) as client:
                async with stream(self.app, v2=True, blocked=blocked) as (_, output):
                    self.history((7, 1, 0, "manual", 3))
                    service.events.notify("7")
                    await event(output, "delta")
                    for age in (2, 1):
                        with self.engine.begin() as db:
                            db.execute(update(HuntHistory).values(time=NOW - age))
                        service.events.notify("7")
                        response = await client.post("/api/hunt", json={})
                        self.assertEqual(response.json()["targets"][0]["reports"]["manual"]["killed"], NOW - age)
                    blocked.set()
                    await event(output, "reset")
                    self.assertFalse((await output.get())["more_body"])
                with patch("backend.clock_feed._MAX_CHANGES", 1):
                    async with stream(self.app, v2=True) as (_, output):
                        with self.engine.begin() as db:
                            db.execute(update(HuntHistory).values(instance_id=2))
                        service.events.notify("7")
                        await event(output, "reset")
                with patch("backend.clock_feed._MAX_CACHED_WORLDS", 1):
                    async with stream(self.app, v2=True) as (ready, output):
                        await client.post("/api/hunt", json={"world_ids": [1042]})
                        fresh = (await client.post("/api/hunt", json={})).json()
                        self.assertGreater(fresh["revisions"]["1044"], ready["revisions"]["1044"])
                        await event(output, "reset")

        asyncio.run(exercise())

    def test_v2_idle_asgi_disconnect_releases_traffic_and_client_counts(self):
        self.app.state.hunt = service = web_hunt._Hunt()
        service.events.ready.set()
        app = traffic.TrafficMiddleware(self.app)
        state = traffic._Traffic("enforce")
        self.enterContext(patch.object(traffic, "_traffic", state))
        self.assertEqual(self.client.get("/api/hunt/events?world_id=1044",
                         headers={**V2, "X-Otter-Login": "stale"}).status_code, 401)

        async def exercise():
            for _ in range(2):
                async with stream(app, v2=True):
                    self.assertEqual((state.connections, len(service.events.clients)), (1, 1))
                self.assertEqual((state.connections, len(service.events.clients)), (0, 0))
                self.assertFalse(state.active)

        asyncio.run(exercise())

    def test_missing_catalog_is_not_an_empty_clock(self):
        with self.engine.begin() as db:
            db.execute(delete(World))
        self.assertEqual(self.client.get("/api/hunt").status_code, 503)


@unittest.skipUnless(os.getenv("OTTERBOT_TEST_POSTGRES") == "1", "isolated PostgreSQL required")
class WebHuntPostgresTests(WebHuntTests):
    def database(self):
        engine = make_engine(Settings())
        self.addCleanup(engine.dispose)
        self.schema = schema = "hunt_" + uuid4().hex
        with engine.begin() as db:
            db.exec_driver_sql(f"CREATE SCHEMA {schema}")

        @self.addCleanup
        def cleanup():
            with engine.begin() as db:
                db.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")

        return engine.execution_options(schema_translate_map={None: schema})

    def test_committed_hunt_notifies_sse_but_only_worker_sends_push(self):
        migration = import_module("backend.migrations.versions.0014_hunt_events")
        with self.engine.begin() as db:
            db.exec_driver_sql(f"SET LOCAL search_path TO {self.schema}")
            Base.metadata.tables[PushSubscription.__tablename__].create(db)
            db.execute(update(WebSession).where(WebSession.token_hash == digest("valid")).values(
                issued_at=datetime.now(UTC) - timedelta(hours=1),
            ))
            db.execute(insert(PushSubscription).values(
                id=uuid4(), session_hash=digest("valid"), endpoint="https://example.invalid/qa",
                p256dh="test", auth="test", filters={"world_ids": [1044], "query": "沉思"},
                tracking_since=datetime.now(UTC) - timedelta(minutes=5),
            ))
            with Operations.context(MigrationContext.configure(db)):
                migration.upgrade()

        async def exercise():
            async with asyncio.timeout(8), web_hunt.hunt_lifespan(self.app):
                await self.app.state.hunt.events.ready.wait()
                async with stream(self.app) as events, stream(self.app, v2=True) as (ready, output):
                    with self.engine.begin() as db:
                        db.execute(insert(HuntHistory), [
                            dict(id=1, world_id=7, monster_id=1, instance_id=0, source="bird", time=now),
                            dict(id=2, world_id=7, monster_id=1, instance_id=1, source="sonar", time=now),
                            dict(id=3, world_id=7, monster_id=3, instance_id=1, source="bird", time=now),
                        ])
                    self.assertEqual((await events.get())['body'], b'event: update\ndata: 1\n\n')
                    change = await event(output, "delta")
                    self.assertEqual(change["from_revision"], ready["revisions"]["1044"])
                    self.assertEqual(set(change["upsert"][0]["reports"]), {"bird", "sonar"})

        now = int(time())
        with patch("backend.web_hunt.time", return_value=now), \
                patch("backend.push_sender.send_hunt", return_value=201) as send, \
                patch.object(push_guard, 'acquire', return_value=True), patch.object(push_guard, 'result'), \
                ThreadPoolExecutor(max_workers=2) as pool:
            asyncio.run(exercise())
            send.assert_not_called()
            hunt_push.dispatch(self.engine, 7, pool)
            send.assert_called_once()
            report = send.call_args.kwargs
            self.assertEqual(report["key"], "1044:叹息海:沉思之物:1")
            self.assertEqual(report["killed"], now)
            self.assertIn("幻影群岛", report["title"])
            self.assertIn("已触发", report["title"])

    def test_fate_delta_uses_game_world_and_stable_occurrence_id(self):
        self.app.include_router(web_fate.router, prefix='/api')
        Base.metadata.tables[FateOccurrence.__tablename__].create(self.engine, checkfirst=True)

        async def exercise():
            async with asyncio.timeout(8), web_hunt.hunt_lifespan(self.app):
                await self.app.state.fate_events.ready.wait()
                async with stream(self.app, clock='fate', v2=True) as (ready, output):
                    now = int(time())
                    with self.engine.begin() as db:
                        key = db.scalar(insert(FateOccurrence).values(world_id=1044, instance=2, fate_id=506,
                            source='bird', zone='测试', status='active', progress=99, first_seen=now,
                            last_seen=now).returning(FateOccurrence.id))
                        db.exec_driver_sql("SELECT pg_notify('otterbot_fate', '1044')")
                    delta = await event(output, 'delta')
                    self.assertEqual(delta['from_revision'], ready['revisions']['1044'])
                    row, = delta['upsert']
                    self.assertEqual((row['id'], row['world_id'], row['progress']), (str(key), 1044, 99))

        asyncio.run(exercise())

    def test_fate_and_hunt_share_listener_but_not_world_keys(self):
        self.app.include_router(web_fate.router, prefix='/api')

        async def exercise():
            async with asyncio.timeout(8), web_hunt.hunt_lifespan(self.app):
                await self.app.state.fate_events.ready.wait()
                async with stream(self.app, clock='fate') as fate, stream(self.app) as hunt:
                    with self.engine.begin() as db:
                        db.exec_driver_sql("SELECT pg_notify('otterbot_fate', '1044')")
                    self.assertEqual((await fate.get())['body'], b'event: update\ndata: 1\n\n')
                    self.assertTrue(hunt.empty())
                    with self.engine.begin() as db:
                        db.exec_driver_sql("SELECT pg_notify('otterbot_hunt', '7')")
                    self.assertEqual((await hunt.get())['body'], b'event: update\ndata: 1\n\n')
                    self.assertTrue(fate.empty())

        asyncio.run(exercise())

    def test_committed_events_concurrent_readers_and_listener_recovery(self):
        migration = import_module("backend.migrations.versions.0014_hunt_events")

        def migrate(operation):
            with self.engine.begin() as db:
                db.exec_driver_sql(f"SET LOCAL search_path TO {self.schema}")
                with Operations.context(MigrationContext.configure(db)):
                    operation()

        async def exercise():
            connections = asyncio.Queue()
            connect = psycopg.AsyncConnection.connect

            async def capture(**kwargs):
                connection = await connect(**kwargs)
                connections.put_nowait(connection)
                return connection

            self.enterContext(patch.object(psycopg.AsyncConnection, "connect", capture))
            async with asyncio.timeout(10), web_hunt.hunt_lifespan(self.app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app), base_url="https://test.invalid", cookies={SESSION: "valid"},
            ) as client:
                hub = self.app.state.hunt.events
                listener = await connections.get()
                await hub.ready.wait()
                async with asyncio.timeout(6):
                    async with stream(self.app) as output, stream(self.app, 1042) as barrier:
                        with patch("backend.web_hunt._load", wraps=web_hunt._load) as load:
                            responses = await asyncio.gather(*[
                                client.post("/api/hunt", json={"query": str(i)}) for i in range(16)
                            ])
                            self.assertTrue(all(r.json()["total"] == 0 for r in responses))
                            self.assertEqual(load.call_count, 1)
                        with self.engine.connect() as db:
                            db.execute(insert(HuntHistory).values(
                                id=20, world_id=7, monster_id=1, source="bird", time=NOW,
                            ))
                            db.rollback()
                            db.exec_driver_sql("SELECT pg_notify('otterbot_hunt', '1044')")
                            db.commit()
                        self.assertEqual((await barrier.get())["body"], b"event: update\ndata: 1\n\n")
                        self.assertTrue(output.empty())
                        self.history((7, 1, 0, "manual", 30), (7, None, None, "maintain", 15))
                        self.assertEqual((await output.get())["body"], b"event: update\ndata: 1\n\n")
                        data = (await client.get("/api/hunt")).json()
                        self.assertEqual(data["maintenance"], NOW - 15)
                        self.assertEqual(set(data["targets"][0]["reports"]), {"manual"})
                        with self.engine.begin() as db:
                            db.execute(update(HuntHistory).where(HuntHistory.id == 1).values(world_id=1044))
                        for changed in (output, barrier):
                            self.assertEqual((await changed.get())["body"], b"event: update\ndata: 1\n\n")
                        self.assertEqual((await client.get("/api/hunt")).json()["total"], 0)
                        self.assertEqual((await client.get("/api/hunt?world_id=1042")).json()["total"], 1)
                        with self.engine.begin() as db:
                            db.exec_driver_sql(f"SELECT pg_terminate_backend({listener.info.backend_pid})")
                        self.assertFalse((await output.get())["more_body"])
                        self.assertFalse(self.app.state.hunt.cache)
                    with self.engine.begin() as db:
                        db.execute(delete(HuntHistory))
                    self.assertEqual((await client.get("/api/hunt")).json()["total"], 0)
                    await connections.get()
                    await hub.ready.wait()
                    async with stream(self.app) as output:
                        with self.engine.begin() as db:
                            db.execute(update(Territory).values(name="新区域"))
                        self.assertEqual((await output.get())["body"], b"event: update\ndata: 1\n\n")

        migrate(migration.upgrade)
        try:
            asyncio.run(exercise())
        finally:
            migrate(migration.downgrade)
