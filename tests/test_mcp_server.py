import asyncio
import os
import secrets
import unittest
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from redis.asyncio import Redis
from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.schema import CreateSchema, DropSchema
from starlette.testclient import TestClient

from backend.catalog import World
from backend.database import Base, make_engine
from backend.gallery import GalleryImage
from backend.game_version import GameVersion
from backend.game_weather import GameWeather, GameWeatherRate, GameWeatherRateEntry, GameWeatherZone
from backend.identity import User
from backend.mcp_quota import QuotaExceeded, quota
from backend.mcp_registry import TOOL_COSTS, MCPAPIKey, MCPClient, MCPPermission, MCPUsageLog, token_hash
from backend.config import MCPSettings
from backend.mcp_server import create_app


@unittest.skipUnless(os.getenv('OTTERBOT_TEST_POSTGRES') == '1' and os.getenv('OTTERBOT_TEST_REDIS_URL'),
                     'Requires isolated PostgreSQL and Redis')
class MCPServerTests(unittest.TestCase):
    def setUp(self):
        settings = MCPSettings.model_validate({'mcp_redis_url': os.environ['OTTERBOT_TEST_REDIS_URL']})
        engine = make_engine(settings)
        self.addCleanup(engine.dispose)
        schema = f'mcp_http_{uuid4().hex}'
        with engine.begin() as db:
            db.execute(CreateSchema(schema))
        self.addCleanup(self.drop_schema, engine, schema)
        self.engine = engine.execution_options(schema_translate_map={None: schema})
        self.keys = ['mcp_' + secrets.token_urlsafe(32) for _ in range(2)]
        with self.engine.begin() as db:
            Base.metadata.create_all(db)
            owner = db.scalar(insert(User).returning(User.id))
            self.client_id = db.execute(insert(MCPClient).values(
                owner_id=owner, client_type='third_party', name='Integration', status='active',
            ).returning(MCPClient.id)).scalar_one()
            for key in self.keys:
                db.execute(insert(MCPAPIKey).values(client_id=self.client_id, token_hash=token_hash(key),
                           prefix=key[:12], expires_at=datetime.now(UTC) + timedelta(hours=1)))
        with patch('backend.mcp_server.make_engine', return_value=self.engine):
            app = create_app(settings)
        self.http = self.enterContext(TestClient(app, base_url='http://localhost:8002'))
        self.http.headers.update({'Accept': 'application/json, text/event-stream', 'MCP-Protocol-Version': '2025-11-25'})

    @staticmethod
    def drop_schema(engine, schema):
        with engine.begin() as db:
            db.execute(DropSchema(schema, cascade=True))

    def rpc(self, method='tools/list', key=0, **params):
        headers = {} if key is None else {'Authorization': f'Bearer {self.keys[key]}'}
        return self.http.post('/mcp', headers=headers, json={
            'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params,
        })

    def grant(self):
        with self.engine.begin() as db:
            db.execute(insert(MCPPermission).values(client_id=self.client_id, tool='hunt_history'))

    def test_transport_compatibility(self):
        headers = {'Authorization': f'Bearer {self.keys[0]}'}
        del self.http.headers['accept']
        init = {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
            'protocolVersion': '2025-11-25', 'capabilities': {}, 'clientInfo': {'name': 'test', 'version': '1'},
        }}
        for path in ('/mcp', '/mcp/'):
            response = self.http.post(path, headers=headers, json=init, follow_redirects=False)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.json()['result']['serverInfo']['version'])
        for header, value, expected in [('Accept', 'text/plain', 406), ('Origin', 'https://other.test', 403)]:
            response = self.http.post('/mcp', headers={**headers, header: value}, json=init)
            self.assertEqual(response.status_code, expected)

    def test_audit_failure_does_not_disclose_results_or_mask_rejections(self):
        self.grant()
        with patch('backend.mcp_server.audit', side_effect=SQLAlchemyError('private')):
            for name, arguments, code in [('unknown', {}, -32003), ('hunt_history', {}, -32602),
                                          ('hunt_history', {'world_id': 1044}, -32603)]:
                result = self.rpc('tools/call', name=name, arguments=arguments).json()
                self.assertEqual(result['error']['code'], code)
                self.assertNotIn('private', str(result))
                self.assertNotIn('result', result)
            self.assertEqual(result['error']['message'], 'Audit unavailable')

    def test_grants_and_disable_apply_without_reconnecting(self):
        self.assertEqual(self.rpc(key=None).status_code, 401)
        self.assertEqual(self.rpc().json()['result']['tools'], [])
        call = {'name': 'hunt_history', 'arguments': {'world_id': 1044}}
        self.assertEqual(self.rpc('tools/call', **call).json()['error']['code'], -32003)
        self.grant()
        self.assertEqual([t['name'] for t in self.rpc().json()['result']['tools']], ['hunt_history'])
        self.assertFalse(self.rpc('tools/call', **call).json()['result'].get('isError', False))
        with self.engine.begin() as db:
            db.execute(update(MCPClient).values(status='disabled'))
            self.assertEqual(set(db.scalars(select(MCPUsageLog.status))), {'forbidden', 'ok'})
        self.assertEqual(self.rpc(key=1).status_code, 401)

    def test_input_errors_name_the_field_without_echoing_values(self):
        with self.engine.begin() as db:
            db.execute(insert(MCPPermission), [
                {'client_id': self.client_id, 'tool': tool} for tool in ('weather_forecast', 'fishing_windows')
            ])
        for tool in self.rpc().json()['result']['tools']:
            limit = tool['inputSchema']['properties']['limit']
            self.assertEqual(tool['inputSchema']['properties']['territory']['minLength'], 1)
            self.assertEqual((limit['minimum'], limit['maximum']), (1, 12))
        for args, hint in [({}, 'territory'), ({'territory': ''}, 'territory'),
                           ({'territory': '海港', 'typo': 'private'}, 'Allowed fields'),
                           ({'territory': '海港', 'limit': 'private'}, 'integer'),
                           ({'territory': '海港', 'limit': 99}, '12')]:
            error = self.rpc('tools/call', name='weather_forecast', arguments=args).json()['error']
            self.assertEqual(error['code'], -32602)
            self.assertIn(hint, error['message'])
            self.assertNotIn('private', error['message'])

    def test_market_structured_price_and_missing_or_unavailable_data(self):
        from jsonschema import validate
        from tests.test_market import MARKET, mock_api
        import httpx

        with self.engine.begin() as db:
            db.execute(insert(MCPPermission).values(client_id=self.client_id, tool='market_price'))
        schema = self.rpc().json()['result']['tools'][0]['outputSchema']
        def price(world=1044, item=5179):
            return self.rpc('tools/call', name='market_price', arguments={'world_id': world, 'item_id': item}).json()

        row = {'pricePerUnit': 48, 'quantity': 2, 'hq': False}
        with mock_api(lambda request: httpx.Response(200, json={**MARKET, 'listings': [row]})):
            data = price()['result']['structuredContent']
            validate(data, schema)
            self.assertEqual(data['listings'], [{'price_per_unit': 48, 'quantity': 2, 'hq': False}])
        with mock_api(lambda request: httpx.Response(404)):
            for world, item in ((999999, 5179), (1044, 999999)):
                error = price(world, item)['error']
                self.assertEqual(error['code'], -32602)
                self.assertIn('world_id', error['message'])
                self.assertIn('item_id', error['message'])
        with mock_api(lambda request: httpx.Response(503)):
            self.assertEqual(price()['error']['code'], -32603)

    def test_market_world_list_and_all_china(self):
        import httpx
        from jsonschema import validate
        from tests.test_market import MARKET, mock_api

        with self.engine.begin() as db:
            db.execute(insert(MCPPermission).values(client_id=self.client_id, tool='market_price'))
            db.execute(insert(World), [
                dict(id=n, name=name, world_id=world, area_id=1, group_id=1, alter_names='')
                for n, (world, name) in enumerate([(1044, '拉诺西亚'), (1060, '萌芽池')], 1)
            ])
        tool = self.rpc().json()['result']['tools'][0]
        def price(**kwargs):
            return self.rpc('tools/call', name='market_price', arguments={'item_id': 5179, **kwargs}).json()

        with mock_api(lambda r: httpx.Response(200, json=MARKET)):
            result = price(world_ids=[1044])['result']['structuredContent']
            validate(result, tool['outputSchema'])
            self.assertEqual(result['world_ids'], [1044])
            self.assertEqual(result['listings'], [])
        region = {'itemID': 5179, 'regionName': '中国', 'worldUploadTimes': {'1060': 77, '1044': 33},
                  'listings': [{'worldID': 1060, 'pricePerUnit': 7, 'quantity': 2, 'hq': False}]}
        with mock_api(lambda r: httpx.Response(200, json=region)):
            for args in ({}, {'world_ids': [1044, 1060]}):
                result = price(**args)['result']['structuredContent']
                validate(result, tool['outputSchema'])
                self.assertEqual(result['listings'][0]['world_name'], '萌芽池')
        with mock_api(lambda r: self.fail('invalid selection reached upstream')):
            for args in ({'world_ids': [99999]}, {'world_ids': [1044], 'world_id': 1060}):
                self.assertEqual(price(**args)['error']['code'], -32602)
        from jsonschema import ValidationError
        validate({'item_id': 5179, 'world_ids': [1044] * 64}, tool['inputSchema'])
        for ids in ([], [0], [1044] * 65):
            with self.assertRaises(ValidationError):
                validate({'item_id': 5179, 'world_ids': ids}, tool['inputSchema'])

    def test_independent_game_grants_and_market_weight(self):
        with self.engine.begin() as db:
            db.execute(insert(MCPPermission), [
                {'client_id': self.client_id, 'tool': tool} for tool in TOOL_COSTS
            ])
        tools = self.rpc().json()['result']['tools']
        self.assertEqual({tool['name'] for tool in tools}, set(TOOL_COSTS))
        self.assertTrue(all(tool['inputSchema']['additionalProperties'] is False for tool in tools))
        reply = self.rpc('tools/call', name='ocean_fishing', arguments={'limit': 1}).json()
        self.assertIn('result', reply)

        with patch('backend.mcp_server.quota', side_effect=QuotaExceeded(5)) as acquire:
            reply = self.rpc('tools/call', name='market_price', arguments={'world_id': 1044, 'item_id': 2})
            self.assertEqual(reply.json()['error']['code'], -32029)
            self.assertEqual(acquire.call_args.args[-1], 5)

    def test_gallery_grants_are_independent_and_hide_uploader(self):
        url = 'https://i.loli.net/example.png'
        with self.engine.begin() as db:
            user = db.scalar(select(MCPClient.owner_id).where(MCPClient.id == self.client_id))
            db.execute(insert(GalleryImage).values(id=1, owner_id=user, category='海边', url=url, review_status='legacy'))
            db.execute(insert(GalleryImage).values(id=2, owner_id=user, category='海边', url='https://i.loli.net/new.png'))
            db.execute(insert(MCPPermission).values(client_id=self.client_id, tool='gallery_search'))
        tools = self.rpc().json()['result']['tools']
        self.assertEqual([tool['name'] for tool in tools], ['gallery_search'])
        self.assertIn('NSFW', tools[0]['description'])
        result = self.rpc('tools/call', name='gallery_search', arguments={'keyword': '海'}).json()
        self.assertEqual(result['result']['structuredContent']['result'],
                         [{'id': 1, 'url': url, 'category': '海边'}])
        for name, args in [('gallery_random', {}), ('gallery_image', {'image_id': 1, 'include_image': True})]:
            self.assertEqual(self.rpc('tools/call', name=name, arguments=args).json()['error']['code'], -32003)
        with self.engine.begin() as db:
            db.execute(delete(MCPPermission).where(MCPPermission.client_id == self.client_id))
        self.assertEqual(self.rpc('tools/call', name='gallery_search', arguments={}).json()['error']['code'], -32003)

    def test_weather_publication_and_audit(self):
        args = {'territory': '海港', 'limit': 1}
        forecast = {'name': 'weather_forecast', 'arguments': args}
        self.assertEqual(self.rpc('tools/call', **forecast).json()['error']['code'], -32003)
        with self.engine.begin() as db:
            db.execute(insert(MCPPermission), [
                {'client_id': self.client_id, 'tool': tool} for tool in ('weather_forecast', 'fishing_windows')
            ])
        tools = {t['name']: t for t in self.rpc().json()['result']['tools']}
        self.assertEqual(set(tools['weather_forecast']['inputSchema']['properties']), set(args))
        self.assertEqual(set(tools['fishing_windows']['inputSchema']['properties']),
                         {*args, 'weather', 'start_hour', 'end_hour', 'previous_weather'})
        self.assertEqual(self.rpc('tools/call', **forecast).json()['error']['message'], 'Weather catalog unavailable')
        with self.engine.begin() as db:
            db.execute(insert(GameVersion).values(id=1, revision=1, version='one', digest='c' * 64))
            db.execute(insert(GameWeather).values(id=1, name='碧空'))
            db.execute(insert(GameWeatherRate).values(id=0))
            db.execute(insert(GameWeatherRateEntry).values(rate_id=0, position=0, weather_id=1, weight=100))
            db.execute(insert(GameWeatherZone).values(id=1, name='海港', map_id=10, rate_id=0))
        result = self.rpc('tools/call', **forecast).json()['result']
        self.assertEqual(result['structuredContent']['result'][0]['weather'], '碧空')
        with self.engine.begin() as db:
            db.execute(update(GameWeather).values(name='薄雾'))
            db.execute(update(GameVersion).values(revision=2, version='two', digest='d' * 64))
        result = self.rpc('tools/call', name='fishing_windows', arguments={
            **args, 'weather': '薄雾', 'start_hour': 0, 'end_hour': 24,
        }).json()['result']
        self.assertEqual(result['structuredContent']['result'][0]['previous_weather'], '薄雾')
        unknown = self.rpc('tools/call', name='weather_forecast', arguments={'territory': '不存在'}).json()
        self.assertEqual(unknown['error']['code'], -32602)
        self.assertIn('territory', unknown['error']['message'])
        with self.engine.begin() as db:
            Base.metadata.tables[GameWeatherRateEntry.__tablename__].drop(db)
        self.assertEqual(self.rpc('tools/call', **forecast).json()['error']['message'], 'Weather catalog unavailable')
        with self.engine.connect() as db:
            statuses = db.execute(select(MCPUsageLog.tool, MCPUsageLog.status)).all()
            self.assertCountEqual(statuses, [('weather_forecast', 'forbidden'), ('weather_forecast', 'error'),
                                             ('weather_forecast', 'ok'), ('fishing_windows', 'ok'),
                                             ('weather_forecast', 'error'), ('weather_forecast', 'error')])

    def test_unknown_tool_does_not_store_caller_input(self):
        self.grant()
        response = self.rpc('tools/call', name='untrusted_input', arguments={'openid': 'private'})
        self.assertEqual(response.json()['error']['code'], -32003)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(select(MCPUsageLog.tool, MCPUsageLog.status)).one(), ('unknown', 'forbidden'))

    def test_rotated_keys_share_one_quota(self):
        self.grant()
        call = {'name': 'hunt_history', 'arguments': {'world_id': 1044}}

        async def occupy():
            async with Redis.from_url(os.environ['OTTERBOT_TEST_REDIS_URL']) as redis, AsyncExitStack() as leases:
                for _ in range(3):
                    await leases.enter_async_context(quota(redis, self.client_id, 'standard'))
                for key in range(2):
                    error = self.rpc('tools/call', key=key, **call).json()['error']
                    self.assertEqual(error['code'], -32029)
                    self.assertGreater(error['data']['retry_after'], 0)

        asyncio.run(occupy())
        with self.engine.connect() as db:
            self.assertEqual(list(db.scalars(select(MCPUsageLog.status))), ['limited', 'limited'])
