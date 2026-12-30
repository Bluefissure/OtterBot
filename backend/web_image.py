import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from io import BytesIO
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from backend.config import see_api_key, web_admin_ids
from backend.database import session_scope
from backend.gallery import (
    MAX_OWNER_PENDING, MAX_PENDING, MAX_PENDING_BYTES, GalleryImage, GalleryPendingFile,
    GalleryUploadAttempt, GalleryUploadBan, ReviewStatus,
)
from backend.gallery_media import LIMIT, MAX_FRAMES, convert, frame, media_type
from backend.gallery_query import Shuffle, gallery_page, shuffled_page, storage_usage
from backend.identity import User
from backend.web_account import require_origin, require_user

router = APIRouter(prefix="/image")
PAGE = 24
PRIVATE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
           "Cross-Origin-Resource-Policy": "same-origin"}


@router.get("")
def gallery(request: Request, response: Response, category: str = "", mine: bool = False,
            keyword: str = Query("", max_length=32),
            status: ReviewStatus | None = None,
            before: int | None = Query(None, gt=0, le=2147483647),
            sort: Literal["latest", "random"] = "latest",
            cursor: str | None = Query(None, max_length=43, pattern=r"^[0-9]+(\.[0-9]+){3}$"),
            user_id: UUID = Depends(require_user)):
    response.headers["Cache-Control"] = "private, no-store"
    admin = str(user_id) in web_admin_ids()
    owner = user_id if mine else None
    if status is not None and not mine:
        raise HTTPException(422, "仅「我的上传」支持按审核状态筛选")
    if (sort == "random" and before is not None) or (sort == "latest" and cursor is not None):
        raise HTTPException(422, "分页参数与排序方式不匹配")
    try:
        order = Shuffle.parse(cursor) if cursor else None
    except ValueError:
        raise HTTPException(422, "无效的图库分页参数") from None
    with session_scope(request.app.state.engine) as session:
        if sort == "random":
            page, following = shuffled_page(session, category, keyword, owner, order, PAGE, status=status)
        else:
            query = gallery_page(category, keyword, before, PAGE + 1, owner=owner, with_owner=True, status=status)
            rows = session.execute(query).all()
            page = rows[:PAGE]
            following = page[-1].id if len(rows) > PAGE else None
        banned = session.scalar(select(GalleryUploadBan.owner_id).where(GalleryUploadBan.owner_id == user_id)) is not None
        return {
            "items": [_item(row._asdict(), user_id, admin) for row in page],
            "admin": admin,
            "next": following,
            "categories": sorted({row.category for row in page}),
            "upload": not banned and bool(see_api_key()),
            "upload_banned": banned,
        }


def _item(item: dict, user_id: UUID, admin: bool) -> dict:
    item["mine"] = item.pop("owner_id") == user_id
    item["can_delete"] = (admin or item["mine"]) and item.get("review_status") != "publishing"
    return item


def _capacity(session: Session, user_id: UUID, size: int, digest: str) -> None:
    # Serialize only the short count + insert transaction, never conversion or network I/O.
    if session.get_bind().dialect.name == "postgresql":
        session.execute(select(func.pg_advisory_xact_lock(7425001)))
    usage = storage_usage(session)
    if usage["count"] >= MAX_PENDING or usage["bytes"] + size > MAX_PENDING_BYTES:
        raise HTTPException(409, "暂存区容量不足，请等待管理员处理后再投稿。")
    own = session.scalars(select(GalleryPendingFile.sha256).join(GalleryImage)
                          .where(GalleryImage.owner_id == user_id)).all()
    if digest in own:
        raise HTTPException(409, "这张图片已在你的待处理投稿中。")
    if len(own) >= MAX_OWNER_PENDING:
        raise HTTPException(409, "你已有 10 张待处理图片，请等待审核或撤回部分投稿。")


def _store(request: Request, body: BytesIO, category: str, user_id: UUID):
    engine = request.app.state.engine
    # Charge attempts separately: malformed media and withdrawals cannot refund a request.
    with session_scope(engine) as session:
        session.scalar(select(User.id).where(User.id == user_id).with_for_update())
        now = datetime.now(UTC)
        attempts = session.scalar(select(func.count()).select_from(GalleryUploadAttempt).where(
            GalleryUploadAttempt.owner_id == user_id, GalleryUploadAttempt.created_at > now - timedelta(minutes=1)))
        if attempts is not None and attempts >= 5:
            raise HTTPException(429, "每分钟最多投稿 5 次，请稍后再试。", headers={"Retry-After": "60"})
        session.add(GalleryUploadAttempt(owner_id=user_id, created_at=now))

    body.seek(0)
    media = convert(body)
    digest = hashlib.sha256(media.content).hexdigest()
    with session_scope(engine) as session:
        session.scalar(select(User.id).where(User.id == user_id).with_for_update())
        if session.get(GalleryUploadBan, user_id):
            raise HTTPException(403, "此账号已被禁止向图库投稿。")
        _capacity(session, user_id, len(media.content), digest)
        image = GalleryImage(owner_id=user_id, category=category, width=media.width, height=media.height,
                             frame_count=media.frame_count, duration_ms=media.duration_ms)
        session.add(image)
        session.flush()
        session.add(GalleryPendingFile(image_id=image.id, content=media.content, size_bytes=len(media.content),
                                       sha256=digest, expires_at=datetime.now(UTC) + timedelta(days=7)))
        return {"id": image.id, "review_status": "pending"}


def _require_uploader(request: Request, user_id: UUID = Depends(require_user)) -> UUID:
    with session_scope(request.app.state.engine) as session:
        if session.get(GalleryUploadBan, user_id):
            raise HTTPException(403, "此账号已被禁止向图库投稿。")
    return user_id


@router.post("", dependencies=[Depends(require_origin)], status_code=201)
async def upload(request: Request, category: str, public_consent: bool, user_id: UUID = Depends(_require_uploader)):
    if not see_api_key():
        raise HTTPException(503, "未配置 S.EE 图床，上传暂不可用。")
    if not public_consent:
        raise HTTPException(400, "请确认同意图片公开。")
    category = category.strip()
    if not category.isprintable() or not 1 <= len(category) <= 32:
        raise HTTPException(422, "分类需为 1 至 32 个可打印字符。")
    # Bound in-flight raw input and decoder memory per API process.
    if not hasattr(request.app.state, "gallery_upload_slots"):
        request.app.state.gallery_upload_slots = asyncio.Semaphore(2)
        request.app.state.gallery_conversion = asyncio.Lock()
    async with request.app.state.gallery_upload_slots:
        with BytesIO() as body:
            async for chunk in request.stream():
                if body.tell() + len(chunk) > LIMIT:
                    raise HTTPException(413, "图片大小不能超过 8 MiB。")
                body.write(chunk)
            async with request.app.state.gallery_conversion:
                return await run_in_threadpool(_store, request, body, category, user_id)


@router.get("/{image_id}/preview")
async def preview(request: Request, image_id: int = Path(gt=0, le=2147483647),
                  index: int | None = Query(None, alias="frame", ge=0, le=MAX_FRAMES - 1),
                  user_id: UUID = Depends(require_user)):
    if not hasattr(request.app.state, "gallery_preview_slots"):
        request.app.state.gallery_preview_slots = asyncio.Semaphore(2)
    async with request.app.state.gallery_preview_slots:
        return await run_in_threadpool(_preview, request, image_id, index, user_id)


def _preview(request: Request, image_id: int, index: int | None, user_id: UUID):
    query = select(GalleryPendingFile.content).join(GalleryImage).where(
        GalleryPendingFile.image_id == image_id,
        (GalleryImage.review_status != "pending") | (GalleryPendingFile.expires_at > func.now()))
    if str(user_id) not in web_admin_ids():
        query = query.where(GalleryImage.owner_id == user_id)
    with session_scope(request.app.state.engine) as session:
        content = session.scalar(query)
    if content is None:
        raise HTTPException(404, "图片不存在或无权访问。", headers=PRIVATE)
    if index is not None:
        content = frame(content, index)
    return Response(content, media_type=media_type(content), headers=PRIVATE)


@router.delete("/{image_id}", dependencies=[Depends(require_origin)], status_code=204)
def remove(request: Request, image_id: int = Path(gt=0, le=2147483647), user_id: UUID = Depends(require_user)):
    with session_scope(request.app.state.engine) as session:
        query = select(GalleryImage).where(GalleryImage.id == image_id)
        if str(user_id) not in web_admin_ids():
            query = query.where(GalleryImage.owner_id == user_id)
        image = session.scalar(query.with_for_update())
        if image is None:
            raise HTTPException(404, "未找到可移除的图片。")
        if image.review_status == "publishing":
            raise HTTPException(409, "正在发布，请稍后再移除。")
        session.execute(delete(GalleryPendingFile).where(GalleryPendingFile.image_id == image_id))
        session.delete(image)
