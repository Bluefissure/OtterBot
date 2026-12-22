"""QQ callbacks enqueue before ACK. Model work never runs on the webhook path."""

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from dataclasses import asdict
from hashlib import sha256
from time import time

from fastapi import HTTPException
from pydantic import Field, SecretStr
from pydantic_ai.exceptions import UsageLimitExceeded
from redis.asyncio import Redis
from redis.exceptions import RedisError

from backend.chat import Chat, ChatSettings, Conversation, ConversationBusy, build_agent
from backend.qq_webhook import Incoming, QQReplies, create_webhook

log = logging.getLogger(__name__)
_LANES = 4
# Keep the Redis server's stream ID as the authoritative enqueue time. Limit work
# per sender across conversations, before any model request or tool invocation.
_ENQUEUE = """
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
if redis.call('XLEN', KEYS[2]) >= 64 then return -1 end
local count = redis.call('INCR', KEYS[3])
if count == 1 then redis.call('EXPIRE', KEYS[3], 60) end
if count > 10 then return 0 end
redis.call('XADD', KEYS[2], '*', 'message', ARGV[1])
redis.call('EXPIRE', KEYS[2], 300)
redis.call('SET', KEYS[1], '1', 'EX', 900)
return 1
"""


class BotSettings(ChatSettings):
    qq_app_id: str = Field(min_length=1)
    qq_app_secret: SecretStr = Field(min_length=1)


def _scope(event: Incoming) -> Conversation:
    return Conversation(event.app_id, event.group_id, event.user_id)


class Inbox:
    def __init__(self, app_id: str, redis: Redis, chat: Chat, replies: QQReplies):
        self.redis = redis
        self.chat = chat
        self.replies = replies
        self.app_id = app_id
        self.prefix = 'otterbot:qq:{' + app_id + '}:'
        self.streams = [self.prefix + f'inbox:{n}' for n in range(_LANES)]

    async def enqueue(self, event: Incoming) -> None:
        if event.app_id != self.app_id:
            raise HTTPException(403, 'Wrong application')
        if len(event.text) > 2000:
            return
        key = _scope(event).key
        stream = self.streams[int(key[-2:], 16) % _LANES]
        message = sha256((key + event.message_id).encode()).hexdigest()
        sender = sha256(event.user_id.encode()).hexdigest()
        try:
            async with asyncio.timeout(2):
                result = await self.redis.execute_command(
                    'EVAL', _ENQUEUE, 3, self.prefix + 'seen:' + message, stream, self.prefix + 'rate:' + sender,
                    json.dumps(asdict(event), ensure_ascii=False),
                )
        except (RedisError, TimeoutError):
            raise HTTPException(503, 'Inbox unavailable') from None
        if result == -1:
            raise HTTPException(503, 'Inbox full')

    async def process(self, stream: str) -> None:
        rows = await self.redis.xread({stream: '0-0'}, count=1, block=1000)
        if not rows:
            return
        entry_id, fields = rows[0][1][0]
        age = time() - int(entry_id.split(b'-')[0]) / 1000
        if age > 180:
            await self.redis.xdel(stream, entry_id)
            return
        event = Incoming(**json.loads(fields[b'message']))
        try:
            text = await self.chat.answer(_scope(event), event.text.strip())
        except ConversationBusy:
            await asyncio.sleep(0.25)
            return
        except (UsageLimitExceeded, TimeoutError):
            text = '这次查询超过了处理上限，请缩小问题范围后再试。'
        except RedisError:
            raise
        except Exception as exc:
            log.warning('Assistant failed: %s', type(exc).__name__)
            text = '暂时无法完成查询，请稍后再试。'
        # Atomically take ownership before sending. Losing a reply after this point
        # is safer than duplicating a possibly successful passive QQ response.
        if await self.redis.xdel(stream, entry_id):
            try:
                await self.replies.send(event, text)
            except Exception as exc:
                log.warning('QQ reply not confirmed: %s', type(exc).__name__)

    async def run(self, stream: str) -> None:
        while True:
            try:
                await self.process(stream)
            except RedisError:
                log.warning('QQ inbox unavailable')
                await asyncio.sleep(1)


def create_app(settings: BotSettings | None = None):
    settings = settings or BotSettings()
    redis = Redis.from_url(settings.agent_redis_url.get_secret_value(), socket_connect_timeout=2, socket_timeout=3)
    agent = build_agent(settings)
    secret = settings.qq_app_secret.get_secret_value()
    replies = QQReplies(settings.qq_app_id, secret)
    inbox = Inbox(settings.qq_app_id, redis, Chat(settings, redis, agent), replies)

    @asynccontextmanager
    async def lifespan(app):
        try:
            async with agent, asyncio.TaskGroup() as group:
                workers = [group.create_task(inbox.run(stream)) for stream in inbox.streams]
                try:
                    yield
                finally:
                    for task in workers:
                        task.cancel()
        finally:
            await replies.aclose()
            await redis.aclose()

    return create_webhook(settings.qq_app_id, secret, inbox.enqueue, lifespan=lifespan)
