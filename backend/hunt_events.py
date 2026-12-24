"""One LISTEN connection per API process. Clients only receive invalidation hints."""

import asyncio
import logging
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress

import psycopg
from fastapi import HTTPException, Request
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse
from starlette.types import Message, Receive, Scope, Send

from .web_account import HEADERS, require_user

logger = logging.getLogger(__name__)
_MAX_CLIENTS = 512
_HEARTBEAT = 15
_SEND_TIMEOUT = 10


class HuntEvents:
    def __init__(self, invalidate: Callable[[int | None], None]):
        self.invalidate = invalidate
        self.ready = asyncio.Event()
        self.generation = 0
        self.clients: dict[asyncio.Event, frozenset[int]] = {}

    @asynccontextmanager
    async def listen(self, engine: Engine):
        if engine.dialect.name != "postgresql":
            yield
            return
        task = asyncio.create_task(self._listen(engine), name="hunt-listener")
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def _listen(self, engine: Engine):
        params = engine.url.translate_connect_args(username="user", database="dbname")
        delay = 1
        while True:
            try:
                async with await psycopg.AsyncConnection.connect(
                    **params, autocommit=True, connect_timeout=2, tcp_user_timeout=3000,
                    application_name="otterbot-hunt-listener",
                ) as db:
                    async with asyncio.timeout(5):
                        await db.execute("LISTEN otterbot_hunt")
                    self.ready.set()
                    delay = 1
                    try:
                        while True:
                            async for notice in db.notifies(timeout=_HEARTBEAT):
                                self.notify(notice.payload)
                            # Detect a silent partition even if nobody is writing.
                            async with asyncio.timeout(5):
                                await db.execute("SELECT 1")
                    finally:
                        self.ready.clear()
                        self.notify("*")
            except (psycopg.Error, OSError) as exc:
                logger.warning("Hunt listener unavailable: %s", type(exc).__name__)
            await asyncio.sleep(delay)
            delay = min(30, delay * 2)

    def notify(self, payload: str):
        if payload == "*":
            # World mappings may have changed. Force subscriptions to re-resolve.
            self.generation += 1
            world = None
        elif len(payload) <= 20 and payload.removeprefix("-").isdecimal():
            world = int(payload)
        else:
            return
        self.invalidate(world)
        for signal, subscribed in self.clients.items():
            if world is None or world in subscribed:
                signal.set()

    def subscribe(self, request: Request, worlds: frozenset[int], generation: int) -> HuntStream:
        if not self.ready.is_set() or self.generation != generation or len(self.clients) >= _MAX_CLIENTS:
            raise HTTPException(503, "狩猎通知暂时不可用", headers=HEADERS)
        signal = asyncio.Event()
        self.clients[signal] = worlds
        return HuntStream(self, request, signal, generation)


class HuntStream(StreamingResponse):
    media_type = "text/event-stream"

    def __init__(self, hub: HuntEvents, request: Request, signal: asyncio.Event, generation: int):
        self.hub = hub
        self.signal = signal
        super().__init__(self._messages(request, generation), headers=HEADERS)

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        async def bounded_send(message: Message):
            async with asyncio.timeout(_SEND_TIMEOUT):
                await send(message)

        # A stalled or failed send can leave the generator suspended at yield.
        try:
            await super().__call__(scope, receive, bounded_send)
        finally:
            del self.hub.clients[self.signal]

    async def _messages(self, request: Request, generation: int):
        yield b"event: ready\ndata: 1\n\n"
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _HEARTBEAT
        while self.hub.ready.is_set():
            try:
                async with asyncio.timeout_at(deadline):
                    await self.signal.wait()
            except TimeoutError:
                pass
            if not self.hub.ready.is_set():
                return
            if loop.time() >= deadline:
                try:
                    await run_in_threadpool(require_user, request)
                except HTTPException as exc:
                    if exc.status_code == 401:
                        yield b"event: unauthorized\ndata: 1\n\n"
                    return
                except SQLAlchemyError:
                    return
                deadline = loop.time() + _HEARTBEAT
                yield b": keep-alive\n\n"
            if self.signal.is_set():
                # A single bit of backlog per client, even under bursty writes.
                await asyncio.sleep(0.2)
                self.signal.clear()
                if not self.hub.ready.is_set():
                    return
                yield b"event: update\ndata: 1\n\n"
                if generation != self.hub.generation:
                    return
