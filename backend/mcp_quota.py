"""Per-application MCP quotas, shared by all server processes."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

from redis.asyncio import Redis

# Points per UTC minute, points per UTC day, concurrent requests.
_LIMITS = {
    "standard": (30, 2_000, 3),
    "partner": (120, 20_000, 10),
    "internal": (600, 100_000, 30),
}
_LEASE_SECONDS = 60  # Longer than the server's 30-second request timeout.

_ACQUIRE = """
local minute, day, leases = KEYS[1], KEYS[2], KEYS[3]
local token, ttl, cost = ARGV[1], tonumber(ARGV[2]), tonumber(ARGV[3])
local minute_limit, day_limit, slots = tonumber(ARGV[4]), tonumber(ARGV[5]), tonumber(ARGV[6])
local now = tonumber(redis.call('TIME')[1])
redis.call('ZREMRANGEBYSCORE', leases, '-inf', now)
-- A connection retry can replay an admission whose reply was lost.
if redis.call('ZSCORE', leases, token) then return 0 end

local minute_end = now + 60 - now % 60
local day_end = now + 86400 - now % 86400
local minute_points = tonumber(redis.call('GET', minute) or '0') + cost
local day_points = tonumber(redis.call('GET', day) or '0') + cost
local retry_at = now
if minute_points > minute_limit then retry_at = minute_end end
if day_points > day_limit then retry_at = day_end end
local active = redis.call('ZCARD', leases)
if active >= slots then
    -- A tier downgrade may require more than one lease to expire.
    local rank = active - slots
    local expiry = redis.call('ZRANGE', leases, rank, rank, 'WITHSCORES')[2]
    retry_at = math.max(retry_at, tonumber(expiry))
end
if retry_at > now then return retry_at - now end

redis.call('SET', minute, minute_points, 'EXAT', minute_end)
redis.call('SET', day, day_points, 'EXAT', day_end)
redis.call('ZADD', leases, now + ttl, token)
redis.call('EXPIRE', leases, ttl)
return 0
"""


class QuotaExceeded(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__("MCP quota exceeded")
        self.retry_after = retry_after


def _keys(client_id: UUID) -> tuple[str, str, str]:
    # One Redis Cluster hash slot per application, independent of tier.
    prefix = f"otterbot:mcp:quota:{{{client_id}}}"
    return f"{prefix}:minute", f"{prefix}:day", f"{prefix}:leases"


@asynccontextmanager
async def quota(redis: Redis, client_id: UUID, tier: str, cost: int = 1) -> AsyncGenerator[None]:
    """Charge admitted work once; only the concurrency slot is refundable."""
    if tier not in _LIMITS:
        raise ValueError("Unknown MCP quota tier")
    if type(cost) is not int or cost <= 0:
        raise ValueError("Quota cost must be a positive integer")

    minute, day, leases = _keys(client_id)
    token = uuid4().hex
    try:
        retry_after = await redis.execute_command(
            "EVAL", _ACQUIRE, 3, minute, day, leases, token, _LEASE_SECONDS, cost, *_LIMITS[tier],
        )
    except asyncio.CancelledError:
        # Redis may have committed the lease before the read was cancelled.
        await asyncio.shield(redis.execute_command("ZREM", leases, token))
        raise
    if retry_after != 0:
        raise QuotaExceeded(retry_after)
    try:
        yield
    finally:
        await asyncio.shield(redis.execute_command("ZREM", leases, token))
