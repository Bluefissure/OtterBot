"""PostgreSQL admission control shared by QQ and Web Push workers."""

from contextvars import ContextVar
from math import ceil
from time import sleep
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from sqlalchemy import (BigInteger, Boolean, Column, DateTime, Double, Engine, Integer,
                        Table, Text, Uuid, case, event, func, select, update)

from backend.database import Base

RATES = {'all': 50, 'qq': 5, 'web': 45, 'hunt': 0, 'fate': 0, 'test': 2,
         'apple': 15, 'google': 25, 'mozilla': 10}
CONTROLS = ('all', 'qq', 'web', 'hunt', 'fate')
_guard = Table('push_guard', Base.metadata,
    Column('scope', Text, primary_key=True),
    Column('paused', Boolean, nullable=False, server_default='false'),
    *(Column(name, Double, nullable=False, server_default='0')
      for name in ('watermark', 'next_at', 'until_at')),
    Column('failures', Integer, nullable=False, server_default='0'),
    *(Column(name, BigInteger, nullable=False, server_default='0')
      for name in ('sent', 'failed', 'expired', 'blocked')),
)
_audit = Table('push_guard_audit', Base.metadata,
    Column('id', Uuid, primary_key=True), Column('actor', Uuid, nullable=False),
    Column('scope', Text, nullable=False), Column('paused', Boolean, nullable=False),
    Column('at', DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp(), index=True),
)
tables = (_guard, _audit)
# Only the synchronous sender holding this lease can close a half-open circuit.
_probe = ContextVar('push_probe', default=0.0)


@event.listens_for(_guard, 'after_create')
def _seed(table, db, **kw):
    db.execute(table.insert(), [{'scope': scope} for scope in RATES])


def _scopes(kind: str, endpoint: str) -> tuple[str, ...]:
    if kind not in ('hunt', 'fate', 'test'):
        raise ValueError('Unknown push kind')
    if endpoint == 'qq':
        return 'all', kind, 'qq'
    host = urlsplit(endpoint).hostname or ''
    for suffix, provider in (('apple.com', 'apple'), ('googleapis.com', 'google'),
                             ('mozilla.com', 'mozilla')):
        if host == suffix or host.endswith('.' + suffix):
            return 'all', kind, 'web', provider
    return 'all', kind, 'web'


def _now(db) -> float:
    return float(db.scalar(select(func.extract('epoch', func.clock_timestamp()))))


def _lock(db, scopes):
    rows = db.execute(select(_guard).where(_guard.c.scope.in_(scopes))
                      .order_by(_guard.c.scope).with_for_update()).all()
    if len(rows) != len(scopes):
        raise RuntimeError('Missing push_guard state')
    return {r.scope: r for r in rows}


def acquire(engine: Engine, kind: str, endpoint: str, deadline: float, *, created_at: float | None = None) -> bool:
    scopes = _scopes(kind, endpoint)
    provider = scopes[-1]
    if created_at is None:
        created_at = deadline - 60
    c = _guard.c
    change = update(_guard).where(c.scope.in_(scopes))
    while True:
        with engine.begin() as db:
            rows = _lock(db, scopes)
            now = _now(db)
            channel = rows[provider]
            wait = max(row.next_at for row in rows.values()) - now
            if now >= deadline:
                db.execute(change.values(expired=c.expired + 1))
                return False
            if channel.until_at > now or any(r.paused or created_at <= r.watermark for r in rows.values()):
                db.execute(change.values(blocked=c.blocked + 1))
                return False
            if now + wait >= deadline:
                db.execute(change.values(expired=c.expired + 1))
                return False
            if wait <= 0:
                slots = {s: now + 1 / RATES[s] for s in scopes if RATES[s]}
                lease = now + 30 if channel.until_at else 0.0
                if lease:
                    db.execute(update(_guard).where(c.scope == provider).values(until_at=lease))
                db.execute(change.values(next_at=case(slots, value=c.scope, else_=c.next_at)))
                _probe.set(lease)
                return True
        # No transaction or checked-out connection while waiting for another slot.
        sleep(min(wait, 1.0))


def result(engine: Engine, kind: str, endpoint: str, status: int | None, *, retry_after: float | None = None) -> None:
    scopes = _scopes(kind, endpoint)
    provider = scopes[-1]
    c = _guard.c
    ok = status is not None and 200 <= status < 300
    fault = status is None or status in (408, 429) or status >= 500
    lease = _probe.get()
    _probe.set(0.0)
    with engine.begin() as db:
        row = _lock(db, scopes)[provider]
        counter = c.sent if ok else c.failed
        db.execute(update(_guard).where(c.scope.in_(scopes)).values({counter: counter + 1}))
        if not fault:
            if row.failures and (not row.until_at or row.until_at == lease):
                db.execute(update(_guard).where(c.scope == provider).values(failures=0, until_at=0))
            return
        now = _now(db)
        failures = min(9, row.failures + 1)
        until = row.until_at if row.until_at != lease else 0.0
        if status == 429 or failures >= 3 or row.until_at:
            delay = retry_after if retry_after is not None else getattr(status, 'retry_after', None)
            until = max(until, now + max(delay or 0, min(300, 2 ** failures)))
        db.execute(update(_guard).where(c.scope == provider).values(
            failures=failures, until_at=until, next_at=max(row.next_at, now + 2 ** failures / RATES[provider])))


def set_paused(engine: Engine, scope: str, paused: bool, actor: UUID) -> None:
    if scope not in CONTROLS:
        raise ValueError('Unknown push control')
    with engine.begin() as db:
        row = _lock(db, (scope,))[scope]
        if row.paused == paused:
            return
        db.execute(update(_guard).where(_guard.c.scope == scope).values(paused=paused, watermark=_now(db)))
        db.execute(_audit.insert().values(id=uuid4(), scope=scope, actor=actor, paused=paused))


def snapshot(engine: Engine) -> dict:
    with engine.connect() as db:
        now = _now(db)
        rows = {r.scope: r for r in db.execute(select(_guard))}
        audit = db.execute(select(_audit).order_by(_audit.c.at.desc()).limit(20)).all()
    return {'scopes': [dict(scope=s, rate=RATES[s], paused=r.paused, sent=r.sent, failed=r.failed,
                            expired=r.expired, blocked=r.blocked, cooldown_seconds=max(0, ceil(r.until_at - now)))
                       for s in RATES for r in (rows[s],)],
            'audit': [dict(scope=r.scope, paused=r.paused, actor=str(r.actor), at=r.at.isoformat()) for r in audit]}
