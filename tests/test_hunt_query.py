import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import event, insert

from backend.catalog import HuntHistory, Monster, Territory, World
from backend.config import Settings
from backend.database import Base, make_engine
from backend.hunt_query import hunt_history


NOW = 1_800_000_000
DAY = 86400


@unittest.skipUnless(os.getenv("OTTERBOT_TEST_POSTGRES") == "1", "Requires isolated PostgreSQL")
class HuntQueryTests(unittest.TestCase):
    def setUp(self):
        self.engine = make_engine(Settings())
        self.addCleanup(self.engine.dispose)
        schema = f"hunt_{uuid4().hex}"
        with self.engine.begin() as db:
            db.exec_driver_sql(f"CREATE SCHEMA {schema}")
        self.addCleanup(self.drop_schema, schema)

        @event.listens_for(self.engine, "begin")
        def select_schema(db):
            db.exec_driver_sql(f"SET LOCAL search_path TO {schema}")

        with self.engine.begin() as db:
            Base.metadata.create_all(db)
            db.execute(insert(World).values(area_id=1, group_id=2, alter_names="[]"), [
                dict(id=7, name="Home", world_id=1044),
                dict(id=1044, name="Away", world_id=1045),
            ])
            db.execute(insert(Territory).values(id=3, name="Zone", nickname="", map_id=818))
            db.execute(insert(Monster).values(
                territory_id=3, rank="S", info="public", spawn_cooldown=60,
                first_spawn_cooldown=10, first_pop_cooldown=20,
            ), [
                dict(id=1, name="One", cn_name="Bravo", monster_key=100, pop_cooldown=120),
                dict(id=2, name="Two", cn_name="Alpha3", monster_key=101, pop_cooldown=120),
                dict(id=3, name="Three", cn_name="Invalid", monster_key=102, pop_cooldown=60),
                dict(id=4, name="Four", cn_name="Zero", monster_key=103, pop_cooldown=0),
            ])
        self.enterContext(patch("backend.hunt_query.time", return_value=NOW))

    def drop_schema(self, schema):
        with self.engine.begin() as db:
            db.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")

    def history(self, *events):
        with self.engine.begin() as db:
            db.execute(insert(HuntHistory), [
                dict(id=i, world_id=world, monster_id=monster, instance_id=instance,
                     source=source, time=NOW - age)
                for i, (world, monster, instance, source, age) in enumerate(events, 1)
            ])

    def test_public_fields_latest_per_instance_and_game_world(self):
        self.history(
            (7, 1, 1, "manual", 90), (7, 1, 0, "bird", 60), (7, 1, 2, "sonar", 80),
            (7, 3, 1, "bird", 1), (7, 4, 1, "bird", 2), (7, None, None, "manual", 3),
            (1044, 1, 1, "bird", 4), (1044, None, None, "maintain", 1),
        )
        first, second = hunt_history(self.engine, 1044)
        self.assertEqual(first, dict(
            world="Home", monster="Bravo", instance=1, territory="Zone", rank="S", info="public",
            kill_timestamp=NOW - 60, next_spawn_timestamp=NOW, next_pop_timestamp=NOW + 60,
            in_cooldown=True,
        ))
        self.assertEqual((second["monster"], second["instance"], second["in_cooldown"]),
                         ("Bravo2", 2, False))
        self.assertEqual(hunt_history(self.engine, 7), [])

    def test_window_precedes_maintenance_and_ties_are_stable(self):
        self.history(
            (7, 1, 1, "bird", 7 * DAY), (7, 1, 2, "manual", 7 * DAY - 1),
            (7, 1, 1, "bird", -1), (7, None, None, "maintain", -1),
            (7, 2, 0, "sonar", 90), (7, None, None, "maintain", 40),
            (7, None, None, "maintain", 15), (7, 1, 3, "manual", 15),
        )
        rows = hunt_history(self.engine, 1044)
        self.assertEqual([(r["monster"], r["instance"], r["kill_timestamp"],
                           r["next_spawn_timestamp"], r["next_pop_timestamp"]) for r in rows], [
            ("Alpha3", "3", NOW - 15, NOW - 5, NOW + 5),
            ("Bravo2", 2, NOW - 15, NOW - 5, NOW + 5),
            ("Bravo3", 3, NOW - 15, NOW + 45, NOW + 105),
        ])
        self.assertEqual(hunt_history(self.engine, 1044, 1), rows[:1])

    def test_current_second_is_included(self):
        self.history((7, 1, 1, "bird", 0))
        self.assertEqual(hunt_history(self.engine, 1044)[0]["kill_timestamp"], NOW)

    def test_limits_and_newest_first(self):
        self.history(*[(7, 1, i, "manual", i) for i in range(1, 52)])
        for limit in (0, 51, True):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                hunt_history(self.engine, 1044, limit)
        self.assertEqual([r["instance"] for r in hunt_history(self.engine, 1044)], list(range(1, 21)))
        self.assertEqual([r["instance"] for r in hunt_history(self.engine, 1044, 50)], list(range(1, 51)))
