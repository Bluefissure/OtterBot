"""Session-bound hunt and FATE notifications; only administrators may send tests."""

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
from backend.fate_query import FateFilters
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


class _FateFilters(FateFilters):
    def normalized(self) -> dict:
        self.world_ids.sort()
        if self.target_ids is not None:
            self.target_ids.sort()
        self.query = self.query.strip()
        return self.model_dump(exclude_defaults=True)


class _Scope(_Body):
    # Omitted means untouched. In particular, an old hunt client knows nothing about FATE.
    filters: _Filters | None = None
    fate_filters: _FateFilters | None = None

    def scopes(self) -> dict[str, dict | None]:
        return {key: value.normalized() if value else None
                for key, value in (('filters', self.filters), ('fate_filters', self.fate_filters))
                if key in self.model_fields_set}


class _Subscription(_Scope):
    endpoint: str = Field(max_length=2048)
    keys: _Keys
    login: str | None = Field(default=None, max_length=64)

    @field_validator('filters', 'fate_filters')
    @classmethod
    def not_null(cls, value):
        if value is None:
            raise ValueError('仅更新条件时可关闭通知')
        return value


class _Target(_Body):
    id: UUID


class _Change(_Scope):
    id: UUID
    if_active: bool = False
    remove_if_idle: bool = False

    @model_validator(mode='after')
    def require_scope(self):
        if not self.model_fields_set.intersection(('filters', 'fate_filters')):
            raise ValueError('请指定通知范围')
        return self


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


def _tracking(db: Connection, key: str, filters: dict | None) -> dict:
    if filters is not None:
        ids = filters['world_ids']
        if max(ids) > 2**31 - 1 or db.scalar(select(func.count(World.world_id.distinct())).where(
            World.world_id.in_(ids),
        )) != len(ids):
            raise HTTPException(422, '未找到该服务器')
    since = datetime.now(UTC) if filters is not None else None
    return {key: filters, 'fate_tracking_since' if key == 'fate_filters' else 'tracking_since': since}


def _change(db: Connection, request: Request, user_id: UUID, current, body: _Scope) -> None:
    scopes = body.scopes()
    if isinstance(body, _Change):
        if body.if_active and any(getattr(current, key) is None for key in scopes):
            raise HTTPException(409, '通知已关闭')
        if (body.remove_if_idle and not scopes.get('filters', current.filters)
                and not scopes.get('fate_filters', current.fate_filters) and str(user_id) not in web_admin_ids()):
            db.execute(delete(PushSubscription).where(PushSubscription.id == current.id))
            return
    changes = {key: value for key, value in scopes.items() if getattr(current, key) != value}
    if not changes:
        return
    if any(changes.values()):
        throttle(request, 'push-filters', str(user_id), connection=db)
    values = {}
    for key, value in changes.items():
        values.update(_tracking(db, key, value))
    db.execute(update(PushSubscription).where(PushSubscription.id == current.id).values(**values))


def _login(request: Request) -> str:
    # A local preference namespace, not a session token or the database lookup digest.
    return digest('push-login:' + request.cookies[SESSION])


@router.get('/key')
def key(request: Request):
    with _transaction(request) as db:
        row = db.execute(select(PushSubscription.id, PushSubscription.filters, PushSubscription.fate_filters).where(
            PushSubscription.session_hash == digest(request.cookies[SESSION]),
        )).one_or_none()
    return {'now': int(datetime.now(UTC).timestamp()),
            'publicKey': push_sender.public_key(), 'id': row.id if row else None, 'login': _login(request),
            'filters': row.filters if row else None, 'fate_filters': row.fate_filters if row else None}


@router.post('/subscribe', dependencies=write)
def subscribe(request: Request, body: _Subscription, user_id: UUID = Depends(_user)):
    test_only = body.filters is None and body.fate_filters is None
    if body.login is not None and body.login != _login(request):
        raise HTTPException(409, '登录已变更', headers=HEADERS)
    if test_only and str(user_id) not in web_admin_ids():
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
        sub = PushSubscription
        current = db.execute(select(sub.id, sub.filters, sub.fate_filters, same.label('same'))
                             .where(owned).with_for_update()).one_or_none()
        if current and current.same:
            if not test_only:
                _change(db, request, user_id, current, body)
            return {'id': current.id}
        if current and test_only and (current.filters is not None or current.fate_filters is not None):
            raise HTTPException(409, '请先关闭原设备的后台通知')
        throttle(request, 'push-subscribe', str(user_id), connection=db)
        # Only the complete browser capability can rebind a device. Never transfer another login's preferences.
        rebind = same if not test_only else same & sub.filters.is_(None) & sub.fate_filters.is_(None)
        if not current:
            devices = select(sub.id).join(WebSession).where(
                WebSession.user_id == user_id, WebSession.expires_at > func.now(),
            )
            if db.scalar(devices.offset(4).limit(1)) and not db.scalar(devices.where(rebind)):
                raise HTTPException(409, '每个账户最多可订阅 5 台设备，请先在其他设备取消订阅')
        db.execute(delete(sub).where(owned | rebind))
        subscription_id = uuid4()
        scopes = body.scopes()
        if current:
            # Key rotation creates a new binding: invalidate queued sends, keep the other opt-in.
            scopes.setdefault('filters', current.filters)
            scopes.setdefault('fate_filters', current.fate_filters)
        tracking = {}
        for key, value in scopes.items():
            tracking.update(_tracking(db, key, value))
        db.execute(insert(PushSubscription).values(id=subscription_id, session_hash=session,
                                                   endpoint=body.endpoint, **body.keys.model_dump(), **tracking))
    return {'id': subscription_id}


@router.post('/filters', dependencies=write, status_code=204)
def filters(request: Request, body: _Change, user_id: UUID = Depends(_user)):
    if body.filters is not None or body.fate_filters is not None:
        _configured()
    with _transaction(request) as db:
        session = _lock_session(db, request)
        current = db.execute(select(PushSubscription.id, PushSubscription.filters, PushSubscription.fate_filters).where(
            PushSubscription.id == body.id, PushSubscription.session_hash == session,
        ).with_for_update()).one_or_none()
        if not current:
            raise HTTPException(404, '订阅不存在')
        _change(db, request, user_id, current, body)


@router.post('/unsubscribe', dependencies=write, status_code=204)
def unsubscribe(request: Request, body: _Target):
    with _transaction(request) as db:
        session = _lock_session(db, request)
        owned = PushSubscription.session_hash == session
        # Legacy clients call PushManager.unsubscribe() on *any* successful response.
        if db.scalar(select(PushSubscription.id).where(owned, PushSubscription.fate_filters.is_not(None))):
            raise HTTPException(409, '请先更新页面，再分别关闭通知')
        db.execute(delete(PushSubscription).where(PushSubscription.id == body.id, owned))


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
