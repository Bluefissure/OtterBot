import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import UTC, datetime
from io import BytesIO
from threading import Event
from time import time
from unittest.mock import Mock, call, patch
from uuid import uuid4

import requests
from PIL import Image
from sqlalchemy import insert, select, update
from sqlalchemy.schema import CreateSchema, DropSchema

from qqbot.push_group import GroupPush, PushError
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
TEXT = "**Sonar · S 级狩猎**\n测试服 · 狩猎目标\n测试区域 (22.0, 33.3) · 分线 2"
BIRD = replace(HUNT, source="bird", full_health=False, zone_id=134)
BIRD_TEXT = TEXT.replace("Sonar", "银山雀")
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

        self.download = self.enterContext(patch("backend.relay_worker.requests.get"))
        response = requests.Response()
        response.status_code = 200
        response._content = b"sonar-map"
        response._content_consumed = True
        cache = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, BIRD_MAP_CACHE_DIR=cache))
        self.download.return_value = response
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

        return group_id

    def enqueue(self, event=HUNT, rank="100S", *, queued_at=None, legacy=False):
        payload = {
            "world_id": WORLD_PK, "rank": rank, "event": asdict(event), "server_name": "测试服",
            "name": "狩猎目标", "territory_name": "测试区域", "map_id": 818,
        }
        with self.engine.begin() as db:
            if not legacy:
                payload["queued_at"] = time() if queued_at is None else queued_at
            return db.execute(insert(RelayOutbox).values(payload=payload).returning(RelayOutbox.id)).scalar_one()

    def deliver(self, outbox_id, app_id="app"):
        DeliveryWorker(self.engine, app_id=app_id, push=self.push, after_outbox_id=0)(outbox_id)

    def test_cutover_filters_before_upload_and_claim_even_with_new_subscriptions(self):
        group = self.subscribe(A, "S")
        old = self.enqueue(queued_at=time())
        worker = DeliveryWorker(self.engine, app_id="app", push=self.push, after_outbox_id=old)
        second = self.subscribe(B, "S")
        worker(old)
        worker(self.enqueue(legacy=True))
        worker(self.enqueue(queued_at=time() - 301))
        worker(self.enqueue(queued_at=time() + 60))
        self.download.assert_not_called()
        current = self.enqueue(queued_at=time())
        worker(current)
        worker(current)
        self.assertEqual([c.args[0] for c in self.push.send.call_args_list], [A, B])
        self.push.image_markdown.assert_called_once()
        with self.engine.connect() as db:
            self.assertCountEqual(db.execute(select(RelayDelivery.outbox_id, RelayDelivery.official_group_id)).all(),
                                  [(current, group), (current, second)])

    def test_cutover_expires_during_upload_and_before_retry(self):
        self.subscribe(A, "S")
        worker = DeliveryWorker(self.engine, app_id="app", push=self.push, after_outbox_id=0)
        with patch("backend.relay_worker.time", side_effect=[100, 400]):
            worker(self.enqueue(queued_at=100))
        self.push.send.assert_not_called()
        current = self.enqueue(queued_at=100)
        self.push.send.side_effect = PushError("rejected")
        with patch("backend.relay_worker.time", return_value=101), self.assertRaises(PushError):
            worker(current)
        with patch("backend.relay_worker.time", return_value=400):
            worker(current)
        self.push.send.assert_called_once()

    def test_first_send_cannot_authorize_later_unsubscribed_group(self):
        self.subscribe(A, "S")
        second = self.subscribe(B, "S")
        self.subscribe(C, "100S")

        def unsubscribe(group, *, markdown):
            if group == A:
                with self.engine.begin() as db:
                    db.execute(update(HuntSubscription).where(
                        HuntSubscription.official_group_id == second,
                    ).values(enabled=False))

        self.push.send.side_effect = unsubscribe
        self.deliver(self.enqueue())
        self.assertEqual([c.args[0] for c in self.push.send.call_args_list], [A, C])
        self.push.image_markdown.assert_called_once()

    def test_expiry_after_unknown_send_preserves_failure_and_stops_next_group(self):
        self.subscribe(A, "S")
        self.subscribe(B, "S")
        current = self.enqueue(queued_at=100)
        with patch("backend.relay_worker.time", return_value=399) as clock:
            def timeout(group, *, markdown):
                clock.return_value = 400
                raise TimeoutError("unknown")

            self.push.send.side_effect = timeout
            with self.assertRaisesRegex(TimeoutError, "unknown"):
                self.deliver(current)
            self.deliver(current)
        self.assertEqual([c.args[0] for c in self.push.send.call_args_list], [A])

    def test_only_enabled_app_world_and_rank_matches_receive_one_shared_map(self):
        self.subscribe(A, "100S")
        self.subscribe(B, "S")
        self.subscribe(C, "S", "100S")
        self.subscribe("d" * 32, "90S")
        self.subscribe("e" * 32, "S", enabled=False)
        self.subscribe("f" * 32, "S", world_id=HUNT.world_id)
        self.subscribe("1" * 32, "100S", app_id="other")

        def upload(stream):
            self.assertEqual(stream.read(), b"sonar-map")
            return IMAGE

        self.push.image_markdown.side_effect = upload
        outbox_id = self.enqueue()
        self.deliver(outbox_id)
        self.deliver(outbox_id)
        self.download.assert_called_once()
        self.assertEqual(self.download.call_args.args, (MAP_URL,))
        options = self.download.call_args.kwargs
        self.assertTrue(0 < options["timeout"] <= 15)
        self.assertTrue(options["verify"])
        self.assertFalse(options["allow_redirects"])
        self.push.image_markdown.assert_called_once()
        markdown = f"**Sonar · S 级狩猎**\n测试服 · 狩猎目标\n测试区域 (22.0, 33.3) · 分线 2\n\n{IMAGE}"
        self.assertEqual(self.push.send.call_args_list, [call(group, markdown=markdown) for group in (A, B, C)])

    def test_map_http_errors_and_redirects_send_only_text(self):
        self.subscribe(A, "S")
        response = self.download.return_value
        response.url = MAP_URL
        response.reason = "sensitive"
        response.headers["Location"] = "https://other.invalid/sensitive"
        for status in (301, 302, 307, 308, 403, 503):
            response.status_code = status
            with self.subTest(status=status), self.assertLogs("backend.relay_worker") as logs:
                self.deliver(self.enqueue())
                self.push.send.assert_called_once_with(A, markdown=TEXT)
                self.push.send.reset_mock()
                self.assertIn(f"stage=download status={status}", logs.output[0])
                self.assertNotIn("sensitive", logs.output[0])
                self.assertNotIn(MAP_URL, logs.output[0])
        self.download.side_effect = requests.exceptions.SSLError("sensitive")
        with self.assertLogs("backend.relay_worker") as logs:
            self.deliver(self.enqueue())
        self.assertIn("stage=download status=None error=SSLError", logs.output[0])
        self.assertNotIn("sensitive", logs.output[0])
        self.push.image_markdown.assert_not_called()
        self.push.send.assert_called_once_with(A, markdown=TEXT)

    def test_valid_map_reaches_original_image_relay_and_markdown(self):
        self.subscribe(A, "S")
        outbox_id = self.enqueue()
        with BytesIO() as png:
            Image.new("RGB", (2, 1)).save(png, format="PNG")
            self.download.return_value._content = png.getvalue()
        with patch.dict(os.environ, QQ_APP_ID="app", QQ_APP_SECRET="synthetic",
                        QBOT_RELAY_URL="https://relay.invalid", QBOT_RELAY_TOKEN="synthetic"), \
                patch("qqbot.push_group.requests.Session") as session:
            self.push.image_markdown.side_effect = GroupPush(environment=True).image_markdown
            relay = session.return_value.__enter__.return_value
            relay.post.return_value.status_code = 403
            with self.assertLogs("backend.relay_worker") as logs:
                self.deliver(outbox_id)
            self.assertIn("stage=image_relay status=403", logs.output[0])
            relay.post.assert_called_once()
            self.push.send.assert_called_once_with(A, markdown=TEXT)
            self.push.send.reset_mock()
            relay.post.return_value.status_code = 200
            filename = "a" * 64 + ".png"
            relay.post.return_value.json.return_value = {"file": filename}
            self.deliver(self.enqueue())
            self.assertEqual(relay.post.call_args.args[0], "https://relay.invalid/image")
            self.assertTrue(relay.post.call_args.kwargs["json"]["base64"].startswith("data:image/png;base64,"))
            self.push.send.assert_called_once()
            relay.get.assert_not_called()
            markdown = self.push.send.call_args.kwargs["markdown"]
            self.assertEqual(markdown.split("\n\n")[-1], f"![图片 #2px #1px](https://relay.invalid/image?file={filename})")
            self.assertNotIn(MAP_URL, markdown)

    def test_broken_sonar_image_never_reaches_relay(self):
        self.subscribe(A, "S")
        with patch.dict(os.environ, QQ_APP_ID="app", QQ_APP_SECRET="synthetic",
                        QBOT_RELAY_URL="https://relay.invalid", QBOT_RELAY_TOKEN="synthetic"), \
                patch("qqbot.push_group.requests.Session") as session:
            self.push.image_markdown.side_effect = GroupPush(environment=True).image_markdown
            with self.assertLogs("backend.relay_worker"):
                self.deliver(self.enqueue())
            session.assert_not_called()
        self.push.send.assert_called_once_with(A, markdown=TEXT)

    def test_bird_renders_once_per_event_from_cached_assets_without_font(self):
        self.subscribe(A, "S")
        base = "https://nest.garlandtools.cn/catalog/"
        assets = {
            base + "territory.json": json.dumps({"data": [
                {"id": 134, "map": {"image": "s1f100", "sizeFactor": 100}},
            ]}).encode(),
            base + "mapmarker.json": json.dumps({"data": [{"mapImage": "s1f100", "markers": [
                {"x": 5, "y": 5, "dataType": 3, "icon": 60453, "name": {"chs": "测试"}},
            ]}]}).encode(),
        }
        for path, color in (("maps/1024/s1f100.png", "black"), ("mapicons/ori/60561.png", "red"),
                            ("mapicons/ori/60453.png", "green")):
            with BytesIO() as png:
                Image.new("RGB", (32, 32), color).save(png, "PNG")
                assets[base + path] = png.getvalue()

        def download(url, **kwargs):
            self.assertFalse(kwargs["allow_redirects"])
            self.assertTrue(kwargs["verify"])
            self.assertTrue(0 < kwargs["timeout"] <= 5)
            response = requests.Response()
            response.status_code = 200
            response._content = assets[url]
            response._content_consumed = True
            return response

        def upload(stream):
            with Image.open(stream) as image:
                self.assertEqual(image.size, (1024, 1024))
                pixel = image.getpixel((524, 808))
                assert isinstance(pixel, tuple)
                red, green, blue = pixel
                self.assertGreater(red, green + blue)
            return IMAGE

        self.download.side_effect = download
        self.push.image_markdown.side_effect = upload
        worker = DeliveryWorker(self.engine, app_id="app", push=self.push, after_outbox_id=0)
        with patch("utils.hunt_relay.map_image.FONT_PATH") as font:
            font.is_file.return_value = False
            worker(self.enqueue(BIRD))
            worker(self.enqueue(BIRD))
        self.assertCountEqual([c.args[0] for c in self.download.call_args_list], assets)
        self.assertEqual(self.push.send.call_args_list, [call(A, markdown=BIRD_TEXT + "\n\n" + IMAGE)] * 2)

    def test_no_bird_zone_or_redirect_never_falls_through_to_sonar(self):
        self.subscribe(A, "S")
        self.download.return_value.status_code = 302
        self.download.return_value.headers["Location"] = "https://other.invalid/sensitive"
        with self.assertLogs(level="WARNING") as logs:
            self.deliver(self.enqueue(replace(BIRD, zone_id=None)))
            self.deliver(self.enqueue(BIRD))
        self.assertNotIn("sensitive", str(logs.output))
        self.download.assert_called_once()
        self.assertEqual(self.download.call_args.args, ("https://nest.garlandtools.cn/catalog/territory.json",))
        self.assertFalse(self.download.call_args.kwargs["allow_redirects"])
        self.push.image_markdown.assert_not_called()
        self.assertEqual(self.push.send.call_args_list, [call(A, markdown=BIRD_TEXT)] * 2)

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
        for event in (replace(HUNT, source="other"), replace(HUNT, kind="fate"), replace(HUNT, full_health=False)):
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

    def test_image_upload_timeout_sends_text_once_even_if_outbox_is_retried(self):
        self.subscribe(A, "S")
        outbox_id = self.enqueue()
        self.push.image_markdown.side_effect = TimeoutError("sensitive")
        with self.assertLogs("backend.relay_worker") as logs:
            self.deliver(outbox_id)
        self.assertNotIn("sensitive", str(logs.output))
        self.deliver(outbox_id)
        self.push.image_markdown.assert_called_once()
        self.push.send.assert_called_once_with(A, markdown=TEXT)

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
