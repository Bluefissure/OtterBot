"""At-most-once administrator test delivery from the durable outbox."""

import logging
from datetime import UTC, datetime

from sqlalchemy import Engine, delete, select, update

from backend import push_guard, push_sender
from backend.config import web_admin_ids
from backend.push_jobs import PushJob
from backend.web_session import PushSubscription, WebSession

logger = logging.getLogger(__name__)


def _timestamp(value: datetime) -> float:
    # SQLite returns naive UTC values.
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).timestamp()


def dispatch(engine: Engine, job_id: int) -> None:
    job, sub = PushJob, PushSubscription
    now = datetime.now(UTC)
    pending = (job.id == job_id, job.kind == 'test', job.claimed_at.is_(None))
    with engine.connect() as db:
        row = db.execute(select(job.subscription_id, job.created_at, job.expires_at, sub.endpoint, WebSession.user_id)
                         .join_from(job, sub, sub.id == job.subscription_id).join(WebSession)
                         .where(*pending, job.available_at <= now, job.expires_at > now,
                                WebSession.expires_at > now)).one_or_none()
    if not row or str(row.user_id) not in web_admin_ids():
        return
    deadline = _timestamp(row.expires_at)
    if not push_guard.acquire(engine, 'test', row.endpoint, deadline, created_at=_timestamp(row.created_at)):
        return

    # Guard waits may outlive a login. Resolve credentials again and commit the
    # claim before network I/O: a crash with unknown delivery must not resend.
    with engine.begin() as db:
        target = db.execute(select(sub.p256dh, sub.auth).join(WebSession).where(
            sub.id == row.subscription_id, sub.endpoint == row.endpoint, WebSession.user_id == row.user_id,
            WebSession.expires_at > datetime.now(UTC),
        )).one_or_none()
        if not target or str(row.user_id) not in web_admin_ids():
            return
        now = datetime.now(UTC)
        if db.scalar(update(job).where(*pending, job.subscription_id == row.subscription_id,
                                       job.available_at <= now, job.expires_at > now)
                     .values(claimed_at=now).returning(job.id)) is None:
            return
    status = None
    try:
        status = push_sender.send_test(row.endpoint, target.p256dh, target.auth, deadline=deadline)
    finally:
        push_guard.result(engine, 'test', row.endpoint, status or None)
    if not 200 <= status < 300:
        logger.warning('Push test failed: status=%d', status)
    if status in (404, 410):
        with engine.begin() as db:
            db.execute(delete(sub).where(sub.id == row.subscription_id))
