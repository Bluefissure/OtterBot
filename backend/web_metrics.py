"""Per-process web timings. Never retain request paths, bodies or SQL text."""

import asyncio
import logging
from bisect import bisect_left
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import perf_counter

from sqlalchemy import Engine, event
from sqlalchemy.pool import PoolProxiedConnection, QueuePool
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)
_BUCKETS_MS = (5, 10, 25, 50, 100, 250, 500, 1000, 2000, 5000)


@dataclass(slots=True)
class _Timing:
    acquire: float = 0
    sql: float = 0
    sql_start: float = 0
    queries: int = 0
    qq: float = 0


# Starlette copies the context into synchronous handlers and dependencies.
_current: ContextVar[_Timing | None] = ContextVar('web_timing', default=None)


class WebPool(QueuePool):
    def connect(self) -> PoolProxiedConnection:
        timing = _current.get()
        if timing is None:
            return super().connect()
        start = perf_counter()
        try:
            return super().connect()
        finally:
            timing.acquire += perf_counter() - start


def track_sql(engine: Engine) -> None:
    def before(*args):
        if (timing := _current.get()) is not None:
            timing.queries += 1
            timing.sql_start = perf_counter()

    def after(*args):
        if (timing := _current.get()) is not None and timing.sql_start:
            timing.sql += perf_counter() - timing.sql_start
            timing.sql_start = 0

    event.listen(engine, 'before_cursor_execute', before)
    event.listen(engine, 'after_cursor_execute', after)
    event.listen(engine, 'handle_error', after)


@contextmanager
def qq_wait() -> Generator[None]:
    start = perf_counter()
    try:
        yield
    finally:
        if (timing := _current.get()) is not None:
            timing.qq += perf_counter() - start


@dataclass(slots=True)
class _Window:
    bins: list[int] = field(default_factory=lambda: [0] * (len(_BUCKETS_MS) + 1))
    total: float = 0
    acquire: float = 0
    sql: float = 0
    queries: int = 0
    qq: float = 0


class WebMetrics:
    """Observe response start, not the lifetime of an SSE connection."""

    def __init__(self, app: ASGIApp):
        self.app = app
        self.windows: dict[tuple[str, int], _Window] = {}

    def _flush(self) -> None:
        for (route, status), w in self.windows.items():
            logger.info('web route=%s status=%d count=%d start_ms=%.2f bins=%s acquire_ms=%.2f '
                        'queries=%d sql_ms=%.2f qq_ms=%.2f', route, status, sum(w.bins),
                        w.total * 1000, w.bins, w.acquire * 1000, w.queries, w.sql * 1000, w.qq * 1000)
        self.windows.clear()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] == 'lifespan':
            loop = asyncio.get_running_loop()

            def flush():
                nonlocal timer
                self._flush()
                timer = loop.call_later(60, flush)

            timer = loop.call_later(60, flush)
            try:
                await self.app(scope, receive, send)
            finally:
                timer.cancel()
                self._flush()
            return
        if scope['type'] != 'http':
            await self.app(scope, receive, send)
            return

        timing = _Timing()
        token = _current.set(timing)
        started = perf_counter()
        recorded = False

        def record(status: int) -> None:
            nonlocal recorded
            recorded = True
            elapsed = perf_counter() - started
            route = getattr(scope.get('route'), 'path', 'unmatched')
            key = (route, status)
            w = self.windows.get(key)
            if w is None:
                self.windows[key] = w = _Window()
            w.bins[bisect_left(_BUCKETS_MS, elapsed * 1000)] += 1
            w.total += elapsed
            w.acquire += timing.acquire
            w.sql += timing.sql
            w.queries += timing.queries
            w.qq += timing.qq

        async def observe(message: Message) -> None:
            if message['type'] == 'http.response.start':
                record(message['status'])
            await send(message)

        try:
            await self.app(scope, receive, observe)
        except Exception:
            if not recorded:
                record(500)
            raise
        finally:
            _current.reset(token)
