import hashlib
from io import BytesIO
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from PIL import Image, ImageOps
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from backend.config import see_api_key, web_admin_ids
from backend.database import session_scope
from backend.gallery import GalleryImage
from backend.gallery_query import Shuffle, gallery_page, shuffled_page
from backend.web_account import require_origin, require_user

router = APIRouter(prefix="/image")
PAGE = 24
LIMIT = 8 * 1024 * 1024
REPEATED = "Image upload repeated limit, this image exists at: "


@router.get("")
def gallery(request: Request, response: Response, category: str = "", mine: bool = False,
            keyword: str = Query("", max_length=32),
            before: int | None = Query(None, gt=0, le=2147483647),
            sort: Literal["latest", "random"] = "latest",
            cursor: str | None = Query(None, max_length=43, pattern=r"^[0-9]+(\.[0-9]+){3}$"),
            user_id: UUID = Depends(require_user)):
    response.headers["Cache-Control"] = "private, no-store"
    admin = str(user_id) in web_admin_ids()
    owner = user_id if mine else None
    if (sort == "random" and before is not None) or (sort == "latest" and cursor is not None):
        raise HTTPException(422, "分页参数与排序方式不匹配")
    try:
        order = Shuffle.parse(cursor) if cursor else None
    except ValueError:
        raise HTTPException(422, "无效的图库分页参数") from None
    with session_scope(request.app.state.engine) as session:
        if sort == "random":
            page, following = shuffled_page(session, category, keyword, owner, order, PAGE)
        else:
            query = gallery_page(category, keyword, before, PAGE + 1, owner=owner, with_owner=True)
            rows = session.execute(query).all()
            page = rows[:PAGE]
            following = page[-1].id if len(rows) > PAGE else None
        return {
            "items": [{"id": row.id, "url": row.url, "category": row.category,
                       "mine": row.owner_id == user_id,
                       "can_delete": admin or row.owner_id == user_id} for row in page],
            "next": following,
            "categories": sorted({row.category for row in page}),
            "upload": bool(see_api_key()),
        }


def _convert(body: BytesIO) -> bytes:
    try:
        with Image.open(body, formats=("JPEG", "PNG", "WEBP")) as source:
            if source.width * source.height > 16_000_000 or getattr(source, "is_animated", False):
                raise HTTPException(422, "仅支持 1600 万像素以内的静态图片。")
            ImageOps.exif_transpose(source, in_place=True)
            image = source.convert("RGBA" if source.has_transparency_data else "RGB")
            image.info.clear()
            out = BytesIO()
            image.save(out, "WEBP", quality=90)
            return out.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise HTTPException(422, "图片损坏或格式不支持，请使用 JPG、PNG 或 WebP。") from None


def _publish(request: Request, body: BytesIO, token: str, category: str, user_id: UUID):
    payload = _convert(body)
    name = hashlib.sha256(payload).hexdigest()[:24] + ".webp"
    try:
        result = httpx.post("https://s.ee/api/v1/file/upload", headers={"Authorization": token},
                            files={"smfile": (name, payload, "image/webp")}, timeout=30)
    except httpx.HTTPError:
        raise HTTPException(502, "图床连接失败，无法确认上传结果。") from None
    if result.status_code in (401, 403):
        raise HTTPException(503, "图床授权失败，请联系管理员。")
    if result.status_code in (413, 429):
        raise HTTPException(result.status_code, "图片过大或上传过于频繁，请缩小图片或稍后再试。")
    if not result.is_success:
        raise HTTPException(502, "图床上传失败，请稍后再试。")
    try:
        data = result.json()
        if str(data.get("message", "")).startswith(REPEATED):
            raise HTTPException(409, "图床已存在这张图片，请勿重复上传。")
        if data.get("success") is not True:
            raise HTTPException(502, "图床未接受图片，请检查格式或图床额度。")
        url = data["data"]["url"]
        if not isinstance(url, str) or len(url) > 1024:
            raise ValueError
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.username is not None:
            raise ValueError
    except (ValueError, AttributeError, KeyError, TypeError):
        raise HTTPException(502, "图床未返回有效的图片地址。") from None
    try:
        with session_scope(request.app.state.engine) as session:
            session.add(GalleryImage(owner_id=user_id, category=category, url=url))
    except IntegrityError:
        raise HTTPException(409, "无法保存，图片可能已收录。") from None
    return {"url": url}


@router.post("", dependencies=[Depends(require_origin)], status_code=201)
async def upload(request: Request, category: str, public_consent: bool, user_id: UUID = Depends(require_user)):
    token = see_api_key()
    if not token:
        raise HTTPException(503, "未配置 S.EE 图床，上传暂不可用。")
    if not public_consent:
        raise HTTPException(400, "请确认同意图片公开。")
    category = category.strip()
    if not category.isprintable() or not 1 <= len(category) <= 32:
        raise HTTPException(422, "分类需为 1 至 32 个可打印字符。")
    with BytesIO() as body:
        async for chunk in request.stream():
            if body.tell() + len(chunk) > LIMIT:
                raise HTTPException(413, "图片大小不能超过 8 MiB。")
            body.write(chunk)
        return await run_in_threadpool(_publish, request, body, token.get_secret_value(), category, user_id)


@router.delete("/{image_id}", dependencies=[Depends(require_origin)], status_code=204)
def remove(request: Request, image_id: int = Path(gt=0, le=2147483647), user_id: UUID = Depends(require_user)):
    with session_scope(request.app.state.engine) as session:
        query = select(GalleryImage).where(GalleryImage.id == image_id)
        if str(user_id) not in web_admin_ids():
            query = query.where(GalleryImage.owner_id == user_id)
        image = session.scalar(query.with_for_update())
        if image is None:
            raise HTTPException(404, "未找到可移除的图片。")
        session.delete(image)
