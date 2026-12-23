"""Pre-registered application keys over stateless MCP Streamable HTTP."""

import asyncio
from contextlib import asynccontextmanager
from time import monotonic
from typing import Annotated

from mcp import MCPError, types
from mcp.server import MCPServer, MethodMiddleware
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field, SecretStr
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import Engine, select
from sqlalchemy.exc import SQLAlchemyError
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from backend.catalog import World
from backend.config import Settings
from backend.database import make_engine
from backend.hunt_query import hunt_history
from backend.mcp_quota import QuotaExceeded, quota
from backend.market import item_search, market_price
from backend.mcp_registry import TOOL_COSTS, Principal, audit, authenticate
from backend.ocean import ocean_fishing
from backend.weather import WeatherUnavailable, fishing_windows, weather_forecast


class MCPSettings(Settings):
    mcp_redis_url: SecretStr = SecretStr('redis://127.0.0.1:6379/0')
    mcp_allowed_hosts: list[str] = ['127.0.0.1:*', 'localhost:*', 'mcp:8002']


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
        await self.app(scope, receive, send)


class ToolPolicy(MethodMiddleware):
    def __init__(self, engine: Engine, redis: Redis):
        self.engine = engine
        self.redis = redis

    async def on_list_tools(self, ctx, params, call_next):
        principal: Principal = ctx.request.state.principal
        result = await call_next(ctx, params)
        return result.model_copy(update={'tools': [t for t in result.tools if t.name in principal.tools]})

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
                raise MCPError(-32603, 'Audit unavailable') from None


def create_app(settings: MCPSettings | None = None):
    settings = settings or MCPSettings()
    engine = make_engine(settings)
    redis = Redis.from_url(settings.mcp_redis_url.get_secret_value(), socket_timeout=2, socket_connect_timeout=2)
    server = MCPServer('OtterBot', middleware=[ToolPolicy(engine, redis)])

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
        """Resolve a Chinese server name to the numeric world_id for hunts and markets. Empty lists all."""
        statement = select(World.world_id, World.name).where(World.world_id > 0).order_by(World.world_id)
        if query.strip():
            statement = statement.where(World.name.contains(query.strip(), autoescape=True))
        with engine.connect() as db:
            return [dict(row) for row in db.execute(statement).mappings()]

    async def weather_query(function, *args):
        try:
            return await asyncio.to_thread(function, engine, *args)
        except (WeatherUnavailable, SQLAlchemyError):
            raise MCPError(-32603, 'Weather catalog unavailable') from None

    @server.tool(name='weather_forecast', annotations=read_only)
    async def forecast(territory: str, limit: int = 3) -> list[dict]:
        """Current and next weather periods for a Chinese zone name. Unix seconds, end exclusive; limit 1–12."""
        return await weather_query(weather_forecast, territory, limit)

    @server.tool(name='fishing_windows', annotations=read_only)
    async def windows(territory: str, weather: str, start_hour: int, end_hour: int,
                      previous_weather: str = '', limit: int = 3) -> list[dict]:
        """Match Chinese weather and ET hours in next 7 real days. Empty weather means any. Hours wrap,
        equal hours mean all day. Unix seconds, end exclusive; limit 1–12. Not a fish species lookup."""
        return await weather_query(fishing_windows, territory, weather, start_hour, end_hour, previous_weather, limit)

    for function in (ocean_fishing, item_search, market_price):
        server.tool(annotations=read_only)(function)

    security = TransportSecuritySettings(allowed_hosts=settings.mcp_allowed_hosts, allowed_origins=[])
    app = server.streamable_http_app(stateless_http=True, json_response=True,
                                      max_request_body_size=65536, transport_security=security)
    app.add_middleware(ApplicationAuth, engine=engine)
    lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def managed_lifespan(app):
        try:
            async with lifespan(app) as state:
                yield state
        finally:
            await redis.aclose()
            engine.dispose()

    app.router.lifespan_context = managed_lifespan
    return app
