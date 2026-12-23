import os
import unittest
from contextlib import redirect_stderr
from io import StringIO
from unittest.mock import Mock, patch
from uuid import uuid4

import pika
from pika.adapters.blocking_connection import BlockingChannel
from pika.exceptions import NackError, UnroutableError
from sqlalchemy import insert, select
from sqlalchemy.schema import CreateSchema, DropSchema

from backend import relay, relay_queue
from backend.config import Settings
from backend.database import Base, make_engine
from backend.relay_store import RelayOutbox


class DeliveryTests(unittest.TestCase):
    def test_worker_rejects_missing_or_invalid_cutover_and_obsolete_group_limit(self):
        for args in ([], ["--after-outbox-id", "-1"], ["--after-outbox-id", str(2**63)],
                     ["--after-outbox-id", "0", "--group-id", "1"]):
            with self.subTest(args=args), patch.dict(os.environ, AMQP_URL="amqp://invalid"), \
                    redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
                relay.main(["worker", "--send", *args])
            self.assertEqual(error.exception.code, 2)

    def test_never_ack_an_unconfirmed_retry_or_dead_letter(self):
        for attempt in (1, relay_queue.MAX_ATTEMPTS):
            with self.subTest(attempt=attempt):
                channel = Mock(spec=BlockingChannel)
                channel.basic_publish.side_effect = NackError([])
                handler = Mock(side_effect=RuntimeError)
                with self.assertLogs(relay_queue.LOGGER), self.assertRaises(NackError):
                    relay_queue._deliver(
                        channel, pika.spec.Basic.Deliver(delivery_tag=7),
                        pika.BasicProperties(headers={"relay-attempt": attempt}), b"123",
                        queue="work", handler=handler,
                    )
                handler.assert_called_once_with(123)
                channel.basic_ack.assert_not_called()

    def test_invalid_ids_and_attempts_cannot_reach_handler_or_loop(self):
        for body, attempt in (
            (b"", 1), (b"0", 1), (b"-1", 1), (b"1_2", 1), (b"{}", 1),
            (b"9223372036854775808", 1), (b"12", -1), (b"12", "bad"),
        ):
            with self.subTest(body=body, attempt=attempt):
                channel = Mock(spec=BlockingChannel)
                handler = Mock()
                with self.assertLogs(relay_queue.LOGGER):
                    relay_queue._deliver(
                        channel, pika.spec.Basic.Deliver(delivery_tag=9),
                        pika.BasicProperties(headers={"relay-attempt": attempt}), body,
                        queue="work", handler=handler,
                    )
                handler.assert_not_called()
                channel.basic_publish.assert_called_once()
                self.assertEqual(channel.basic_publish.call_args.kwargs["routing_key"], "work.dead")
                channel.basic_ack.assert_called_once_with(delivery_tag=9)


@unittest.skipUnless(os.getenv("OTTERBOT_TEST_AMQP_URL"), "Requires isolated RabbitMQ")
class RabbitTests(unittest.TestCase):
    def setUp(self):
        self.url = os.environ["OTTERBOT_TEST_AMQP_URL"]
        self.queue = f"otterbot.test.relay.{uuid4().hex}"
        self.broker = self.enterContext(relay_queue._channel(self.url, self.queue))
        self.addCleanup(self.broker.queue_delete, queue=f"{self.queue}.dead")
        self.addCleanup(self.broker.queue_delete, queue=self.queue)

    def test_retries_survive_reconnect_then_one_persistent_dead_letter(self):
        self.broker.basic_publish(exchange="", routing_key=self.queue, body=b"5000000001", mandatory=True)
        seen = []

        def fail(outbox_id):
            seen.append(outbox_id)
            raise RuntimeError("delivery failed")

        with self.assertLogs(relay_queue.LOGGER):
            for _ in range(relay_queue.MAX_ATTEMPTS):
                self.assertTrue(relay_queue.consume_once(self.url, fail, queue=self.queue))
        self.assertFalse(relay_queue.consume_once(self.url, fail, queue=self.queue))
        self.assertEqual(seen, [5_000_000_001] * relay_queue.MAX_ATTEMPTS)
        dead = f"{self.queue}.dead"
        _, properties, body = self.broker.basic_get(queue=dead, auto_ack=True)
        self.assertEqual(body, b"5000000001")
        assert properties is not None
        self.assertEqual(properties.delivery_mode, pika.DeliveryMode.Persistent)
        self.assertIsNone(self.broker.basic_get(queue=dead, auto_ack=True)[0])

    @unittest.skipUnless(os.getenv("OTTERBOT_TEST_POSTGRES") == "1", "Requires isolated PostgreSQL")
    def test_outbox_confirm_rollback_skip_locked_and_id_only_delivery(self):
        schema = f"relay_queue_{uuid4().hex}"
        # A missing SKIP LOCKED should fail promptly rather than hang the test.
        self.enterContext(patch.dict(os.environ, PGOPTIONS=f"-c search_path={schema} -c lock_timeout=1s"))
        engine = make_engine(Settings())
        self.addCleanup(engine.dispose)
        with engine.begin() as db:
            db.execute(CreateSchema(schema))

        def drop_schema():
            with engine.begin() as db:
                db.execute(DropSchema(schema, cascade=True))

        self.addCleanup(drop_schema)
        first, second = 5_000_000_001, 5_000_000_002
        with engine.begin() as db:
            Base.metadata.tables["relay_outbox"].create(db)
            db.execute(insert(RelayOutbox), [
                {"id": first, "payload": {"private": "first"}},
                {"id": second, "payload": {"private": "second"}},
            ])

        with self.assertRaises(UnroutableError):
            relay_queue._publish_one(engine, self.broker, f"{self.queue}.missing")
        with engine.begin() as locker:
            row = select(RelayOutbox.published_at).where(RelayOutbox.id == first).with_for_update()
            self.assertIsNone(locker.scalar(row))
            self.assertEqual(relay_queue.publish_once(engine, self.url, queue=self.queue), second)
            self.assertIsNone(relay_queue.publish_once(engine, self.url, queue=self.queue))
        self.assertEqual(relay_queue.publish_once(engine, self.url, queue=self.queue), first)
        with engine.connect() as db:
            for timestamp in db.scalars(select(RelayOutbox.published_at)):
                assert timestamp is not None
                self.assertIsNotNone(timestamp.tzinfo)

        _, properties, body = self.broker.basic_get(queue=self.queue, auto_ack=True)
        self.assertEqual(body, str(second).encode("ascii"))
        assert properties is not None
        self.assertEqual(properties.delivery_mode, pika.DeliveryMode.Persistent)
        seen = []
        self.assertTrue(relay_queue.consume_once(self.url, seen.append, queue=self.queue))
        self.assertFalse(relay_queue.consume_once(self.url, seen.append, queue=self.queue))
        self.assertEqual(seen, [first])
