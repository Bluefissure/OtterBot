"""MCP application identities, bearer authentication and metadata-only usage records."""

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import re
from uuid import UUID

from sqlalchemy import (
    BigInteger, CheckConstraint, DateTime, Engine, ForeignKey, Index, String, func, insert,
    select, update,
)
from sqlalchemy.orm import Mapped, mapped_column

from backend.database import Base
from backend.identity import User


class MCPClient(Base):
    __tablename__ = "mcp_clients"
    __table_args__ = (
        CheckConstraint("btrim(name) <> '' AND btrim(external_app_id) <> ''"),
        CheckConstraint("client_type IN ('official', 'third_party', 'agent')"),
        CheckConstraint("status IN ('pending', 'active', 'disabled')"),
        CheckConstraint("tier IN ('standard', 'partner', 'internal')"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    owner_id: Mapped[UUID] = mapped_column(ForeignKey(User.id, ondelete="RESTRICT"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(server_default="")
    client_type: Mapped[str] = mapped_column(String(16))
    external_app_id: Mapped[str | None] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(16), server_default="pending")
    tier: Mapped[str] = mapped_column(String(16), server_default="standard")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(),
    )


class MCPAPIKey(Base):
    __tablename__ = "mcp_api_keys"
    __table_args__ = (CheckConstraint("octet_length(token_hash) = 32"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    client_id: Mapped[UUID] = mapped_column(ForeignKey("mcp_clients.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[bytes] = mapped_column(unique=True)
    prefix: Mapped[str] = mapped_column(String(12))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    note: Mapped[str | None] = mapped_column(String(128))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


TOOL_COSTS = {
    "hunt_history": 1, "world_search": 1, "weather_forecast": 1,
    "fishing_windows": 1, "ocean_fishing": 1, "item_search": 1, "market_price": 5,
    "quest_search": 1, "quest_detail": 1, "quest_graph": 1, "quest_path": 1,
    "hunt_clock": 1, "hunt_monster_search": 1,
    "gallery_search": 1, "gallery_random": 1, "gallery_image": 1,
}


class MCPPermission(Base):
    __tablename__ = "mcp_permissions"
    __table_args__ = (CheckConstraint(f"tool IN {tuple(TOOL_COSTS)}", name="mcp_permissions_tool_check"),)

    client_id: Mapped[UUID] = mapped_column(ForeignKey("mcp_clients.id", ondelete="CASCADE"), primary_key=True)
    tool: Mapped[str] = mapped_column(String(64), primary_key=True)


class MCPUsageLog(Base):
    __tablename__ = "mcp_usage_logs"
    __table_args__ = (
        CheckConstraint("elapsed_ms >= 0"),
        Index("ix_mcp_usage_logs_client_time", "client_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    client_id: Mapped[UUID] = mapped_column(ForeignKey("mcp_clients.id", ondelete="RESTRICT"))
    tool: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32))
    elapsed_ms: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


@dataclass(frozen=True)
class Principal:
    client_id: UUID
    tier: str
    tools: frozenset[str]


def token_hash(token: str) -> bytes:
    # Issued tokens have 256 random bits; the database never receives the bearer.
    return sha256(token.encode("ascii")).digest()


def authenticate(engine: Engine, token: str) -> Principal | None:
    if not re.fullmatch(r"mcp_[A-Za-z0-9_-]{43}", token):
        return None
    with engine.begin() as db:
        match = db.execute(update(MCPAPIKey).where(
            MCPAPIKey.token_hash == token_hash(token),
            MCPAPIKey.revoked_at.is_(None),
            MCPAPIKey.expires_at.is_(None) | (MCPAPIKey.expires_at > func.now()),
            MCPAPIKey.client_id == MCPClient.id,
            MCPClient.status == "active",
        ).values(last_used_at=func.now()).returning(MCPAPIKey.client_id, MCPClient.tier)).one_or_none()
        if match is None:
            return None
        tools = db.scalars(select(MCPPermission.tool).where(MCPPermission.client_id == match.client_id))
        return Principal(match.client_id, match.tier, frozenset(tools))


def audit(engine: Engine, client_id: UUID, tool: str, status: str, elapsed_ms: int) -> None:
    """Record a tool name and outcome label, never arguments, exceptions or credentials."""
    if (tool != "unknown" and tool not in TOOL_COSTS) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", status):
        raise ValueError("Invalid MCP usage labels")
    with engine.begin() as db:
        # An audit writer does not need SELECT(id) for an implicit RETURNING.
        db.execute(insert(MCPUsageLog).inline().values(
            client_id=client_id, tool=tool, status=status, elapsed_ms=elapsed_ms,
        ))
