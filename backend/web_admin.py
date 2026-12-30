"""Web administrator controls for push delivery, traffic, gallery and MCP applications."""

from argparse import Namespace
from typing import Annotated, Literal, get_args
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_serializer, field_validator, model_validator
from sqlalchemy import Select, case, delete, func, insert, select, tuple_, update
from sqlalchemy.dialects.postgresql import array_agg, aggregate_order_by

from backend import mcp_admin, push_guard, push_jobs, traffic
from backend.config import web_admin_ids
from backend.gallery import (
    GalleryBanLog, GalleryImage, GalleryPendingFile, GalleryReviewLog, GalleryUploadBan, ReviewStatus,
)
from backend.gallery_query import MEDIA_COLUMNS, PRIVATE_COLUMNS, storage_usage
from backend.identity import User
from backend.mcp_registry import MCPClient, MCPPermission, MCPUsageLog, TOOL_COSTS
from backend.web_account import HEADERS, require_origin, require_user


def require_admin(response: Response, user_id: UUID = Depends(require_user)) -> UUID:
    if str(user_id) not in web_admin_ids():
        raise HTTPException(403, '需要管理员权限', headers=HEADERS)
    response.headers.update(HEADERS)
    return user_id


router = APIRouter(prefix='/admin', dependencies=[Depends(require_admin)])
write = [Depends(require_origin)]
PAGE_SIZE = 20
Page = Annotated[int, Query(ge=1, le=2**31 - 1)]


class Empty(BaseModel):
    model_config = ConfigDict(extra='forbid')


Control = Literal['all', 'qq', 'web', 'hunt', 'fate']


class Pause(Empty):
    scope: Control
    paused: StrictBool


# Keep the public projection explicit even when internal counters gain new fields.
class Counts(BaseModel):
    requests: int
    exceeded: int
    blocked: int


Category = Literal['query', 'group', 'write', 'search', 'detail', 'sse', 'admin']
CooldownID = Annotated[str, Field(pattern='^[a-f0-9]{32}$')]


class Release(Empty):
    id: CooldownID


class Cooldown(BaseModel):
    id: CooldownID
    category: Category
    remaining_seconds: int


class Released(BaseModel):
    id: CooldownID
    category: Category
    actor: str
    at: str


class Traffic(Counts):
    mode: Literal['observe', 'enforce']
    connections: int
    categories: dict[Category, Counts]
    cooldown_count: int
    cooldowns: list[Cooldown]
    releases: list[Released]


class Scope(BaseModel):
    scope: Control | Literal['test', 'apple', 'google', 'mozilla']
    paused: bool
    rate: int
    sent: int
    failed: int
    expired: int
    blocked: int
    cooldown_seconds: int


class Audit(BaseModel):
    scope: Control
    paused: bool
    actor: UUID
    at: str

    @field_serializer('actor')
    def masked_actor(self, actor: UUID) -> str:
        return f'{actor.hex[:8]}…'


class Guard(BaseModel):
    scopes: list[Scope]
    audit: list[Audit]


class QueueStats(BaseModel):
    pending: int
    oldest_seconds: int
    expired: int
    in_flight: int
    in_flight_seconds: int


class Protection(BaseModel):
    traffic: Traffic
    guard: Guard
    queue: QueueStats


@router.get('/protection', response_model=Protection)
def protection(request: Request):
    engine = request.app.state.engine
    return {'traffic': traffic.snapshot(), 'guard': push_guard.snapshot(engine), 'queue': push_jobs.stats(engine)}


@router.post('/protection', dependencies=write, status_code=204)
def pause(request: Request, body: Pause, actor: UUID = Depends(require_admin)):
    push_guard.set_paused(request.app.state.engine, body.scope, body.paused, actor)


@router.post('/protection/release', dependencies=write, status_code=204)
def release(body: Release, actor: UUID = Depends(require_admin)):
    if not traffic.release(body.id, actor):
        raise HTTPException(409, '冷却已结束，请刷新', headers=HEADERS)


_GALLERY_QUEUE = select(
    GalleryImage.id, GalleryImage.category, GalleryImage.owner_id, GalleryImage.created_at,
    GalleryImage.review_status, GalleryImage.review_version, GalleryImage.reviewed_by, GalleryImage.reviewed_at,
    GalleryImage.rejection_reason, *MEDIA_COLUMNS, *PRIVATE_COLUMNS,
).outerjoin(GalleryPendingFile)


def _gallery_page(request: Request, query: Select, page: int):
    count = select(func.count()).select_from(query.order_by(None).subquery())
    with request.app.state.engine.connect() as db:
        total = db.scalar(count)
        rows = db.execute(query.offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)).mappings()
        return {'items': [dict(row) for row in rows], 'total': total, 'page': page, 'page_size': PAGE_SIZE}


@router.get('/gallery')
def gallery(request: Request, status: ReviewStatus = 'pending', page: Page = 1, owner_id: UUID | None = None,
            category: str = Query('', max_length=32), keyword: str = Query('', max_length=32)):
    filters = [GalleryImage.review_status == status]
    if owner_id is not None:
        filters.append(GalleryImage.owner_id == owner_id)
    query = _GALLERY_QUEUE.where(*filters)
    if name := category.strip():
        query = query.where(GalleryImage.category == name)
    if term := keyword.strip():
        query = query.where(GalleryImage.category.icontains(term, autoescape=True))
    result = _gallery_page(request, query.order_by(GalleryImage.created_at, GalleryImage.id), page)
    # Suggest categories across pending pages without scanning the historical gallery.
    if status == 'pending':
        with request.app.state.engine.connect() as db:
            result['categories'] = list(db.scalars(select(GalleryImage.category).where(*filters)
                                                   .distinct().order_by(GalleryImage.category).limit(100)))
    return result


@router.get('/gallery/stats')
def gallery_stats(request: Request):
    counts = dict.fromkeys(get_args(ReviewStatus), 0)
    query = select(GalleryImage.review_status, func.count()).group_by(GalleryImage.review_status)
    with request.app.state.engine.connect() as db:
        for status, count in db.execute(query):
            counts[status] = count
        return {**counts, 'storage': storage_usage(db)}


@router.get('/gallery/reviews')
def gallery_reviews(request: Request, page: Page = 1, image_id: int | None = Query(None, gt=0, le=2**31 - 1)):
    query = select(GalleryReviewLog)
    if image_id is not None:
        query = query.where(GalleryReviewLog.image_id == image_id)
    return _gallery_page(request, query.order_by(GalleryReviewLog.created_at.desc(), GalleryReviewLog.id.desc()), page)


class ReviewDecision(Empty):
    status: Literal['approved', 'rejected', 'pending']
    reason: str | None = Field(default=None, max_length=500)

    @model_validator(mode='after')
    def validate_reason(self):
        if self.status == 'rejected':
            self.reason = (self.reason or '').strip()
            if not self.reason or '\0' in self.reason:
                raise ValueError('请填写有效的驳回原因')
        elif self.reason is not None:
            raise ValueError('仅驳回图片时可填写原因')
        return self


ReviewVersion = Annotated[int, Field(strict=True, ge=0, le=2**31 - 1)]


class GalleryReview(ReviewDecision):
    version: ReviewVersion


class ReviewTarget(Empty):
    id: int = Field(strict=True, gt=0, le=2**31 - 1)
    version: ReviewVersion


class BatchReview(ReviewDecision):
    items: list[ReviewTarget] = Field(min_length=1, max_length=100)

    @model_validator(mode='after')
    def validate_batch(self):
        if self.status == 'pending' or len({item.id for item in self.items}) != len(self.items):
            raise ValueError('批量操作仅支持通过或驳回，不能重复选择图片')
        return self


def _review(request: Request, actor: UUID, body: ReviewDecision, versions: dict[int, int], *, single: bool):
    reopen = body.status == 'pending'
    allowed = ('approved', 'rejected') if reopen else ('pending', 'legacy', 'failed')
    conflict = HTTPException(409, '图片已变更，请刷新后重新选择。本次审核未保存。', headers=HEADERS)
    with request.app.state.engine.begin() as db:
        # Lock overlapping batches in the same order. Any stale image aborts the whole decision.
        images = db.execute(select(GalleryImage.id, GalleryImage.owner_id, GalleryImage.review_status, GalleryImage.url)
                            .where(GalleryImage.id.in_(versions.keys()))
                            .order_by(GalleryImage.id).with_for_update()).all()
        if single and not images:
            raise HTTPException(404, '图片不存在', headers=HEADERS)
        if len(images) != len(versions) or any(row.review_status not in allowed for row in images):
            raise conflict
        local = [row.id for row in images if row.url is None]
        if local:
            if reopen:
                raise HTTPException(409, '原文件已清理，需重新投稿。', headers=HEADERS)
            available = db.scalars(select(GalleryPendingFile.image_id).join(GalleryImage).where(
                GalleryPendingFile.image_id.in_(local),
                (GalleryImage.review_status == 'failed') | (GalleryPendingFile.expires_at > func.now()),
            )).all()
            if len(available) != len(local):
                raise conflict
        # Existing links can become visible immediately. Private files must first reach S.EE.
        target = case((GalleryImage.url.is_(None), 'publishing'), else_='approved') if body.status == 'approved' else body.status
        changed = db.execute(update(GalleryImage).where(
            tuple_(GalleryImage.id, GalleryImage.review_version).in_(list(versions.items())),
        ).values(
            review_status=target, review_version=GalleryImage.review_version + 1,
            reviewed_by=None if reopen else actor, reviewed_at=None if reopen else func.now(),
            rejection_reason=body.reason,
        ).returning(GalleryImage.id, GalleryImage.review_status)).all()
        if len(changed) != len(images):
            raise conflict
        states = {row.id: row.review_status for row in changed}
        if local:
            if body.status == 'rejected':
                db.execute(delete(GalleryPendingFile).where(GalleryPendingFile.image_id.in_(local)))
            else:
                db.execute(update(GalleryPendingFile).where(GalleryPendingFile.image_id.in_(local))
                           .values(claim_token=None, claimed_at=None))
        db.execute(insert(GalleryReviewLog), [
            dict(image_id=row.id, owner_id=row.owner_id, reviewer_id=actor, previous_status=row.review_status,
                 new_status=states[row.id], reason=body.reason) for row in images
        ])
        if single:
            return dict(db.execute(_GALLERY_QUEUE.where(GalleryImage.id == images[0].id)).mappings().one())
        return {'count': len(changed)}


@router.post('/gallery/{image_id}/review', dependencies=write)
def review_image(request: Request, image_id: Annotated[int, Path(gt=0, le=2**31 - 1)], body: GalleryReview,
                 actor: UUID = Depends(require_admin)):
    return _review(request, actor, body, {image_id: body.version}, single=True)


@router.post('/gallery/batch', dependencies=write)
def review_batch(request: Request, body: BatchReview, actor: UUID = Depends(require_admin)):
    return _review(request, actor, body, {item.id: item.version for item in body.items}, single=False)


class UploadBan(Empty):
    owner_ids: list[UUID] = Field(min_length=1, max_length=100)
    reason: str = Field(max_length=500)

    @model_validator(mode='after')
    def validate_ban(self):
        self.reason = self.reason.strip()
        if not self.reason or '\0' in self.reason or len(set(self.owner_ids)) != len(self.owner_ids):
            raise ValueError('请提供有效的禁投原因，账号不可重复')
        return self


@router.get('/gallery/bans')
def upload_bans(request: Request, page: Page = 1):
    return _gallery_page(request, select(GalleryUploadBan).order_by(
        GalleryUploadBan.created_at.desc(), GalleryUploadBan.owner_id), page)


@router.post('/gallery/bans', dependencies=write)
def ban_uploaders(request: Request, body: UploadBan, actor: UUID = Depends(require_admin)):
    with request.app.state.engine.begin() as db:
        owners = db.scalars(select(User.id).where(
            User.id.in_(body.owner_ids), User.id.in_(select(GalleryImage.owner_id))
        ).order_by(User.id).with_for_update()).all()
        if len(owners) != len(body.owner_ids):
            raise HTTPException(409, '部分投稿人已不存在或没有投稿，请刷新后重新选择', headers=HEADERS)
        banned = set(db.scalars(select(GalleryUploadBan.owner_id).where(GalleryUploadBan.owner_id.in_(owners))))
        rows = [dict(owner_id=owner, actor_id=actor, reason=body.reason) for owner in owners if owner not in banned]
        if rows:
            db.execute(insert(GalleryUploadBan), rows)
            db.execute(insert(GalleryBanLog).values(banned=True), rows)
        return {'count': len(rows)}


@router.delete('/gallery/bans/{owner_id}', dependencies=write, status_code=204)
def unban_uploader(request: Request, owner_id: UUID, actor: UUID = Depends(require_admin)):
    with request.app.state.engine.begin() as db:
        reason = db.scalar(delete(GalleryUploadBan).where(GalleryUploadBan.owner_id == owner_id)
                           .returning(GalleryUploadBan.reason))
        if reason is None:
            raise HTTPException(404, '该账号未被禁止投稿', headers=HEADERS)
        db.execute(insert(GalleryBanLog).values(owner_id=owner_id, actor_id=actor, banned=False, reason=reason))


class Grants(Empty):
    tools: list[str]
    expected_tools: list[str]

    @field_validator('tools', 'expected_tools')
    @classmethod
    def valid_tools(cls, tools: list[str]) -> list[str]:
        if len(set(tools)) != len(tools) or any(tool not in TOOL_COSTS for tool in tools):
            raise ValueError('工具不存在或重复')
        return tools


@router.get('/apps')
def apps(request: Request, status: Literal['pending', 'active', 'disabled'] | None = None, page: Page = 1):
    tools = select(array_agg(aggregate_order_by(MCPPermission.tool, MCPPermission.tool))).where(
        MCPPermission.client_id == MCPClient.id,
    ).scalar_subquery()
    query = select(
        MCPClient.id, MCPClient.name, MCPClient.owner_id, MCPClient.description, MCPClient.external_app_id,
        MCPClient.created_at, MCPClient.approved_at, MCPClient.status, tools.label('tools'),
    ).order_by(MCPClient.created_at.desc(), MCPClient.id.desc())
    if status is not None:
        query = query.where(MCPClient.status == status)
    with request.app.state.engine.connect() as db:
        rows = db.execute(query.offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE + 1)).mappings().all()
    return {'apps': [dict(row, tools=row.tools or []) for row in rows[:PAGE_SIZE]],
            'tool_names': list(TOOL_COSTS), 'has_more': len(rows) > PAGE_SIZE}


@router.get('/apps/{client_id}/usage')
def usage(request: Request, client_id: UUID, page: Page = 1):
    query = select(MCPUsageLog.tool, MCPUsageLog.status, MCPUsageLog.created_at, MCPUsageLog.elapsed_ms).where(
        MCPUsageLog.client_id == client_id,
    ).order_by(MCPUsageLog.created_at.desc(), MCPUsageLog.id.desc())
    with request.app.state.engine.connect() as db:
        if db.scalar(select(MCPClient.id).where(MCPClient.id == client_id)) is None:
            raise HTTPException(404, '应用不存在', headers=HEADERS)
        rows = db.execute(query.offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE + 1)).mappings().all()
    return {'items': [dict(row) for row in rows[:PAGE_SIZE]], 'has_more': len(rows) > PAGE_SIZE}


def _change(request: Request, client_id: UUID, action: str, body: Empty) -> None:
    required = 'pending' if action in ('approve', 'reject') else 'active'
    with request.app.state.engine.begin() as db:
        status = db.scalar(select(MCPClient.status).where(MCPClient.id == client_id).with_for_update())
        if status is None:
            raise HTTPException(404, '应用不存在', headers=HEADERS)
        if status != required:
            raise HTTPException(409, '应用状态已改变，请刷新', headers=HEADERS)
        if isinstance(body, Grants):
            # The client lock blocks new FK references; lock existing grants against CLI revocation.
            owned = MCPPermission.client_id == client_id
            current = set(db.scalars(select(MCPPermission.tool).where(owned).with_for_update()))
            if current != set(body.expected_tools):
                raise HTTPException(409, '工具权限已改变，请刷新', headers=HEADERS)
            desired = set(body.tools)
            if removed := current - desired:
                db.execute(delete(MCPPermission).where(owned, MCPPermission.tool.in_(removed)))
            if added := desired - current:
                db.execute(insert(MCPPermission), [{'client_id': client_id, 'tool': tool} for tool in added])
        if action != 'permissions':
            command = 'approve' if action == 'approve' else 'disable'
            mcp_admin._execute(db, Namespace(command=command, client_id=client_id))


@router.post('/apps/{client_id}/approve', dependencies=write, status_code=204)
def approve(request: Request, client_id: UUID, body: Grants):
    _change(request, client_id, 'approve', body)


@router.post('/apps/{client_id}/permissions', dependencies=write, status_code=204)
def permissions(request: Request, client_id: UUID, body: Grants):
    _change(request, client_id, 'permissions', body)


@router.post('/apps/{client_id}/reject', dependencies=write, status_code=204)
def reject(request: Request, client_id: UUID, body: Empty):
    _change(request, client_id, 'reject', body)


@router.post('/apps/{client_id}/disable', dependencies=write, status_code=204)
def disable(request: Request, client_id: UUID, body: Empty):
    _change(request, client_id, 'disable', body)
