"""Serve an operator-curated public directory, independent of MCP and the legacy database."""

import json
import os
from pathlib import Path

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter()


class PublicBot(BaseModel):
    model_config = ConfigDict(strict=True, str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=64)
    user_id: str = Field(pattern=r"^[1-9][0-9]+$")
    auto_accept_friend: bool
    auto_accept_invite: bool


@router.get("/tata")
def directory(response: Response) -> list[PublicBot] | None:
    """Null means no directory is configured; [] means no entries are public."""
    response.headers["Cache-Control"] = "no-store"
    path = os.getenv("OTTERBOT_PUBLIC_BOTS_FILE")
    if not path:
        return None

    try:
        entries = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(entries, list):
            raise ValueError("Expected an array")
        bots = []
        ids = set()
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError("Expected a directory entry")
            if entry.get("public") is not True:
                continue
            bot = PublicBot.model_validate(entry)
            if bot.user_id in ids:
                raise ValueError("Duplicate public account")
            ids.add(bot.user_id)
            bots.append(bot)
        return bots
    except (OSError, ValueError):
        # Validation messages can contain file contents and paths.
        raise HTTPException(status_code=503, detail="Community directory unavailable") from None
