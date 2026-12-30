"""Optional read-only Bird catch-up. HTTP observations never create deliveries."""

import json
import logging
import math
from http.client import HTTPSConnection
from threading import Event
from time import monotonic, time
from urllib.parse import urlencode

from sqlalchemy import Engine, select

from backend.catalog import World
from backend.database import session_scope
from backend.fate_catalog import CATALOG
from backend.fate_store import FateAuditCursor, Observation, record

LOG = logging.getLogger(__name__)
_MAX_BODY = 4 * 1024 * 1024


class AuditBlocked(Exception):
    """Stop until the operator checks permission or rate limits."""


def _get(path: str, **params) -> dict:
    # Direct TLS only: no environment proxy, netrc, redirect or cookie handling.
    conn = HTTPSConnection('nest.garlandtools.cn', timeout=5)
    try:
        conn.request('GET', '/api/hunts/' + path + '?' + urlencode(params),
                     headers={'User-Agent': 'OtterBot/2', 'Accept': 'application/json'})
        response = conn.getresponse()
        if response.status in (401, 403, 429):
            raise AuditBlocked
        if response.status != 200 or response.headers.get_content_type() != 'application/json':
            raise ValueError('Unexpected Bird response')
        body = response.read(_MAX_BODY + 1)
        if len(body) > _MAX_BODY:
            raise ValueError('Oversized Bird response')
        data = json.loads(body)
        if not isinstance(data, dict) or not isinstance(data.get('results'), list):
            raise ValueError('Invalid Bird envelope')
        return data
    finally:
        conn.close()


def _number(value, maximum: int = 2**31 - 1) -> int:
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError('Invalid integer')
    return value


def _seconds(value) -> int | None:
    if value is None:
        return None
    return _number(value, 2**63 - 1) // 1000 or None


def _parse(row: dict, history: bool, now: int) -> Observation | None:
    if not isinstance(row, dict) or row.get('type') != 'fate' or row.get('isFinished') is not history:
        return None
    fate = _number(row['rawId'])
    if fate not in CATALOG:
        return None
    world = _number(row['worldId'])
    if not world:
        return None
    line = 0 if row.get('instance') in (None, '') else _number(row['instance'])
    start, deadline = _seconds(row.get('startedAt')), _seconds(row.get('endsAt'))
    end = _seconds(row.get('endedAt')) if history else None
    first, last = _seconds(row.get('firstSeenAt')), _seconds(row.get('lastUpdated'))
    first = first or last or start or end
    last = last or first
    if not first or not last or first > last or max(last, start or 0, end or 0) > now + 60:
        return None
    if start and (start > last or (deadline and deadline <= start) or (end and end < start)):
        return None
    progress = None if row.get('progress') is None else _number(row['progress'], 100)
    observation = None
    status = 'active'
    if history:
        observation = _number(row['observationId'], 2**63 - 1)
        if not observation or not end:
            return None
        reason = row.get('endedReason')
        if reason == 'completed':
            status, progress = 'completed', 100
        elif reason == 'failed':
            status = 'failed'
        else:
            # Missing reports are not evidence of when (or whether) a boss died.
            status, end = 'unknown', None
    elif progress == 100 or (deadline or last + 900) <= now:
        return None
    x = y = None
    if row.get('x') not in (None, '') and row.get('y') not in (None, ''):
        x, y = float(row['x']), float(row['y'])
        if not math.isfinite(x) or not math.isfinite(y):
            return None
    return Observation(world, fate, line, 'bird-http', first, last, progress, x, y,
                       start, deadline, end, observation, status)


def _merge(engine: Engine, rows: list, history: bool, now: int) -> None:
    reports = []
    for row in rows:
        try:
            report = _parse(row, history, now)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if report:
            reports.append(report)
    if not reports:
        return
    with engine.connect() as conn:
        worlds = set(conn.scalars(select(World.world_id).where(
            World.world_id.in_({r.world_id for r in reports}))))
    for report in reports:
        if report.world_id in worlds:
            with session_scope(engine) as session:
                record(session, report, live=False)


def reconcile(engine: Engine, stop: Event, interval: int) -> None:
    now = int(time())
    cutoff = monotonic() + 30
    params = {'type': 'fate', 'all_worlds': 1}
    snapshot = _get('snapshot', **params)
    _merge(engine, snapshot['results'], False, now)
    # Persist a frozen interval before the first network request. A restart may
    # replay a page, never skip it. HTTP timeouts hold no database connection.
    with session_scope(engine) as db:
        cursor = db.get(FateAuditCursor, 1, with_for_update=True)
        if cursor is None:
            cursor = FateAuditCursor(id=1, since=now - max(86400, interval * 2), until=now, position=0)
            db.add(cursor)
        elif cursor.position == 0 and cursor.until <= cursor.since:
            cursor.until = min(now, cursor.since + 86400)
            cursor.since -= min(interval, 3600)
        since, until, offset = cursor.since, cursor.until, cursor.position
    params.update({'raw_ids': ','.join(map(str, CATALOG)), 'from': since * 1000,
                   'until': until * 1000, 'no_count': 1, 'limit': 50})
    while not stop.is_set() and monotonic() < cutoff:
        data = _get('history', offset=offset, **params)
        rows = data['results']
        more = data.get('hasMore', False)
        if type(more) is not bool or (more and not rows):
            raise ValueError('Invalid Bird pagination')
        _merge(engine, rows, True, now)
        with session_scope(engine) as db:
            cursor = db.get(FateAuditCursor, 1, with_for_update=True)
            if not cursor or (cursor.since, cursor.until, cursor.position) != (since, until, offset):
                return  # Another relay advanced this page.
            if not more:
                cursor.since, cursor.position = until, 0
                return
            offset += len(rows)
            cursor.position = offset


def run_audit(engine: Engine, stop: Event, interval: int) -> None:
    while not stop.is_set():
        try:
            reconcile(engine, stop, interval)
        except AuditBlocked:
            LOG.error('FATE audit disabled: check authorization and rate limits')
            return
        except Exception as exc:
            # Database and HTTP exceptions can contain sensitive payloads.
            LOG.warning('FATE audit failed: %s', type(exc).__name__)
        stop.wait(interval)
