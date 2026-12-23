import os
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, UniqueConstraint, create_engine, delete, insert, update
from sqlalchemy.pool import StaticPool

from backend.catalog import HuntHistory, Monster, Territory, World
from backend.config import Settings
from backend.database import Base, make_engine
from backend.email_auth import digest
from backend.identity import User
from backend.web_account import SESSION
from backend.web_hunt import router
from backend.web_session import WebSession

NOW = 1_800_000_000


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
        app = FastAPI()
        app.state.engine = engine
        app.include_router(router, prefix="/api")
        self.client = self.enterContext(TestClient(app, base_url="https://test.invalid"))
        self.client.cookies.set(SESSION, "valid")
        self.enterContext(patch("backend.web_hunt.time", return_value=NOW))
        with engine.begin() as db:
            user_id = uuid4()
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
                           self.client.post("/api/hunt", json={"world_id": 1044, "source": "bird"})):
                with self.subTest(token=token, method=result.request.method):
                    self.assertEqual(result.headers["cache-control"], "private, no-store")
                    if token == "valid":
                        self.assertEqual(result.status_code, 200)
                        self.assertEqual(result.json()["targets"][0]["name"], "沉思之物")
                    else:
                        self.assertEqual(result.status_code, 401)
                        self.assertEqual(result.json(), {"detail": "请先登录"})

    def test_default_world_and_explicit_selection(self):
        self.assertEqual(self.client.get("/api/hunt").json()["world_id"], 1044)
        with self.engine.begin() as db:
            db.execute(insert(World).values(
                id=8, name="萌芽池", world_id=1060, area_id=1, group_id=1, alter_names="[]",
            ))
        self.assertEqual(self.client.get("/api/hunt").json()["world_id"], 1060)
        self.assertEqual(self.client.get("/api/hunt?world_id=1044").json()["world_id"], 1044)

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

    def test_missing_catalog_is_not_an_empty_clock(self):
        with self.engine.begin() as db:
            db.execute(delete(World))
        self.assertEqual(self.client.get("/api/hunt").status_code, 503)


@unittest.skipUnless(os.getenv("OTTERBOT_TEST_POSTGRES") == "1", "isolated PostgreSQL required")
class WebHuntPostgresTests(WebHuntTests):
    def database(self):
        engine = make_engine(Settings())
        self.addCleanup(engine.dispose)
        schema = "hunt_" + uuid4().hex
        with engine.begin() as db:
            db.exec_driver_sql(f"CREATE SCHEMA {schema}")

        @self.addCleanup
        def cleanup():
            with engine.begin() as db:
                db.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")

        return engine.execution_options(schema_translate_map={None: schema})
