"""QQ Bot webhook and single-shot passive text replies."""

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import monotonic, time
from urllib.parse import quote

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from fastapi import FastAPI, HTTPException, Request
from starlette.types import Lifespan

from qqbot.group_event import offer_group_event


@dataclass(frozen=True)
class Incoming:
    app_id: str
    group_id: str | None
    user_id: str
    message_id: str
    text: str


def _verify(request: Request, body: bytearray, key: Ed25519PublicKey) -> int:
    timestamp = request.headers.get("X-Signature-Timestamp", "")
    signature = request.headers.get("X-Signature-Ed25519", "")
    if not re.fullmatch(r"[0-9]{1,12}", timestamp) or len(signature) != 128:
        raise HTTPException(401, "Invalid QQ signature")
    try:
        key.verify(bytes.fromhex(signature), timestamp.encode() + body)
    except (ValueError, InvalidSignature):
        raise HTTPException(401, "Invalid QQ signature") from None
    return int(timestamp)


def _field(data: object, name: str) -> str:
    value = data.get(name) if isinstance(data, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise HTTPException(400, f"Invalid QQ {name}")
    return value


def _challenge(data: object, key: Ed25519PrivateKey) -> dict[str, str]:
    timestamp = _field(data, "event_ts")
    token = _field(data, "plain_token")
    # QQ can send an unsigned challenge. Never sign a timestamp followed by JSON:
    # the same key verifies webhook deliveries.
    if not re.fullmatch(r"[0-9]{1,12}", timestamp) or not re.fullmatch(r"[A-Za-z0-9_+/=.-]{1,256}", token):
        raise HTTPException(400, "Invalid QQ challenge")
    return {"plain_token": token, "signature": key.sign((timestamp + token).encode()).hex()}


def _message(app_id: str, event: dict) -> Incoming | None:
    kind = _field(event, "t")
    if kind not in ("GROUP_AT_MESSAGE_CREATE", "C2C_MESSAGE_CREATE"):
        return None
    data = event.get("d")
    if not isinstance(data, dict):
        raise HTTPException(400, "Invalid QQ message")
    author = data.get("author")
    if kind == "GROUP_AT_MESSAGE_CREATE":
        group = _field(data, "group_openid")
        user = _field(author, "member_openid")
    else:
        group = None
        user = _field(author, "user_openid")
    message_id = _field(data, "id")
    content = data.get("content", "")
    if not isinstance(content, str):
        raise HTTPException(400, "Invalid QQ content")
    if not content.strip():  # Attachment-only message.
        return None
    return Incoming(app_id, group, user, message_id, content)


def create_webhook(
    app_id: str,
    secret: str,
    handler: Callable[[Incoming], Awaitable[None]],
    *,
    lifespan: Lifespan[FastAPI] | None = None,
) -> FastAPI:
    if not app_id or not secret:
        raise ValueError("QQ app ID and secret are required")
    # QQ repeats the UTF-8 bytes of the app secret to fill the Ed25519 seed.
    seed = secret.encode()
    private = Ed25519PrivateKey.from_private_bytes((seed * ((31 + len(seed)) // len(seed)))[:32])
    public = private.public_key()
    app = FastAPI(lifespan=lifespan)

    @app.post("/qq")
    async def receive(request: Request) -> dict:
        if request.headers.get("X-Bot-Appid", app_id) != app_id:
            raise HTTPException(401, "Wrong QQ app")
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 1024 * 1024:
                raise HTTPException(413, "QQ event too large")
            body.extend(chunk)
        timestamp = None
        if "X-Signature-Ed25519" in request.headers or "X-Signature-Timestamp" in request.headers:
            timestamp = _verify(request, body, public)
        try:
            event = json.loads(body)
        except (ValueError, RecursionError):
            raise HTTPException(400, "Invalid QQ JSON") from None
        if not isinstance(event, dict) or type(event.get("op")) is not int:
            raise HTTPException(400, "Invalid QQ event")
        if event["op"] == 13:
            return _challenge(event.get("d"), private)
        if timestamp is None or abs(int(time()) - timestamp) > 300:
            raise HTTPException(401, "Missing or stale QQ signature")
        if event["op"] == 0:
            message = _message(app_id, event)
            offer_group_event(app_id, event)
            if message is not None:
                await handler(message)
        return {"op": 12, "d": 0}

    return app


class QQReplies:
    def __init__(self, app_id: str, secret: str, *, transport: httpx.AsyncBaseTransport | None = None):
        if not app_id or not secret:
            raise ValueError("QQ app ID and secret are required")
        self._app_id = app_id
        self._secret = secret
        self._client = httpx.AsyncClient(base_url="https://api.bot.qq.com", transport=transport, timeout=5)
        self._lock = asyncio.Lock()
        self._token = ""
        self._refresh_at = 0.0

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _access_token(self) -> str:
        async with self._lock:
            now = monotonic()
            if self._token and now < self._refresh_at:
                return self._token
            response = await self._client.post(
                "/app/getAppAccessToken", json={"appId": self._app_id, "clientSecret": self._secret}
            )
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict) or not isinstance(token := data.get("access_token"), str) or not token:
                raise ValueError("Missing QQ access token")
            lifetime = int(data["expires_in"])
            if lifetime <= 0:
                raise ValueError("Expired QQ access token")
            # QQ issues a new token within the final minute of the current one.
            self._refresh_at = now + lifetime - min(60, lifetime / 10)
            self._token = token
            return token

    async def send(self, incoming: Incoming, text: str) -> None:
        """Send one passive reply. An uncertain outcome must not trigger a replay."""
        if incoming.app_id != self._app_id or not incoming.message_id.strip():
            raise ValueError("A passive reply requires this app's message ID")
        if incoming.group_id is None:
            route, target = "users", incoming.user_id
        else:
            route, target = "groups", incoming.group_id
        content = text[:1500]
        if not target.strip() or target in (".", "..") or not content.strip():
            raise ValueError("A QQ reply requires a target and text")
        async with asyncio.timeout(10):
            token = await self._access_token()
            response = await self._client.post(
                f"/v2/{route}/{quote(target, safe='')}/messages",
                headers={"Authorization": f"QQBot {token}"},
                json={"msg_type": 0, "content": content, "msg_id": incoming.message_id, "msg_seq": 1},
            )
            response.raise_for_status()
            receipt = response.json()
            if not isinstance(receipt, dict) or not receipt.get("id"):
                raise ValueError("Missing QQ message receipt")
