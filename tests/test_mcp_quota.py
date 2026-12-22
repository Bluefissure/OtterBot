import asyncio
import os
import unittest
from contextlib import AsyncExitStack
from unittest.mock import AsyncMock
from uuid import uuid4

from redis.asyncio import Redis
from redis.exceptions import ConnectionError

from backend.mcp_quota import QuotaExceeded, _keys, quota


class QuotaTests(unittest.IsolatedAsyncioTestCase):
    async def test_store_failure_never_admits_work(self):
        redis = AsyncMock()
        redis.execute_command.side_effect = ConnectionError("unavailable")
        with self.assertRaises(ConnectionError):
            async with quota(redis, uuid4(), "standard"):
                self.fail("Admitted without Redis")

    async def test_invalid_tier_or_cost_cannot_bypass_limits(self):
        redis = AsyncMock()
        redis.execute_command.return_value = 0
        for tier, cost in (("unknown", 1), ("standard", 0), ("partner", -1), ("internal", True)):
            with self.subTest(tier=tier, cost=cost), self.assertRaises(ValueError):
                async with quota(redis, uuid4(), tier, cost):
                    self.fail("Admitted invalid quota request")


@unittest.skipUnless(os.getenv("OTTERBOT_TEST_REDIS_URL"), "Requires isolated Redis")
class RedisQuotaTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.redis = Redis.from_url(os.environ["OTTERBOT_TEST_REDIS_URL"])
        self.addAsyncCleanup(self.redis.aclose)

    def new_app(self):
        client_id = uuid4()
        self.addAsyncCleanup(self.redis.execute_command, "DEL", *_keys(client_id))
        return client_id

    async def test_weighted_limits_and_rejections_do_not_spend_points(self):
        for tier, per_minute, per_day in (
            ("standard", 30, 2_000), ("partner", 120, 20_000), ("internal", 600, 100_000),
        ):
            with self.subTest(tier=tier):
                app = self.new_app()
                minute, day, leases = _keys(app)
                await self.redis.execute_command("MSET", minute, per_minute - 2, day, per_day - 3)
                with self.assertRaises(QuotaExceeded) as error:
                    async with quota(self.redis, app, tier, cost=3):
                        self.fail("Exceeded minute points")
                self.assertIsInstance(error.exception.retry_after, int)
                self.assertIn(error.exception.retry_after, range(1, 61))
                async with quota(self.redis, app, tier, cost=2):
                    self.assertEqual(int(await self.redis.execute_command("GET", day)), per_day - 1)
                    self.assertIn(await self.redis.execute_command("TTL", day), range(0, 86_401))

                # A fresh minute must not reset the day's spend.
                await self.redis.execute_command("DEL", minute)
                with self.assertRaises(QuotaExceeded) as error:
                    async with quota(self.redis, app, tier, cost=2):
                        self.fail("Exceeded daily points")
                self.assertIn(error.exception.retry_after, range(1, 86_401))
                self.assertEqual(await self.redis.execute_command("EXISTS", minute, leases), 0)
                async with quota(self.redis, app, tier):
                    self.assertEqual(int(await self.redis.execute_command("GET", day)), per_day)

    async def test_atomic_concurrency_is_per_app_and_releases_only_slots(self):
        for tier, slots in (("standard", 3), ("partner", 10), ("internal", 30)):
            with self.subTest(tier=tier):
                app = self.new_app()
                _, day, leases = _keys(app)
                async with AsyncExitStack() as stack:
                    results = await asyncio.gather(*(
                        stack.enter_async_context(quota(self.redis, app, tier))
                        for _ in range(slots + 4)
                    ), return_exceptions=True)
                    self.assertEqual(results.count(None), slots)
                    for result in results:
                        if result is not None:
                            assert isinstance(result, QuotaExceeded), result
                            self.assertIn(result.retry_after, range(1, 61))
                    async with quota(self.redis, self.new_app(), tier):
                        self.assertEqual(await self.redis.execute_command("ZCARD", leases), slots)
                self.assertEqual(await self.redis.execute_command("ZCARD", leases), 0)
                self.assertEqual(int(await self.redis.execute_command("GET", day)), slots)

    async def test_expired_lease_is_reclaimed_and_late_exit_cannot_release_successor(self):
        app = self.new_app()
        _, _, leases = _keys(app)
        async with AsyncExitStack() as remaining:
            async with quota(self.redis, app, "standard"):
                [(first, deadline)] = await self.redis.execute_command(
                    "ZRANGE", leases, 0, -1, "WITHSCORES", withscores=True,
                )
                self.assertGreater(deadline - (await self.redis.execute_command("TIME"))[0], 30)
                self.assertGreater(await self.redis.execute_command("TTL", leases), 30)
                await self.redis.execute_command("ZADD", leases, 0, first)
                for _ in range(3):
                    await remaining.enter_async_context(quota(self.redis, app, "standard"))
            with self.assertRaises(QuotaExceeded):
                async with quota(self.redis, app, "standard"):
                    self.fail("Late exit released another request's lease")

    async def test_cancelled_request_releases_lease_without_refund(self):
        app = self.new_app()
        _, day, leases = _keys(app)
        entered = asyncio.Event()

        async def request():
            async with quota(self.redis, app, "standard", cost=2):
                entered.set()
                await asyncio.Future()

        async with asyncio.TaskGroup() as group:
            task = group.create_task(request())
            await asyncio.wait_for(entered.wait(), timeout=5)
            task.cancel()
        self.assertTrue(task.cancelled())
        self.assertEqual(await self.redis.execute_command("ZCARD", leases), 0)
        self.assertEqual(int(await self.redis.execute_command("GET", day)), 2)
