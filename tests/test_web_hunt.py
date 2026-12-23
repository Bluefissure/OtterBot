import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, UniqueConstraint, create_engine, delete, insert
from sqlalchemy.pool import StaticPool

from backend.catalog import HuntHistory, Monster, Territory, World
from backend.database import Base
from backend.hunt_query import PUBLIC_WINDOW_SECONDS
from backend.web_hunt import router

NOW = 1_800_000_000


class WebHuntTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", poolclass=StaticPool,
                               connect_args={"check_same_thread": False})
        self.addCleanup(engine.dispose)
        tables = MetaData()
        for model in (World, Territory, Monster, HuntHistory):
            table = Base.metadata.tables[model.__tablename__].to_metadata(tables)
            for constraint in table.constraints:
                if isinstance(constraint, UniqueConstraint):
                    constraint.deferrable = None  # SQLite only defers foreign keys.
        tables.create_all(engine)
        self.engine = engine
        app = FastAPI()
        app.state.engine = engine
        app.include_router(router, prefix="/api")
        self.client = self.enterContext(TestClient(app))
        self.enterContext(patch("backend.web_hunt.time", return_value=NOW))
        with engine.begin() as db:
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
            (7, 1, 1, "bird", PUBLIC_WINDOW_SECONDS), (7, 1, 1, "sonar", 50),
            (7, None, None, "maintain", 30), (7, None, None, "maintain", 15),
            (7, 1, 1, "manual", 15),
        )
        data = self.client.get("/api/hunt").json()
        self.assertEqual(data["maintenance"], NOW - 15)
        self.assertEqual(data["targets"][0]["reports"], {
            "sonar": dict(killed=NOW - 50, base=NOW - 15, spawn=NOW - 5, pop=NOW + 5),
            "manual": dict(killed=NOW - 15, base=NOW - 15, spawn=NOW + 45, pop=NOW + 105),
        })

    def test_missing_catalog_is_not_an_empty_clock(self):
        with self.engine.begin() as db:
            db.execute(delete(World))
        self.assertEqual(self.client.get("/api/hunt").status_code, 503)
