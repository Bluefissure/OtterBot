"""Verified website credentials, short-lived challenges and shared request budgets."""

import logging
import smtplib
import ssl
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from hashlib import sha256
from secrets import token_urlsafe

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from email_validator import EmailNotValidError, validate_email
from fastapi import HTTPException, Request
from sqlalchemy import Connection, delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from backend.config import smtp_settings
from backend.web_session import EmailCredential, RateLimit


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def address(value: str) -> str:
    try:
        result = validate_email(value.strip(), check_deliverability=False, allow_smtputf8=False)
        assert result.ascii_email is not None  # SMTPUTF8 is disabled.
        return result.ascii_email.lower()
    except EmailNotValidError:
        raise HTTPException(400, '邮箱格式不正确') from None


def configured() -> bool:
    return smtp_settings() is not None


def deliver(email: str, purpose: str, code: str) -> None:
    action = {'register': '注册账号', 'attach': '绑定邮箱'}[purpose]
    smtp = smtp_settings()
    if smtp is None:
        raise ValueError('SMTP is not configured')
    msg = EmailMessage()
    msg['From'] = smtp.sender
    msg['To'] = email
    msg['Subject'] = f'小獭 · {action}'
    msg.set_content(f'{action}验证码：{code}\n10 分钟内有效。请勿转发给他人。如非本人操作，请忽略。')
    context = ssl.create_default_context()
    implicit = smtp.tls == 'ssl'
    try:
        with (smtplib.SMTP_SSL(smtp.host, smtp.port, timeout=10, context=context) if implicit else
              smtplib.SMTP(smtp.host, smtp.port, timeout=10)) as client:
            if not implicit:
                client.starttls(context=context)
            client.login(smtp.username, smtp.password.get_secret_value())
            client.send_message(msg)
    except (OSError, smtplib.SMTPException):
        # Never log provider responses: they can contain recipient or message data.
        logging.getLogger(__name__).warning('Account email delivery failed')


def throttle(request: Request, action: str, target: str, *, connection: Connection | None = None) -> None:
    ip = request.client.host if request.client else 'unknown'
    now = datetime.now(UTC)
    limits = [('ip:' + ip, 30, 600), ('target:' + target, 8, 600)]
    if action == 'send':
        limits.extend([('minute:' + target, 1, 60), ('hour:' + target, 5, 3600), ('site', 200, 3600)])
    elif action in ('push-subscribe', 'push-filters'):
        # A shared campus IP may host many devices. Filter edits are more frequent than registration.
        per_user = (30, 60) if action == 'push-filters' else (8, 600)
        limits = [('ip:' + ip, 180, 60), ('target:' + target, *per_user)]
    # Authentication commits separately even on failure; push edits spend only on actual changes.
    with nullcontext(connection) if connection is not None else request.app.state.engine.begin() as db:
        db.execute(delete(RateLimit).where(RateLimit.expires_at <= now))
        insert = pg_insert if db.dialect.name == 'postgresql' else sqlite_insert
        for name, maximum, seconds in limits:
            statement = insert(RateLimit).values(key=digest(action + ':' + name), hits=1,
                                                  expires_at=now + timedelta(seconds=seconds))
            hits = db.execute(statement.on_conflict_do_update(
                index_elements=[RateLimit.key], set_={'hits': RateLimit.hits + 1},
            ).returning(RateLimit.hits)).scalar_one()
            if hits > maximum:
                break
    if hits > maximum:
        raise HTTPException(429, '请求过于频繁，请稍后再试')


hasher = PasswordHasher(parallelism=1)
_dummy = hasher.hash(token_urlsafe())


def check_password(credential: EmailCredential | None, password: str) -> None:
    try:
        hasher.verify(credential.password_hash if credential else _dummy, password)
    except VerifyMismatchError:
        raise HTTPException(401, '邮箱或密码错误') from None
    if not credential:
        raise HTTPException(401, '邮箱或密码错误')
