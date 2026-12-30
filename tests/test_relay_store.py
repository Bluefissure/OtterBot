import argparse
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import timedelta
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine, event, insert, select, update
from sqlalchemy.exc import IntegrityError

from backend import relay
from backend.catalog import HuntHistory, Monster, Territory, World
from backend.config import Settings
from backend.database import Base, make_engine, session_scope
from backend.fate_audit import reconcile
from backend.fate_catalog import CATALOG
from backend.fate_store import FateOccurrence, Observation, record
from backend.relay_store import RelayDedup, RelayOutbox, RelayStore
from utils.hunt_relay.protocol import FateEvent, HuntEvent


SIGHTING = HuntEvent(1044, 13150, 1, 21.98, 33.34, source="sonar", full_health=True)
BIRD = HuntEvent(1044, 13150, 1, 18.12, 25.45, datacenter_id=101, zone_id=1190)
WORLD_PK = 5_000_000_001


class ReceiverTests(unittest.TestCase):
    def test_each_fate_category_has_a_final_and_a_canonical_target(self):
        targets = {item["target_id"] for item in CATALOG.values()}
        self.assertEqual(len(targets), 12)
        self.assertEqual(targets, {item["target_id"] for item in CATALOG.values() if item["final"]})
        self.assertTrue(targets.issubset(CATALOG))
        self.assertEqual(CATALOG[506]["name"], "受伤的魔兽——贝希摩斯")
        self.assertNotEqual(CATALOG[196]["zone"], CATALOG[207]["zone"])

    def test_audit_denial_or_redirect_never_follows_external_destination(self):
        from backend.fate_audit import run_audit

        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        for status in (403, 429, 302):
            with self.subTest(status=status), patch("backend.fate_audit.HTTPSConnection") as connect, \
                    self.assertLogs("backend.fate_audit", "WARNING"):
                response = connect.return_value.getresponse.return_value
                response.status = status
                stop = Event()
                if status == 302:
                    connect.return_value.request.side_effect = lambda *a, **kw: stop.set()
                run_audit(engine, stop, 3600)
                self.assertEqual(connect.call_count, 1)
                self.assertEqual(connect.call_args.args[0], "nest.garlandtools.cn")
                response.read.assert_not_called()

    def test_bird_audit_only_on_explicit_opt_in_and_fates_enabled(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        args = argparse.Namespace(config=None, source="bird", duration=None, enqueue=False)
        for disabled, hunts_only, interval, expected in (("0", "0", "0", False), ("0", "1", "3600", False),
                                                         ("1", "0", "3600", False), ("0", "0", "3600", True)):
            with patch.dict(os.environ, FATE_DISABLED=disabled, BIRD_HUNTS_ONLY=hunts_only,
                            FATE_AUDIT_SECONDS=interval), patch.object(relay, "Thread") as thread, \
                    patch.object(relay, "load_settings", return_value=SimpleNamespace(mqtt={})), \
                    patch("utils.hunt_relay.transport.MqttListener") as listener:
                relay.receive(engine, args)
                self.assertEqual(listener.call_args.kwargs["include_fates"], disabled == hunts_only == "0")
                self.assertEqual(thread.return_value.start.called, expected)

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

    def fates(self):
        with self.engine.connect() as db:
            return db.execute(select(FateOccurrence.__table__).order_by(FateOccurrence.first_seen)).all()

    def test_fates_resolve_without_monsters_and_unknown_events_consume_no_claims(self):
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
        row, = self.fates()
        self.assertEqual((row.source, row.status, row.world_id), ("bird,sonar", "active", 1044))
        task, = self.outbox()
        self.assertEqual(task["occurrence_id"], str(row.id))
        with self.engine.connect() as db:
            self.assertEqual(db.scalars(select(RelayDedup.key)).all(), [f"official:fate:{row.id}"])

    def test_concurrent_fate_restart_completion_and_late_sighting(self):
        event = FateEvent(1044, 1922, 1, None, None, progress=99)
        barrier = Barrier(2)

        def ingest(source):
            barrier.wait(timeout=5)
            self.live(replace(event, source=source))

        with ThreadPoolExecutor(2) as pool:
            list(pool.map(ingest, ["bird", "sonar"]))
        fresh, = self.fates()
        self.assertEqual((fresh.progress, fresh.source), (99, "bird,sonar"))
        self.assertIsNotNone(fresh.alerted_at)
        restarted = RelayStore(self.engine, shadow=False)
        restarted(replace(event, progress=100))
        restarted(event)
        closed, = self.fates()
        self.assertEqual((closed.id, closed.progress, closed.status), (fresh.id, 100, "completed"))
        self.assertIsNotNone(closed.ended_at)
        self.assertEqual(len(self.outbox()), 1)

    def test_fate_scope_stage_shadow_and_no_completion_push(self):
        event = FateEvent(1044, 505, 1, None, None, progress=1)
        self.live(event)
        final = replace(event, target_id=506)
        self.live(final)
        self.live(replace(final, instance_id=2))
        self.live(replace(final, world_id=1045))
        self.live(replace(final, instance_id=3, progress=100))
        RelayStore(self.engine)(replace(final, instance_id=4))
        rows = self.fates()
        self.assertEqual(len(rows), 6)
        self.assertEqual({(r.world_id, r.instance, r.fate_id) for r in rows if r.alerted_at},
                         {(1044, 1, 506), (1044, 2, 506), (1045, 1, 506)})
        self.assertEqual(len(self.outbox()), 3)

    def test_snapshot_then_first_live_and_expired_sighting(self):
        report = Observation(1044, 506, 1, 'bird-http', 1000, 1020, 99, None, None)
        with session_scope(self.engine) as db:
            record(db, report, live=False)
            real = replace(report, source='bird')
            record(db, real, live=True)
            record(db, real, live=True)
            record(db, replace(real, instance=3, ends_at=1020), live=True)
        self.assertEqual(len(self.outbox()), 1)
        self.assertEqual([r.instance for r in self.fates() if r.alerted_at], [1])

    def test_audit_resume_after_page_failure(self):
        empty = {'results': []}
        page = {'results': [{}], 'hasMore': True}
        with patch('backend.fate_audit._get', side_effect=[empty, page, TimeoutError(), empty, empty]) as get:
            with self.assertRaises(TimeoutError):
                reconcile(self.engine, Event(), 3600)
            reconcile(self.engine, Event(), 3600)
            self.assertEqual(get.call_args_list[2], get.call_args_list[4])
            self.assertEqual(get.call_args.kwargs['offset'], 1)

    def test_unknown_line_merges_only_with_unique_candidate_in_either_order(self):
        unknown = FateEvent(1044, 1871, 0, None, None, progress=10)
        known = replace(unknown, instance_id=2, source="sonar")
        self.live(unknown)
        self.live(known)
        self.live(replace(known, world_id=1045))
        self.live(replace(unknown, world_id=1045))
        self.assertEqual(sorted((r.world_id, r.instance, r.source) for r in self.fates()),
                         [(1044, 2, "bird,sonar"), (1045, 2, "bird,sonar")])
        self.assertEqual(len(self.outbox()), 2)
        self.live(replace(known, instance_id=1))
        for _ in range(3):
            RelayStore(self.engine, shadow=False)(unknown)
        self.assertEqual(sorted(r.instance for r in self.fates() if r.world_id == 1044), [0, 1, 2])
        self.assertEqual(len(self.outbox()), 4)

    def test_history_before_live_and_late_failure_cannot_reopen_or_override_completion(self):
        history = Observation(1044, 1432, 0, "bird-http", 1000, 1210, 100, None, None,
                              started_at=999, ended_at=1200, observation_id=77, status="completed")
        with session_scope(self.engine) as db:
            record(db, history, live=False)
            record(db, Observation(1044, 1432, 1, "sonar", 1220, 1220, 75, None, None), live=True)
            record(db, replace(history, status="failed", ended_at=1300, progress=30), live=False)
        row, = self.fates()
        self.assertEqual((row.status, row.progress, row.ended_at, row.instance), ("completed", 100, 1200, 1))
        self.assertEqual(self.outbox(), [])

    def test_different_verified_starts_and_recovery_after_long_gap(self):
        report = Observation(1044, 1922, 1, "bird", 1000, 1000, 1, None, None, started_at=900)
        with session_scope(self.engine) as db:
            record(db, report, live=True)
            record(db, replace(report, first_seen=1200, last_seen=1200, started_at=1150), live=True)
            after_gap = replace(report, first_seen=9000, last_seen=9000, started_at=None)
            record(db, after_gap, live=True)
            record(db, after_gap, live=True)
        self.assertEqual([r.started_at for r in self.fates()], [900, 1150, None])
        self.assertEqual(len(self.outbox()), 3)

    def test_http_recovery_is_idempotent_missing_never_overrides_completion(self):
        now = 1_800_000_000
        base = dict(type="fate", worldId="1044", rawId="1922", instance="1", progress=42,
                    firstSeenAt=(now-100)*1000, lastUpdated=(now-10)*1000, isFinished=False,
                    startedAt=(now-120)*1000, endsAt=(now+30)*1000, x="12.5", y="19")
        missing = dict(base, isFinished=True, observationId=9, endedAt=now*1000, endedReason="missing")
        history = dict(missing, instance="2", observationId=10, endedReason="completed")
        replies = [{"results": [base, {"type": "fate", "isFinished": False}]},
                   {"results": [missing], "hasMore": True}, {"results": [history]}]
        with patch("backend.fate_audit._get", side_effect=replies * 2), patch("backend.fate_audit.time", return_value=now):
            reconcile(self.engine, Event(), 3600)
            unknown, = [r for r in self.fates() if r.instance == 1]
            self.assertEqual((unknown.status, unknown.ended_at, unknown.x), ("unknown", None, 12.5))
            with patch("backend.relay_store.time", return_value=now+1):
                self.live(FateEvent(1044, 1922, 1, None, None, progress=100))
            reconcile(self.engine, Event(), 3600)
        self.assertEqual({(r.observation_id, r.status, r.ended_at) for r in self.fates()},
                         {(9, "completed", now+1), (10, "completed", now)})
        self.assertEqual(self.outbox(), [])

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
