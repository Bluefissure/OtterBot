"""QQ group settings. Local owner metadata is only a candidate index."""

import asyncio
from contextlib import asynccontextmanager
from typing import Annotated, Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import and_, delete, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.catalog import Monster, World
from backend.config import group_union_issuer, qq_connect_app_id, qq_group_settings
from backend.database import session_scope
from backend.fate_catalog import CATALOG
from backend.fate_groups import FateGroupSubscription
from backend.hunt_catalog import VERSIONS, delivery_worlds
from backend.identity import HuntSubscription, OfficialGroup, QQIdentity, group_owner_binding
from backend.qq_group_info import GroupUnavailable, WebGroupClient, qq_http_client
from backend.web_metrics import qq_wait
from backend.web_account import HEADERS, require_origin, require_user
from utils.hunt_relay.official import accepts_rank

router = APIRouter(prefix='/account/groups')


def _candidates(user_id: UUID):
    issuer = group_union_issuer()
    linked = issuer if issuer and issuer.strip() and issuer == qq_connect_app_id() else None
    return select(OfficialGroup.id, OfficialGroup.app_id, OfficialGroup.group_openid,
                  OfficialGroup.union_issuer, OfficialGroup.owner_union_openid).join(
        QQIdentity, and_(group_owner_binding(linked), QQIdentity.user_id == user_id,
                         QQIdentity.issuer == OfficialGroup.union_issuer,
                         QQIdentity.subject == OfficialGroup.owner_union_openid))


_VERIFY_SECONDS = 5
_VERIFY_WORKERS = 4


class _Pool:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client
        self.active = asyncio.Semaphore(16)
        self.current: WebGroupClient | None = None

    def bind(self, config):
        secret = config.app_secret.get_secret_value()
        if not self.current or self.current.app != config.app_id or self.current.secret != secret:
            self.current = WebGroupClient(self.client, config.app_id, secret)
        return self.current


@asynccontextmanager
async def qq_lifespan(app):
    async with qq_http_client() as client:
        app.state.qq_groups = _Pool(client)
        try:
            yield
        finally:
            del app.state.qq_groups


@asynccontextmanager
async def _pool(app):
    pool = getattr(app.state, 'qq_groups', None)
    if pool is not None:
        yield pool
    else:
        # Standalone router without the website lifespan: never share across loops.
        async with qq_http_client() as client:
            yield _Pool(client)


async def _lookup(pool: _Pool, config, candidates):
    if pool.active.locked():
        return {}
    client = pool.bind(config)
    pending = iter(candidates)
    results = {}

    async def worker():
        for row in pending:
            try:
                info = await client.info(row.group_openid)
            except (httpx.HTTPError, ValueError, GroupUnavailable):
                continue
            if info.union_owner:
                results[row] = info

    try:
        async with pool.active, asyncio.timeout(_VERIFY_SECONDS), asyncio.TaskGroup() as tasks:
            for _ in range(min(len(candidates), _VERIFY_WORKERS)):
                tasks.create_task(worker())
    except TimeoutError:
        # Preserve only completed replies, never a cached owner or profile.
        pass
    return results


def _rows(engine, query):
    with Session(engine) as db:
        return db.execute(query).all()


async def _verify(app, query):
    rows = await run_in_threadpool(_rows, app.state.engine, query)
    if not rows:
        return {}, False
    config = qq_group_settings()
    error = HTTPException(503, '暂时无法向 QQ 核验群主身份，请稍后再试。', headers=HEADERS)
    if config is None:
        raise error
    candidates = [r for r in rows if r.app_id == config.app_id and r.union_issuer == config.union_issuer]
    if not candidates:
        raise error
    async with _pool(app) as pool:
        with qq_wait():
            results = await _lookup(pool, config, candidates)
    verified = {row: results[row] for row in candidates
                if row in results and results[row].union_owner == row.owner_union_openid}
    partial = len(results) != len(rows)
    if partial and not verified:
        raise error
    return verified, partial


@router.get('')
async def groups(request: Request, response: Response, user_id: UUID = Depends(require_user)):
    response.headers.update(HEADERS)
    query = _candidates(user_id).order_by(OfficialGroup.id)
    verified, partial = await _verify(request.app, query)
    return await run_in_threadpool(_settings, request.app.state.engine, query, verified, partial)


def _settings(engine, query, verified, partial):
    empty = {'groups': [], 'worlds': [], 'ranks': []}
    if not verified:
        return empty
    with session_scope(engine) as db:
        # Recheck the binding after network I/O, without holding a connection during QQ calls.
        current = set(db.execute(query.with_for_update(read=True)))
        owned: dict[int, list[dict]] = {r.id: [] for r in verified if r in current}
        if not owned:
            return empty
        rows = db.scalars(select(HuntSubscription).where(
            HuntSubscription.official_group_id.in_(owned), HuntSubscription.enabled,
        ).order_by(HuntSubscription.world_id, HuntSubscription.rank))
        for row in rows:
            if row.rank == 'S' or accepts_rank(row.rank):
                owned[row.official_group_id].append({'world_id': row.world_id, 'rank': row.rank})
        fate: dict[int, list[dict]] = {key: [] for key in owned}
        for sub in db.scalars(select(FateGroupSubscription).where(
                FateGroupSubscription.official_group_id.in_(owned)
        ).order_by(FateGroupSubscription.world_id, FateGroupSubscription.target_id)):
            fate[sub.official_group_id].append({'world_id': sub.world_id, 'target_id': sub.target_id})
        worlds = db.execute(select(World.id, World.world_id, World.name, World.area_id).where(
            World.id.in_(delivery_worlds())).order_by(World.id)).all()
        ranks = db.scalars(select(Monster.rank).distinct().order_by(Monster.rank))
        return {'groups': [{'id': str(row.id), 'role': 'owner', 'subscriptions': owned[row.id],
                            'fate_subscriptions': fate[row.id],
                            'group_name': info.name, 'group_member_num': info.members,
                            'group_finger_memo': info.memo, 'group_class_text': info.category,
                            'group_tags': info.tags}
                           for row, info in verified.items() if row in current],
                'worlds': [dict(id=w.id, name=w.name, area=w.area_id) for w in worlds],
                'fate_worlds': [dict(id=w.world_id, name=w.name, area=w.area_id) for w in worlds],
                'fate_catalog': list(CATALOG.values()),
                'versions': VERSIONS,
                'partial': partial,
                'ranks': ['S', *(r for r in ranks if accepts_rank(r))]}


WorldId = Annotated[int, Field(gt=0, le=2**63 - 1)]
Rank = Annotated[str, Field(pattern=r'^[0-9]{0,15}S$')]


class _Change(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    previous_world_ids: list[WorldId]
    world_ids: list[WorldId]

    @field_validator('world_ids', 'previous_world_ids')
    @classmethod
    def unique(cls, ids: list[int]) -> list[int]:
        if len(set(ids)) != len(ids):
            raise ValueError('服务器编号重复')
        return ids


class _HuntChange(_Change):
    rank: Rank


class _FateChange(_Change):
    target_id: int = Field(gt=0, le=2**31 - 1)


class _Batch(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    kind: Literal['hunt', 'fate']
    changes: list[_HuntChange | _FateChange] = Field(min_length=1, max_length=64)

    @model_validator(mode='after')
    def targets(self):
        seen = set()
        for change in self.changes:
            if len(change.world_ids) > 64 and not set(change.world_ids).issubset(change.previous_world_ids):
                raise ValueError('新增后每项最多 64 服')
            if isinstance(change, _FateChange) != (self.kind == 'fate'):
                raise ValueError('订阅类别不匹配')
            key = change.target_id if isinstance(change, _FateChange) else change.rank
            if key in seen:
                raise ValueError('订阅目标重复')
            seen.add(key)
        return self


class Subscription(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    world_ids: list[WorldId] = Field(min_length=1, max_length=64)
    rank: Rank
    enabled: bool

    @model_validator(mode='before')
    @classmethod
    def legacy_world(cls, value: object) -> object:
        if isinstance(value, dict) and 'world_id' in value and 'world_ids' not in value:
            value = value.copy()
            value['world_ids'] = [value.pop('world_id')]
        return value

    @field_validator('world_ids')
    @classmethod
    def unique_worlds(cls, value: list[int]) -> list[int]:
        if len(set(value)) != len(value):
            raise ValueError('服务器编号重复')
        return value


@router.put('/{group_id}/subscriptions', dependencies=[Depends(require_origin)])
async def configure(request: Request, group_id: Annotated[int, Path(gt=0, le=2**63 - 1)],
                    body: Subscription | _Batch, user_id: UUID = Depends(require_user)):
    query = _candidates(user_id).where(OfficialGroup.id == group_id)
    verified, _ = await _verify(request.app, query)
    return await run_in_threadpool(_write, request.app.state.engine, query, verified, group_id, body)


def _write(engine, query, verified, group_id, body: Subscription | _Batch):
    with session_scope(engine) as db:
        if not verified or db.execute(query.with_for_update()).one_or_none() not in verified:
            raise HTTPException(404, '无法管理此群', headers=HEADERS)
        if isinstance(body, _Batch):
            _batch(db, group_id, body)
        else:
            pairs = {(world, body.rank) for world in body.world_ids}
            if body.enabled:
                _save_hunts(db, group_id, pairs, set())
            else:
                if db.scalar(select(func.count(World.id)).where(World.id.in_(body.world_ids))) != len(pairs):
                    raise HTTPException(422, '服务器不可用', headers=HEADERS)
                _save_hunts(db, group_id, set(), pairs)
    return Response(status_code=204, headers=HEADERS)


def _batch(db: Session, group_id: int, body: _Batch):
    # Compare only the edited targets under the group's lock. A stale tab must
    # not silently replace another edit, nor reset the age of unchanged opt-ins.
    fate = body.kind == 'fate'
    if fate:
        sub = FateGroupSubscription
        rows = select(sub.target_id, sub.world_id).where(sub.official_group_id == group_id)
    else:
        hunt = HuntSubscription
        rows = select(hunt.rank, hunt.world_id).where(hunt.official_group_id == group_id, hunt.enabled)
    current: dict[int | str, set[int]] = {}
    for key, world in db.execute(rows):
        current.setdefault(key, set()).add(world)
    added, removed = set(), set()
    for change in body.changes:
        key = change.target_id if isinstance(change, _FateChange) else change.rank
        before = current.get(key, set())
        after = set(change.world_ids)
        if before != after and before != set(change.previous_world_ids):
            raise HTTPException(409, '订阅已变更，请刷新后重试', headers=HEADERS)
        added.update((world, key) for world in after - before)
        removed.update((world, key) for world in before - after)
    if not fate:
        _save_hunts(db, group_id, added, removed)
        return
    if added:
        targets = {entry['target_id'] for entry in CATALOG.values()}
        worlds = set(db.scalars(select(World.world_id).where(World.id.in_(delivery_worlds()))))
        if any(world not in worlds or target not in targets for world, target in added):
            raise HTTPException(422, '服务器或特殊 FATE 不可用', headers=HEADERS)
        db.execute(insert(FateGroupSubscription), [
            dict(official_group_id=group_id, world_id=world, target_id=target) for world, target in added
        ])
    if removed:
        db.execute(delete(FateGroupSubscription).where(
            FateGroupSubscription.official_group_id == group_id,
            tuple_(FateGroupSubscription.world_id, FateGroupSubscription.target_id).in_(removed),
        ))


def _save_hunts(db: Session, group_id: int, added, removed):
    if added:
        if not {world for world, _ in added} <= set(db.scalars(delivery_worlds())):
            raise HTTPException(422, '服务器不可用', headers=HEADERS)
        ranks = {rank for _, rank in added} - {'S'}
        if ranks and ranks != set(db.scalars(select(Monster.rank).where(Monster.rank.in_(ranks)))):
            raise HTTPException(422, '狩猎等级不可用', headers=HEADERS)
        subscriptions = insert(HuntSubscription).values([
            dict(official_group_id=group_id, world_id=world, rank=rank, enabled=True)
            for world, rank in added
        ])
        db.execute(subscriptions.on_conflict_do_update(
            index_elements=[HuntSubscription.official_group_id, HuntSubscription.world_id, HuntSubscription.rank],
            set_={'enabled': True}, where=~HuntSubscription.enabled,
        ))
    if removed:
        db.execute(update(HuntSubscription).where(
            HuntSubscription.official_group_id == group_id, HuntSubscription.enabled,
            tuple_(HuntSubscription.world_id, HuntSubscription.rank).in_(removed),
        ).values(enabled=False))
