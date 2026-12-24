import unittest

from mcp import MCPError, types
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy.orm import Session

from backend.game_quest import GameQuest, GameQuestEdge
from backend.game_version import GameVersion
from backend.mcp_quest import register
from tests.test_web_quest import _database


class QuestTools(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = _database()
        self.addCleanup(engine.dispose)
        with Session(engine) as db:
            db.add(GameVersion(id=1, version='1', revision=1, digest='test'))
            for i in range(1, 44):
                db.add(GameQuest(id=i, name=f'任务{i}', level=10, quest_type=3 if i < 43 else 1,
                                 endpoint=i == 42, endpoint_desc='1.0'))
            db.flush()
            db.add_all(GameQuestEdge(quest_id=i, prerequisite_id=i - 1) for i in range(2, 44))
            db.commit()
        self.server = MCPServer('quests')
        register(self.server, engine)

    async def query(self, name, **arguments):
        result = await self.server.call_tool('quest_' + name, arguments)
        assert isinstance(result, types.CallToolResult)
        self.assertFalse(result.is_error, result.content)
        assert result.structured_content is not None
        return result.structured_content

    async def test_search_detail(self):
        found = await self.query('search', query='任务', kind='main', page=2)
        self.assertEqual(found['total'], 42)
        self.assertEqual(found['items'][0]['id'], 7)
        detail = await self.query('detail', quest_id=21)
        self.assertEqual((detail['level'], detail['quest_type']), (10, 3))
        self.assertEqual(detail['progress'], dict(id=42, name='任务42', version='1.0', remaining=21, percentage=50))
        self.assertIsNone((await self.query('detail', quest_id=43))['progress'])

    async def test_graph_path(self):
        graph = await self.query('graph', quest_id=42, kind='main', depth=1)
        self.assertEqual({n['id']: n['column'] for n in graph['nodes']}, {41: -1, 42: 0})
        path = await self.query('path', quest_id=1, end_id=42, page=2)
        self.assertEqual([n['id'] for n in path['nodes']], [41, 42])
        self.assertFalse(path['has_more'])
        self.assertEqual((await self.query('path', quest_id=42, end_id=1))['total'], 0)

    async def test_invalid(self):
        for name, args in [('graph', dict(quest_id=1, depth=11)), ('detail', dict(quest_id=99)),
                           ('search', dict(query=' ')), ('path', dict(quest_id=1, end_id=2, page=0))]:
            with self.assertRaises((MCPError, ToolError)):
                await self.server.call_tool('quest_' + name, args)
