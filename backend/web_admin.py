"""Web administrator review of MCP applications and tool grants."""

from argparse import Namespace
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy import delete, insert, select
from sqlalchemy.dialects.postgresql import array_agg, aggregate_order_by

from backend import mcp_admin
from backend.config import web_admin_ids
from backend.mcp_registry import MCPClient, MCPPermission, MCPUsageLog, TOOL_COSTS
from backend.web_account import HEADERS, require_origin, require_user


def require_admin(response: Response, user_id: UUID = Depends(require_user)) -> UUID:
    if str(user_id) not in web_admin_ids():
        raise HTTPException(403, '需要管理员权限', headers=HEADERS)
    response.headers.update(HEADERS)
    return user_id


router = APIRouter(prefix='/admin', dependencies=[Depends(require_admin)])
write = [Depends(require_origin)]
PAGE_SIZE = 20
Page = Annotated[int, Query(ge=1, le=2**31 - 1)]


class Empty(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Grants(Empty):
    tools: list[str]
    expected_tools: list[str]

    @field_validator('tools', 'expected_tools')
    @classmethod
    def valid_tools(cls, tools: list[str]) -> list[str]:
        if len(set(tools)) != len(tools) or any(tool not in TOOL_COSTS for tool in tools):
            raise ValueError('工具不存在或重复')
        return tools


@router.get('/apps')
def apps(request: Request, status: Literal['pending', 'active', 'disabled'] | None = None, page: Page = 1):
    tools = select(array_agg(aggregate_order_by(MCPPermission.tool, MCPPermission.tool))).where(
        MCPPermission.client_id == MCPClient.id,
    ).scalar_subquery()
    query = select(
        MCPClient.id, MCPClient.name, MCPClient.owner_id, MCPClient.description, MCPClient.external_app_id,
        MCPClient.created_at, MCPClient.approved_at, MCPClient.status, tools.label('tools'),
    ).order_by(MCPClient.created_at.desc(), MCPClient.id.desc())
    if status is not None:
        query = query.where(MCPClient.status == status)
    with request.app.state.engine.connect() as db:
        rows = db.execute(query.offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE + 1)).mappings().all()
    return {'apps': [dict(row, tools=row.tools or []) for row in rows[:PAGE_SIZE]],
            'tool_names': list(TOOL_COSTS), 'has_more': len(rows) > PAGE_SIZE}


@router.get('/apps/{client_id}/usage')
def usage(request: Request, client_id: UUID, page: Page = 1):
    query = select(MCPUsageLog.tool, MCPUsageLog.status, MCPUsageLog.created_at, MCPUsageLog.elapsed_ms).where(
        MCPUsageLog.client_id == client_id,
    ).order_by(MCPUsageLog.created_at.desc(), MCPUsageLog.id.desc())
    with request.app.state.engine.connect() as db:
        if db.scalar(select(MCPClient.id).where(MCPClient.id == client_id)) is None:
            raise HTTPException(404, '应用不存在', headers=HEADERS)
        rows = db.execute(query.offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE + 1)).mappings().all()
    return {'items': [dict(row) for row in rows[:PAGE_SIZE]], 'has_more': len(rows) > PAGE_SIZE}


def _change(request: Request, client_id: UUID, action: str, body: Empty) -> None:
    required = 'pending' if action in ('approve', 'reject') else 'active'
    with request.app.state.engine.begin() as db:
        status = db.scalar(select(MCPClient.status).where(MCPClient.id == client_id).with_for_update())
        if status is None:
            raise HTTPException(404, '应用不存在', headers=HEADERS)
        if status != required:
            raise HTTPException(409, '应用状态已改变，请刷新', headers=HEADERS)
        if isinstance(body, Grants):
            # The client lock blocks new FK references; lock existing grants against CLI revocation.
            owned = MCPPermission.client_id == client_id
            current = set(db.scalars(select(MCPPermission.tool).where(owned).with_for_update()))
            if current != set(body.expected_tools):
                raise HTTPException(409, '工具权限已改变，请刷新', headers=HEADERS)
            desired = set(body.tools)
            if removed := current - desired:
                db.execute(delete(MCPPermission).where(owned, MCPPermission.tool.in_(removed)))
            if added := desired - current:
                db.execute(insert(MCPPermission), [{'client_id': client_id, 'tool': tool} for tool in added])
        if action != 'permissions':
            command = 'approve' if action == 'approve' else 'disable'
            mcp_admin._execute(db, Namespace(command=command, client_id=client_id))


@router.post('/apps/{client_id}/approve', dependencies=write, status_code=204)
def approve(request: Request, client_id: UUID, body: Grants):
    _change(request, client_id, 'approve', body)


@router.post('/apps/{client_id}/permissions', dependencies=write, status_code=204)
def permissions(request: Request, client_id: UUID, body: Grants):
    _change(request, client_id, 'permissions', body)


@router.post('/apps/{client_id}/reject', dependencies=write, status_code=204)
def reject(request: Request, client_id: UUID, body: Empty):
    _change(request, client_id, 'reject', body)


@router.post('/apps/{client_id}/disable', dependencies=write, status_code=204)
def disable(request: Request, client_id: UUID, body: Empty):
    _change(request, client_id, 'disable', body)
