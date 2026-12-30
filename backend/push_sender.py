"""Deliver encrypted reports and administrator tests to browser push services."""

import json
import os
import re
import time
from base64 import urlsafe_b64decode, urlsafe_b64encode
from contextlib import closing
from email.utils import parsedate_to_datetime
from http.client import HTTPException, HTTPSConnection
from pathlib import Path

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from email_validator import validate_email
from http_ece import ECEException
from py_vapid import Vapid, VapidException
from pywebpush import WebPusher, WebPushException


_TTL = 60
# Match the raw browser URL, before any normalization. Only fixed TLS egress hosts
# and provider-specific, single-token paths; no ports, escapes or query strings.
_ENDPOINT = re.compile(
    r'https://(?:web\.push\.apple\.com/'
    r'|fcm\.googleapis\.com/(?:fcm/send|wp)/(?:[A-Za-z0-9_-]+:)?'
    r'|updates\.push\.services\.mozilla\.com/wpush/v2/)'
    r'[A-Za-z0-9_-]{32,}'
)


def _config() -> tuple[ec.EllipticCurvePrivateKey, str] | None:
    path = os.getenv('VAPID_PRIVATE_KEY_FILE')
    subject = os.getenv('VAPID_SUBJECT', '')
    if not path or not subject.startswith('mailto:') or not subject.isascii():
        return None
    try:
        validate_email(subject[7:], check_deliverability=False, allow_smtputf8=False)
        key = serialization.load_pem_private_key(Path(path).read_bytes(), password=None)
    except (OSError, TypeError, ValueError, UnsupportedAlgorithm):
        return None
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        return None
    point = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    if _encode(point) != os.getenv('VAPID_PUBLIC_KEY'):
        return None
    return key, subject


def _encode(value: bytes) -> str:
    return urlsafe_b64encode(value).rstrip(b'=').decode('ascii')


def public_key() -> str | None:
    value = os.getenv('VAPID_PUBLIC_KEY', '')
    if len(value) != 87:
        return None
    try:
        point = urlsafe_b64decode(value + '=')
        if _encode(point) != value:
            return None
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
    except ValueError:
        return None
    return value


def check_worker_key() -> None:
    if public_key() is None:
        raise ValueError('VAPID_PUBLIC_KEY must be an unpadded base64url P-256 public key')
    if _config() is None:
        raise ValueError('Check VAPID_SUBJECT (mailto:) and VAPID_PRIVATE_KEY_FILE matching VAPID_PUBLIC_KEY')


class _RateLimited(int):
    retry_after: int | None = None


def _rate_limited(value: str | None) -> _RateLimited:
    status = _RateLimited(429)
    if value:
        if re.fullmatch(r'[0-9]{1,10}', value):
            status.retry_after = int(value)
        else:
            try:
                date = parsedate_to_datetime(value)
                if date.tzinfo is not None:
                    status.retry_after = max(0, int(date.timestamp()) - int(time.time()))
            except (ValueError, OverflowError, OSError):
                pass
    return status


def validate_subscription(endpoint: str, p256dh: str, auth: str) -> bool:
    if len(endpoint) > 2048 or not _ENDPOINT.fullmatch(endpoint) or len(p256dh) != 87 or len(auth) != 22:
        return False
    try:
        point = urlsafe_b64decode(p256dh + '=')
        secret = urlsafe_b64decode(auth + '==')
        if _encode(point) != p256dh or _encode(secret) != auth:
            return False
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)
    except ValueError:
        return False
    return True


def send_test(endpoint: str, p256dh: str, auth: str, *, deadline: float | None = None) -> int:
    return _send(endpoint, p256dh, auth, {'type': 'hunt-test'}, ends_at=deadline)


def send_hunt(endpoint: str, p256dh: str, auth: str, *, key: str, killed: int, title: str, body: str) -> int:
    return _send(endpoint, p256dh, auth, {
        'type': 'hunt', 'key': key, 'killed': killed, 'title': title, 'body': body,
    }, killed)


def send_fate(endpoint: str, p256dh: str, auth: str, *, key: str, alerted: int, ends_at: int | None,
              title: str, body: str, subscription: str) -> int:
    return _send(endpoint, p256dh, auth, {
        'type': 'fate', 'subscription': subscription, 'key': key, 'alerted': alerted, 'title': title, 'body': body,
    }, alerted, ends_at)


def _send(endpoint: str, p256dh: str, auth: str, payload: dict, reported_at: int | None = None,
          ends_at: float | None = None) -> int:
    now = time.time()
    # Queuing and slow deliveries spend the report's original 60-second budget.
    if reported_at is not None and not 0 <= now - reported_at < _TTL:
        return 0
    expires = (reported_at if reported_at is not None else now) + _TTL
    if ends_at is not None:
        expires = min(expires, ends_at)
        if now >= expires:
            return 0
    payload['expiresAt'] = int(expires * 1000)
    # Revalidate stored subscriptions at the network boundary, not just at intake.
    if not validate_subscription(endpoint, p256dh, auth):
        return 0
    config = _config()
    if config is None:
        return 0
    key, subject = config
    host, _, token_path = endpoint.removeprefix('https://').partition('/')
    try:
        headers = Vapid(key).sign({'aud': 'https://' + host, 'sub': subject, 'exp': int(now) + 3600})
        headers.update({'Content-Type': 'application/octet-stream', 'Content-Encoding': 'aes128gcm'})
        pusher = WebPusher({'endpoint': endpoint, 'keys': {'p256dh': p256dh, 'auth': auth}})
        body = pusher.encode(json.dumps(payload, ensure_ascii=False).encode(), 'aes128gcm')['body']
        # Direct TLS: no ambient proxies, URL logging, redirects or response body reads.
        with closing(HTTPSConnection(host, timeout=5)) as connection:
            connection.connect()
            remaining = expires - time.time()
            if remaining <= 0:
                return 0
            headers['TTL'] = str(min(_TTL, int(remaining)))
            connection.request('POST', '/' + token_path, body, headers)
            with connection.getresponse() as response:
                if response.status == 429:
                    return _rate_limited(response.getheader('Retry-After'))
                return response.status
    except (OSError, HTTPException, ValueError, UnsupportedAlgorithm, VapidException, WebPushException, ECEException):
        # Exceptions and provider responses may contain capability URLs or credentials.
        return 0
