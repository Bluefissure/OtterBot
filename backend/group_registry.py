"""Private QQ group discovery worker and one-shot operator import/refresh."""

import asyncio
import fcntl
import json
import logging
import os
import re
import socket
import stat
import sys
from collections import Counter, OrderedDict
from contextlib import AsyncExitStack, contextmanager
from pathlib import Path
from time import monotonic

import httpx
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import SQLAlchemyError

from backend.config import Settings, group_socket, qq_group_settings
from backend.database import make_engine, session_scope
from backend.identity import OfficialGroup
from backend.qq_group_info import GroupUnavailable, group_client, group_info

_GROUP = re.compile(r'[a-fA-F0-9]{32}')
_INTERVAL = 0.5
_COOLDOWN = 60


class Registry:
    def __init__(self, engine: Engine, app: str, secret: str, issuer: str):
        self.engine = engine
        self.app = app
        self.secret = secret
        self.issuer = issuer
        self.clients = AsyncExitStack()
        self.client: httpx.AsyncClient | None = None
        self.renew = self.next_check = 0.0

    async def _client(self) -> httpx.AsyncClient:
        # One serial consumer. Reuse the app token across bursts, not per message.
        delay = self.next_check - monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        self.next_check = monotonic() + _INTERVAL
        if self.client is not None and monotonic() < self.renew:
            return self.client
        await self.clients.aclose()
        client: httpx.AsyncClient = await asyncio.wait_for(
            self.clients.enter_async_context(group_client(self.app, self.secret)), timeout=5,
        )
        self.client = client
        self.renew = monotonic() + 300
        return client

    async def _owner(self, client: httpx.AsyncClient, group: str) -> str | None:
        try:
            info = await group_info(client, group)
        except GroupUnavailable as exc:
            result = exc.result
            if result.status in (403, 404) or result.code == 11253:
                return None
            raise
        owner = info.union_owner
        return owner if owner and re.fullmatch(r'[!-~]{1,128}', owner) else None

    async def check(self, group: str, *, removed: bool = False) -> str:
        try:
            client = None if removed else await self._client()
            with session_scope(self.engine) as db:
                # Serialize the *lookup* too: an overlapping CLI run must never
                # overwrite a newer owner or a removal with an older QQ reply.
                db.execute(text("SET LOCAL lock_timeout = '6s'"))
                db.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))'),
                           {'key': f'qq-group:{self.app}:{group}'})
                async with asyncio.timeout(5):
                    owner = await self._owner(client, group) if client else None
                row = db.scalar(select(OfficialGroup).where(
                    OfficialGroup.app_id == self.app, OfficialGroup.group_openid == group,
                ).with_for_update())
                if not owner:
                    if row is not None:
                        row.owner_union_openid = None
                    return 'revoked'
                if row is None:
                    row = OfficialGroup(app_id=self.app, group_openid=group)
                    db.add(row)
                elif row.union_issuer != self.issuer:
                    # Never relabel a previously stored group ID under another issuer.
                    row.union_group_openid = None
                row.union_issuer = self.issuer
                row.owner_union_openid = owner
                return 'verified'
        except GroupUnavailable as exc:
            if exc.result.status == 401:
                self.renew = 0
        except (TimeoutError, httpx.HTTPError, SQLAlchemyError, ValueError):
            pass
        return 'unavailable'


@contextmanager
def _receiver(path: Path):
    # The directory is a dedicated volume accessible only to the worker and
    # the trusted sender (same UID or host root). No TCP or abstract sockets.
    directory = path.parent.stat()
    if not path.is_absolute() or directory.st_uid != os.geteuid() or stat.S_IMODE(directory.st_mode) != 0o700:
        raise ValueError('Private socket directory required')
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if path.is_socket() and not path.is_symlink():
            path.unlink()  # Stale after unclean shutdown; the directory lock is ours.
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.bind(str(path))
            try:
                path.chmod(0o600)
                sock.setblocking(False)
                yield sock
            finally:
                path.unlink(missing_ok=True)
    finally:
        os.close(fd)


async def listen(registry: Registry, path: Path) -> None:
    loop = asyncio.get_running_loop()
    pending: OrderedDict[tuple[str, bool], None] = OrderedDict()
    cooldown: OrderedDict[str, float] = OrderedDict()
    ready = asyncio.Event()
    packet = re.compile(rb'([+-])' + re.escape(registry.app.encode()) + rb':([a-fA-F0-9]{32})')

    def receive():
        try:
            match = packet.fullmatch(sock.recv(128))
        except BlockingIOError:
            return
        if not match:
            return
        group = match[2].decode('ascii')
        removed = match[1] == b'-'
        if not removed and monotonic() < cooldown.get(group, 0):
            return
        key = (group, removed)
        if removed:
            # Supersede earlier refreshes, but never let a subsequent rejoin
            # erase a pending revocation before the new owner is verified.
            pending.pop((group, False), None)
            cooldown.pop(group, None)
        if key not in pending and len(pending) >= 256:
            if not removed:
                return
            pending.popitem()
        pending[key] = None
        if removed:
            pending.move_to_end(key, last=False)
        ready.set()

    with _receiver(path) as sock:
        loop.add_reader(sock, receive)
        try:
            while True:
                await ready.wait()
                (group, removed), _ = pending.popitem(last=False)
                if not pending:
                    ready.clear()
                if not removed:
                    cooldown[group] = monotonic() + _COOLDOWN
                    cooldown.move_to_end(group)
                    if len(cooldown) > 1024:
                        cooldown.popitem(last=False)
                status = await registry.check(group, removed=removed)
                if status == 'unavailable':
                    cooldown.pop(group, None)
                    print('Group verification unavailable', file=sys.stderr, flush=True)
        finally:
            loop.remove_reader(sock)


def _read_groups() -> list[str]:
    data = sys.stdin.read(1_048_577)
    groups = data.splitlines()
    if len(data) > 1_048_576 or not groups or not all(_GROUP.fullmatch(g) for g in groups):
        raise ValueError('Invalid import')
    return list(dict.fromkeys(groups))


async def _run(command: str, registry: Registry) -> int:
    async with registry.clients:
        if command == 'listen':
            await listen(registry, group_socket())
            return 0
        if command == 'import':
            groups = _read_groups()
        else:
            with registry.engine.connect() as db:
                groups = list(db.scalars(select(OfficialGroup.group_openid).where(
                    OfficialGroup.app_id == registry.app).order_by(OfficialGroup.id)))
        counts = Counter(verified=0, revoked=0, unavailable=0)
        for group in groups:
            counts[await registry.check(group)] += 1
        print(json.dumps(counts))
        return int(bool(counts['revoked'] or counts['unavailable']))


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in ('listen', 'import', 'refresh'):
        print('Usage: python -m backend.group_registry {listen|import|refresh}', file=sys.stderr)
        return 2
    qq = qq_group_settings()
    if (not qq or not re.fullmatch(r'[a-zA-Z0-9_-]{1,64}', qq.app_id)
            or not qq.app_secret.get_secret_value().strip() or not re.fullmatch(r'[!-~]{1,160}', qq.union_issuer)):
        print('Missing or invalid QQ settings', file=sys.stderr)
        return 2
    try:
        engine = make_engine(Settings())
        try:
            return asyncio.run(_run(sys.argv[1], Registry(
                engine, qq.app_id, qq.app_secret.get_secret_value(), qq.union_issuer)))
        finally:
            engine.dispose()
    except (ValueError, OSError, SQLAlchemyError):
        print('Group registry unavailable or invalid input', file=sys.stderr)
        return 2


if __name__ == '__main__':
    # HTTPX request paths and SQL parameters contain private identifiers.
    logging.disable(logging.CRITICAL)
    raise SystemExit(main())
