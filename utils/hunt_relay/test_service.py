import hashlib
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

from utils.hunt_relay.official import OfficialSender
from utils.hunt_relay.protocol import HuntEvent
from utils.hunt_relay.service import Deduplicator, HuntRelay


class MemoryRedis:
    def __init__(self):
        self.values = {}
        self.lock = threading.Lock()
        self.calls = []

    def set(self, key, value, *, nx=False, ex=None):
        with self.lock:
            self.calls.append((key, value, nx, ex))
            if nx and key in self.values:
                return None
            self.values[key] = value
            return True


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.event = HuntEvent(1044, 13150, 0, 21.98, 33.34, datacenter_id=101)
        self.redis = MemoryRedis()
        self.repo = Mock()
        self.repo.resolve.return_value = SimpleNamespace(event=self.event, server_name="幻影群岛", name="测试狩猎")
        self.group = Mock()
        self.guild = Mock()
        self.service = HuntRelay(self.repo, self.redis, group_sender=self.group,
                                 guild_sender=self.guild)

    def test_duplicate_events_record_and_notify_each_target_once(self):
        self.service(self.event)
        self.service(self.event)
        self.repo.record.assert_called_once()
        self.group.send.assert_called_once()
        self.guild.send.assert_called_once()
        self.assertEqual(set(self.redis.values.values()),
                         {"1044_13150_0", "BIRD:1044_13150_0", "GUILD:1044_13150_0"})
        for key, value, nx, expiry in self.redis.calls:
            self.assertEqual(key, hashlib.md5(value.encode()).hexdigest())
            self.assertEqual((nx, expiry), (True, 3600))

    def test_existing_sonar_keys_suppress_notifications_but_not_bird_log(self):
        for key in ("1044_13150_0", "GUILD:1044_13150_0"):
            self.redis.values[hashlib.md5(key.encode()).hexdigest()] = key
        self.service(self.event)
        self.repo.record.assert_called_once()
        self.group.send.assert_not_called()
        self.guild.send.assert_not_called()

    def test_concurrent_claims_have_one_winner(self):
        dedup = Deduplicator(self.redis)
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: dedup.claim("1044_13150_0"), range(32)))
        self.assertEqual(sum(results), 1)

    def test_dry_run_and_unknown_monster_do_not_write_or_send(self):
        self.service.dry_run = True
        self.service(self.event)
        self.service.dry_run = False
        self.repo.resolve.return_value = None
        self.service(self.event)
        self.assertEqual(self.redis.calls, [])
        self.repo.record.assert_not_called()
        self.group.send.assert_not_called()
        self.guild.send.assert_not_called()

    def test_group_failure_does_not_block_guild_and_connections_are_closed(self):
        self.group.send.side_effect = RuntimeError("group unavailable")
        with self.assertLogs("utils.hunt_relay.service", level="ERROR"):
            self.service(self.event)
        self.guild.send.assert_called_once()
        self.assertEqual(self.repo.close_connections.call_count, 2)

    def test_guild_only_does_not_create_bird_hunt_log(self):
        service = HuntRelay(self.repo, self.redis, guild_sender=self.guild)
        service(self.event)
        self.repo.record.assert_not_called()
        self.guild.send.assert_called_once()
        self.assertEqual(list(self.redis.values.values()), ["GUILD:1044_13150_0"])

    def test_sources_share_legacy_delivery_but_keep_independent_hunt_logs(self):
        self.service(self.event)
        self.service(replace(self.event, source="sonar", datacenter_id=None))
        self.assertEqual(self.repo.record.call_count, 2)
        self.group.send.assert_called_once()
        self.guild.send.assert_called_once()
        self.assertEqual(set(self.redis.values.values()), {
            "1044_13150_0", "GUILD:1044_13150_0", "BIRD:1044_13150_0", "SONAR:1044_13150_0",
        })

    def test_fate_routes_to_legacy_destinations_without_creating_a_hunt_log(self):
        fate = replace(self.event, source="sonar", kind="fate", target_id=1922, zone_id=123)
        self.service(fate)
        self.service(fate)
        self.repo.record.assert_not_called()
        self.group.send.assert_called_once()
        self.guild.send.assert_called_once()
        self.assertEqual(set(self.redis.values.values()), {"1044_1922_0", "GUILD:1044_1922_0"})

    def test_bird_fate_deduplicates_with_sonar_and_never_claims_guild(self):
        bird = replace(self.event, kind="fate", target_id=1922, zone_id=1192, map_x=None, map_y=None)
        self.service(bird)
        self.group.send.assert_called_once()
        self.guild.send.assert_not_called()
        self.assertEqual(set(self.redis.values.values()), {"1044_1922_0"})

        sonar = replace(bird, source="sonar", map_x=21.0, map_y=22.0)
        self.service(sonar)
        self.group.send.assert_called_once()
        self.guild.send.assert_called_once()
        self.repo.record.assert_not_called()
        self.assertEqual(set(self.redis.values.values()), {"1044_1922_0", "GUILD:1044_1922_0"})

    def test_bird_fate_without_coordinates_can_be_previewed_safely(self):
        self.service.dry_run = True
        bird = replace(self.event, kind="fate", target_id=1922, zone_id=1192, map_x=None, map_y=None)
        with self.assertLogs("utils.hunt_relay.service") as logs:
            self.service(bird)
        self.assertIn("bird fate/", logs.output[0])
        self.assertFalse(self.redis.calls)
        self.group.send.assert_not_called()
        self.guild.send.assert_not_called()
        self.repo.record.assert_not_called()

    def test_official_only_filters_events_and_does_not_cooldown_distinct_hunts(self):
        push = Mock()
        push.image_markdown.return_value = "![map](https://example.invalid/map)"
        sender = OfficialSender(push, "test-group", {1044, 1045})
        relay = HuntRelay(self.repo, self.redis, official_sender=sender)
        event = replace(self.event, source="sonar", full_health=True)
        self.repo.resolve.side_effect = lambda current: SimpleNamespace(
            event=current, rank="100S", server_name="幻影群岛", name="测试狩猎",
            territory_name="地图", image_bytes=b"map",
        )
        for pending in (
            self.event,
            replace(event, kind="fate"),
            replace(event, world_id=1046),
            replace(event, full_health=False),
        ):
            relay(pending)
        push.send.assert_not_called()

        for pending in (event, replace(event, world_id=1045), replace(event, instance_id=1)):
            relay(pending)
            relay(pending)
        self.assertEqual(push.send.call_count, 3)
        self.assertIn("分线 1", push.send.call_args.kwargs["markdown"])
        self.assertTrue(push.send.call_args.kwargs["markdown"].endswith("\n\n![map](https://example.invalid/map)"))
        self.repo.record.assert_not_called()
        self.assertEqual(set(self.redis.values), {
            "qq-official:sonar:test-group:hunt:1044_13150_0",
            "qq-official:sonar:test-group:hunt:1045_13150_0",
            "qq-official:sonar:test-group:hunt:1044_13150_1",
        })
