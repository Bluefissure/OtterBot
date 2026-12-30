import hmac
import json
import re
from contextlib import closing
from http.client import HTTPException as ProviderError, HTTPSConnection
from datetime import UTC, datetime, timedelta
from secrets import compare_digest, token_urlsafe, token_hex
from time import time
from typing import Literal
from urllib.parse import urlencode
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend import email_auth as mail, password_reset, traffic
from backend.config import QQConnectSettings, qq_connect_app_id, qq_connect_settings, web_admin_ids, web_origin
from backend.email_auth import digest as _hash
from backend.identity import QQIdentity, User
from backend.web_session import Challenge, EmailCredential, WebSession

router = APIRouter(prefix="/account")
SESSION = "__Host-otter_session"
STATE = "__Host-otter_state"
TTL = timedelta(days=30)
MAX_SESSION = timedelta(days=180)
RENEW_INTERVAL = timedelta(hours=1)
QQ = "https://graph.qq.com/oauth2.0/"
HEADERS = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"}


def _signed_state(key: bytes, issued: str, state: str) -> str:
    payload = f"v2.{issued}.{state}"
    signature = hmac.digest(key, payload.encode("ascii"), "sha256").hex()
    return f"{payload}.{signature}"


def require_origin(request: Request) -> None:
    origin = web_origin()
    if not origin or request.headers.getlist("origin") != [origin]:
        raise HTTPException(403, "请从本站发起操作", headers=HEADERS)


def _session(request: Request) -> WebSession:
    token = request.cookies.get(SESSION)
    if token:
        with Session(request.app.state.engine) as db:
            row = db.scalar(select(WebSession).where(
                WebSession.token_hash == _hash(token), WebSession.expires_at > func.now(),
            ))
            if row:
                return row
    raise HTTPException(401, "请先登录", headers=HEADERS)


def check_login(request: Request) -> None:
    login = request.headers.getlist("x-otter-login")
    if login and login != [_hash("push-login:" + request.cookies[SESSION])]:
        raise HTTPException(401, "登录状态已变化", headers=HEADERS)


def require_user(request: Request) -> UUID:
    user_id = _session(request).user_id
    if traffic.is_stream(request):
        check_login(request)
    traffic.authenticated(request, user_id)
    return user_id


@router.get("/status")
def status(response: Response):
    response.headers.update(HEADERS)
    origin = web_origin()
    return {"login_available": qq_connect_settings(origin) is not None, "email_available": bool(origin),
            "email_verification_available": bool(origin) and mail.configured()}


def _authorize(request: Request, response: Response, *, bind_db: Session | None = None) -> str:
    config = qq_connect_settings(web_origin())
    if config is None:
        raise HTTPException(503, "本站尚未配置 QQ 互联", headers=HEADERS)
    key = config.bridge_key.get_secret_value()
    purpose = "bind:" if bind_db is not None else "login:"
    nonce = purpose + ("v2:" if key else "") + token_urlsafe(32)
    state = _hash(nonce + ":" + request.cookies.get(SESSION, ""))
    wire_state = _signed_state(key, str(int(time())), state) if key else state
    query = urlencode({"response_type": "code", "client_id": config.app_id,
                       "redirect_uri": config.redirect_uri, "state": wire_state})
    if bind_db is not None:
        bind_db.execute(delete(Challenge).where(Challenge.expires_at <= func.now()))
        bind_db.add(Challenge(key=_hash(nonce), code_hash=state,
                              expires_at=datetime.now(UTC) + timedelta(minutes=5)))
    response.set_cookie(STATE, nonce, max_age=300, secure=True, httponly=True)
    return QQ + "authorize?" + query


@router.get("/login")
def login(request: Request, response: Response):
    response.headers.update(HEADERS)
    response.status_code = 303
    response.headers["Location"] = _authorize(request, response)


def _openid(code: str, config: QQConnectSettings) -> str:
    # Do not persist provider tokens or fetch profile/QQ number data.
    with httpx.Client(timeout=8, trust_env=False) as client:
        token = client.post(QQ + "token", data={
            "grant_type": "authorization_code", "client_id": config.app_id,
            "client_secret": config.app_secret.get_secret_value(), "code": code,
            "redirect_uri": config.redirect_uri, "fmt": "json",
        }).raise_for_status().json()
        access = token.get("access_token") if isinstance(token, dict) else None
        if not isinstance(access, str) or not access:
            raise ValueError("Invalid token response")
    # QQ requires GET here. Do not log its query string or follow redirects.
    with closing(HTTPSConnection("graph.qq.com", timeout=8)) as connection:
        connection.request("GET", "/oauth2.0/me?" + urlencode({"access_token": access, "fmt": "json"}))
        result = connection.getresponse()
        if result.status != 200:
            raise ValueError("OpenID lookup failed")
        profile = json.loads(result.read(16384))
    if not isinstance(profile, dict) or str(profile.get("client_id")) != config.app_id:
        raise ValueError("Invalid issuer")
    subject = profile.get("openid")
    if not isinstance(subject, str) or not subject.strip() or len(subject) > 128:
        raise ValueError("Invalid subject")
    return subject


def _finish(error: str = ""):
    response = RedirectResponse("/account/" + ("?error=" + error if error else ""), 303, headers=HEADERS)
    response.delete_cookie(STATE, secure=True, httponly=True)
    return response


def _issue(db: Session, user_id: UUID, request: Request, response: Response) -> None:
    token = token_urlsafe(32)
    db.execute(delete(WebSession).where(
        (WebSession.expires_at <= func.now()) |
        (WebSession.token_hash == _hash(request.cookies.get(SESSION, "")))
    ))
    now = datetime.now(UTC)
    db.add(WebSession(token_hash=_hash(token), user_id=user_id, issued_at=now, expires_at=now + TTL))
    response.set_cookie(SESSION, token, max_age=int(TTL.total_seconds()), secure=True, httponly=True)


def _renew(request: Request, response: Response, session: WebSession) -> datetime:
    now = datetime.now(UTC)
    # SQLite in account tests returns naive UTC, PostgreSQL returns aware timestamps.
    issued = session.issued_at
    current = session.expires_at
    if issued.tzinfo is None:
        issued = issued.replace(tzinfo=UTC)
        current = current.replace(tzinfo=UTC)
    deadline = issued + MAX_SESSION
    expires = min(now + TTL, deadline)
    if current >= expires or (expires < deadline and expires - current < RENEW_INTERVAL):
        return current
    # Compare-and-set: a concurrent logout must never resurrect this login.
    with request.app.state.engine.begin() as db:
        changed = db.scalar(update(WebSession).where(
            WebSession.token_hash == session.token_hash,
            WebSession.expires_at == session.expires_at,
            WebSession.expires_at > func.now(),
        ).values(expires_at=expires).returning(WebSession.expires_at))
    if changed is None:
        return _session(request).expires_at
    response.set_cookie(SESSION, request.cookies[SESSION], max_age=int((expires - now).total_seconds()),
                        secure=True, httponly=True)
    return expires


@router.post("/renew", dependencies=[Depends(require_origin)], status_code=204)
def renew(request: Request, response: Response):
    response.headers.update(HEADERS)
    if request.cookies.get(SESSION):
        _renew(request, response, _session(request))


@router.get("/callback")
def callback(request: Request, state: str = "", code: str = ""):
    nonce = request.cookies.get(STATE)
    current = request.cookies.get(SESSION, "")
    config = qq_connect_settings(web_origin())
    if (not nonce or config is None or len(request.query_params.getlist("state")) != 1
            or len(request.query_params.getlist("code")) > 1):
        return _finish("state")
    key = config.bridge_key.get_secret_value()
    if nonce.startswith(("bind:v2:", "login:v2:")) != bool(key):
        return _finish("state")
    expected = _hash(nonce + ":" + current)
    if key:
        match = re.fullmatch(r"v2\.([0-9]{10})\.[0-9a-f]{64}\.[0-9a-f]{64}", state)
        if not match or not 0 <= int(time()) - int(match[1]) <= 300:
            return _finish("state")
        if not compare_digest(state, _signed_state(key, match[1], expected)):
            return _finish("state")
    elif not compare_digest(state.encode(), expected.encode()):
        return _finish("state")
    if nonce.startswith("bind:"):
        with Session(request.app.state.engine) as db, db.begin():
            if not db.scalar(delete(Challenge).where(
                Challenge.key == _hash(nonce), Challenge.code_hash == expected,
                Challenge.expires_at > func.now(),
            ).returning(Challenge.key)):
                return _finish("state")
    if not code:
        return _finish("cancelled")
    issuer = config.app_id
    try:
        subject = _openid(code, config)
    except (httpx.HTTPError, ValueError, OSError, ProviderError):
        return _finish("provider")
    response = _finish()
    try:
        with Session(request.app.state.engine) as db, db.begin():
            identity = db.get(QQIdentity, ("connect", issuer, subject), with_for_update=True)
            if nonce.startswith("bind:"):
                session = db.scalar(select(WebSession).where(
                    WebSession.token_hash == _hash(current), WebSession.expires_at > func.now(),
                ).with_for_update())
                if identity or not session:
                    return _finish("conflict")
                db.add(QQIdentity(kind="connect", issuer=issuer, subject=subject, user_id=session.user_id))
                _issue(db, session.user_id, request, response)
                return response
            if identity:
                user_id = identity.user_id
            else:
                user_id = uuid4()
                db.add(User(id=user_id))
                db.flush()
                db.add(QQIdentity(kind="connect", issuer=issuer, subject=subject, user_id=user_id))
            _issue(db, user_id, request, response)
    except IntegrityError:
        return _finish("conflict")
    return response


def _binding_key(row: QQIdentity) -> str:
    return _hash(json.dumps([row.kind, row.issuer, row.subject, row.bound_at.isoformat()]))


@router.get("/me")
def me(request: Request, response: Response):
    session = _session(request)
    expires_at = _renew(request, response, session)
    response.headers.update(HEADERS)
    with Session(request.app.state.engine) as db:
        bindings = db.scalars(select(QQIdentity).where(QQIdentity.user_id == session.user_id)
                              .order_by(QQIdentity.bound_at, QQIdentity.kind))
        credential = db.get(EmailCredential, session.user_id)
        return {**status(response), "email": credential.email if credential else None,
                "is_admin": str(session.user_id) in web_admin_ids(),
                "id": session.user_id, "expires_at": expires_at, "bindings": [
            {"kind": row.kind, "issuer": row.issuer, "bound_at": row.bound_at,
             "key": _binding_key(row)} for row in bindings
        ]}


class EmailAction(BaseModel):
    email: str = Field(max_length=254)
    purpose: Literal["register", "attach"]


class NewPassword(BaseModel):
    email: str = Field(max_length=254)
    code: SecretStr = Field(min_length=16, max_length=16)
    password: SecretStr = Field(min_length=12, max_length=128)


class Verification(NewPassword):
    purpose: Literal["register", "attach"]


class Password(BaseModel):
    password: SecretStr = Field(min_length=1, max_length=128)


class Login(Password):
    email: str = Field(max_length=254)


def _challenge(request: Request, purpose: str, email: str, db: Session) -> tuple[str, UUID | None]:
    if not mail.configured():
        raise HTTPException(503, "邮箱服务未启用")
    session_key = ""
    user_id = None
    if purpose == "attach":
        session_key = _hash(request.cookies.get(SESSION, ""))
        session = db.scalar(select(WebSession).where(
            WebSession.token_hash == session_key,
            WebSession.expires_at > func.now(),
            WebSession.issued_at > datetime.now(UTC) - timedelta(minutes=15),
        ).with_for_update())
        if not session or db.get(EmailCredential, session.user_id):
            raise HTTPException(403, "请重新使用 QQ 登录后再绑定邮箱")
        user_id = session.user_id
    return _hash(f"{purpose}:{session_key}:{email}"), user_id


@router.post("/email/request", dependencies=[Depends(require_origin)], status_code=204)
def request_email(request: Request, data: EmailAction, tasks: BackgroundTasks):
    email = mail.address(data.email)
    mail.throttle(request, "send", email)
    with Session(request.app.state.engine) as db, db.begin():
        key, _ = _challenge(request, data.purpose, email, db)
        db.execute(delete(Challenge).where(Challenge.expires_at <= func.now()))
        existing = db.scalar(select(EmailCredential.user_id).where(EmailCredential.email == email))
        if existing is None:
            code = token_hex(8)
            db.merge(Challenge(key=key, code_hash=_hash(code),
                               expires_at=datetime.now(UTC) + timedelta(minutes=10)))
            tasks.add_task(mail.deliver, email, data.purpose, code)


@router.post("/email/verify", dependencies=[Depends(require_origin)], status_code=204)
def verify_email(request: Request, data: Verification):
    email = mail.address(data.email)
    mail.throttle(request, "verify", email)
    invalid = HTTPException(400, "验证码错误或已失效")
    try:
        with Session(request.app.state.engine) as db, db.begin():
            key, user_id = _challenge(request, data.purpose, email, db)
            consumed = db.scalar(delete(Challenge).where(
                Challenge.key == key, Challenge.expires_at > func.now(),
                Challenge.code_hash == _hash(data.code.get_secret_value().lower()),
            ).returning(Challenge.key))
            if not consumed:
                raise invalid
            if user_id is None:
                user_id = uuid4()
                db.add(User(id=user_id))
                db.flush()
            else:
                db.execute(delete(WebSession).where(WebSession.user_id == user_id))
            db.add(EmailCredential(user_id=user_id, email=email,
                                   password_hash=mail.hasher.hash(data.password.get_secret_value())))
    except IntegrityError:
        raise invalid from None
    response = Response(status_code=204, headers=HEADERS)
    if data.purpose != "register":
        response.delete_cookie(SESSION, secure=True, httponly=True)
    return response


@router.post("/email/reset", dependencies=[Depends(require_origin)], status_code=204)
def reset_password(request: Request, data: NewPassword):
    email = mail.address(data.email)
    mail.throttle(request, "reset", email)
    if not password_reset.redeem(request.app.state.engine, email, data.code.get_secret_value(),
                                 data.password.get_secret_value()):
        raise HTTPException(400, "重置码错误或已失效，请联系管理员重新核验。")
    response = Response(status_code=204, headers=HEADERS)
    response.delete_cookie(SESSION, secure=True, httponly=True)
    response.delete_cookie(STATE, secure=True, httponly=True)
    return response


@router.post("/email/login", dependencies=[Depends(require_origin)], status_code=204)
def email_login(request: Request, data: Login):
    email = mail.address(data.email)
    mail.throttle(request, "login", email)
    response = Response(status_code=204, headers=HEADERS)
    with Session(request.app.state.engine) as db, db.begin():
        credential = db.scalar(select(EmailCredential).where(EmailCredential.email == email).with_for_update())
        mail.check_password(credential, data.password.get_secret_value())
        assert credential is not None
        _issue(db, credential.user_id, request, response)
    return response


@router.post("/qq/{action}", dependencies=[Depends(require_origin)])
def qq_method(request: Request, response: Response, action: Literal["bind", "unlink"], data: Password,
              user_id: UUID = Depends(require_user)):
    mail.throttle(request, "reauth", str(user_id))
    response.headers.update(HEADERS)
    with Session(request.app.state.engine) as db, db.begin():
        credential = db.get(EmailCredential, user_id, with_for_update=True)
        if not credential:
            raise HTTPException(409, "请先启用邮箱登录")
        mail.check_password(credential, data.password.get_secret_value())
        if action == "bind":
            return {"url": _authorize(request, response, bind_db=db)}
        result = db.scalar(delete(QQIdentity).where(
            QQIdentity.user_id == user_id, QQIdentity.kind == "connect",
            QQIdentity.issuer == qq_connect_app_id(),
        ).returning(QQIdentity.user_id))
        if not result:
            raise HTTPException(409, "绑定已变更")
        db.execute(delete(WebSession).where(WebSession.user_id == user_id))
        _issue(db, user_id, request, response)
        return {"unlinked": True}


class Binding(BaseModel):
    kind: str = Field(pattern="^(private_bot|group_member|union)$")
    issuer: str = Field(min_length=1, max_length=160)
    key: str = Field(pattern="^[a-f0-9]{64}$")


@router.post("/unlink", dependencies=[Depends(require_origin)])
def unlink(request: Request, binding: Binding, user_id: UUID = Depends(require_user)):
    with Session(request.app.state.engine) as db, db.begin():
        row = db.scalar(select(QQIdentity).where(
            QQIdentity.user_id == user_id, QQIdentity.kind == binding.kind,
            QQIdentity.issuer == binding.issuer,
        ).with_for_update())
        if not row or not compare_digest(binding.key, _binding_key(row)):
            raise HTTPException(409, "绑定已变更，请刷新页面", headers=HEADERS)
        db.delete(row)
    return Response(status_code=204, headers=HEADERS)


@router.post("/logout", dependencies=[Depends(require_origin)])
def logout(request: Request, everywhere: bool = False):
    with Session(request.app.state.engine) as db, db.begin():
        condition = (WebSession.user_id == require_user(request) if everywhere else
                     WebSession.token_hash == _hash(request.cookies.get(SESSION, "")))
        db.execute(delete(WebSession).where(condition))
    response = Response(status_code=204, headers=HEADERS)
    response.delete_cookie(SESSION, secure=True, httponly=True)
    response.delete_cookie(STATE, secure=True, httponly=True)
    return response
