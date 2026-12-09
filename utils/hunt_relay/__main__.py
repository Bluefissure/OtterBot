"""Run with python -m utils.hunt_relay from the application root."""

import argparse
import logging
import math
import os
import signal
from pathlib import Path

from .config import APP_ROOT, load_settings

LOGGER = logging.getLogger("utils.hunt_relay")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Sonar and Bird hunt relay worker")
    parser.add_argument("--source", choices=("bird", "sonar"), required=True)
    parser.add_argument("--target", choices=("group", "guild", "both", "official"), required=True)
    parser.add_argument("--config", help="Private JSON configuration for the selected source")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="Check configuration, database and Redis")
    mode.add_argument("--dry-run", action="store_true", help="Resolve live reports without writes or sends")
    mode.add_argument("--send", action="store_true", help="Explicitly enable delivery")
    parser.add_argument("--duration", type=float, help="Stop a dry run after this many seconds")
    parser.add_argument("--group", help="Opted-in official group alias")
    parser.add_argument("--world", action="append", type=int, help="Official world ID; repeat as needed")
    parser.add_argument("--qq-config-dir", type=Path, help="Directory containing official group configuration")
    args = parser.parse_args(argv)
    if args.duration is not None and (
        not args.dry_run or not math.isfinite(args.duration) or args.duration <= 0
    ):
        parser.error("--duration requires --dry-run and a finite positive duration")
    if args.target == "official":
        if args.source != "sonar" or not args.group or not args.world or any(world <= 0 for world in args.world):
            parser.error("official requires --source sonar, --group, and positive --world IDs")
    elif args.group is not None or args.world is not None or args.qq_config_dir is not None:
        parser.error("--group, --world, and --qq-config-dir require --target official")
    logging.basicConfig(level=logging.INFO,
                        format="%(levelname)s:%(asctime)s:%(name)s:%(message)s")
    redis_client = None
    guild_sender = None
    official_sender = None
    listener = None
    previous_signals = {}
    try:
        settings = load_settings(args.config, source=args.source)
        wants_guild = args.target in ("guild", "both")
        if wants_guild and not (
            settings.area_channels or settings.world_channels
            or (args.source == "sonar" and (settings.fate_area_channels or settings.fate_world_channels))
        ):
            raise ValueError("Guild target requires channel routes in --config")
        if args.target == "official":
            from qqbot.push_group import GroupPush
            from .official import OfficialSender

            push = GroupPush(args.qq_config_dir or APP_ROOT / "qqbot")
            official_sender = OfficialSender(push, push.group_id(args.group), args.world)
        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "FFXIV.settings")
        import django
        django.setup()
        from django.db import connection, connections
        import redis
        from .legacy import DjangoRepository, GroupSender, GuildSender
        from .service import HuntRelay

        connection.ensure_connection()
        if not args.dry_run:
            redis_client = redis.Redis(host=settings.redis_host, port=settings.redis_port,
                                       db=settings.redis_db, decode_responses=True,
                                       socket_connect_timeout=5, socket_timeout=5)
            redis_client.ping()
        repository = DjangoRepository()
        bird_renderer = None
        if args.source == "bird" and args.send:
            from .map_image import HuntMapRenderer

            bird_renderer = HuntMapRenderer(settings.catalog_url, settings.map_cache_dir)
        group_sender = GroupSender(bird_renderer=bird_renderer) if args.target in ("group", "both") else None
        if wants_guild:
            guild_sender = GuildSender(
                settings.guild_config, settings.area_channels, settings.world_channels,
                fate_area_channels=settings.fate_area_channels,
                fate_world_channels=settings.fate_world_channels,
                bird_renderer=bird_renderer,
            )
        if args.check:
            LOGGER.info("Configuration, database and Redis checked: source=%s target=%s", args.source, args.target)
            return 0
        service = HuntRelay(repository, redis_client, group_sender=group_sender,
                            guild_sender=guild_sender, official_sender=official_sender, dry_run=args.dry_run)
        if args.source == "bird":
            from .transport import MqttListener

            listener = MqttListener(**settings.mqtt, handler=service, include_fates=group_sender is not None)
        else:
            from .sonar import SonarListener

            listener = SonarListener(settings.sonar_url, service)

        def stop(signum, frame):
            LOGGER.info("Stopping hunt relay: signal=%s", signum)
            listener.stop()

        for signum in (signal.SIGINT, signal.SIGTERM):
            previous_signals[signum] = signal.signal(signum, stop)
        if guild_sender is not None and not args.dry_run:
            guild_sender.start()
        LOGGER.info("Starting hunt relay: source=%s target=%s dry_run=%s", args.source, args.target, args.dry_run)
        return listener.run(duration=args.duration)
    except Exception:
        LOGGER.exception("Hunt relay worker failed")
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
