"""Public hunt tools. No listener or persistent clock cache."""

import asyncio
from typing import Annotated, Any, Literal

from mcp import MCPError, types
from mcp.server import MCPServer
from pydantic import Field
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from .hunt_query import _MAX_WORLDS, HuntFilters, clock_page, monster_page

WorldId = Annotated[int, Field(strict=True, gt=0, le=2147483647)]
Query = Annotated[str, Field(max_length=128, pattern=r'^[^\x00]*$')]
Limit = Annotated[int, Field(strict=True, ge=1, le=50)]
Offset = Annotated[int, Field(strict=True, ge=0, le=100000)]


def register(server: MCPServer, engine: Engine) -> None:
    read_only = types.ToolAnnotations(read_only_hint=True)

    async def run(function, *args) -> dict:
        try:
            return await asyncio.to_thread(function, engine, *args)
        except ValueError:
            raise MCPError(-32602, 'Invalid hunt filters or unknown world') from None
        except (SQLAlchemyError, LookupError):
            raise MCPError(-32603, 'Hunt data unavailable') from None

    @server.tool(annotations=read_only)
    async def hunt_clock(
        world_ids: Annotated[list[WorldId], Field(min_length=1, max_length=_MAX_WORLDS)],
        version: Annotated[str, Field(max_length=8)] = '',
        stage: Literal['', 'active', 'cooling'] = '',
        source: Literal['', 'bird', 'sonar', 'manual'] = '',
        query: Query = '', offset: Offset = 0, limit: Limit = 20,
    ) -> dict[str, Any]:
        """Page live hunt clocks for 1–64 distinct game world IDs. Filter by expansion (e.g. 7.0),
        name/zone substring, stage and source (default latest). Active means spawn window opened,
        not confirmed alive. All report times are Unix seconds. Counts are all/active/cooling
        before stage filtering; matched is after filtering. Continue with next_offset if non-null.
        """
        try:
            filters = HuntFilters(world_ids=world_ids, version=version, stage=stage, source=source, query=query)
        except ValueError:
            raise MCPError(-32602, 'Invalid hunt filters') from None
        return await run(clock_page, filters, offset, limit)

    @server.tool(annotations=read_only)
    async def hunt_monster_search(query: Query = '', offset: Offset = 0, limit: Limit = 20) -> dict[str, Any]:
        """Search the hunt catalog by Chinese or English name or zone substring, independent of reports.
        Empty lists all. Info describes triggers; spawn/pop cooldowns are seconds, first_* applies
        after maintenance. Level is the expansion level cap. Continue with non-null next_offset.
        """
        return await run(monster_page, query, offset, limit)
