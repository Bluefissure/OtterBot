import hashlib
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

from utils.bird.protocol import HuntEvent
from utils.bird.service import BirdService, Deduplicator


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
        self.event = HuntEvent(101, 1044, 13150, 0, 2198, 3334)
        self.redis = MemoryRedis()
        self.repo = Mock()
        self.repo.resolve.return_value = SimpleNamespace(server_name="幻影群岛", monster_name="测试狩猎")
        self.group = Mock()
        self.guild = Mock()
        self.service = BirdService(self.repo, self.redis, group_sender=self.group,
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
        with self.assertLogs("utils.bird.service", level="ERROR"):
            self.service(self.event)
        self.guild.send.assert_called_once()
        self.assertEqual(self.repo.close_connections.call_count, 2)

    def test_guild_only_does_not_create_bird_hunt_log(self):
        service = BirdService(self.repo, self.redis, guild_sender=self.guild)
        service(self.event)
        self.repo.record.assert_not_called()
        self.guild.send.assert_called_once()
        self.assertEqual(list(self.redis.values.values()), ["GUILD:1044_13150_0"])

    def test_special_fate_uses_sonar_group_key_and_never_writes_a_hunt_log(self):
        event = replace(self.event, kind="fate", monster_key=1922, x=None, y=None)
        self.service(event)
        self.service(event)
        self.group.send.assert_called_once()
        self.guild.send.assert_not_called()
        self.repo.record.assert_not_called()
        self.assertEqual(list(self.redis.values.values()), ["1044_1922_0"])
