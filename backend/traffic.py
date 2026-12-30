"""Single API process, continuously refilled quotas. Never retain URLs or session keys."""
import os
from collections import Counter, OrderedDict, deque
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from math import ceil
from threading import Lock
from time import monotonic
from uuid import UUID, uuid4

from fastapi import HTTPException, Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from backend.config import web_admin_ids

# Account, peer. Global ceiling per category is 100 peer budgets.
_LIMITS = {
    'query': (60, 300), 'group': (12, 60), 'admin': (60, 300),
    'write': (10, 50), 'search': (0, 120), 'detail': (0, 240), 'sse': (20, 200),
}
_STREAMS = ('/api/hunt/events', '/api/fate/events')
_MAX_KEYS = 65536


def is_stream(request: Request) -> bool:
    return request.scope['path'].rstrip('/') in _STREAMS


def _category(path: str, method: str) -> str | None:
    if not path.startswith('/api/') or method == 'OPTIONS':
        return None
    if path in _STREAMS:
        return 'sse'
    if path.startswith('/api/quest/'):
        return 'search' if path == '/api/quest/search' else 'detail'
    if path == '/api/admin/protection' or path.startswith('/api/admin/protection/'):
        return 'admin'
    if path == '/api/account/groups' or path.startswith('/api/account/groups/'):
        return 'group' if method == 'GET' else 'write'
    if path in ('/api/hunt', '/api/fate', '/api/fate/alerts', '/api/account/me', '/api/push/key'):
        return 'query'
    if path in ('/api/account/unlink', '/api/push/unsubscribe'):
        return 'write'
    if path.split('/', 3)[2] in ('account', 'push', 'health', 'mcp'):
        return None
    return 'query' if method in ('GET', 'HEAD') else 'write'


def _counts() -> dict[str, int]:
    return dict(requests=0, exceeded=0, blocked=0)


@dataclass(slots=True)
class _Bucket:
    updated: float
    credit: float
    strikes: int = 0
    first: float = 0


@dataclass(slots=True)
class _Cooldown:
    id: str
    until: float


class _Traffic:
    def __init__(self, mode: str):
        if mode not in ('observe', 'enforce'):
            raise ValueError('OTTERBOT_TRAFFIC_MODE must be observe or enforce')
        self.mode = mode
        self.lock = Lock()
        self.stats = {name: _counts() for name in _LIMITS}
        self.buckets: OrderedDict[tuple, _Bucket] = OrderedDict()
        self.admin_buckets: OrderedDict[tuple, _Bucket] = OrderedDict()
        self.cooldowns: dict[tuple, _Cooldown] = {}
        self.releases: deque[dict[str, str]] = deque(maxlen=20)
        self.active: Counter[UUID | int] = Counter()
        self.connections = 0

    def charge(self, category: str, key: UUID | int | None, limit: int, now: float) -> int:
        account = isinstance(key, UUID) and category != 'admin'
        identity = (category, key)
        previous = self.cooldowns.get(identity) if account else None
        if previous and previous.until > now:
            return ceil(previous.until - now)

        # One token costs 60 credits; accrue `limit` credits per second.
        buckets = self.admin_buckets if category == 'admin' else self.buckets
        bucket = buckets.get(identity)
        if bucket is None and key is not None and len(buckets) >= _MAX_KEYS:
            oldest = next(iter(buckets.values()))
            if now >= oldest.updated + 60:
                buckets.popitem(last=False)
            else:
                # Identity churn must not evict a live limit or ban a shared peer.
                identity = (category, type(key))
                account = False
                bucket = buckets.get(identity)
        if bucket is None:
            buckets[identity] = _Bucket(now, 60 * (limit - 1))
            return 0
        buckets.move_to_end(identity)
        if now >= bucket.updated + 60:
            bucket.credit = 60 * limit
        else:
            bucket.credit = min(60 * limit, bucket.credit + (now - bucket.updated) * limit)
        bucket.updated = now
        if bucket.credit >= 60:
            bucket.credit -= 60
            return 0
        if account:
            if not bucket.strikes or now - bucket.first >= 60:
                bucket.strikes = 0
                bucket.first = now
            bucket.strikes += 1
            if bucket.strikes >= 5:
                bucket.strikes = 0
                duration = 1800 if previous and now - previous.until < 3600 else 300
                # Keep active penalties separate from rate buckets, including after LRU eviction.
                if len(self.cooldowns) >= _MAX_KEYS:
                    oldest_key = next(iter(self.cooldowns))
                    if now - self.cooldowns[oldest_key].until >= 3600:
                        del self.cooldowns[oldest_key]
                if previous or len(self.cooldowns) < _MAX_KEYS:
                    self.cooldowns.pop(identity, None)
                    self.cooldowns[identity] = _Cooldown(uuid4().hex, now + duration)
                    return duration
        return max(1, ceil((60 - bucket.credit) / limit))


_traffic = _Traffic(os.getenv('OTTERBOT_TRAFFIC_MODE', 'observe'))


def snapshot() -> dict:
    with _traffic.lock:
        categories = {name: values.copy() for name, values in _traffic.stats.items()}
        connections = _traffic.connections
        now = monotonic()
        cooldowns = []
        count = 0
        for (category, _), cooldown in _traffic.cooldowns.items():
            if cooldown.until > now:
                count += 1
                if count <= 100:
                    cooldowns.append(dict(id=cooldown.id, category=category, remaining_seconds=ceil(cooldown.until - now)))
        releases = [entry.copy() for entry in _traffic.releases]
    totals = {key: sum(row[key] for row in categories.values()) for key in _counts()}
    return dict(mode=_traffic.mode, connections=connections, categories=categories, **totals,
                cooldowns=cooldowns, cooldown_count=count, releases=releases)


def release(id: str, actor: UUID) -> bool:
    with _traffic.lock:
        for identity, cooldown in _traffic.cooldowns.items():
            if cooldown.id == id and cooldown.until > monotonic():
                del _traffic.cooldowns[identity]
                _traffic.buckets.pop(identity, None)
                _traffic.releases.appendleft(dict(id=id, category=identity[0], at=datetime.now(UTC).isoformat(),
                                                  actor=sha256(actor.bytes).hexdigest()[:12]))
                return True
    return False


class _Visit:
    def __init__(self, category: str, peer: int):
        self.category = category
        self.peer = peer
        self.user: UUID | None = None
        self.exceeded = False
        self.closed = False

    def check(self, retry: int) -> None:
        if not retry or self.exceeded:
            return
        self.exceeded = True
        counts = _traffic.stats[self.category]
        counts['exceeded'] += 1
        if _traffic.mode == 'enforce':
            counts['blocked'] += 1
            raise HTTPException(429, '请求过于频繁，请稍后再试', headers={
                'Retry-After': str(retry), 'Cache-Control': 'no-store',
            })

    def begin(self) -> None:
        with _traffic.lock:
            _traffic.stats[self.category]['requests'] += 1
            now = monotonic()
            limit = _LIMITS[self.category][1]
            self.check(_traffic.charge(self.category, self.peer, limit, now)
                       or _traffic.charge(self.category, None, limit * 100, now))

    def authenticate(self, user: UUID) -> None:
        # Stream heartbeats revalidate the cookie, not the connection quota.
        with _traffic.lock:
            if self.user is not None or self.closed:
                return
            now = monotonic()
            self.check(_traffic.charge(self.category, user, _LIMITS[self.category][0], now))
            if self.category == 'sse':
                if _traffic.active[user] >= 8 or _traffic.active[self.peer] >= 100:
                    self.check(5)
                _traffic.active[user] += 1
                _traffic.active[self.peer] += 1
                _traffic.connections += 1
            self.user = user

    def close(self) -> None:
        if self.category == 'sse':
            with _traffic.lock:
                # A cancelled ASGI task may still have a dependency running in a thread.
                self.closed = True
                if self.user is None:
                    return
                for key in (self.peer, self.user):
                    _traffic.active[key] -= 1
                    if not _traffic.active[key]:
                        del _traffic.active[key]
                _traffic.connections -= 1


def authenticated(request: Request, user: UUID) -> None:
    visit = request.scope.get('traffic.visit')
    if visit is None:
        return
    if visit.category == 'admin':
        # Only verified operators can consume the emergency console's reserved budget.
        # The route's require_admin dependency remains responsible for authorization.
        if str(user) not in web_admin_ids():
            return
        visit.begin()
    visit.authenticate(user)


class TrafficMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] != 'http' or not (category := _category(scope['path'].rstrip('/'), scope['method'])):
            await self.app(scope, receive, send)
            return
        client = scope.get('client')
        visit = _Visit(category, hash(client[0] if client else 'unknown'))
        try:
            if category != 'admin':
                visit.begin()
        except HTTPException as exc:
            await JSONResponse({'detail': exc.detail}, exc.status_code, headers=exc.headers)(scope, receive, send)
            return
        scope['traffic.visit'] = visit
        try:
            await self.app(scope, receive, send)
        finally:
            visit.close()
