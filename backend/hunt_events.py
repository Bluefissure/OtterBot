"""One LISTEN connection per API process, with bounded invalidation and delta streams."""

import asyncio
import json
import logging
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from typing import TYPE_CHECKING

import psycopg
from fastapi import HTTPException, Request
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
from starlette.responses import StreamingResponse
from starlette.types import Message, Receive, Scope, Send

from .web_account import HEADERS, require_user

if TYPE_CHECKING:
    from .clock_feed import ClockFeed

logger = logging.getLogger(__name__)
_MAX_CLIENTS = 512
_HEARTBEAT = 15
_SEND_TIMEOUT = 10


def frame(event: str, **payload) -> bytes:
    data = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    return f"event: {event}\ndata: {data}\n\n".encode()


_RESET = frame("reset", reason="resync")


class HuntEvents:
    def __init__(self, invalidate: Callable[[int | None], None] | None = None):
        self.invalidate = invalidate
        self.ready = asyncio.Event()
        self.generation = 0
        self.clients: dict[HuntStream, frozenset[int]] = {}

    @asynccontextmanager
    async def listen(self, engine: Engine, fate: "HuntEvents"):
        if engine.dialect.name != "postgresql":
            yield
            return
        task = asyncio.create_task(self._listen(engine, fate), name="hunt-listener")
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def _listen(self, engine: Engine, fate: "HuntEvents"):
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
                        await db.execute("LISTEN otterbot_fate")
                    self.ready.set()
                    fate.ready.set()
                    delay = 1
                    try:
                        while True:
                            async for notice in db.notifies(timeout=_HEARTBEAT):
                                if notice.channel == "otterbot_fate":
                                    fate.notify(notice.payload)
                                else:
                                    self.notify(notice.payload)
                                    if notice.payload == "*":
                                        fate.notify("*")
                            # Detect a silent partition even if nobody is writing.
                            async with asyncio.timeout(5):
                                await db.execute("SELECT 1")
                    finally:
                        self.ready.clear()
                        fate.ready.clear()
                        self.notify("*")
                        fate.notify("*")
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
        if self.invalidate is not None:
            self.invalidate(world)
        for client, subscribed in self.clients.items():
            if world is None or world in subscribed:
                client.signal.set()

    def changed(self, world: int):
        # HTTP can refresh the cache before a stream processes its wakeup.
        for client, subscribed in self.clients.items():
            if client.feed and world in subscribed:
                client.signal.set()

    def check_available(self, generation: int):
        if not self.ready.is_set() or self.generation != generation or len(self.clients) >= _MAX_CLIENTS:
            raise HTTPException(503, "狩猎通知暂时不可用", headers=HEADERS)

    def subscribe(self, request: Request, worlds: frozenset[int], generation: int,
                  feed: ClockFeed | None = None) -> HuntStream:
        self.check_available(generation)
        client = HuntStream(self, request, generation, feed)
        self.clients[client] = worlds
        return client


class HuntStream(StreamingResponse):
    media_type = "text/event-stream"

    def __init__(self, hub: HuntEvents, request: Request, generation: int, feed: ClockFeed | None):
        self.hub = hub
        self.signal = asyncio.Event()
        self.feed = feed
        super().__init__(self._messages(request, generation), headers=HEADERS)

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        async def bounded_send(message: Message):
            async with asyncio.timeout(_SEND_TIMEOUT):
                await send(message)

        # ASGI 2.4 normally detects disconnect only on the next send. Listen
        # during idle periods too, so a replacement doesn't consume two quotas.
        sender = asyncio.create_task(self.stream_response(bounded_send))
        listener = asyncio.create_task(self.listen_for_disconnect(receive))
        try:
            done, _ = await asyncio.wait((sender, listener), return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except OSError as exc:
            raise ClientDisconnect() from exc
        finally:
            del self.hub.clients[self]
            sender.cancel()
            listener.cancel()
            await asyncio.gather(sender, listener, return_exceptions=True)
        if self.background is not None:
            await self.background()

    async def _messages(self, request: Request, generation: int):
        feed = self.feed
        if feed:
            yield frame("ready", protocol=2, epoch=feed.epoch, revisions=feed.revisions)
        else:
            yield b"event: ready\ndata: 1\n\n"
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _HEARTBEAT
        while True:
            delay = feed.delay() if feed else None
            expiry = loop.time() + delay if delay is not None else None
            wake = deadline if expiry is None else min(deadline, expiry)
            try:
                async with asyncio.timeout_at(wake):
                    await self.signal.wait()
            except TimeoutError:
                pass
            if feed and generation != self.hub.generation:
                yield _RESET
                return
            if not self.hub.ready.is_set():
                return
            if loop.time() >= deadline:
                try:
                    await run_in_threadpool(require_user, request)
                except HTTPException as exc:
                    if exc.status_code == 401:
                        yield frame("unauthorized") if feed else b"event: unauthorized\ndata: 1\n\n"
                    return
                except SQLAlchemyError:
                    return
                deadline = loop.time() + _HEARTBEAT
                yield b": keep-alive\n\n"
            if self.signal.is_set():
                # A single bit of backlog per client, even under bursty writes.
                await asyncio.sleep(0.2)
                self.signal.clear()
            elif expiry is None or loop.time() < expiry:
                continue
            if feed:
                async for message in feed.changes():
                    if message is None:
                        yield _RESET
                        return
                    yield message
            elif self.hub.ready.is_set():
                yield b"event: update\ndata: 1\n\n"
                if generation != self.hub.generation:
                    return
            else:
                return
