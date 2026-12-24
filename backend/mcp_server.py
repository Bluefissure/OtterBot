"""Pre-registered application keys over stateless MCP Streamable HTTP."""

import asyncio
import logging
from contextlib import asynccontextmanager
from time import monotonic
from typing import Annotated

from jsonschema import Draft202012Validator
from jsonschema.protocols import Validator
from mcp import MCPError, types
from mcp.server import MCPServer, MethodMiddleware
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import Engine, select
from sqlalchemy.exc import SQLAlchemyError
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from backend import mcp_gallery, mcp_hunt, mcp_quest
from backend.catalog import World
from backend.config import MCPSettings
from backend.database import make_engine
from backend.hunt_query import hunt_history
from backend.mcp_quota import QuotaExceeded, quota
from backend.market import MarketError, MarketId, MarketLimit, MarketNotFound, MarketPrice, item_search, market_price, market_prices
from backend.mcp_registry import TOOL_COSTS, Principal, audit, authenticate
from backend.ocean import ocean_fishing
from backend.weather import UnknownTerritory, UnknownWeather, WeatherUnavailable, fishing_windows, weather_forecast


class ApplicationAuth:
    """Authenticate each HTTP request, including discovery. No OAuth issuer or session identity."""

    def __init__(self, app: ASGIApp, engine: Engine):
        self.app = app
        self.engine = engine

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] == 'http':
            request = Request(scope)
            headers = request.headers.getlist('authorization')
            scheme, _, token = headers[0].partition(' ') if len(headers) == 1 else ('', '', '')
            principal = None
            if scheme.lower() == 'bearer' and token and token.isascii() and len(token) <= 256:
                try:
                    principal = await asyncio.to_thread(authenticate, self.engine, token)
                except SQLAlchemyError:
                    await JSONResponse({'error': 'authentication unavailable'}, 503)(scope, receive, send)
                    return
            if principal is None:
                response = JSONResponse({'error': 'invalid credentials'}, 401, {'WWW-Authenticate': 'Bearer'})
                await response(scope, receive, send)
                return
            request.state.principal = principal
            if scope['path'] == '/mcp/':
                scope = {**scope, 'path': '/mcp', 'raw_path': b'/mcp'}
            if request.method == 'POST' and 'accept' not in request.headers:
                scope = {**scope, 'headers': [*scope['headers'], (b'accept', b'application/json')]}
        await self.app(scope, receive, send)


class ToolPolicy(MethodMiddleware):
    def __init__(self, engine: Engine, redis: Redis):
        self.engine = engine
        self.redis = redis
        self.validators: dict[str, Validator] = {}

    async def on_list_tools(self, ctx, params, call_next):
        principal: Principal = ctx.request.state.principal
        result = await call_next(ctx, params)
        tools = [t.model_copy(update={'input_schema': self.validators[t.name].schema})
                 for t in result.tools if t.name in principal.tools]
        return result.model_copy(update={'tools': tools})

    async def on_call_tool(self, ctx, params, call_next):
        principal: Principal = ctx.request.state.principal
        start = monotonic()
        status = 'error'
        # Never persist arbitrary client-provided names or arguments in the audit log.
        tool = params.name if params.name in TOOL_COSTS else 'unknown'
        try:
            if tool == 'unknown' or tool not in principal.tools:
                status = 'forbidden'
                raise MCPError(-32003, 'Tool not permitted')
            async with asyncio.timeout(30), quota(self.redis, principal.client_id, principal.tier, TOOL_COSTS[tool]):
                arguments = params.arguments or {}
                for error in self.validators[tool].iter_errors(arguments):
                    # ValidationError.message contains the rejected value. Report only schema constraints.
                    if error.validator == 'additionalProperties' and isinstance(error.schema, dict):
                        fields = ', '.join(error.schema['properties'])
                        raise MCPError(-32602, 'Unexpected argument. Allowed fields: ' + fields)
                    if error.validator == 'required':
                        missing = [key for key in error.validator_value if key not in arguments]
                        raise MCPError(-32602, 'Missing required arguments: ' + ', '.join(missing))
                    field = '.'.join(map(str, error.absolute_path)) or 'arguments'
                    raise MCPError(-32602, f'{field}: expected {error.validator} {error.validator_value}')
                result = await call_next(ctx, params)
                if not isinstance(result, types.CallToolResult) or result.is_error:
                    raise MCPError(-32603, 'Tool failed')
                status = 'ok'
                return result
        except QuotaExceeded as exc:
            status = 'limited'
            raise MCPError(-32029, 'Quota exceeded', {'retry_after': exc.retry_after}) from None
        except (RedisError, TimeoutError, SQLAlchemyError):
            raise MCPError(-32603, 'Service unavailable') from None
        finally:
            elapsed = int((monotonic() - start) * 1000)
            try:
                await asyncio.to_thread(audit, self.engine, principal.client_id, tool, status, elapsed)
            except SQLAlchemyError:
                logging.getLogger(__name__).error('MCP audit write failed: tool=%s status=%s', tool, status)
                # Withhold successful results, but never mask an existing rejection.
                if status == 'ok':
                    raise MCPError(-32603, 'Audit unavailable') from None


def create_app(settings: MCPSettings | None = None):
    settings = settings or MCPSettings()
    engine = make_engine(settings)
    redis = Redis.from_url(settings.mcp_redis_url.get_secret_value(), socket_timeout=2, socket_connect_timeout=2)
    policy = ToolPolicy(engine, redis)
    server = MCPServer('OtterBot', version='2.0.0.dev0', middleware=[policy])

    @server.tool(name='hunt_history', annotations=types.ToolAnnotations(read_only_hint=True))
    async def history(world_id: Annotated[int, Field(gt=0, le=2147483647)],
                      limit: Annotated[int, Field(ge=1, le=50)] = 20) -> list[dict]:
        """Public recent hunt sightings by game world ID, newest first."""
        try:
            return await asyncio.to_thread(hunt_history, engine, world_id, limit=limit)
        except SQLAlchemyError:
            raise MCPError(-32603, 'Database unavailable') from None

    read_only = types.ToolAnnotations(read_only_hint=True)

    @server.tool(annotations=read_only)
    def world_search(query: Annotated[str, Field(max_length=32)] = '') -> list[dict]:
        """Resolve CN server names to world_id. Empty lists all; pass IDs as market_price.world_ids or omit for all CN."""
        statement = select(World.world_id, World.name).where(World.world_id > 0).order_by(World.world_id)
        if query.strip():
            statement = statement.where(World.name.contains(query.strip(), autoescape=True))
        with engine.connect() as db:
            return [dict(row) for row in db.execute(statement).mappings()]

    async def weather_query(function, *args):
        try:
            return await asyncio.to_thread(function, engine, *args)
        except UnknownWeather:
            raise MCPError(-32602, '未知天气，请检查 weather 和 previous_weather') from None
        except UnknownTerritory:
            raise MCPError(-32602, '未找到可预报的地图，请检查 territory 是否为中文区域名') from None
        except (WeatherUnavailable, SQLAlchemyError):
            raise MCPError(-32603, 'Weather catalog unavailable') from None

    @server.tool(name='weather_forecast', annotations=read_only)
    async def forecast(territory: Annotated[str, Field(min_length=1)],
                       limit: Annotated[int, Field(ge=1, le=12)] = 3) -> list[dict]:
        """Current and next weather periods for a Chinese zone name. Unix seconds, end exclusive; limit 1–12."""
        return await weather_query(weather_forecast, territory, limit)

    @server.tool(name='fishing_windows', annotations=read_only)
    async def windows(territory: Annotated[str, Field(min_length=1)], weather: str,
                      start_hour: Annotated[int, Field(ge=0, le=23)],
                      end_hour: Annotated[int, Field(ge=0, le=24)], previous_weather: str = '',
                      limit: Annotated[int, Field(ge=1, le=12)] = 3) -> list[dict]:
        """Match Chinese weather and ET hours in next 7 real days. Empty weather means any. Hours wrap,
        equal hours mean all day. Unix seconds, end exclusive; limit 1–12. Not a fish species lookup."""
        return await weather_query(fishing_windows, territory, weather, start_hour, end_hour, previous_weather, limit)

    @server.tool(name='market_price', annotations=read_only)
    async def price(
        item_id: MarketId,
        world_ids: Annotated[list[MarketId], Field(min_length=1, max_length=64)] | None = None,
        limit: MarketLimit = 5,
        world_id: MarketId | None = None,
    ) -> MarketPrice:
        """按单价升序查询在售物品，limit 是合计条数。省略选服查全中国区；world_ids 接受 world_search
        返回的服务器编号列表，每条报价含服名、编号、更新时间（Unix 毫秒）。旧版单服 world_id 不可与列表同传。"""
        if world_id is not None and world_ids is not None:
            raise MCPError(-32602, 'world_ids 和 world_id 不能同时指定')
        try:
            if world_id is not None:
                return await market_price(world_id, item_id, limit)
            catalog = await asyncio.to_thread(world_search)
            if not catalog:
                raise MCPError(-32603, '服务器目录暂不可用')
            return await market_prices({row['world_id']: row['name'] for row in catalog}, world_ids, item_id, limit)
        except MarketNotFound:
            raise MCPError(-32602, '未找到该服务器和物品的市场数据，请用 world_search 核对 world_id、item_search 核对 item_id') from None
        except MarketError:
            raise MCPError(-32603, '市场数据服务暂不可用') from None

    for function in (ocean_fishing, item_search):
        server.tool(annotations=read_only)(function)
    mcp_quest.register(server, engine)
    mcp_hunt.register(server, engine)
    mcp_gallery.register(server, engine)

    security = TransportSecuritySettings(allowed_hosts=settings.mcp_allowed_hosts,
                                         allowed_origins=settings.mcp_allowed_origins)
    app = server.streamable_http_app(stateless_http=True, json_response=True,
                                      max_request_body_size=65536, transport_security=security)
    app.add_middleware(ApplicationAuth, engine=engine)
    lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def managed_lifespan(app):
        try:
            async with lifespan(app) as state:
                policy.validators = {
                    tool.name: Draft202012Validator({**tool.input_schema, 'additionalProperties': False})
                    for tool in await server.list_tools()
                }
                yield state
        finally:
            await redis.aclose()
            engine.dispose()

    app.router.lifespan_context = managed_lifespan
    return app
