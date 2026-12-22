"""Verified website credentials, short-lived challenges and shared request budgets."""

import logging
import os
import smtplib
import ssl
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from hashlib import sha256
from secrets import token_urlsafe

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from email_validator import EmailNotValidError, validate_email
from fastapi import HTTPException, Request
from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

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
    port = os.getenv('OTTERBOT_SMTP_PORT', '')
    return (port.isascii() and port.isdigit() and len(port) <= 5 and 0 < int(port) <= 65535
            and os.getenv('OTTERBOT_SMTP_TLS') in ('ssl', 'starttls')
            and all(os.getenv('OTTERBOT_SMTP_' + field) for field in ('HOST', 'FROM', 'USERNAME', 'PASSWORD')))


def deliver(email: str, purpose: str, code: str) -> None:
    action = {'register': '注册账号', 'attach': '绑定邮箱'}[purpose]
    msg = EmailMessage()
    msg['From'] = os.environ['OTTERBOT_SMTP_FROM']
    msg['To'] = email
    msg['Subject'] = f'小獭 · {action}'
    msg.set_content(f'{action}验证码：{code}\n10 分钟内有效。请勿转发给他人。如非本人操作，请忽略。')
    host = os.environ['OTTERBOT_SMTP_HOST']
    port = int(os.environ['OTTERBOT_SMTP_PORT'])
    context = ssl.create_default_context()
    implicit = os.environ['OTTERBOT_SMTP_TLS'] == 'ssl'
    try:
        with (smtplib.SMTP_SSL(host, port, timeout=10, context=context) if implicit else
              smtplib.SMTP(host, port, timeout=10)) as client:
            if not implicit:
                client.starttls(context=context)
            client.login(os.environ['OTTERBOT_SMTP_USERNAME'], os.environ['OTTERBOT_SMTP_PASSWORD'])
            client.send_message(msg)
    except (OSError, smtplib.SMTPException):
        # Never log provider responses: they can contain recipient or message data.
        logging.getLogger(__name__).warning('Account email delivery failed')


def throttle(request: Request, action: str, target: str) -> None:
    # Commit separately: failed authentication must still spend its budget.
    ip = request.client.host if request.client else 'unknown'
    now = datetime.now(UTC)
    limits = [('ip:' + ip, 30, 600), ('target:' + target, 8, 600)]
    if action == 'send':
        limits.extend([('minute:' + target, 1, 60), ('hour:' + target, 5, 3600), ('site', 200, 3600)])
    with Session(request.app.state.engine) as db, db.begin():
        db.execute(delete(RateLimit).where(RateLimit.expires_at <= now))
        insert = pg_insert if db.get_bind().dialect.name == 'postgresql' else sqlite_insert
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
