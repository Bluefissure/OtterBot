"""Administrator-only Web Push tests. No hunt events or durable delivery queue."""

import logging
from contextlib import asynccontextmanager, contextmanager
from uuid import UUID, uuid4

from anyio import CapacityLimiter, create_task_group, sleep, to_thread
from anyio.abc import TaskGroup
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from sqlalchemy import Engine, and_, delete, func, insert, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from backend import push_sender
from backend.config import web_admin_ids
from backend.email_auth import digest, throttle
from backend.web_account import HEADERS, SESSION, require_origin
from backend.web_admin import require_admin
from backend.web_session import PushSubscription, WebSession

router = APIRouter(prefix='/push', dependencies=[Depends(require_admin)])
write = [Depends(require_origin)]
logger = logging.getLogger(__name__)


class _Body(BaseModel):
    model_config = ConfigDict(extra='forbid')


class _Keys(_Body):
    p256dh: str = Field(max_length=87)
    auth: str = Field(max_length=22)


class _Subscription(_Body):
    endpoint: str = Field(max_length=2048)
    keys: _Keys


class _Target(_Body):
    id: UUID


class _Test(_Target):
    delay: StrictInt

    @field_validator('delay')
    @classmethod
    def valid_delay(cls, value: int) -> int:
        if value not in (0, 15, 60):
            raise ValueError('无效的测试延迟')
        return value


@contextmanager
def _transaction(request: Request):
    # Never let SQL exceptions containing endpoints or keys reach the server log.
    try:
        with request.app.state.engine.begin() as db:
            yield db
    except IntegrityError:
        raise HTTPException(409, '订阅已变更，请重试', headers=HEADERS) from None
    except SQLAlchemyError:
        raise HTTPException(503, '订阅服务暂时不可用', headers=HEADERS) from None


def _configured() -> None:
    if not push_sender.public_key():
        raise HTTPException(503, '未配置 Web Push', headers=HEADERS)


@router.get('/key')
def key():
    return {'publicKey': push_sender.public_key()}


@router.post('/subscribe', dependencies=write)
def subscribe(request: Request, body: _Subscription):
    _configured()
    if not push_sender.validate_subscription(body.endpoint, body.keys.p256dh, body.keys.auth):
        raise HTTPException(422, '无效的推送订阅', headers=HEADERS)
    session = digest(request.cookies[SESSION])
    with _transaction(request) as db:
        # Serialize concurrent tabs and exclude logout while replacing the subscription.
        if not db.scalar(select(WebSession.token_hash).where(
            WebSession.token_hash == session, WebSession.expires_at > func.now(),
        ).with_for_update()):
            raise HTTPException(401, '请先登录', headers=HEADERS)
        same = (PushSubscription.endpoint == body.endpoint, PushSubscription.p256dh == body.keys.p256dh,
                PushSubscription.auth == body.keys.auth)
        owned = PushSubscription.session_hash == session
        current = db.scalar(select(PushSubscription.id).where(owned, *same))
        if current:
            return {'id': current}
        # Rebinding or rotating keys invalidates any tests queued against the old ID.
        db.execute(delete(PushSubscription).where(owned | and_(*same)))
        subscription_id = uuid4()
        db.execute(insert(PushSubscription).values(id=subscription_id, session_hash=session,
                                                   endpoint=body.endpoint, **body.keys.model_dump()))
    return {'id': subscription_id}


@router.post('/unsubscribe', dependencies=write, status_code=204)
def unsubscribe(request: Request, body: _Target):
    with _transaction(request) as db:
        db.execute(delete(PushSubscription).where(
            PushSubscription.id == body.id, PushSubscription.session_hash == digest(request.cookies[SESSION]),
        ))


def _deliver(engine: Engine, subscription_id: UUID) -> None:
    # Resolve credentials only after the delay and worker wait, never from the request.
    with engine.connect() as db:
        row = db.execute(select(PushSubscription.endpoint, PushSubscription.p256dh, PushSubscription.auth,
                                WebSession.user_id).join(WebSession).where(
            PushSubscription.id == subscription_id, WebSession.expires_at > func.now(),
        )).one_or_none()
    if not row or str(row.user_id) not in web_admin_ids():
        return
    status = push_sender.send_test(row.endpoint, row.p256dh, row.auth)
    if not 200 <= status < 300:
        logger.warning('Push test failed: status=%d', status)
    if status in (404, 410):
        with engine.begin() as db:
            db.execute(delete(PushSubscription).where(PushSubscription.id == subscription_id))


class _Tests:
    def __init__(self, group: TaskGroup, engine: Engine):
        self.group = group
        self.engine = engine
        self.workers = CapacityLimiter(2)
        self.pending = 0

    def schedule(self, body: _Test) -> None:
        if self.pending >= 16:
            raise HTTPException(429, '等待测试过多，请稍后再试', headers=HEADERS)
        self.pending += 1
        self.group.start_soon(self._run, body.id, body.delay)

    async def _run(self, subscription_id: UUID, delay: int) -> None:
        try:
            await sleep(delay)
            await to_thread.run_sync(_deliver, self.engine, subscription_id, limiter=self.workers)
        except Exception as exc:
            # Isolate failed deliveries from the application lifespan; never log payloads.
            logger.warning('Push test failed: %s', type(exc).__name__)
        finally:
            self.pending -= 1


@asynccontextmanager
async def push_lifespan(app: FastAPI):
    async with create_task_group() as group:
        app.state.push_tests = _Tests(group, app.state.engine)
        try:
            yield
        finally:
            group.cancel_scope.cancel()


def _authorize_test(request: Request, body: _Test, user_id: UUID = Depends(require_admin)) -> _Test:
    _configured()
    with _transaction(request) as db:
        if not db.scalar(select(PushSubscription.id).where(
            PushSubscription.id == body.id, PushSubscription.session_hash == digest(request.cookies[SESSION]),
        )):
            raise HTTPException(404, '订阅不存在', headers=HEADERS)
    try:
        throttle(request, 'push-test', str(user_id))
    except HTTPException as exc:
        exc.headers = HEADERS
        raise
    return body


@router.post('/test', dependencies=write, status_code=202)
async def test_push(request: Request, body: _Test = Depends(_authorize_test)):
    request.app.state.push_tests.schedule(body)
