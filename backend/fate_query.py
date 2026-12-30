"""Read-only special FATE clocks. All world identifiers here are game IDs."""

from time import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, field_validator
from sqlalchemy import Engine, func, select

from .fate_catalog import CATALOG
from .hunt_query import _WorldData
from .fate_store import FateOccurrence as Occurrence

_TARGETS = {entry['target_id'] for entry in CATALOG.values()}
_VERSIONS = {entry['version'] for entry in CATALOG.values()}
_FINALS = {key for key, entry in CATALOG.items() if entry['final']}
_RULES = {e['target_id']: e for e in CATALOG.values() if e['final']}


class FateFilters(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    world_ids: list[PositiveInt] = Field(min_length=1, max_length=64)
    target_ids: list[PositiveInt] | None = Field(None, max_length=len(_TARGETS))
    version: str = ''
    query: str = Field('', max_length=256, pattern=r'^[^\x00]*$')

    @field_validator('world_ids')
    @classmethod
    def worlds(cls, ids: list[int]) -> list[int]:
        if len(set(ids)) != len(ids) or max(ids) > 2**31 - 1:
            raise ValueError('服务器编号无效')
        return ids

    @field_validator('target_ids')
    @classmethod
    def targets(cls, ids: list[int] | None) -> list[int] | None:
        if ids is not None and (len(ids) != len(set(ids)) or not _TARGETS.issuperset(ids)):
            raise ValueError('特殊 FATE 编号无效')
        return ids

    @field_validator('version')
    @classmethod
    def version_known(cls, value: str) -> str:
        if value and value not in _VERSIONS:
            raise ValueError('版本无效')
        return value


class FateQuery(FateFilters):
    world_ids: list[PositiveInt] = Field(default_factory=list, min_length=1, max_length=64)
    view: Literal['clock', 'active', 'history'] = 'clock'
    sort: Literal['asc', 'desc'] | None = None
    offset: int = Field(0, ge=0, le=2**31 - 1)
    limit: int = Field(100, ge=1, le=500)


class AlertQuery(FateFilters):
    since: int = Field(ge=0, le=2**63 - 1)


def matches(filters: FateFilters, entry: dict, zone: str) -> bool:
    if filters.target_ids is not None and entry['target_id'] not in filters.target_ids:
        return False
    if filters.version and filters.version != entry['version']:
        return False
    term = filters.query.strip().casefold()
    return not term or any(term in value.casefold() for value in (entry['nickname'], entry['name'], entry['zone'], zone))


_FIELDS = ('id', 'instance', 'first_seen', 'last_seen', 'started_at', 'ends_at', 'ended_at',
           'progress', 'source', 'x', 'y', 'alerted_at')


def _expiry(row: dict) -> int:
    return row['ends_at'] if row['ends_at'] is not None else row['last_seen'] + 900


def _row(entry: dict, world: int, now: int, record=None, completed: int | None = None) -> dict:
    result = {**entry, **{key: getattr(record, key, None) for key in _FIELDS}, 'world_id': world,
              'status': 'unknown', 'last_completed': completed, 'window_start': None, 'window_end': None}
    if record is None:
        result.update(instance=0, source='')
    else:
        result.update(status=record.status, zone=record.zone or entry['zone'])
        if result['status'] == 'active' and _expiry(result) <= now:
            result['status'] = 'unknown'
    rule = _RULES[entry['target_id']]
    low, high = rule['window_min'], rule['window_max']
    result.update(window_min=low, window_max=high)
    if completed is not None and low is not None and high is not None:
        result.update(window_start=completed + low, window_end=completed + high)
    return result


def _active(now: int):
    return ((Occurrence.status == 'active') & Occurrence.ended_at.is_(None)
            & (Occurrence.progress.is_(None) | (Occurrence.progress < 100))
            & (func.coalesce(Occurrence.ends_at, Occurrence.last_seen + 900) > now))


def eligible(engine: Engine, world_ids: list[int], since: int) -> list[dict]:
    now = int(time())
    statement = select(Occurrence.__table__).where(
        Occurrence.world_id.in_(world_ids), Occurrence.fate_id.in_(_FINALS), _active(now),
        Occurrence.alerted_at > max(since, now - 60), Occurrence.alerted_at <= now,
    ).order_by(Occurrence.alerted_at, Occurrence.id)
    with engine.connect() as db:
        return [_row(CATALOG[r.fate_id], r.world_id, now, r) for r in db.execute(statement)]


def query(engine: Engine, worlds: list[int], filters: FateQuery, now: int) -> tuple[list[dict], int, int | None]:
    ids = [k for k, e in CATALOG.items() if (filters.target_ids is None or e['target_id'] in filters.target_ids)
           and (not filters.version or filters.version == e['version'])]
    if not ids:
        return [], 0, None
    base = select(Occurrence.__table__).where(Occurrence.world_id.in_(worlds), Occurrence.fate_id.in_(ids))
    if filters.view == 'history':
        if term := filters.query.strip():
            accepted = [k for k in ids if matches(filters, CATALOG[k], '')]
            base = base.where(Occurrence.fate_id.in_(accepted) | Occurrence.zone.icontains(term, autoescape=True))
        stamp = func.coalesce(Occurrence.ended_at, Occurrence.last_seen)
        order = (stamp.asc(), Occurrence.id.asc()) if filters.sort == 'asc' else (stamp.desc(), Occurrence.id.desc())
        with engine.connect() as db:
            total = db.scalar(base.with_only_columns(func.count()).select_from(Occurrence)) or 0
            page = db.execute(base.order_by(*order).limit(filters.limit).offset(filters.offset))
            rows = [_row(CATALOG[r.fate_id], r.world_id, now, r) for r in page]
        return rows, total, min((_expiry(r) for r in rows if r['status'] == 'active'), default=None)

    # Only the newest sighting per variant and line can contribute to a clock.
    # Completion time is independent of that sighting and never inferred from silence.
    partition = (Occurrence.world_id, Occurrence.fate_id, Occurrence.instance)
    ranked = base.add_columns(func.row_number().over(partition_by=partition, order_by=(
        Occurrence.last_seen.desc(), Occurrence.id.desc())).label('position')).subquery()
    # A late preliminary must not hide a running final on the same line.
    current = (ranked.c.status == 'active') & (func.coalesce(ranked.c.ends_at, ranked.c.last_seen + 900) > now)
    latest = select(ranked).where(ranked.c.position == 1).order_by(
        current.desc(), (current & ranked.c.fate_id.in_(_FINALS)).desc(),
        ranked.c.last_seen.desc(), ranked.c.fate_id.in_(_FINALS).desc(), ranked.c.id.desc())
    confirmed = select(*partition, func.max(Occurrence.ended_at)).where(
        Occurrence.world_id.in_(worlds), Occurrence.fate_id.in_(_FINALS.intersection(ids)),
        Occurrence.status == 'completed', Occurrence.ended_at.is_not(None), Occurrence.ended_at <= now,
    ).group_by(*partition)
    completed: dict[tuple[int, int, int], int] = {}
    clocks: dict[tuple[int, int, int], dict] = {}
    with engine.connect() as db:
        for world, fate_id, line, end in db.execute(confirmed):
            if end is not None:
                key = (world, CATALOG[fate_id]['target_id'], line)
                completed[key] = max(end, completed.get(key, 0))
        for r in db.execute(latest):
            entry = CATALOG[r.fate_id]
            key = (r.world_id, entry['target_id'], r.instance)
            if key in clocks or not matches(filters, entry, r.zone):
                continue
            clocks[key] = _row(entry, r.world_id, now, r, completed.get(key))
    if filters.view == 'clock':
        present = {(world, target) for world, target, _ in clocks}
        for world in worlds:
            for fate_id in ids:
                entry = CATALOG[fate_id]
                pair = (world, entry['target_id'])
                if pair not in present and (entry['final'] or filters.query.strip()) and matches(filters, entry, ''):
                    clocks[(*pair, 0)] = _row(entry, world, now)
                    present.add(pair)
    active = filters.view == 'active'
    rows = [row for row in clocks.values() if not active or row['status'] == 'active']

    def order_key(row: dict):
        stamp = row['ends_at' if active else 'last_completed']
        value = stamp or 0
        return (row['status'] != 'active', stamp is None, -value if filters.sort == 'desc' else value,
                row['world_id'], row['target_id'], row['instance'])

    rows.sort(key=order_key)
    expiry = min((_expiry(r) for r in rows if r['status'] == 'active'), default=None)
    return rows[filters.offset:filters.offset + filters.limit], len(rows), expiry


def load_clock(engine: Engine, world: int, now: int) -> _WorldData:
    rows, total, expiry = query(engine, [world], FateQuery(limit=500), now)
    if total > len(rows):
        # Never emit a partial world delta.
        from sqlalchemy.exc import SQLAlchemyError
        raise SQLAlchemyError('FATE world exceeds stream capacity')
    targets = []
    for row in rows:
        if row['id'] is not None:
            row['id'] = str(row['id'])
            targets.append(row)
    return _WorldData(now, None, expiry, set(), targets)
