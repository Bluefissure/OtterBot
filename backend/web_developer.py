"""Self-service MCP applications. Approval, tier and grants remain admin-only."""

from argparse import Namespace
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, insert, select, update

from backend import mcp_admin
from backend.mcp_registry import MCPAPIKey, MCPClient, MCPPermission, TOOL_COSTS
from backend.web_account import require_origin, require_user

router = APIRouter(prefix="/developer")
write = [Depends(require_origin)]


class Application(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=128, pattern=r"^[^\x00]+$")
    description: str = Field(min_length=1, max_length=2000, pattern=r"^[^\x00]+$")
    client_type: Literal["third_party", "agent"]
    external_app_id: str | None = Field(None, min_length=1, max_length=160, pattern=r"^[^\x00]+$")


class Lifetime(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ttl_days: int | None = Field(default=90, strict=True, ge=1, le=3650)


Note = Annotated[str, Field(max_length=128, pattern=r"^[^\x00]*$")]


class NewKey(Lifetime):
    note: Note | None = None


class KeyNote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: Note | None


@router.get("")
def dashboard(request: Request, response: Response, user_id: UUID = Depends(require_user)):
    response.headers["Cache-Control"] = "private, no-store"
    owned = MCPClient.owner_id == user_id
    with request.app.state.engine.connect() as db:
        rows = db.execute(select(MCPClient).where(owned).order_by(MCPClient.created_at.desc())).mappings()
        apps = {row.id: dict(row, tools=[], keys=[]) for row in rows}
        if apps:
            for client_id, tool in db.execute(select(MCPPermission.client_id, MCPPermission.tool).where(
                MCPPermission.client_id.in_(apps.keys()),
            )):
                apps[client_id]["tools"].append(tool)
            keys = select(
                MCPAPIKey.client_id, MCPAPIKey.id, MCPAPIKey.prefix, MCPAPIKey.note, MCPAPIKey.created_at,
                MCPAPIKey.expires_at, MCPAPIKey.revoked_at, MCPAPIKey.last_used_at,
                func.coalesce(MCPAPIKey.expires_at <= func.now(), False).label("expired"),
            ).where(MCPAPIKey.client_id.in_(apps.keys())).order_by(MCPAPIKey.created_at.desc())
            for key in db.execute(keys).mappings():
                apps[key.client_id]["keys"].append(dict(key))
    return {"apps": list(apps.values()), "tool_names": list(TOOL_COSTS)}


@router.post("", dependencies=write, status_code=201)
def apply(request: Request, body: Application, user_id: UUID = Depends(require_user)):
    with request.app.state.engine.begin() as db:
        client_id = db.scalar(insert(MCPClient).values(
            **body.model_dump(), owner_id=user_id, status="pending", tier="standard",
        ).returning(MCPClient.id))
    return {"id": client_id}


def _manage(request: Request, user_id: UUID, client_id: UUID, command: str, *,
            key_id: UUID | None = None, ttl_days: int | None = 90, note: str | None = None):
    with request.app.state.engine.begin() as db:
        # Match admin rotation's key-before-client lock order. Never accept a CLI command from the body.
        owned = select(MCPClient.id).where(MCPClient.id == client_id, MCPClient.owner_id == user_id)
        if key_id is not None:
            key = select(MCPAPIKey.id).where(MCPAPIKey.id == key_id, MCPAPIKey.client_id.in_(owned))
            if db.scalar(key.with_for_update()) is None:
                raise HTTPException(404, "密钥不存在")
        if db.scalar(owned.with_for_update()) is None:
            raise HTTPException(404, "应用不存在")
        try:
            return mcp_admin._execute(db, Namespace(
                command=command, client_id=client_id, key_id=key_id, ttl_days=ttl_days, overlap_seconds=3600,
                note=note,
            ))
        except ValueError as exc:
            raise HTTPException(409, "应用或密钥状态已变化，请刷新后重试") from exc


@router.post("/{client_id}/disable", dependencies=write)
def disable(request: Request, client_id: UUID, user_id: UUID = Depends(require_user)):
    return _manage(request, user_id, client_id, "disable")


@router.post("/{client_id}/keys", dependencies=write)
def issue(request: Request, response: Response, client_id: UUID, body: NewKey,
          user_id: UUID = Depends(require_user)):
    response.headers["Cache-Control"] = "no-store"
    return _manage(request, user_id, client_id, "issue", ttl_days=body.ttl_days,
                   note=(body.note or "").strip() or None)


@router.post("/{client_id}/keys/{key_id}/note", dependencies=write)
def edit_note(request: Request, client_id: UUID, key_id: UUID, body: KeyNote,
              user_id: UUID = Depends(require_user)):
    owned = select(MCPClient.id).where(MCPClient.id == client_id, MCPClient.owner_id == user_id)
    with request.app.state.engine.begin() as db:
        changed = db.scalar(update(MCPAPIKey).where(
            MCPAPIKey.id == key_id, MCPAPIKey.client_id.in_(owned),
        ).values(note=(body.note or "").strip() or None).returning(MCPAPIKey.id))
        if changed is None:
            raise HTTPException(404, "密钥不存在")
    return {"id": changed}


@router.post("/{client_id}/keys/{key_id}/rotate", dependencies=write)
def rotate(request: Request, response: Response, client_id: UUID, key_id: UUID, body: Lifetime,
           user_id: UUID = Depends(require_user)):
    response.headers["Cache-Control"] = "no-store"
    return _manage(request, user_id, client_id, "rotate", key_id=key_id, ttl_days=body.ttl_days)


@router.post("/{client_id}/keys/{key_id}/revoke", dependencies=write)
def revoke(request: Request, client_id: UUID, key_id: UUID, user_id: UUID = Depends(require_user)):
    return _manage(request, user_id, client_id, "revoke-key", key_id=key_id)
