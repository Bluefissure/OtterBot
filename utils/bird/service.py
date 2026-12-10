"""Shared processing, preserving the Redis contract used by Sonar."""

import hashlib
import logging

LOGGER = logging.getLogger(__name__)


class Deduplicator:
    def __init__(self, redis_client):
        self.redis = redis_client

    def claim(self, relay_key):
        key = hashlib.md5(relay_key.encode()).hexdigest()
        return bool(self.redis.set(key, relay_key, nx=True, ex=3600))


class BirdService:
    def __init__(self, repository, redis_client, *, group_sender=None,
                 guild_sender=None, dry_run=False):
        self.repository = repository
        self.dedup = Deduplicator(redis_client)
        self.group_sender = group_sender
        self.guild_sender = guild_sender
        self.dry_run = dry_run

    def __call__(self, event):
        self.repository.close_connections()
        try:
            LOGGER.info("Received %s: world=%s target=%s instance=%s",
                        event.kind, event.world_id, event.monster_key, event.instance_id)
            hunt = self.repository.resolve(event)
            if hunt is None:
                return
            if self.dry_run:
                LOGGER.info("Dry run: %s %s %s (%s, %s); no writes or sends",
                            event.kind, hunt.server_name, hunt.monster_name,
                            event.map_x, event.map_y)
                return
            if self.group_sender is not None and event.kind == "hunt":
                try:
                    if self.dedup.claim("BIRD:" + event.relay_key):
                        self.repository.record(hunt)
                except Exception:
                    LOGGER.exception("Bird hunt log failed: %s", event.relay_key)
            for target, prefix, sender in (
                ("group", "", self.group_sender),
                ("guild", "GUILD:", self.guild_sender),
            ):
                if sender is None or (target == "guild" and event.kind == "fate"):
                    continue
                try:
                    if self.dedup.claim(prefix + event.relay_key):
                        count = sender.send(hunt)
                        LOGGER.info("Hunt dispatched: target=%s recipients=%s key=%s",
                                    target, count, event.relay_key)
                except Exception:
                    LOGGER.exception("Hunt dispatch failed: target=%s key=%s",
                                     target, event.relay_key)
        finally:
            self.repository.close_connections()
