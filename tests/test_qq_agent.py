import asyncio
import os
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import ConnectionError

from backend.chat import Conversation
from backend.qq_agent import Inbox
from backend.qq_webhook import Incoming


@unittest.skipUnless(os.getenv('OTTERBOT_TEST_REDIS_URL'), 'Requires isolated Redis')
class InboxTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.redis = Redis.from_url(os.environ['OTTERBOT_TEST_REDIS_URL'])
        self.addAsyncCleanup(self.redis.aclose)
        self.chat = AsyncMock()
        self.chat.answer.return_value = '回复'
        self.replies = AsyncMock()
        self.message = Incoming(uuid4().hex, 'group', 'sender', 'msg', ' 天气 ')
        self.inbox = Inbox(self.message.app_id, self.redis, self.chat, self.replies)
        self.addAsyncCleanup(self.cleanup_inbox)

    async def cleanup_inbox(self):
        keys = [key async for key in self.redis.scan_iter(match=self.inbox.prefix + '*')]
        if keys:
            await self.redis.delete(*keys)

    async def pending(self):
        return [key for key in self.inbox.streams if await self.redis.xlen(key)]

    async def test_duplicate_callbacks_and_fifo_survive_worker_restart(self):
        await asyncio.gather(*(self.inbox.enqueue(self.message) for _ in range(5)))
        second = replace(self.message, message_id='other', text='明天呢')
        await self.inbox.enqueue(second)
        self.chat.answer.assert_not_awaited()
        stream, = await self.pending()
        worker = Inbox(self.message.app_id, self.redis, self.chat, self.replies)
        await worker.process(stream)
        self.chat.answer.assert_awaited_once_with(Conversation(self.message.app_id, 'group', 'sender'), '天气')
        await worker.process(stream)
        self.assertEqual([call.args[0] for call in self.replies.send.await_args_list], [self.message, second])
        self.assertFalse(await self.pending())

    async def test_direct_reply_timeout_does_not_replay_or_cross_route(self):
        direct = replace(self.message, group_id=None)
        self.replies.send.side_effect = TimeoutError
        await self.inbox.enqueue(direct)
        stream, = await self.pending()
        with self.assertLogs('backend.qq_agent', level='WARNING'):
            await self.inbox.process(stream)
        self.chat.answer.assert_awaited_once_with(Conversation(direct.app_id, None, 'sender'), '天气')
        self.replies.send.assert_awaited_once_with(direct, '回复')
        await self.inbox.enqueue(direct)
        self.assertFalse(await self.pending())

    async def test_rate_limit_across_groups_and_expired_work(self):
        for i in range(11):
            await self.inbox.enqueue(replace(self.message, group_id=str(i)))
        self.assertEqual(sum([await self.redis.xlen(key) for key in self.inbox.streams]), 10)
        with patch('backend.qq_agent.time', return_value=10**10):
            for key in await self.pending():
                await self.inbox.process(key)
        self.chat.answer.assert_not_awaited()
        self.replies.send.assert_not_awaited()

    async def test_redis_outage_refuses_callback(self):
        with patch.object(self.redis, 'execute_command', side_effect=ConnectionError):
            with self.assertRaises(HTTPException) as ctx:
                await self.inbox.enqueue(self.message)
        self.assertEqual(ctx.exception.status_code, 503)
