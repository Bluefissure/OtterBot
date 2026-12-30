"""Session-bound hunt notifications and administrator-only Web Push tests."""

from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator
from sqlalchemy import Connection, and_, delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from backend import push_jobs, push_sender
from backend.catalog import World
from backend.config import web_admin_ids
from backend.email_auth import digest, throttle
from backend.hunt_query import HuntFilters
from backend.web_account import HEADERS, SESSION, require_origin, require_user
from backend.web_admin import require_admin
from backend.web_session import PushSubscription, WebSession


def _user(response: Response, user_id: UUID = Depends(require_user)) -> UUID:
    response.headers.update(HEADERS)
    return user_id


router = APIRouter(prefix='/push', dependencies=[Depends(_user)])
write = [Depends(require_origin)]


class _Body(BaseModel):
    model_config = ConfigDict(extra='forbid')


class _Keys(_Body):
    p256dh: str = Field(max_length=87)
    auth: str = Field(max_length=22)


class _Filters(HuntFilters):
    @model_validator(mode='before')
    @classmethod
    def explicit_scope(cls, value: object) -> object:
        if not isinstance(value, dict) or 'world_ids' not in value or 'stage' in value:
            raise ValueError('请选择服务器且不要指定时钟阶段')
        return value

    def normalized(self) -> dict:
        # Neither order nor duplicate favorites change matching. An empty favorites list matches nothing.
        self.world_ids.sort()
        if self.favorites is not None:
            self.favorites = sorted(set(self.favorites))
        self.query = self.query.strip()
        return self.model_dump(exclude_defaults=True)


class _Subscription(_Body):
    endpoint: str = Field(max_length=2048)
    keys: _Keys
    filters: _Filters | None = None
    login: str | None = Field(default=None, max_length=64)

    @field_validator('filters')
    @classmethod
    def not_null(cls, value: _Filters | None) -> _Filters:
        if value is None:
            raise ValueError('仅更新条件时可关闭通知')
        return value


class _Target(_Body):
    id: UUID


class _Change(_Target):
    filters: _Filters | None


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
    except HTTPException as exc:
        exc.headers = HEADERS
        raise
    except IntegrityError:
        raise HTTPException(409, '订阅已变更，请重试', headers=HEADERS) from None
    except SQLAlchemyError:
        raise HTTPException(503, '订阅服务暂时不可用', headers=HEADERS) from None


def _configured() -> None:
    if not push_sender.public_key():
        raise HTTPException(503, '未配置 Web Push', headers=HEADERS)


def _lock_session(db: Connection, request: Request) -> str:
    # Serialize tabs and exclude logout while changing this login's subscription.
    session = digest(request.cookies[SESSION])
    if not db.scalar(select(WebSession.token_hash).where(
        WebSession.token_hash == session, WebSession.expires_at > func.now(),
    ).with_for_update()):
        raise HTTPException(401, '请先登录')
    return session


def _tracking(db: Connection, filters: dict | None) -> dict:
    if filters is None:
        return {'filters': None, 'tracking_since': None}
    ids = filters['world_ids']
    if max(ids) > 2**31 - 1 or db.scalar(select(func.count(World.world_id.distinct())).where(
        World.world_id.in_(ids),
    )) != len(ids):
        raise HTTPException(422, '未找到该服务器')
    return {'filters': filters, 'tracking_since': datetime.now(UTC)}


def _change(db: Connection, request: Request, user_id: UUID, subscription_id: UUID,
            previous: dict | None, filters: _Filters | None) -> None:
    values = filters.normalized() if filters else None
    if previous == values:
        return
    if values is not None:
        throttle(request, 'push-filters', str(user_id), connection=db)
    db.execute(update(PushSubscription).where(PushSubscription.id == subscription_id).values(**_tracking(db, values)))


def _login(request: Request) -> str:
    # A local preference namespace, not a session token or the database lookup digest.
    return digest('push-login:' + request.cookies[SESSION])


@router.get('/key')
def key(request: Request):
    with _transaction(request) as db:
        row = db.execute(select(PushSubscription.id, PushSubscription.filters).where(
            PushSubscription.session_hash == digest(request.cookies[SESSION]),
        )).one_or_none()
    return {'publicKey': push_sender.public_key(), 'id': row.id if row else None, 'login': _login(request),
            'filters': row.filters if row else None}


@router.post('/subscribe', dependencies=write)
def subscribe(request: Request, body: _Subscription, user_id: UUID = Depends(_user)):
    if body.login is not None and body.login != _login(request):
        raise HTTPException(409, '登录已变更', headers=HEADERS)
    if body.filters is None and str(user_id) not in web_admin_ids():
        raise HTTPException(403, '仅管理员可以订阅测试', headers=HEADERS)
    _configured()
    if not push_sender.validate_subscription(body.endpoint, body.keys.p256dh, body.keys.auth):
        raise HTTPException(422, '无效的推送订阅', headers=HEADERS)
    with _transaction(request) as db:
        # Serialize new bindings across all logins, not just tabs of one session.
        if db.dialect.name == 'postgresql':
            db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f'push-devices:{user_id}', 0))))
        session = _lock_session(db, request)
        same = and_(PushSubscription.endpoint == body.endpoint, PushSubscription.p256dh == body.keys.p256dh,
                    PushSubscription.auth == body.keys.auth)
        owned = PushSubscription.session_hash == session
        current = db.execute(select(PushSubscription.id, PushSubscription.filters, same.label('same'))
                             .where(owned).with_for_update()).one_or_none()
        if current and current.same:
            if body.filters is not None:
                _change(db, request, user_id, current.id, current.filters, body.filters)
            return {'id': current.id}
        if current and current.filters is not None and body.filters is None:
            raise HTTPException(409, '请先关闭原设备的狩猎通知')
        throttle(request, 'push-subscribe', str(user_id), connection=db)
        # Only the complete browser capability can rebind a device. Never transfer another login's preferences.
        rebind = same if body.filters else same & PushSubscription.filters.is_(None)
        sub = PushSubscription
        if not current:
            devices = select(sub.id).join(WebSession).where(
                WebSession.user_id == user_id, WebSession.expires_at > func.now(),
            )
            if db.scalar(devices.offset(4).limit(1)) and not db.scalar(devices.where(rebind)):
                raise HTTPException(409, '每个账户最多可订阅 5 台设备，请先在其他设备取消订阅')
        db.execute(delete(sub).where(owned | rebind))
        subscription_id = uuid4()
        tracking = _tracking(db, body.filters.normalized() if body.filters else None)
        db.execute(insert(PushSubscription).values(id=subscription_id, session_hash=session,
                                                   endpoint=body.endpoint, **body.keys.model_dump(), **tracking))
    return {'id': subscription_id}


@router.post('/filters', dependencies=write, status_code=204)
def filters(request: Request, body: _Change, user_id: UUID = Depends(_user)):
    if body.filters is not None:
        _configured()
    with _transaction(request) as db:
        session = _lock_session(db, request)
        current = db.execute(select(PushSubscription.filters).where(
            PushSubscription.id == body.id, PushSubscription.session_hash == session,
        ).with_for_update()).one_or_none()
        if not current:
            raise HTTPException(404, '订阅不存在')
        _change(db, request, user_id, body.id, current.filters, body.filters)


@router.post('/unsubscribe', dependencies=write, status_code=204)
def unsubscribe(request: Request, body: _Target):
    with _transaction(request) as db:
        db.execute(delete(PushSubscription).where(
            PushSubscription.id == body.id, PushSubscription.session_hash == digest(request.cookies[SESSION]),
        ))


@router.post('/test', dependencies=write, status_code=202)
def test_push(request: Request, body: _Test, user_id: UUID = Depends(require_admin)):
    _configured()
    with _transaction(request) as db:
        if not db.scalar(select(PushSubscription.id).where(
            PushSubscription.id == body.id, PushSubscription.session_hash == _lock_session(db, request),
        ).with_for_update()):
            raise HTTPException(404, '订阅不存在')
        throttle(request, 'push-test', str(user_id), connection=db)
        push_jobs.enqueue_test(db, body.id, body.delay)
