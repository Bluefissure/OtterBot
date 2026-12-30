"""RabbitMQ transports decimal IDs only. Run each role outside the HTTP process."""

import argparse
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from pika.adapters.blocking_connection import BlockingChannel
from sqlalchemy import Engine, create_engine, select, update

from . import relay_queue
from .config import Settings, amqp_url
from .push_jobs import PushJob

LIVE = 'otterbot.webpush'
TEST = 'otterbot.webpush.test'


def publish_one(engine: Engine, channel: BlockingChannel, *, live: str = LIVE, test: str = TEST) -> int | None:
    now = datetime.now(UTC)
    with engine.begin() as db:
        job = db.execute(select(PushJob.id, PushJob.kind, PushJob.expires_at).where(
            PushJob.published_at.is_(None), PushJob.available_at <= now, PushJob.expires_at > now,
        ).order_by(PushJob.available_at, PushJob.id).limit(1).with_for_update(skip_locked=True)).first()
        if job is None:
            return None
        # A NACK or lost confirm rolls back this row. Redelivery is guarded per device, not per batch.
        ttl = max(1, int((job.expires_at - datetime.now(UTC)).total_seconds() * 1000))
        relay_queue._send(channel, test if job.kind == 'test' else live, str(job.id).encode('ascii'), ttl_ms=ttl)
        db.execute(update(PushJob).where(PushJob.id == job.id).values(published_at=datetime.now(UTC)))
        return job.id


def publish(engine: Engine, url: str) -> None:
    def run(channel: BlockingChannel) -> None:
        while True:
            if publish_one(engine, channel) is None:
                channel.connection.sleep(0.5)

    relay_queue._serve(url, run, LIVE, TEST)


def deliver(engine: Engine, job_id: int, *, tests: bool, pool: ThreadPoolExecutor) -> None:
    # A consumer may beat the publisher's commit. The original insert is already committed.
    now = datetime.now(UTC)
    with engine.connect() as db:
        job = db.execute(select(PushJob.kind, PushJob.world_id).where(
            PushJob.id == job_id, PushJob.available_at <= now, PushJob.expires_at > now, PushJob.finished_at.is_(None),
        )).first()
    if job is None:
        return
    if (job.kind == 'test') != tests:
        raise ValueError('Wrong Web Push queue')
    if tests:
        from . import push_test
        push_test.dispatch(engine, job_id)
    elif job.kind in ('hunt', 'fate') and job.world_id is not None:
        if job.kind == 'hunt':
            from .hunt_push import dispatch
        else:
            from .fate_push import dispatch
        dispatch(engine, job.world_id, pool)
    else:
        raise ValueError('Unknown Web Push job')
    # This is a completion receipt, not a send claim: partial fan-out must remain retryable.
    with engine.begin() as db:
        db.execute(update(PushJob).where(PushJob.id == job_id, PushJob.finished_at.is_(None))
                   .values(finished_at=datetime.now(UTC)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('role', choices=('publish', 'worker', 'test-worker'))
    role = parser.parse_args().role
    logging.basicConfig(level=logging.INFO)
    logging.getLogger('pika').setLevel(logging.WARNING)
    url = amqp_url()
    if not url:
        parser.error('AMQP_URL is required')
    # The publisher and test lane are serial. Bound aggregate demand on the shared database.
    engine = create_engine(Settings().database_url, pool_size=4 if role == 'worker' else 1, max_overflow=0,
                           pool_timeout=2, hide_parameters=True, pool_pre_ping=True,
                           connect_args={'connect_timeout': 2, 'tcp_user_timeout': 3000})
    try:
        if role == 'publish':
            publish(engine, url)
            return
        from .push_sender import check_worker_key
        check_worker_key()
        tests = role == 'test-worker'
        with ThreadPoolExecutor(max_workers=4) as pool:
            def dispatch(job_id: int) -> None:
                deliver(engine, job_id, tests=tests, pool=pool)

            relay_queue.consume(url, dispatch, queue=TEST if tests else LIVE, concurrency=1 if tests else 3)
    finally:
        engine.dispose()


if __name__ == '__main__':
    main()
