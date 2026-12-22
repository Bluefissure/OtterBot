"""Review community adoptions after independently verifying QQ ownership and OneBot setup."""

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import DateTime, Engine, ForeignKey, Index, String, UniqueConstraint, false, func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from backend.config import Settings
from backend.database import Base, make_engine, session_scope
from backend.identity import User


class BotAdoption(Base):
    __tablename__ = "bot_adoptions"
    __table_args__ = (
        UniqueConstraint("owner_id", "user_id"),
        # A pending application is not proof of ownership and cannot reserve another person's QQ.
        Index("uq_bot_adoptions_verified", "user_id", unique=True,
              postgresql_where=text("verified"), sqlite_where=text("verified")),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey(User.id, ondelete="RESTRICT"))
    user_id: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(64))
    auto_accept_friend: Mapped[bool] = mapped_column(server_default=false())
    auto_accept_invite: Mapped[bool] = mapped_column(server_default=false())
    public: Mapped[bool] = mapped_column(server_default=false())
    verified: Mapped[bool] = mapped_column(server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PublicBot(BaseModel):
    model_config = ConfigDict(strict=True, str_strip_whitespace=True, from_attributes=True)

    name: str = Field(min_length=1, max_length=64)
    user_id: str = Field(pattern=r"^[1-9][0-9]+$")
    auto_accept_friend: bool
    auto_accept_invite: bool


def curated_bots() -> dict[str, PublicBot]:
    path = os.getenv("OTTERBOT_PUBLIC_BOTS_FILE")
    if not path:
        return {}
    entries = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(entries, list):
        raise ValueError("Expected an array")
    bots = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("Expected a directory entry")
        if entry.get("public") is not True:
            continue
        bot = PublicBot.model_validate(entry)
        if bot.user_id in bots:
            raise ValueError("Duplicate public account")
        bots[bot.user_id] = bot
    return bots


def main(argv: list[str] | None = None, *, engine: Engine | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="list requests for operator review")
    for action in ("verify", "revoke"):
        commands.add_parser(action).add_argument("id", type=UUID, help="current application ID")
    args = parser.parse_args(argv)
    owned = engine is None
    try:
        if engine is None:
            engine = make_engine(Settings())
        with session_scope(engine) as db:
            if args.command == "list":
                rows = db.execute(select(BotAdoption.__table__).order_by(BotAdoption.created_at)).mappings()
                print(json.dumps([dict(row) for row in rows], default=str))
                return 0
            bot = db.get(BotAdoption, args.id, with_for_update=True)
            verify = args.command == "verify"
            if bot is None or bot.verified == verify:
                print("Application changed or missing; review the current request", file=sys.stderr)
                return 1
            # Retire the file entry first so that withdrawing the adoption cannot republish it.
            if verify and bot.user_id in curated_bots():
                print("Remove this QQ from the curated directory before verification", file=sys.stderr)
                return 1
            bot.verified = verify
            if not verify:
                bot.id = uuid4()
    except (ValueError, OSError, SQLAlchemyError):
        print("Review failed; check configuration, directory and existing ownership", file=sys.stderr)
        return 1
    finally:
        if owned and engine is not None:
            engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
