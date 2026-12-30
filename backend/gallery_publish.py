"""Publish locally reviewed images from the API process; PostgreSQL owns the queue."""

import asyncio
import hashlib
import logging
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from backend.config import see_api_key
from backend.database import session_scope
from backend.gallery import GalleryImage, GalleryPendingFile, GalleryUploadAttempt
from backend.gallery_media import media_type

logger = logging.getLogger(__name__)
POLL_SECONDS = 2
CONCURRENCY = 3
CLAIM_LOCK = 7425002
REPEATED = 'Image upload repeated limit, this image exists at: '
UNCERTAIN = '无法确认图床上传结果，请稍后重试。'


@dataclass(frozen=True)
class _Job:
    image_id: int
    token: UUID
    sha256: str
    size_bytes: int
    animated: bool
    retry: bool



class _PublishError(Exception):
    """Only fixed, user-visible messages; never store provider responses or URLs."""


def _url(value: object) -> str:
    if isinstance(value, str) and len(value) <= 1024 and value.isprintable() and '\\' not in value:
        try:
            parts = urlsplit(value)
            if parts.scheme == 'https' and parts.hostname and parts.username is None and parts.port in (None, 443):
                return value
        except ValueError:
            pass
    raise _PublishError('图床未返回有效的图片地址。')


def _accepted(data: dict, *, legacy: bool = False) -> bool:
    # The documented code is 200, examples use 0, and older uploads only set success.
    if 'code' not in data:
        return legacy and data.get('success') is True
    return type(data['code']) is int and data['code'] in (200, 0) and data.get('success') is not False


async def _lookup(client: httpx.AsyncClient, headers: dict[str, str], filename: str) -> str | None:
    result = await client.get('https://s.ee/api/v1/files', headers=headers, params={'page': 1})
    try:
        data = result.json()
    except ValueError:
        raise _PublishError(UNCERTAIN) from None
    if not (result.is_success and isinstance(data, dict) and _accepted(data) and isinstance(data.get('data'), list)):
        raise _PublishError(UNCERTAIN)
    for item in data['data']:
        if isinstance(item, dict) and item.get('filename') == filename:
            return _url(item.get('url'))
    return None


def _uploaded(result: httpx.Response) -> str | None:
    if result.status_code in (401, 403):
        raise _PublishError('图床授权失败，请联系管理员。')
    if result.status_code in (413, 429):
        raise _PublishError('图片过大或上传过于频繁，请缩小图片或稍后再试。')
    if not result.is_success:
        return None
    try:
        data = result.json()
    except ValueError:
        return None
    if not isinstance(data, dict) or str(data.get('message', '')).startswith(REPEATED):
        # Duplicate messages may point at another account. Only trust our own file listing.
        return None
    if not _accepted(data, legacy=True):
        raise _PublishError('图床未接受图片，请检查格式或图床额度。')
    if not isinstance(data.get('data'), dict) or not data['data'].get('url'):
        return None
    return _url(data['data']['url'])


async def _verify(client: httpx.AsyncClient, url: str, job: _Job) -> None:
    # Byte identity preserves every frame, duration, loop and alpha without decoding untrusted media.
    if urlsplit(url).netloc != 'i.see.you':
        raise _PublishError('无法验证此图床地址的动图。')
    digest = hashlib.sha256()
    size = 0
    async with client.stream('GET', url, headers={'Accept-Encoding': 'identity'}, follow_redirects=False) as result:
        if result.status_code != 200 or result.headers.get('Content-Encoding', 'identity') != 'identity':
            raise _PublishError('无法读取图床动图，请稍后重试。')
        async for chunk in result.aiter_bytes():
            size += len(chunk)
            if size > job.size_bytes:
                break
            digest.update(chunk)
    if size != job.size_bytes or digest.hexdigest() != job.sha256:
        raise _PublishError('图床返回的动图与原图不一致，未发布。')


def _content(engine: Engine, job: _Job) -> bytes | None:
    with session_scope(engine) as session:
        return session.scalar(select(GalleryPendingFile.content).where(
            GalleryPendingFile.image_id == job.image_id, GalleryPendingFile.claim_token == job.token))


async def _publish(engine: Engine, client: httpx.AsyncClient, job: _Job) -> str:
    key = see_api_key()
    if not key:
        raise _PublishError('尚未配置图床密钥，请联系管理员。')
    headers = {'Authorization': key.get_secret_value()}
    content = await asyncio.to_thread(_content, engine, job)
    if content is None:
        raise _PublishError('发布任务已失效。')
    mime = media_type(content)
    filename = job.sha256[:24] + '.' + mime.split('/')[1]
    url = await _lookup(client, headers, filename) if job.retry else None
    if url is None:
        try:
            result = await client.post('https://s.ee/api/v1/file/upload', headers=headers,
                                       files={'file': (filename, content, mime)})
        except httpx.HTTPError:
            url = None
        else:
            url = _uploaded(result)
        if url is None:
            url = await _lookup(client, headers, filename)
            if url is None:
                raise _PublishError(UNCERTAIN)
    if job.animated:
        await _verify(client, url, job)
    return url


_LOCAL = select(GalleryImage, GalleryPendingFile).join(GalleryPendingFile).where(GalleryImage.url.is_(None))
_PUBLISHING = _LOCAL.where(GalleryImage.review_status == 'publishing')


def _fail(image: GalleryImage, file: GalleryPendingFile, error: str) -> None:
    image.review_status = 'failed'
    image.review_version += 1
    file.claim_token = file.claimed_at = None
    file.error = error


def _claim(engine: Engine) -> list[_Job]:
    jobs = []
    with session_scope(engine) as session:
        # Serialize only slot accounting, never BYTEA reads or network calls.
        if not session.scalar(select(func.pg_try_advisory_xact_lock(CLAIM_LOCK))):
            return []
        slots = CONCURRENCY
        active = _PUBLISHING.where(GalleryPendingFile.claim_token.is_not(None)).add_columns(
            GalleryPendingFile.claimed_at <= func.now() - timedelta(minutes=3))
        for image, file, stale in session.execute(active.with_for_update()):
            if stale:
                _fail(image, file, UNCERTAIN)
            else:
                slots -= 1
        if slots <= 0:
            return []
        queued = (_PUBLISHING.where(GalleryPendingFile.claim_token.is_(None))
                  .order_by(GalleryImage.reviewed_at, GalleryImage.id).limit(slots).with_for_update(skip_locked=True))
        for image, file in session.execute(queued):
            token = uuid4()
            jobs.append(_Job(image.id, token, file.sha256, file.size_bytes, image.frame_count > 1, file.error is not None))
            file.claim_token = token
            file.claimed_at = func.now()
            file.error = None
    return jobs


def _finish(engine: Engine, job: _Job, url: str | None, error: str = UNCERTAIN) -> None:
    with session_scope(engine) as session:
        row = session.execute(_PUBLISHING.where(GalleryImage.id == job.image_id,
                                               GalleryPendingFile.claim_token == job.token).with_for_update()).one_or_none()
        if row is None:  # Late response from a replaced or expired claim.
            return
        image, file = row
        if url is None:
            _fail(image, file, error)
        else:
            image.url = url
            image.review_status = 'approved'
            image.review_version += 1
            session.delete(file)


def _expire(engine: Engine) -> None:
    with session_scope(engine) as session:
        expired = _LOCAL.where(GalleryImage.review_status == 'pending', GalleryPendingFile.expires_at <= func.now())
        for image, file in session.execute(expired.with_for_update(skip_locked=True)):
            image.review_status = 'expired'
            image.review_version += 1
            session.delete(file)
        session.execute(delete(GalleryUploadAttempt).where(
            GalleryUploadAttempt.created_at < func.now() - timedelta(minutes=1)))


async def _deliver(engine: Engine, client: httpx.AsyncClient, job: _Job) -> None:
    try:
        # Bound the complete sequence, including slow streams, well inside the claim lease.
        async with asyncio.timeout(90):
            url = await _publish(engine, client, job)
        await asyncio.to_thread(_finish, engine, job, url)
        return
    except _PublishError as exc:
        error = str(exc)
    except IntegrityError:
        error = '图库中已存在此图片地址。'
    except (httpx.HTTPError, TimeoutError):
        error = UNCERTAIN
    except Exception as exc:
        logger.warning('Gallery publish failed: %s', type(exc).__name__)
        error = UNCERTAIN
    try:
        await asyncio.to_thread(_finish, engine, job, None, error)
    except SQLAlchemyError as exc:
        # A later poll will mark the expired claim failed, never resubmit it.
        logger.warning('Gallery failure update unavailable: %s', type(exc).__name__)


async def _run(engine: Engine) -> None:
    loop = asyncio.get_running_loop()
    sweep_at = 0
    async with (
        httpx.AsyncClient(timeout=httpx.Timeout(16, connect=5), trust_env=False) as client,
        asyncio.TaskGroup() as tasks,
    ):
        while True:
            await asyncio.sleep(POLL_SECONDS)
            try:
                if loop.time() >= sweep_at:
                    await asyncio.to_thread(_expire, engine)
                    sweep_at = loop.time() + 3600
                for job in await asyncio.to_thread(_claim, engine):
                    tasks.create_task(_deliver(engine, client, job))
            except SQLAlchemyError as exc:
                logger.warning('Gallery queue unavailable: %s', type(exc).__name__)


@asynccontextmanager
async def gallery_lifespan(app: FastAPI):
    worker = asyncio.create_task(_run(app.state.engine))
    try:
        yield
    finally:
        worker.cancel()
        with suppress(asyncio.CancelledError):
            await worker
