import unittest
from unittest.mock import patch

from mcp import MCPError, types
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import MetaData, UniqueConstraint, create_engine, event, insert
from sqlalchemy.pool import StaticPool

from backend.catalog import HuntHistory, Monster, Territory, World
from backend.database import Base
from backend.mcp_hunt import register


class HuntTools(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
        self.addCleanup(engine.dispose)
        self.engine = engine
        tables = MetaData()
        for model in (World, Territory, Monster, HuntHistory):
            table = Base.metadata.tables[model.__tablename__].to_metadata(tables)
            for constraint in table.constraints:
                if isinstance(constraint, UniqueConstraint):
                    constraint.deferrable = None
        tables.create_all(engine)
        with engine.begin() as db:
            db.execute(insert(World).values(area_id=1, group_id=1, alter_names='[]'), [
                dict(id=i, name=str(i), world_id=100+i) for i in range(1, 65)])
            db.execute(insert(Territory).values(id=3, name='叹息海', nickname='', map_id=1))
            db.execute(insert(Monster).values(territory_id=3, info='触发条件', rank='90S', spawn_cooldown=60,
                       pop_cooldown=120, first_spawn_cooldown=10, first_pop_cooldown=20, monster_key=1), [
                dict(id=1, name='Think', cn_name='沉思之物'), dict(id=2, name='Other', cn_name='其他')])
            db.execute(insert(HuntHistory).values(monster_id=1, instance_id=0), [
                dict(id=1, world_id=1, time=950, source='bird'),
                dict(id=3, world_id=2, time=980, source='manual')])
            db.execute(insert(HuntHistory).values(id=2, world_id=1, time=990, source='maintain',
                                                 monster_id=None, instance_id=None))
        self.enterContext(patch('backend.hunt_query.time', return_value=1000))
        self.server = MCPServer('test')
        register(self.server, engine)

    async def call(self, name, **kwargs):
        result = await self.server.call_tool(name, kwargs)
        assert isinstance(result, types.CallToolResult) and result.structured_content is not None
        return result.structured_content

    async def test_catalog(self):
        for query in ('其他', 'ThER'):
            monster, = (await self.call('hunt_monster_search', query=query))['monsters']
            self.assertEqual((monster['level'], monster['rank'], monster['version']), (90, 'S', '6.0'))
            self.assertEqual((monster['info'], monster['first_pop_cooldown']), ('触发条件', 20))
        self.assertEqual((await self.call('hunt_monster_search', query='%'))['monsters'], [])
        self.assertEqual((await self.call('hunt_monster_search', query='叹息海', limit=1))['next_offset'], 1)

    async def test_clock(self):
        args = dict(world_ids=[101, 102], version='6.0', query='沉思', limit=1)
        first = await self.call('hunt_clock', **args)
        self.assertEqual(first['counts'], [2, 1, 1])
        self.assertEqual(first['targets'][0]['reports']['bird']['spawn'], 1000)
        second = await self.call('hunt_clock', **args, offset=first['next_offset'])
        self.assertEqual(second['targets'][0]['world_id'], 102)
        self.assertIsNone(second['next_offset'])
        self.assertEqual((await self.call('hunt_clock', **args, stage='active', source='manual'))['matched'], 0)

    async def test_batch_world_isolation_and_query_count(self):
        with self.engine.begin() as db:
            db.execute(insert(HuntHistory).values(id=4, world_id=2, time=995, source='maintain',
                                                 monster_id=None, instance_id=None))
            db.execute(insert(HuntHistory).values(id=5, world_id=2, time=1003, source='bird',
                                                 monster_id=1, instance_id=1))
            db.execute(insert(HuntHistory).values(id=6, world_id=2, time=970, source='bird',
                                                 monster_id=1, instance_id=0))

        queries = []

        @event.listens_for(self.engine, 'before_cursor_execute')
        def record(conn, cursor, statement, parameters, context, executemany):
            queries.append(statement)

        for ids in ([101], [102, 101], list(range(101, 165))):
            queries.clear()
            page = await self.call('hunt_clock', world_ids=ids)
            self.assertEqual(len(queries), 3)
            self.assertEqual([target['world_id'] for target in page['targets']], ids[:2])
            clocks = {target['world_id']: target['reports']['bird'] for target in page['targets']}
            self.assertEqual((clocks[101]['killed'], clocks[101]['base']), (950, 990))
            if 102 in ids:
                self.assertEqual((clocks[102]['killed'], clocks[102]['base']), (970, 995))
                self.assertEqual(page['next_expiry'], 1003)
                self.assertEqual(page['counts'], [2, 1, 1])
            else:
                self.assertGreater(page['next_expiry'], 1003)

    async def test_bounds(self):
        result = await self.call('hunt_clock', world_ids=list(range(101, 165)))
        self.assertEqual(len(result['worlds']), 64)
        self.assertEqual(result['matched'], 2)
        for ids in ([], [101, 101], [999], [0], list(range(101, 166))):
            with self.assertRaises((MCPError, ToolError)):
                await self.call('hunt_clock', world_ids=ids)
        for args in (dict(query='x'*129), dict(offset=-1), dict(limit=51)):
            with self.assertRaises(ToolError):
                await self.call('hunt_monster_search', **args)
