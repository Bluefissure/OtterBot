"""Run with python -m utils.bird from the application root."""

import argparse
import logging
import os
import signal

from .config import DEFAULT_CONFIG, load_settings

LOGGER = logging.getLogger("utils.bird")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Bird MQTT hunt worker")
    parser.add_argument("--target", choices=("group", "guild", "both"), default="both")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument("--check", action="store_true", help="Check configuration, database and Redis; do not subscribe or send")
    parser.add_argument("--dry-run", action="store_true", help="Receive and resolve live hunts without writes or sends")
    parser.add_argument("--duration", type=float, help="Stop a dry run after this many seconds")
    args = parser.parse_args(argv)
    if args.duration is not None and (not args.dry_run or args.duration <= 0):
        parser.error("--duration requires --dry-run and a positive duration")
    logging.basicConfig(level=logging.INFO,
                        format="%(levelname)s:%(asctime)s:%(name)s:%(message)s")
    redis_client = None
    guild_sender = None
    listener = None
    previous_signals = {}
    try:
        settings = load_settings(args.config)
        if args.target in ("guild", "both") and not (
            settings.area_channels or settings.world_channels
        ):
            raise ValueError("Guild target requires channel routes in --config")
        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "FFXIV.settings")
        import django
        django.setup()
        from django.db import connection, connections
        import redis
        from .legacy import DjangoRepository, GroupSender, GuildSender
        from .map_image import HuntMapRenderer
        from .service import BirdService
        from .transport import MqttListener

        connection.ensure_connection()
        redis_client = redis.Redis(host=settings.redis_host, port=settings.redis_port,
                                   db=settings.redis_db, decode_responses=True,
                                   socket_connect_timeout=5, socket_timeout=5)
        redis_client.ping()
        repository = DjangoRepository()
        renderer = HuntMapRenderer(settings.catalog_url, settings.map_cache_dir)
        group_sender = GroupSender(renderer) if args.target in ("group", "both") else None
        if args.target in ("guild", "both"):
            guild_sender = GuildSender(settings.guild_config, settings.area_channels,
                                       settings.world_channels, renderer)
        if args.check:
            LOGGER.info("Configuration, database and Redis checked: target=%s", args.target)
            return 0
        service = BirdService(repository, redis_client, group_sender=group_sender,
                              guild_sender=guild_sender, dry_run=args.dry_run)
        listener = MqttListener(**settings.mqtt, handler=service,
                                include_fates=group_sender is not None)

        def stop(signum, frame):
            LOGGER.info("Stopping Bird worker: signal=%s", signum)
            listener.stop()

        for signum in (signal.SIGINT, signal.SIGTERM):
            previous_signals[signum] = signal.signal(signum, stop)
        if guild_sender is not None and not args.dry_run:
            guild_sender.start()
        LOGGER.info("Starting Bird worker: target=%s dry_run=%s", args.target, args.dry_run)
        return listener.run(duration=args.duration)
    except Exception:
        LOGGER.exception("Bird worker failed")
        return 1
    finally:
        if listener is not None:
            listener.stop()
        if guild_sender is not None:
            guild_sender.close()
        if redis_client is not None:
            redis_client.close()
        if "connections" in locals():
            connections.close_all()
        for signum, handler in previous_signals.items():
            signal.signal(signum, handler)


if __name__ == "__main__":
    raise SystemExit(main())
