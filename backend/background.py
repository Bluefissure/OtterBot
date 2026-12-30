"""Supervise the five background roles without loading their credentials as root."""
import os
import runpy
import signal
import socket
import stat
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Role:
    uid: int | None  # The group worker uses the socket directory's configured identity.
    command: tuple[str, ...]
    extra_keys: tuple[str, ...] = ()


_BIRD_CONFIG = Path('/run/bird/config.json')
_ROLES = {
    'bird': Role(65534, ('backend.relay', 'receive', 'bird', '--config', str(_BIRD_CONFIG), '--enqueue')),
    'sonar': Role(61543, ('backend.relay', 'receive', 'sonar', '--enqueue')),
    'publisher': Role(61544, ('backend.relay', 'publish'), ('AMQP_URL',)),
    'hunt-retention': Role(61545, ('backend.hunt_retention',)),
    'group-worker': Role(None, ('backend.group_registry', 'listen'),
                         ('QQ_APP_ID', 'QQ_APP_SECRET', 'OTTERBOT_GROUP_UNION_ISSUER')),
}
_ROLE_DIR = Path('/run/roles')
# Abstract AF_UNIX sockets are local to the Linux network namespace and leave no stale file.
_HEALTH = '\0otterbot-background'


def _group_id(key: str) -> int:
    value = int(os.environ.get(key, '61542'))
    if not 0 < value < 2**32 - 1 or any(role.uid == value for role in _ROLES.values()):
        raise ValueError(f'Invalid {key}')
    return value


def _check_file(info: os.stat_result, uid: int, gid: int) -> None:
    if (not stat.S_ISREG(info.st_mode) or (info.st_uid, info.st_gid) != (uid, gid)
            or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)):
        raise PermissionError('Invalid role file permissions')


def _role_files(name: str) -> tuple[Path, ...]:
    primary = _ROLE_DIR / f'{name}.env'
    if name == 'group-worker':
        qq = _ROLE_DIR / 'group-qq.env'
        if qq.exists():
            return primary, qq
    return (primary,)


def _load_environment(name: str) -> None:
    from dotenv import dotenv_values

    uid, gid = os.geteuid(), os.getegid()
    if not uid or not gid or os.getgroups():
        raise PermissionError('Expected an unprivileged role')
    values: dict[str, str | None] = {}
    for index, path in enumerate(_role_files(name)):
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), encoding='utf-8') as stream:
            _check_file(os.fstat(stream.fileno()), uid, gid)
            fields = dotenv_values(stream=stream, interpolate=False)
        if index and (fields.keys() != set(_ROLES[name].extra_keys) or fields.keys() & values.keys()):
            raise ValueError('Expected separate group credentials without overrides')
        values.update(fields)

    required = {'POSTGRES_USER', 'POSTGRES_PASSWORD', 'POSTGRES_DB', *_ROLES[name].extra_keys}
    optional = {'POSTGRES_PORT'}
    if name in ('bird', 'sonar'):
        optional.add('FATE_DISABLED')
    if name == 'bird':
        optional.update(('BIRD_HUNTS_ONLY', 'FATE_AUDIT_SECONDS'))
    if not required <= values.keys() <= required | optional:
        raise ValueError('Unexpected or missing role keys')
    for key, value in values.items():
        if not value or not value.strip():
            raise ValueError('Empty role value')
        os.environ[key] = value
    # The deployment can switch the database without rewriting each role's credentials.
    if database := os.environ.pop('OTTER_DB_NAME', None):
        os.environ['POSTGRES_DB'] = database
    os.environ['POSTGRES_HOST'] = 'db'
    if name == 'group-worker':
        os.environ['OTTERBOT_GROUP_SOCKET'] = '/run/ob-group-registry/events.sock'


def _child(name: str) -> int:
    try:
        _load_environment(name)
        # Run the real __main__ (including its logging and signal policy). Never
        # pass dotenv values in argv or in an exec's initial /proc environment.
        sys.argv = list(_ROLES[name].command)
        runpy.run_module(sys.argv[0], run_name='__main__', alter_sys=True)
        return 0
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else int(exc.code is not None)
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        # Parser, database and transport exceptions can contain secrets.
        print(f'{name} failed: {type(exc).__name__}', file=sys.stderr, flush=True)
        return 1


@dataclass
class Child:
    name: str
    uid: int
    gid: int
    process: subprocess.Popen[bytes] | None = None
    started: float = 0
    retry_at: float = 0
    delay: int = 1

    def maintain(self, now: float) -> None:
        if self.process is not None:
            code = self.process.poll()
            if code is None:
                return
            self.process = None
            if now - self.started >= 60:
                self.delay = 1
            reason = f'exited ({code})'
        elif now >= self.retry_at:
            try:
                self.process = subprocess.Popen(
                    [sys.executable, '-m', 'backend.background', 'child', self.name],
                    user=self.uid, group=self.gid, extra_groups=[], stdin=subprocess.DEVNULL,
                    env={'PYTHONUNBUFFERED': '1', 'PYTHONDONTWRITEBYTECODE': '1',
                         'OTTER_DB_NAME': os.environ.get('OTTER_DB_NAME', '')},
                )
                self.started = now
                return
            except OSError as exc:
                reason = f'launch failed ({type(exc).__name__})'
        else:
            return

        # Listeners already retry transient failures. Repeating permanent
        # authentication failures risks locking out the upstream account.
        if self.name in ('bird', 'sonar'):
            self.retry_at = float('inf')
            action = 'manual restart required'
        else:
            self.retry_at = now + self.delay
            action = f'retrying in {self.delay}s'
            self.delay = min(self.delay * 2, 60)
        print(f'{self.name} {reason}; {action}', file=sys.stderr, flush=True)


def _preflight(children: list[Child]) -> None:
    # Check metadata only, before another role could read a mis-mounted secret.
    for child in children:
        for path in _role_files(child.name):
            _check_file(path.lstat(), child.uid, child.gid)
        if child.name == 'bird':
            _check_file(_BIRD_CONFIG.lstat(), child.uid, child.gid)


def _healthy(children: list[Child], now: float) -> bool:
    # Don't report healthy during a crash loop's startup window.
    return all(c.process is not None and now - c.started >= 2 and c.process.poll() is None for c in children)


def _shutdown(children: list[Child]) -> None:
    deadline = time.monotonic() + 45
    for child in children:
        if child.process is not None:
            # asyncio.run handles SIGINT by cancelling listen and removing the socket.
            child.process.send_signal(signal.SIGINT if child.name == 'group-worker' else signal.SIGTERM)
    for child in children:
        if child.process is not None:
            try:
                child.process.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                child.process.kill()
                child.process.wait()


def _health() -> int:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(2)
        try:
            client.connect(_HEALTH)
            return int(client.recv(1) != b'1')
        except OSError:
            return 1


def _supervise() -> int:
    group_uid, group_gid = _group_id('GROUP_UID'), _group_id('GROUP_GID')
    children = [Child(name, role.uid or group_uid, role.uid or group_gid) for name, role in _ROLES.items()]
    _preflight(children)
    stopping = False

    def stop(*_args: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(_HEALTH)
        server.listen()
        server.settimeout(0.5)
        try:
            while not stopping:
                for child in children:
                    if not stopping:
                        child.maintain(time.monotonic())
                try:
                    client, _ = server.accept()
                except TimeoutError:
                    continue
                with client:
                    live = not stopping and _healthy(children, time.monotonic())
                    try:
                        client.sendall(b'1' if live else b'0')
                    except ConnectionError:
                        pass  # The health probe disconnected.
        finally:
            _shutdown(children)
    return 0


def main() -> int:
    match sys.argv[1:]:
        case []:
            return _supervise()
        case ['health']:
            return _health()
        case ['child', name] if name in _ROLES:
            return _child(name)
        case _:
            return 2


if __name__ == '__main__':
    raise SystemExit(main())
