import asyncio
from typing import Annotated, Any, Literal

from fastapi import HTTPException
from mcp import MCPError, types
from mcp.server import MCPServer
from pydantic import Field
from sqlalchemy import Engine

from . import quest_query
from .quest_query import Kind

QuestId = Annotated[int, Field(ge=1, le=2**63 - 1)]


def register(server: MCPServer, engine: Engine) -> None:
    read_only = types.ToolAnnotations(read_only_hint=True)

    async def run(function, *args, **kwargs):
        try:
            return await asyncio.to_thread(function, engine, *args, **kwargs)
        except HTTPException as exc:
            raise MCPError(-32603 if exc.status_code == 503 else -32602, exc.detail) from None

    @server.tool(annotations=read_only)
    async def quest_search(query: Annotated[str, Field(min_length=1, max_length=128)], kind: Kind = 'all',
                           page: Annotated[int, Field(ge=1, le=100000)] = 1) -> dict[str, Any]:
        """Search multilingual quest names, aliases or #ID. Six summaries per page, plus total."""
        if not query.strip().removeprefix('#').strip():
            raise MCPError(-32602, '请输入任务名或编号')
        result = await run(quest_query.search, query, kind, page)
        return dict(total=result['total'], items=[dict(item, prerequisites=item['prerequisites'][:40],
                                                      pre_count=len(item['prerequisites'])) for item in result['items']])

    @server.tool(annotations=read_only)
    async def quest_detail(quest_id: QuestId) -> dict[str, Any]:
        """Quest level, type and notes. Main-story progress estimates percentage and quests remaining
        to the nearest version endpoint assuming this quest is complete. Not character data; null if unknown."""
        result = await run(quest_query.detail, quest_id)
        notes = result['tooltip']
        result['tooltip'] = [line[:512] for line in notes[:16]]
        result['tooltip_truncated'] = result['tooltip'] != notes
        return result

    @server.tool(annotations=read_only)
    async def quest_graph(quest_id: QuestId, depth: Annotated[int, Field(ge=1, le=10)] = 2,
                          direction: Literal['both', 'pre', 'next'] = 'both', kind: Kind = 'all',
                          page: Annotated[int, Field(ge=1, le=10)] = 1) -> dict[str, Any]:
        """Prerequisites (pre, negative columns) and successors (next, positive) by kind. Root always
        included in graph. Max 400 nodes, 40/page; next lists first 40 matching IDs, next_count gives total."""
        return await run(quest_query.graph, quest_id, depth, direction, kind, page=page)

    @server.tool(annotations=read_only)
    async def quest_path(quest_id: QuestId, end_id: QuestId, kind: Kind = 'all',
                         page: Annotated[int, Field(ge=1, le=30)] = 1) -> dict[str, Any]:
        """Directed routes from quest_id to end_id; kind filters intermediate quests. Total zero if unreachable.
        Max 1200 nodes, 40/page in dependency order; next lists first 40 route IDs, next_count gives total."""
        return await run(quest_query.path, quest_id, end_id, kind, page=page)
