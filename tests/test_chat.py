import asyncio
import json
import os
import unittest
from uuid import uuid4

from pydantic import SecretStr
from pydantic_ai import Agent
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel
from redis.asyncio import Redis

from backend.chat import Chat, Conversation, ConversationBusy
from backend.config import ChatSettings


@unittest.skipUnless(os.getenv('OTTERBOT_TEST_REDIS_URL'), 'Requires isolated Redis')
class ChatTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.redis = Redis.from_url(os.environ['OTTERBOT_TEST_REDIS_URL'])
        self.addAsyncCleanup(self.redis.aclose)
        self.scope = Conversation(uuid4().hex, 'group', 'alice')
        self.settings = ChatSettings(agent_model='local', agent_api_key=SecretStr('test'),
                                     agent_mcp_key=SecretStr('test'), agent_requests=2)

    async def delete_history(self, key):
        await self.redis.delete(key)

    async def test_history_is_scoped_and_bounded(self):
        def recall(messages, info):
            prompts = [p.content for m in messages for p in m.parts if isinstance(p, UserPromptPart)]
            return ModelResponse(parts=[TextPart('|'.join(prompts))])

        chat = Chat(self.settings, self.redis, Agent(FunctionModel(recall)))
        app = self.scope.app_id
        for scope in [self.scope, Conversation(app, None, 'alice'), Conversation(app, 'other', 'alice'),
                      Conversation(app, 'group', 'bob'), Conversation(uuid4().hex, 'group', 'alice')]:
            self.addAsyncCleanup(self.delete_history, scope.key)
            self.assertEqual(await chat.answer(scope, 'one'), 'one')
        for i in range(5):
            answer = await chat.answer(self.scope, str(i))
        self.assertEqual(answer, '0|1|2|3|4')
        self.assertGreater(await self.redis.ttl(self.scope.key), 0)
        self.assertEqual(len(json.loads(await self.redis.get(self.scope.key))), 4)

    async def test_tool_loop_hits_request_budget_and_does_not_save_partial_history(self):
        def loop(messages, info):
            return ModelResponse(parts=[ToolCallPart('lookup', {})])

        agent = Agent(FunctionModel(loop))

        @agent.tool_plain
        def lookup() -> str:
            return 'result'

        chat = Chat(self.settings, self.redis, agent)
        with self.assertRaises(UsageLimitExceeded):
            await chat.answer(self.scope, 'loop')
        self.assertFalse(await self.redis.exists(self.scope.key))

    async def test_busy_or_cancelled_session(self):
        started = asyncio.Event()

        async def stalled(messages, info):
            started.set()
            await asyncio.Event().wait()
            return ModelResponse(parts=[TextPart('late')])

        chat = Chat(self.settings, self.redis, Agent(FunctionModel(stalled)))
        task = asyncio.create_task(chat.answer(self.scope, 'slow'))
        try:
            await asyncio.wait_for(started.wait(), 3)
            with self.assertRaises(ConversationBusy):
                await chat.answer(self.scope, 'overlap')
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse(await self.redis.exists(self.scope.key + ':busy'))
