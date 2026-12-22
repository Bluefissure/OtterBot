import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import UTC, datetime
from io import BytesIO
from threading import Event
from unittest.mock import Mock, call, patch
from uuid import uuid4

from sqlalchemy import insert, select, update
from sqlalchemy.schema import CreateSchema, DropSchema

from qqbot.push_group import PushError
from backend.catalog import World
from backend.config import Settings
from backend.database import Base, make_engine
from backend.identity import HuntSubscription, OfficialGroup
from backend.relay_store import RelayOutbox
from backend.relay_worker import DeliveryWorker, RelayDelivery
from utils.hunt_relay.protocol import HuntEvent


WORLD_PK = 5_000_000_001
HUNT = HuntEvent(1044, 13156, 2, 21.98, 33.34, source="sonar", full_health=True)
MAP_URL = "https://api.ffxivsonar.com/render/map?mapid=818&flagx=22.0&flagy=33.3"
IMAGE = "![地图](https://example.invalid/map)"
A, B, C = "a" * 32, "b" * 32, "c" * 32


@unittest.skipUnless(os.getenv("OTTERBOT_TEST_POSTGRES") == "1", "Requires isolated PostgreSQL")
class RelayWorkerPostgresTests(unittest.TestCase):
    def setUp(self):
        engine = make_engine(Settings())
        self.addCleanup(engine.dispose)
        # Delivery commits on independent connections, including concurrent workers.
        schema = f"worker_{uuid4().hex}"
        with engine.begin() as db:
            db.execute(CreateSchema(schema))
        self.addCleanup(self.drop_schema, engine, schema)
        self.engine = engine.execution_options(schema_translate_map={None: schema})
        with self.engine.begin() as db:
            Base.metadata.create_all(db)
            world = insert(World).values(area_id=1, group_id=2, alter_names="[]")
            db.execute(world.values(id=WORLD_PK, name="测试服", world_id=1044))
            db.execute(world.values(id=1044, name="其他服", world_id=1045))

        self.download = self.enterContext(patch("backend.relay_worker.urlopen"))
        self.download.side_effect = lambda url, timeout: BytesIO(b"sonar-map")
        self.push = Mock(spec=["send", "image_markdown"])
        self.push.image_markdown.return_value = IMAGE

    @staticmethod
    def drop_schema(engine, schema):
        with engine.begin() as db:
            db.execute(DropSchema(schema, cascade=True))

    def subscribe(self, openid, *ranks, app_id="app", world_id=WORLD_PK, enabled=True):
        with self.engine.begin() as db:
            group_id = db.execute(insert(OfficialGroup).values(
                app_id=app_id, group_openid=openid,
            ).returning(OfficialGroup.id)).scalar_one()
            db.execute(insert(HuntSubscription), [
                dict(official_group_id=group_id, world_id=world_id, rank=rank, enabled=enabled)
                for rank in ranks
            ])

    def enqueue(self, event=HUNT, rank="100S"):
        payload = {
            "world_id": WORLD_PK, "rank": rank, "event": asdict(event), "server_name": "测试服",
            "name": "狩猎目标", "territory_name": "测试区域", "map_id": 818,
        }
        with self.engine.begin() as db:
            return db.execute(insert(RelayOutbox).values(payload=payload).returning(RelayOutbox.id)).scalar_one()

    def deliver(self, outbox_id, app_id="app"):
        DeliveryWorker(self.engine, app_id=app_id, push=self.push)(outbox_id)

    def test_only_enabled_app_world_and_rank_matches_receive_one_shared_map(self):
        self.subscribe(A, "100S")
        self.subscribe(B, "S")
        self.subscribe(C, "S", "100S")
        self.subscribe("d" * 32, "90S")
        self.subscribe("e" * 32, "S", enabled=False)
        self.subscribe("f" * 32, "S", world_id=HUNT.world_id)
        self.subscribe("1" * 32, "100S", app_id="other")

        def upload(stream, target):
            self.assertEqual(stream.read(), b"sonar-map")
            self.assertEqual(target, MAP_URL)
            return IMAGE

        self.push.image_markdown.side_effect = upload
        outbox_id = self.enqueue()
        self.deliver(outbox_id)
        self.deliver(outbox_id)
        self.assertEqual(self.download.call_args.args[0], MAP_URL)
        self.push.image_markdown.assert_called_once()
        markdown = f"**Sonar · S 级狩猎**\n测试服 · 狩猎目标\n测试区域 (22.0, 33.3) · 分线 2\n\n{IMAGE}"
        self.assertEqual(self.push.send.call_args_list, [call(group, markdown=markdown) for group in (A, B, C)])

    def test_same_event_in_distinct_outboxes_and_same_openid_in_other_app(self):
        self.subscribe(A, "S")
        self.subscribe(A, "S", app_id="other")
        event = replace(HUNT, instance_id=0)
        first = self.enqueue(event)
        self.deliver(first)
        self.deliver(first, app_id="other")
        self.deliver(self.enqueue(event))
        markdown = f"**Sonar · S 级狩猎**\n测试服 · 狩猎目标\n测试区域 (22.0, 33.3)\n\n{IMAGE}"
        self.assertEqual(self.push.send.call_args_list, [call(A, markdown=markdown)] * 3)

    def test_ineligible_snapshots_and_empty_audience_skip_image_and_push(self):
        self.subscribe(A, "S", "SS", "AS", "100A", "100S")
        for event in (replace(HUNT, source="bird"), replace(HUNT, kind="fate"), replace(HUNT, full_health=False)):
            self.deliver(self.enqueue(event))
        for rank in ("S", "SS", "AS", "100A"):
            self.deliver(self.enqueue(rank=rank))
        self.deliver(self.enqueue(), app_id="other")
        self.download.assert_not_called()
        self.push.send.assert_not_called()

    def test_concurrent_redelivery_during_send_does_not_duplicate_either_group(self):
        self.subscribe(A, "S")
        self.subscribe(B, "S")
        outbox_id = self.enqueue()
        sending, release = Event(), Event()

        def send(group, *, markdown):
            if group == A:
                sending.set()
                self.assertTrue(release.wait(5))

        self.push.send.side_effect = send
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.deliver, outbox_id)
            try:
                self.assertTrue(sending.wait(5))
                # The competing worker must wait until the first outcome is known.
                with ThreadPoolExecutor(max_workers=1) as other:
                    second = other.submit(self.deliver, outbox_id)
                    release.set()
                    second.result(timeout=5)
            finally:
                release.set()
            first.result(timeout=5)
        self.assertEqual([c.args[0] for c in self.push.send.call_args_list], [A, B])

    def test_rejection_does_not_starve_later_groups_and_only_rejected_group_retries(self):
        for group in (A, B, C):
            self.subscribe(group, "S")
        outbox_id = self.enqueue()
        self.push.send.side_effect = ["ok", PushError("rejected"), "ok", "ok"]
        with self.assertRaisesRegex(PushError, "rejected"):
            self.deliver(outbox_id)
        self.deliver(outbox_id)
        self.deliver(outbox_id)
        self.assertEqual([c.args[0] for c in self.push.send.call_args_list], [A, B, C, B])

    def test_duplicate_queue_messages_cannot_reset_rejection_limit(self):
        self.subscribe(A, "S")
        outbox_id = self.enqueue()
        self.push.send.side_effect = PushError("rejected")
        for _ in range(3):
            with self.assertRaises(PushError):
                self.deliver(outbox_id)
        self.deliver(outbox_id)
        self.assertEqual(self.push.send.call_count, 3)

    def test_unsubscribe_during_upload_prevents_send(self):
        self.subscribe(A, "S")

        def disable(*args):
            with self.engine.begin() as db:
                db.execute(update(HuntSubscription).values(enabled=False))
            return IMAGE

        self.push.image_markdown.side_effect = disable
        self.deliver(self.enqueue())
        self.push.send.assert_not_called()

    def test_image_upload_timeout_before_send_is_retryable(self):
        self.subscribe(A, "S")
        outbox_id = self.enqueue()
        self.push.image_markdown.side_effect = [TimeoutError("upload"), IMAGE]
        with self.assertRaisesRegex(TimeoutError, "upload"):
            self.deliver(outbox_id)
        self.push.send.assert_not_called()
        self.deliver(outbox_id)
        self.push.send.assert_called_once()

    def test_uncertain_send_remains_for_review_even_when_stale(self):
        self.subscribe(A, "S")
        self.subscribe(B, "S")
        outbox_id = self.enqueue()
        self.push.send.side_effect = [TimeoutError("unknown"), "ok"]
        with self.assertRaisesRegex(TimeoutError, "unknown"):
            self.deliver(outbox_id)
        with self.engine.begin() as db:
            db.execute(update(RelayDelivery).values(claimed_at=datetime(2000, 1, 1, tzinfo=UTC)))
        self.deliver(outbox_id)
        self.assertEqual([c.args[0] for c in self.push.send.call_args_list], [A, B])
        with self.engine.connect() as db:
            confirmed = db.execute(select(OfficialGroup.group_openid, RelayDelivery.sent_at.is_not(None))
                                   .join(RelayDelivery).order_by(OfficialGroup.id)).all()
        self.assertEqual(confirmed, [(A, False), (B, True)])
