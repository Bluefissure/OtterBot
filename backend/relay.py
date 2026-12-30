"""Standalone ingestion, outbox publisher and official QQ consumer."""

import argparse
import logging
import math
import secrets
import signal
from pathlib import Path
from threading import Event, Thread

from sqlalchemy import Engine

from backend import config
from backend.config import Settings
from backend.database import make_engine
from backend.relay_store import RelayStore
from utils.hunt_relay.config import load_settings
from utils.hunt_relay.protocol import HuntEvent

LOG = logging.getLogger(__name__)


def receive(engine: Engine, args: argparse.Namespace) -> int:
    settings = load_settings(args.config, source=args.source)
    store = RelayStore(engine, shadow=not args.enqueue)
    disabled = config.fate_disabled()
    audit_interval = 0

    def ingest(event: HuntEvent) -> None:
        if disabled and event.kind == "fate":
            return
        try:
            summary = store(event)
        except Exception as exc:
            # The listeners otherwise log the traceback, including SQL and parameters.
            LOG.error("Storage failed: source=%s error=%s", args.source, type(exc).__name__)
            return
        LOG.info("%s", summary)

    if args.source == "bird":
        from utils.hunt_relay.transport import MqttListener

        assert settings.mqtt is not None
        include_fates = not disabled and not config.bird_hunts_only()
        if include_fates:
            audit_interval = config.fate_audit_seconds()
        # Use a distinct MQTT session for each receiver, including during cutover.
        listener = MqttListener(**settings.mqtt, handler=ingest,
                                client_id="ob2" + secrets.token_hex(10), live_only=True, recover=True,
                                include_fates=include_fates)
    else:
        from utils.hunt_relay.sonar import SonarListener

        listener = SonarListener(settings.sonar_url, ingest)

    stop = Event()
    audit = None
    if audit_interval:
        from backend.fate_audit import run_audit

        audit = Thread(target=run_audit, args=(engine, stop, audit_interval), daemon=True)
        audit.start()
    previous = {sig: signal.signal(sig, lambda *_: listener.stop())
                for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        LOG.info("Listening: source=%s shadow=%s", args.source, not args.enqueue)
        return listener.run(duration=args.duration)
    finally:
        stop.set()
        listener.stop()
        if audit:
            audit.join(timeout=6)
        for sig, callback in previous.items():
            signal.signal(sig, callback)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="role", required=True)
    receiver = commands.add_parser("receive", allow_abbrev=False)
    receiver.add_argument("source", choices=("sonar", "bird"))
    receiver.add_argument("--config", type=Path)
    receiver.add_argument("--duration", type=float, help="Limit a shadow run in seconds")
    receiver.add_argument("--enqueue", action="store_true", help="Enable official hunt and FATE alerts")
    commands.add_parser("publish")
    worker = commands.add_parser("worker", allow_abbrev=False)
    worker.add_argument("--send", action="store_true", required=True)
    worker.add_argument("--qq-root", type=Path, help="Legacy file configuration instead of environment")
    worker.add_argument("--after-outbox-id", type=int, required=True,
                        help="Send only newer tasks to matching subscribed groups")
    args = parser.parse_args(argv)
    amqp_url = config.amqp_url()
    if args.role == "receive":
        if args.duration is not None and (args.enqueue or not math.isfinite(args.duration) or args.duration <= 0):
            parser.error("--duration requires a positive finite shadow interval")
    elif args.role == "worker" and not 0 <= args.after_outbox_id < 2**63:
        parser.error("worker requires a nonnegative bigint outbox watermark")
    elif not amqp_url:
        parser.error("publisher and worker require AMQP_URL")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("pika").setLevel(logging.WARNING)
    if args.role == "receive":
        try:
            engine = make_engine(Settings())
            try:
                return receive(engine, args)
            finally:
                engine.dispose()
        except Exception as exc:
            # Configuration and transport exceptions can contain credentials or URLs.
            LOG.error("Receiver stopped: source=%s error=%s", args.source, type(exc).__name__)
            return 1

    engine = make_engine(Settings())
    try:
        from backend.relay_queue import consume, publish

        assert amqp_url
        if args.role == "publish":
            publish(engine, amqp_url)
        else:
            from backend.relay_worker import DeliveryWorker
            from qqbot.push_group import GroupPush

            push = GroupPush(args.qq_root, environment=args.qq_root is None)
            consume(amqp_url, DeliveryWorker(engine, app_id=push.app_id, push=push,
                                             after_outbox_id=args.after_outbox_id))
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
