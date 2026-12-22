import json
import os
from contextlib import closing
from http.client import HTTPException as ProviderError, HTTPSConnection
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import compare_digest, token_urlsafe
from urllib.parse import urlencode, urlsplit
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.identity import QQIdentity, User
from backend.web_session import WebSession

router = APIRouter(prefix="/account")
SESSION = "__Host-otter_session"
STATE = "__Host-otter_state"
TTL = 7 * 86400
QQ = "https://graph.qq.com/oauth2.0/"
HEADERS = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"}


def _origin() -> str:
    value = os.getenv("OTTERBOT_WEB_ORIGIN", "")
    url = urlsplit(value)
    if url.scheme != "https" or not url.hostname or url.username or value != f"https://{url.netloc}":
        return ""
    return value


def _configured() -> bool:
    return bool(_origin() and os.getenv("OTTERBOT_QQ_CONNECT_APP_ID")
                and os.getenv("OTTERBOT_QQ_CONNECT_APP_SECRET"))


def require_origin(request: Request) -> None:
    origin = _origin()
    if not origin or request.headers.getlist("origin") != [origin]:
        raise HTTPException(403, "请从本站发起操作", headers=HEADERS)


def _hash(value: str) -> str:
    return sha256(value.encode()).hexdigest()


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


def require_user(request: Request) -> UUID:
    return _session(request).user_id


@router.get("/status")
def status(response: Response):
    response.headers.update(HEADERS)
    return {"login_available": _configured()}


@router.get("/login")
def login():
    if not _configured():
        raise HTTPException(503, "本站尚未配置 QQ 互联", headers=HEADERS)
    nonce = token_urlsafe(32)
    query = urlencode({"response_type": "code", "client_id": os.environ["OTTERBOT_QQ_CONNECT_APP_ID"],
                       "redirect_uri": _origin() + "/api/account/callback", "state": _hash(nonce)})
    response = RedirectResponse(QQ + "authorize?" + query, 303, headers=HEADERS)
    response.set_cookie(STATE, nonce, max_age=300, secure=True, httponly=True)
    return response


def _openid(code: str, app_id: str) -> str:
    # Do not persist provider tokens or fetch profile/QQ number data.
    with httpx.Client(timeout=8, trust_env=False) as client:
        token = client.post(QQ + "token", data={
            "grant_type": "authorization_code", "client_id": app_id,
            "client_secret": os.environ["OTTERBOT_QQ_CONNECT_APP_SECRET"], "code": code,
            "redirect_uri": _origin() + "/api/account/callback", "fmt": "json",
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
    if not isinstance(profile, dict) or str(profile.get("client_id")) != app_id:
        raise ValueError("Invalid issuer")
    subject = profile.get("openid")
    if not isinstance(subject, str) or not subject.strip() or len(subject) > 128:
        raise ValueError("Invalid subject")
    return subject


def _finish(error: str = ""):
    response = RedirectResponse("/account/" + ("?error=" + error if error else ""), 303, headers=HEADERS)
    response.delete_cookie(STATE, secure=True, httponly=True)
    return response


@router.get("/callback")
def callback(request: Request, state: str = "", code: str = ""):
    nonce = request.cookies.get(STATE)
    if not nonce or not compare_digest(state.encode(), _hash(nonce).encode()):
        return _finish("state")
    if not code or not _configured():
        return _finish("cancelled")
    issuer = os.environ["OTTERBOT_QQ_CONNECT_APP_ID"]
    try:
        subject = _openid(code, issuer)
    except (httpx.HTTPError, ValueError, OSError, ProviderError):
        return _finish("provider")
    token = token_urlsafe(32)
    try:
        with Session(request.app.state.engine) as db, db.begin():
            identity = db.get(QQIdentity, ("connect", issuer, subject))
            if identity:
                user_id = identity.user_id
            else:
                user_id = uuid4()
                db.add(User(id=user_id))
                db.flush()
                db.add(QQIdentity(kind="connect", issuer=issuer, subject=subject, user_id=user_id))
            db.execute(delete(WebSession).where(
                (WebSession.expires_at <= func.now()) |
                (WebSession.token_hash == _hash(request.cookies.get(SESSION, "")))
            ))
            db.add(WebSession(token_hash=_hash(token), user_id=user_id,
                              expires_at=datetime.now(UTC) + timedelta(seconds=TTL)))
    except IntegrityError:
        return _finish("conflict")
    response = _finish()
    response.set_cookie(SESSION, token, max_age=TTL, secure=True, httponly=True)
    return response


def _binding_key(row: QQIdentity) -> str:
    return _hash(json.dumps([row.kind, row.issuer, row.subject, row.bound_at.isoformat()]))


@router.get("/me")
def me(request: Request, response: Response):
    session = _session(request)
    response.headers.update(HEADERS)
    with Session(request.app.state.engine) as db:
        bindings = db.scalars(select(QQIdentity).where(QQIdentity.user_id == session.user_id)
                              .order_by(QQIdentity.bound_at, QQIdentity.kind))
        return {"id": session.user_id, "expires_at": session.expires_at, "bindings": [
            {"kind": row.kind, "issuer": row.issuer, "bound_at": row.bound_at,
             "key": _binding_key(row)} for row in bindings
        ]}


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
