import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import event, insert, select, update
from sqlalchemy.exc import IntegrityError

from backend import relay
from backend.catalog import HuntHistory, Monster, Territory, World
from backend.config import Settings
from backend.database import Base, make_engine
from backend.relay_store import RelayDedup, RelayOutbox, RelayStore
from utils.hunt_relay.protocol import HuntEvent


SIGHTING = HuntEvent(1044, 13150, 1, 21.98, 33.34, source="sonar", full_health=True)
BIRD = HuntEvent(1044, 13150, 1, 18.12, 25.45, datacenter_id=101, zone_id=1190)
WORLD_PK = 5_000_000_001


class ReceiverTests(unittest.TestCase):
    def test_invalid_configuration_exits_once_without_exposing_values(self):
        with patch.object(relay, "Settings", side_effect=ValueError("private-dsn")), \
                self.assertLogs(relay.LOG, "ERROR") as logs:
            self.assertEqual(relay.main(["receive", "bird"]), 1)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("ValueError", logs.output[0])
        self.assertNotIn("private-dsn", logs.output[0])

    def test_sonar_storage_failure_is_redacted_and_next_event_is_processed(self):
        settings = SimpleNamespace(sonar_url="wss://example.invalid")
        with patch.object(relay, "Settings"), patch.object(relay, "make_engine"), \
                patch.object(relay, "load_settings", return_value=settings), \
                patch.object(relay, "RelayStore") as store, \
                patch("utils.hunt_relay.sonar.SonarListener") as listener, \
                self.assertLogs(relay.LOG) as logs:
            store.return_value.side_effect = [RuntimeError("private-sql"), "recorded"]

            def receive(*, duration):
                ingest = listener.call_args.args[1]
                ingest(SIGHTING)
                ingest(replace(SIGHTING, instance_id=2))
                return 0

            listener.return_value.run.side_effect = receive
            self.assertEqual(relay.main(["receive", "sonar"]), 0)
        self.assertIn("RuntimeError", str(logs.output))
        self.assertNotIn("private-sql", str(logs.output))
        self.assertIn("recorded", logs.output[-1])
        self.assertEqual(store.return_value.call_count, 2)


@unittest.skipUnless(os.getenv("OTTERBOT_TEST_POSTGRES") == "1", "Requires isolated PostgreSQL")
class RelayStoreTests(unittest.TestCase):
    def setUp(self):
        self.engine = make_engine(Settings())
        self.addCleanup(self.engine.dispose)
        schema = f"relay_{uuid4().hex}"
        with self.engine.begin() as db:
            db.exec_driver_sql(f"CREATE SCHEMA {schema}")
        self.addCleanup(self.drop_schema, schema)

        # The store commits its own transactions, including on concurrent connections.
        @event.listens_for(self.engine, "begin")
        def select_schema(db):
            db.exec_driver_sql(f"SET LOCAL search_path TO {schema}")

        with self.engine.begin() as db:
            Base.metadata.create_all(db)
            db.execute(insert(World).values(area_id=1, group_id=2, alter_names="[]"), [
                dict(id=WORLD_PK + 1, name="重复", world_id=1044),
                dict(id=WORLD_PK, name="拉诺西亚", world_id=1044),
                dict(id=WORLD_PK + 2, name="另一个世界", world_id=1045),
            ])
            db.execute(insert(Territory).values(id=3, name="珂露西亚岛", nickname="", map_id=818))
            db.execute(insert(Monster).values(
                territory_id=3, spawn_cooldown=1, first_spawn_cooldown=2,
                pop_cooldown=3, first_pop_cooldown=4, info="",
            ), [
                dict(id=21, name="Duplicate", cn_name="", rank="A", monster_key=13150),
                dict(id=20, name="Test", cn_name="咕噜", rank="100S", monster_key=13150),
                dict(id=22, name="Other", cn_name="", rank="80S", monster_key=13151),
            ])
        self.live = RelayStore(self.engine, shadow=False)

    def drop_schema(self, schema):
        with self.engine.begin() as db:
            db.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")

    def history(self):
        with self.engine.connect() as db:
            return db.execute(select(
                HuntHistory.id, HuntHistory.world_id, HuntHistory.monster_id,
                HuntHistory.instance_id, HuntHistory.source,
            ).order_by(HuntHistory.id.desc())).all()

    def outbox(self):
        with self.engine.connect() as db:
            return db.scalars(select(RelayOutbox.payload).order_by(RelayOutbox.id)).all()

    def test_shadow_records_once_without_consuming_the_live_push(self):
        shadow = RelayStore(self.engine)
        shadow(SIGHTING)
        shadow(SIGHTING)
        self.assertEqual(self.history(), [(-1, WORLD_PK, 20, 1, "sonar")])
        self.assertEqual(self.outbox(), [])

        self.live(SIGHTING)
        self.live(SIGHTING)
        self.assertEqual(self.history(), [(-1, WORLD_PK, 20, 1, "sonar")])
        outbox = self.outbox()
        self.assertGreater(outbox[0].pop("queued_at"), 0)
        self.assertEqual(outbox, [{
            "world_id": WORLD_PK, "rank": "100S", "event": asdict(SIGHTING),
            "server_name": "拉诺西亚", "name": "咕噜", "territory_name": "珂露西亚岛", "map_id": 818,
        }])
        with self.engine.connect() as db:
            self.assertIsNone(db.scalar(select(RelayOutbox.published_at)))

    def test_history_by_source_and_official_push_by_world_target_instance(self):
        self.live(BIRD)
        self.live(BIRD)
        self.live(replace(SIGHTING, full_health=False))
        self.assertEqual([p["event"] for p in self.outbox()], [asdict(BIRD)])
        for sighting in (SIGHTING, replace(SIGHTING, world_id=1045),
                         replace(SIGHTING, instance_id=2), replace(SIGHTING, target_id=13151)):
            self.live(sighting)
        self.assertEqual(self.history(), [
            (-1, WORLD_PK, 20, 1, "bird"), (-2, WORLD_PK, 20, 1, "sonar"),
            (-3, WORLD_PK + 2, 20, 1, "sonar"), (-4, WORLD_PK, 20, 2, "sonar"),
            (-5, WORLD_PK, 22, 1, "sonar"),
        ])
        self.assertEqual([(p["world_id"], p["name"], p["event"]["instance_id"]) for p in self.outbox()], [
            (WORLD_PK, "咕噜", 1), (WORLD_PK + 2, "咕噜", 1), (WORLD_PK, "咕噜", 2),
            (WORLD_PK, "Other", 1),
        ])

    def test_first_eligible_source_wins_without_changing_history_or_map(self):
        shadow = RelayStore(self.engine)
        shadow(BIRD)
        self.live(SIGHTING)
        self.live(BIRD)
        self.live(replace(SIGHTING, instance_id=2, full_health=False))
        bird = replace(BIRD, instance_id=2)
        self.live(bird)
        self.live(replace(SIGHTING, instance_id=2))
        self.assertEqual([p["event"] for p in self.outbox()], [asdict(SIGHTING), asdict(bird)])
        self.assertCountEqual([(row.instance_id, row.source) for row in self.history()],
                              [(1, "bird"), (1, "sonar"), (2, "bird"), (2, "sonar")])

    def test_deployed_sonar_claim_blocks_bird_without_extending_window(self):
        key = "official:sonar:1044_13150_1"
        with self.engine.begin() as db:
            db.execute(insert(RelayDedup).values(key=key))
            db.execute(update(RelayDedup).values(claimed_at=RelayDedup.claimed_at - timedelta(seconds=3590)))
        self.live(BIRD)
        self.assertEqual(self.outbox(), [])
        with self.engine.begin() as db:
            db.execute(update(RelayDedup).where(RelayDedup.key == key).values(
                claimed_at=RelayDedup.claimed_at - timedelta(seconds=10)))
        self.live(BIRD)
        self.live(SIGHTING)
        self.assertEqual([p["event"] for p in self.outbox()], [asdict(BIRD)])
        self.assertCountEqual([row.source for row in self.history()], ["bird", "sonar"])

    def test_bird_cli_only_enqueues_live_sightings(self):
        settings = SimpleNamespace(mqtt=dict(host="invalid", port=443, username="test", password="test"))
        with patch.object(relay, "load_settings", return_value=settings), \
                patch.object(relay, "make_engine", return_value=self.engine), patch.object(relay, "logging"), \
                patch("utils.hunt_relay.transport.mqtt.Client") as mqtt:
            client = mqtt.return_value
            client.connect.return_value = 0

            def receive():
                def emit(body, retained=False):
                    client.on_message(client, None, SimpleNamespace(
                        topic="h/101/1044/13150", payload=body, retain=retained))

                emit(b'{"i":3,"c":{"x":100,"y":100}}', retained=True)
                emit(b'{"hp":0,"i":4,"c":{"x":100,"y":100}}')
                emit(b'{"hp":100,"i":5}')
                emit(b'{"i":1,"m":1190,"c":{"x":1812,"y":2545}}')
                emit(b'{"hp":42,"i":2,"c":{"x":100,"y":100}}')
                return 0

            client.loop_forever.side_effect = receive
            self.assertEqual(relay.main(["receive", "bird", "--enqueue"]), 0)
        self.assertCountEqual([p["event"] for p in self.outbox()], [
            asdict(BIRD), asdict(replace(BIRD, instance_id=2, map_x=1, map_y=1, zone_id=None)),
        ])
        self.assertCountEqual([row.instance_id for row in self.history()], [1, 2])

    def test_concurrent_sources_share_one_complete_snapshot(self):
        start = Barrier(4, timeout=5)

        def ingest(event):
            start.wait()
            self.live(event)

        with ThreadPoolExecutor(max_workers=4) as pool:
            attempts = [pool.submit(ingest, event) for event in (BIRD, SIGHTING, BIRD, SIGHTING)]
            for attempt in attempts:
                attempt.result(timeout=10)
        self.assertCountEqual([row.source for row in self.history()], ["bird", "sonar"])
        payload, = self.outbox()
        self.assertIn(payload["event"], (asdict(BIRD), asdict(SIGHTING)))

    def test_only_numbered_s_ranks_queue_official_pushes(self):
        for instance, rank in enumerate(("S", "SS", "100SS", "100A", "XS")):
            with self.engine.begin() as db:
                db.execute(update(Monster).where(Monster.id == 20).values(rank=rank))
            self.live(replace(SIGHTING, instance_id=instance))
            self.live(replace(BIRD, instance_id=instance))
        self.assertEqual(len(self.history()), 10)
        self.assertEqual(self.outbox(), [])
        with self.engine.begin() as db:
            db.execute(update(Monster).where(Monster.id == 20).values(rank="100S"))
        self.live(BIRD)
        self.assertEqual([p["event"] for p in self.outbox()], [asdict(BIRD)])

    def test_fates_resolve_without_monsters_and_skips_consume_no_claims(self):
        fate = replace(SIGHTING, kind="fate", target_id=1763, zone_id=813, map_x=None, map_y=None)
        bird = self.live(replace(fate, source="bird"))
        self.assertIn("大象", bird)
        self.assertIn("兽道诸神信仰：伪神降临", bird)
        self.assertIn("拉诺西亚", bird)
        self.assertIn("813", bird)
        sonar = self.live(fate)
        self.assertIn("兽道诸神信仰：伪神降临", sonar)
        self.assertNotIn("大象", sonar)
        self.assertIn("Unknown_Fate: 13150", self.live(replace(SIGHTING, kind="fate")))
        self.live(replace(SIGHTING, target_id=999999))
        self.live(replace(SIGHTING, world_id=999999))
        self.assertEqual(self.history(), [])
        self.assertEqual(self.outbox(), [])
        with self.engine.connect() as db:
            self.assertEqual(db.scalars(select(RelayDedup.key)).all(), [])

    def test_history_and_official_windows_expire_independently_without_sliding(self):
        def age_claims(seconds):
            with self.engine.begin() as db:
                db.execute(update(RelayDedup).values(
                    claimed_at=RelayDedup.claimed_at - timedelta(seconds=seconds)
                ))

        self.live(replace(SIGHTING, full_health=False))
        age_claims(3590)
        self.live(SIGHTING)
        self.assertEqual((len(self.history()), len(self.outbox())), (1, 1))
        age_claims(10)
        self.live(SIGHTING)
        self.assertEqual((len(self.history()), len(self.outbox())), (2, 1))
        age_claims(3590)
        self.live(SIGHTING)
        self.assertEqual((len(self.history()), len(self.outbox())), (2, 2))

    def test_failed_enqueue_rolls_back_history_and_both_claims(self):
        with self.engine.begin() as db:
            db.exec_driver_sql("ALTER TABLE relay_outbox ALTER COLUMN published_at SET NOT NULL")
        with self.assertRaises(IntegrityError):
            self.live(SIGHTING)
        self.assertEqual(self.history(), [])
        with self.engine.begin() as db:
            db.exec_driver_sql("ALTER TABLE relay_outbox ALTER COLUMN published_at DROP NOT NULL")
        self.live(SIGHTING)
        self.assertEqual((len(self.history()), len(self.outbox())), (1, 1))

    def test_concurrent_ingestion_has_one_history_and_one_push(self):
        start = Barrier(4, timeout=5)

        def ingest():
            start.wait()
            self.live(SIGHTING)

        with ThreadPoolExecutor(max_workers=4) as pool:
            attempts = [pool.submit(ingest) for _ in range(4)]
            for attempt in attempts:
                attempt.result(timeout=10)
        self.assertEqual((len(self.history()), len(self.outbox())), (1, 1))
