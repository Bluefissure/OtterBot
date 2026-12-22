"""One-shot QQ group information check using operator-injected environment only."""

import asyncio
import json
import logging
import os
import re
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass
from threading import Lock
from time import monotonic

import httpx


@dataclass(frozen=True, repr=False)
class GroupInfo:
    status: int
    code: int | None
    owner: str | None = None
    union_owner: str | None = None
    name: str | None = None
    memo: str | None = None
    category: str | None = None
    tags: list[str] | None = None
    members: int | None = None


class GroupUnavailable(Exception):
    def __init__(self, result: GroupInfo):
        self.result = result
        super().__init__('QQ group verification unavailable')


def _decode(response: httpx.Response) -> tuple[dict, int | None]:
    try:
        body = response.json()
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise GroupUnavailable(GroupInfo(response.status_code, None))
    raw = body.get('code')
    code = int(raw) if re.fullmatch(r'[0-9]{1,8}', str(raw)) else None
    if response.status_code != 200 or ('code' in body and code != 0):
        raise GroupUnavailable(GroupInfo(response.status_code, code))
    return body, code


# Sync API handlers run separate event loops. Pace starts across all of them.
_rate_lock = Lock()
_next_start = 0.0


async def _pace():
    global _next_start
    while True:
        with _rate_lock:
            now = monotonic()
            delay = _next_start - now
            if delay <= 0:
                _next_start = now + 1 / 30
                return
        await asyncio.sleep(delay)


@asynccontextmanager
async def group_client(app: str, secret: str):
    async with httpx.AsyncClient(base_url='https://api.bot.qq.com', timeout=4, trust_env=False) as client:
        await _pace()
        data, code = _decode(await client.post('/app/getAppAccessToken', json={'appId': app, 'clientSecret': secret}))
        token = data.get('access_token')
        if not isinstance(token, str) or not token.strip() or not token.isascii() or not token.isprintable():
            raise GroupUnavailable(GroupInfo(200, code))
        client.headers.update({'Authorization': f'QQBot {token}', 'Cache-Control': 'no-cache'})
        yield client


async def group_info(client: httpx.AsyncClient, group: str) -> GroupInfo:
    if not re.fullmatch(r'[a-fA-F0-9]{32}', group):
        raise ValueError('Invalid group reference')
    await _pace()
    data, code = _decode(await client.get(f'/v2/groups/{group}/info'))
    if data.get('group_openid') != group:
        raise GroupUnavailable(GroupInfo(200, code))
    owner = data.get('owner_openid')
    union = data.get('owner_union_openid')
    def text(value):
        # Escaped lone surrogates are valid JSON input but cannot be sent as UTF-8.
        return value if isinstance(value, str) and not re.search(r'[\ud800-\udfff]', value) else None

    tags = data.get('group_tags')
    members = data.get('group_member_num')
    return GroupInfo(
        200, code, owner if isinstance(owner, str) and owner.strip() else None,
        union if isinstance(union, str) and union.strip() else None,
        name=text(data.get('group_name')), memo=text(data.get('group_finger_memo')),
        category=text(data.get('group_class_text')),
        tags=tags if isinstance(tags, list) and all(text(t) is not None for t in tags) else None,
        members=members if type(members) is int and 0 <= members <= 2**31 - 1 else None,
    )


async def _probe(app: str, secret: str, group: str) -> GroupInfo:
    async with group_client(app, secret) as client:
        return await group_info(client, group)


def main() -> int:
    app = os.getenv('QQ_APP_ID')
    secret = os.getenv('QQ_APP_SECRET')
    group = os.getenv('QQ_TEST_GROUP_OPENID', '')
    status = code = None
    owner = union = False
    if app and secret and re.fullmatch(r'[a-fA-F0-9]{32}', group):
        try:
            result = asyncio.run(_probe(app, secret, group))
            status, code = result.status, result.code
            owner, union = bool(result.owner), bool(result.union_owner)
        except GroupUnavailable as exc:
            status, code = exc.result.status, exc.result.code
        except (httpx.HTTPError, ValueError):
            pass
    print(json.dumps({'http': status, 'code': code, 'owner_openid_present': owner,
                      'owner_union_openid_present': union}))
    return 0 if union else 1


if __name__ == '__main__':
    # HTTPX request logs include the group path. Never emit them from this process.
    logging.disable(logging.CRITICAL)
    if len(sys.argv) != 1:
        raise SystemExit(2)
    raise SystemExit(main())
