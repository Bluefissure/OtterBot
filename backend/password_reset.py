"""Issue one password reset code from a restricted administrator terminal after ownership review."""

import argparse
import re
import sys
from datetime import UTC, datetime, timedelta
from getpass import getpass
from secrets import compare_digest, token_hex
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.config import Settings
from backend.database import make_engine
from backend.email_auth import address, digest, hasher
from backend.identity import User
from backend.web_session import Challenge, EmailCredential, PasswordResetReview, WebSession


def _key(review_id: UUID) -> str:
    return digest(f'manual-reset:{review_id}')


def _open_review(db: Session, user_id: UUID) -> PasswordResetReview | None:
    # Both issuance and redemption lock the credential first, even if no review exists yet.
    return db.scalar(select(PasswordResetReview).where(
        PasswordResetReview.user_id == user_id, PasswordResetReview.outcome.is_(None),
    ).with_for_update())


def _close(db: Session, review: PasswordResetReview, outcome: str) -> None:
    review.outcome = outcome
    review.closed_at = datetime.now(UTC)
    db.execute(delete(Challenge).where(Challenge.key == _key(review.id)))


def issue(engine: Engine, email: str, reviewer: str) -> str:
    with Session(engine) as db, db.begin():
        account = db.scalar(select(User.id).join(EmailCredential).where(
            EmailCredential.email == email,
        ).with_for_update(of=EmailCredential))
        if not account:
            raise ValueError('没有匹配的已验证邮箱账号')
        previous = _open_review(db, account)
        if previous:
            _close(db, previous, 'superseded')
        now = datetime.now(UTC)
        review_id = uuid4()
        expiry = now + timedelta(minutes=10)
        code = token_hex(8)
        db.add(PasswordResetReview(id=review_id, user_id=account, reviewer=reviewer,
                                   issued_at=now, expires_at=expiry, failed_attempts=0))
        db.add(Challenge(key=_key(review_id), code_hash=digest(code), expires_at=expiry))
    return code


def redeem(engine: Engine, email: str, code: str, password: str) -> bool:
    with Session(engine) as db, db.begin():
        credential = db.scalar(select(EmailCredential).where(EmailCredential.email == email).with_for_update())
        if not credential:
            return False
        review = _open_review(db, credential.user_id)
        if not review:
            return False
        expected = db.scalar(select(Challenge.code_hash).where(
            Challenge.key == _key(review.id), Challenge.expires_at > func.now(),
        ))
        if not expected:
            _close(db, review, 'expired')
            return False
        if not compare_digest(expected, digest(code.lower())):
            review.failed_attempts += 1
            if review.failed_attempts >= 5:
                _close(db, review, 'locked')
            return False
        credential.password_hash = hasher.hash(password)
        _close(db, review, 'used')
        db.execute(delete(WebSession).where(WebSession.user_id == credential.user_id))
        return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reviewer', required=True, help='管理员审计标识，不得填写用户信息')
    args = parser.parse_args(argv)
    if not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', args.reviewer):
        parser.error('管理员标识只能包含 1–64 位字母、数字、下划线、点或连字符')
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        parser.error('仅限受控交互终端，禁止重定向或记录输出')
    try:
        email = address(getpass('输入已核实的账号邮箱：'))
        if input('已独立核实账号归属及私聊对象？输入 YES 签发，旧码将失效：') != 'YES':
            return 1
        engine = make_engine(Settings())
        try:
            code = issue(engine, email, args.reviewer)
        finally:
            engine.dispose()
    except (HTTPException, ValueError, SQLAlchemyError, EOFError):
        print('签发失败，请核对邮箱、账号和数据库配置。', file=sys.stderr)
        return 1
    print(f'仅私发给已核实的本人，10 分钟内一次有效：{code}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
