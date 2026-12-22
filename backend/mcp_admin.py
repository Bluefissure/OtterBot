"""Manage MCP clients and keys. Save issue/rotate stdout securely: tokens cannot be recovered."""

import argparse
from datetime import timedelta
import json
import secrets
import sys
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import Connection, Engine, delete, func, insert, select, update
from sqlalchemy.exc import SQLAlchemyError

from backend.config import Settings
from backend.database import make_engine
from backend.mcp_registry import TOOL_COSTS, MCPAPIKey, MCPClient, MCPPermission, token_hash


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    register = commands.add_parser("register", help="register a pending client for an existing user")
    register.add_argument("--owner", type=UUID, required=True)
    register.add_argument("--name", required=True)
    register.add_argument("--description", default="")
    register.add_argument("--client-type", choices=("official", "third_party", "agent"), required=True)
    register.add_argument("--external-app-id")
    register.add_argument("--tier", choices=("standard", "partner", "internal"), default="standard")
    commands.add_parser("list-clients")
    for command in ("approve", "disable", "grant", "revoke", "list-keys", "issue", "rotate", "revoke-key"):
        sub = commands.add_parser(command)
        sub.add_argument("key_id" if command in ("rotate", "revoke-key") else "client_id", type=UUID)
        if command in ("grant", "revoke"):
            sub.add_argument("tool", choices=tuple(TOOL_COSTS))
        if command in ("issue", "rotate"):
            lifetime = sub.add_mutually_exclusive_group()
            lifetime.add_argument("--ttl-days", type=int, default=90, help="new key lifetime in days (default: 90)")
            lifetime.add_argument("--no-expiry", dest="ttl_days", action="store_const", const=None,
                                  help="new key remains valid until revoked or rotated")
            sub.set_defaults(note=None)
        if command == "rotate":
            sub.add_argument("--overlap-seconds", type=int, default=3600,
                             help="maximum remaining lifetime of the old key (default: 3600)")
    return parser


def _issue(db: Connection, args: argparse.Namespace) -> dict:
    if args.ttl_days is not None and not 1 <= args.ttl_days <= 3650:
        raise ValueError("--ttl-days must be between 1 and 3650")
    expires_at = None if args.ttl_days is None else func.now() + timedelta(days=args.ttl_days)
    if args.command == "rotate":
        if not 0 <= args.overlap_seconds < (args.ttl_days or 3650) * 86400:
            raise ValueError("overlap must be nonnegative and shorter than the new lifetime or 3650 days")
        # PostgreSQL LEAST ignores NULL, so even a perpetual key gets a finite cutoff.
        previous = db.execute(update(MCPAPIKey).where(
            MCPAPIKey.id == args.key_id, MCPAPIKey.revoked_at.is_(None),
            MCPAPIKey.expires_at.is_(None) | (MCPAPIKey.expires_at > func.now()),
        ).values(expires_at=func.least(
            MCPAPIKey.expires_at, func.now() + timedelta(seconds=args.overlap_seconds),
        )).returning(MCPAPIKey.client_id, MCPAPIKey.note)).one_or_none()
        if previous is None:
            raise ValueError("Key does not exist, has expired or is revoked")
        client_id, note = previous
    else:
        client_id, note = args.client_id, args.note
    status = db.scalar(select(MCPClient.status).where(MCPClient.id == client_id).with_for_update())
    if status != "active":
        raise ValueError("An active client is required")
    token = "mcp_" + secrets.token_urlsafe(32)
    key = db.execute(insert(MCPAPIKey).values(
        client_id=client_id, token_hash=token_hash(token), prefix=token[:12], expires_at=expires_at, note=note,
    ).returning(MCPAPIKey.id, MCPAPIKey.prefix, MCPAPIKey.expires_at)).mappings().one()
    return {**key, "token": token}


def _execute(db: Connection, args: argparse.Namespace) -> dict | list[dict]:
    command = args.command
    if command == "register":
        client_id = db.scalar(insert(MCPClient).values(
            owner_id=args.owner, name=args.name.strip(), description=args.description,
            client_type=args.client_type, external_app_id=args.external_app_id, tier=args.tier,
        ).returning(MCPClient.id))
        return {"id": client_id, "status": "pending"}
    if command == "list-clients":
        tools = func.array_agg(MCPPermission.tool).filter(MCPPermission.tool.is_not(None))
        rows = db.execute(select(MCPClient, tools.label("tools")).outerjoin(MCPPermission).group_by(
            MCPClient.id,
        ).order_by(MCPClient.created_at, MCPClient.id)).mappings()
        return [{**row, "tools": row["tools"] or []} for row in rows]
    if command == "list-keys":
        rows = db.execute(select(
            MCPAPIKey.id, MCPAPIKey.prefix, MCPAPIKey.created_at, MCPAPIKey.expires_at,
            MCPAPIKey.revoked_at, MCPAPIKey.last_used_at,
        ).where(MCPAPIKey.client_id == args.client_id).order_by(MCPAPIKey.created_at, MCPAPIKey.id))
        return [dict(row) for row in rows.mappings()]
    if command in ("issue", "rotate"):
        return _issue(db, args)
    if command == "revoke-key":
        key_id = db.scalar(update(MCPAPIKey).where(
            MCPAPIKey.id == args.key_id, MCPAPIKey.revoked_at.is_(None),
        ).values(revoked_at=func.now()).returning(MCPAPIKey.id))
        if key_id is None:
            raise ValueError("Key does not exist or is already revoked")
        return {"id": key_id, "revoked": True}
    if command in ("approve", "disable"):
        allowed = ("pending",) if command == "approve" else ("pending", "active")
        status = "active" if command == "approve" else "disabled"
        transition = update(MCPClient).where(
            MCPClient.id == args.client_id, MCPClient.status.in_(allowed),
        ).values(status=status)
        if command == "approve":
            transition = transition.values(approved_at=func.now())
        client_id = db.scalar(transition.returning(MCPClient.id))
        if client_id is None:
            raise ValueError("Client does not exist or transition is not allowed")
        return {"id": client_id, "status": status}
    if command == "grant":
        db.execute(insert(MCPPermission).values(client_id=args.client_id, tool=args.tool))
    else:
        removed = db.scalar(delete(MCPPermission).where(
            MCPPermission.client_id == args.client_id, MCPPermission.tool == args.tool,
        ).returning(MCPPermission.client_id))
        if removed is None:
            raise ValueError("Permission not granted")
    return {"id": args.client_id, "tool": args.tool, "granted": command == "grant"}


def main(argv: list[str] | None = None, *, engine: Engine | None = None) -> int:
    args = _parser().parse_args(argv)
    owned = engine is None
    try:
        if engine is None:
            engine = make_engine(Settings())
        with engine.begin() as db:
            result = _execute(db, args)
    except (ValidationError, SQLAlchemyError):
        # Neither validation inputs nor database errors (including bind parameters) belong in logs.
        print("MCP admin operation failed; check settings, database and constraints", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        if owned and engine is not None:
            engine.dispose()
    # Never release a bearer before the transaction commits.
    print(json.dumps(result, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
