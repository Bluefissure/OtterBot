"""QQ group verification for the website, registry and one-shot probe."""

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


# Pace token and group requests together across all clients in this process.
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


def qq_http_client():
    return httpx.AsyncClient(base_url='https://api.bot.qq.com', timeout=4, trust_env=False)


async def _issue(client: httpx.AsyncClient, app: str, secret: str):
    await _pace()
    start = monotonic()
    data, code = _decode(await client.post('/app/getAppAccessToken', json={'appId': app, 'clientSecret': secret}))
    token = data.get('access_token')
    if not isinstance(token, str) or not token.strip() or not token.isascii() or not token.isprintable():
        raise GroupUnavailable(GroupInfo(200, code))
    return token, start, data.get('expires_in')


@asynccontextmanager
async def group_client(app: str, secret: str):
    async with qq_http_client() as client:
        token, _, _ = await _issue(client, app, secret)
        client.headers.update({'Authorization': f'QQBot {token}', 'Cache-Control': 'no-cache'})
        yield client


def _path(group: str):
    if not re.fullmatch(r'[a-fA-F0-9]{32}', group):
        raise ValueError('Invalid group reference')
    return f'/v2/groups/{group}/info'


class WebGroupClient:
    """One credential generation on the website's event loop."""

    def __init__(self, client: httpx.AsyncClient, app: str, secret: str):
        self.client = client
        self.app = app
        self.secret = secret
        self._refresh = asyncio.Lock()
        self._failures = 0
        self._token: tuple[str, float] | None = None

    async def _access(self):
        failures = self._failures
        async with self._refresh:
            if self._token and monotonic() < self._token[1]:
                return self._token
            # Waiters share failures too. A later request may retry immediately.
            if failures != self._failures:
                raise GroupUnavailable(GroupInfo(503, None))
            try:
                token, start, lifetime = await _issue(self.client, self.app, self.secret)
                if not re.fullmatch(r'[0-9]{1,10}', str(lifetime)):
                    raise GroupUnavailable(GroupInfo(200, None))
                seconds = int(lifetime)
                deadline = start + seconds - min(60, seconds / 10)
                if deadline <= monotonic():
                    raise GroupUnavailable(GroupInfo(200, None))
            except (httpx.HTTPError, ValueError, GroupUnavailable):
                self._failures += 1
                raise
            self._token = token, deadline
            return self._token

    async def info(self, group: str) -> GroupInfo:
        path = _path(group)
        for attempt in range(2):
            token = await self._access()
            await _pace()
            if monotonic() >= token[1] or token is not self._token:
                continue
            response = await self.client.get(path, headers={
                'Authorization': f'QQBot {token[0]}', 'Cache-Control': 'no-cache',
            })
            if response.status_code != 401:
                return _parse(response, group)
            # A delayed rejection must not invalidate a concurrent refresh.
            if self._token is token:
                self._token = None
            if attempt:
                raise GroupUnavailable(GroupInfo(401, None))
        raise GroupUnavailable(GroupInfo(200, None))


async def group_info(client: httpx.AsyncClient, group: str) -> GroupInfo:
    path = _path(group)
    await _pace()
    return _parse(await client.get(path), group)


def _parse(response: httpx.Response, group: str) -> GroupInfo:
    data, code = _decode(response)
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
