"""At-least-once relay of outbox IDs. Handlers must tolerate redelivery."""

import logging
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from concurrent.futures import ThreadPoolExecutor

import pika
from pika.adapters.blocking_connection import BlockingChannel
from pika.exceptions import AMQPConnectionError, NackError, UnroutableError
from sqlalchemy import Engine, select, update
from sqlalchemy.exc import OperationalError

from backend.relay_store import RelayOutbox

LOGGER = logging.getLogger(__name__)
QUEUE = "otterbot.relay"
MAX_ATTEMPTS = 3
Handler = Callable[[int], None]

_NEXT_ID = (
    select(RelayOutbox.id)
    .where(RelayOutbox.published_at.is_(None))
    .order_by(RelayOutbox.id)
    .limit(1)
    .with_for_update(skip_locked=True)
)


@contextmanager
def _channel(amqp_url: str, queue: str) -> Generator[BlockingChannel]:
    params = pika.URLParameters(amqp_url)
    if params.blocked_connection_timeout is None:
        params.blocked_connection_timeout = 30
    with pika.BlockingConnection(params) as connection:
        channel = connection.channel()
        channel.queue_declare(queue=queue, durable=True)
        channel.queue_declare(queue=f"{queue}.dead", durable=True)
        channel.confirm_delivery()
        yield channel


def _send(channel: BlockingChannel, queue: str, body: bytes, attempt: int = 1) -> None:
    # In confirm mode Pika raises on both a broker NACK and an unroutable return.
    channel.basic_publish(
        exchange="", routing_key=queue, body=body, mandatory=True,
        properties=pika.BasicProperties(
            delivery_mode=pika.DeliveryMode.Persistent, headers={"relay-attempt": attempt},
        ),
    )


def _publish_one(engine: Engine, channel: BlockingChannel, queue: str) -> int | None:
    with engine.begin() as db:
        outbox_id = db.scalar(_NEXT_ID)
        if outbox_id is None:
            return None
        # Hold the row lock through confirmation. A crash before commit can duplicate, not lose, the ID.
        _send(channel, queue, str(outbox_id).encode("ascii"))
        db.execute(update(RelayOutbox).where(RelayOutbox.id == outbox_id).values(
            published_at=datetime.now(UTC),
        ))
        return outbox_id


def publish_once(engine: Engine, amqp_url: str, *, queue: str = QUEUE) -> int | None:
    """Publish one unlocked, pending outbox ID, or return None if none is available."""
    with _channel(amqp_url, queue) as channel:
        return _publish_one(engine, channel, queue)


def _deliver(
    channel: BlockingChannel, method: pika.spec.Basic.Deliver | pika.spec.Basic.GetOk,
    properties: pika.BasicProperties, body: bytes, *, queue: str, handler: Handler,
) -> None:
    assert method.delivery_tag is not None
    attempt = (properties.headers or {}).get("relay-attempt", 1)
    outbox_id = int(body) if len(body) <= 19 and body.isdigit() else 0
    if not 0 < outbox_id < 2**63 or type(attempt) is not int or not 1 <= attempt <= MAX_ATTEMPTS:
        LOGGER.warning("Dead-lettering malformed relay delivery")
        _send(channel, f"{queue}.dead", b"invalid relay delivery")
    else:
        try:
            handler(outbox_id)
        except Exception as exc:
            LOGGER.warning("Relay %d failed on attempt %d: %s", outbox_id, attempt, type(exc).__name__)
            if attempt < MAX_ATTEMPTS:
                _send(channel, queue, body, attempt + 1)
            else:
                _send(channel, f"{queue}.dead", body, attempt)
    # Confirm the replacement first, including dead letters. On failure close without ACK for redelivery.
    channel.basic_ack(delivery_tag=method.delivery_tag)


def consume_once(amqp_url: str, handler: Handler, *, queue: str = QUEUE) -> bool:
    """Settle one delivery (including retry/dead-letter), or return False for an empty queue."""
    with _channel(amqp_url, queue) as channel:
        method, properties, body = channel.basic_get(queue=queue, auto_ack=False)
        if method is None:
            return False
        assert properties is not None
        _deliver(channel, method, properties, body or b"", queue=queue, handler=handler)
        return True


def _serve(amqp_url: str, run: Callable[[BlockingChannel], None]) -> None:
    while True:
        try:
            with _channel(amqp_url, QUEUE) as channel:
                run(channel)
        except (AMQPConnectionError, NackError, UnroutableError, OperationalError) as exc:
            LOGGER.warning("Relay interrupted by %s; reconnecting", type(exc).__name__)
        time.sleep(2)


def publish(engine: Engine, amqp_url: str) -> None:
    """Drain pending outbox rows, polling while idle and servicing AMQP heartbeats."""
    def run(channel: BlockingChannel) -> None:
        while True:
            if _publish_one(engine, channel, QUEUE) is None:
                channel.connection.sleep(1)

    _serve(amqp_url, run)


def consume(amqp_url: str, handler: Handler) -> None:
    """Deliver IDs serially. Raise from handler to retry, then dead-letter after MAX_ATTEMPTS."""
    def run(channel: BlockingChannel) -> None:
        # One delivery at a time. Pika owns this thread; only the DB/QQ handler
        # leaves it, so slow fan-out cannot starve broker heartbeats.
        with ThreadPoolExecutor(max_workers=1) as pool:
            def dispatch(outbox_id: int) -> None:
                task = pool.submit(handler, outbox_id)
                while not task.done():
                    channel.connection.process_data_events(time_limit=0.2)
                task.result()

            while True:
                method, properties, body = channel.basic_get(queue=QUEUE, auto_ack=False)
                if method is None:
                    channel.connection.sleep(0.5)
                    continue
                assert properties is not None
                _deliver(channel, method, properties, body or b"", queue=QUEUE, handler=dispatch)

    _serve(amqp_url, run)
