"""Shared processing, preserving the Redis contract used by Sonar."""

import hashlib
import logging

from .protocol import FateEvent

LOGGER = logging.getLogger(__name__)


class Deduplicator:
    def __init__(self, redis_client):
        self.redis = redis_client

    def claim(self, relay_key, *, hashed=True):
        key = hashlib.md5(relay_key.encode()).hexdigest() if hashed else relay_key
        return bool(self.redis.set(key, relay_key, nx=True, ex=3600))


class HuntRelay:
    def __init__(self, repository, redis_client, *, group_sender=None,
                 guild_sender=None, official_sender=None, dry_run=False):
        self.repository = repository
        self.dedup = Deduplicator(redis_client)
        self.legacy_targets = tuple(
            (target, prefix, sender)
            for target, prefix, sender in (
                ("group", "", group_sender),
                ("guild", "GUILD:", guild_sender),
            )
            if sender is not None
        )
        self.bird_fate_targets = tuple(route for route in self.legacy_targets if route[0] == "group")
        self.record_hunts = group_sender is not None
        self.official_sender = official_sender
        self.dry_run = dry_run

    def _dispatch(self, target, sender, hunt, key, *, hashed=True):
        try:
            if self.dedup.claim(key, hashed=hashed):
                count = sender.send(hunt)
                LOGGER.info("Report dispatched: target=%s recipients=%s key=%s",
                            target, count, hunt.event.relay_key)
        except Exception:
            LOGGER.exception("Report dispatch failed: target=%s key=%s; not retried",
                             target, hunt.event.relay_key)

    def __call__(self, event):
        if isinstance(event, FateEvent) and event.progress == 100:
            return  # Legacy routes send sightings only.
        legacy_targets = (
            self.bird_fate_targets if event.source == "bird" and event.kind == "fate" else self.legacy_targets
        )
        official = self.official_sender
        if official is not None and not official.accepts_event(event):
            official = None
        if not legacy_targets and official is None:
            return
        self.repository.close_connections()
        try:
            hunt = self.repository.resolve(event)
            if hunt is None:
                return
            if official is not None and not official.accepts_hunt(hunt):
                official = None
            if not legacy_targets and official is None:
                return
            if self.dry_run:
                location = "" if event.map_x is None else f" ({event.map_x:.1f}, {event.map_y:.1f})"
                LOGGER.info("Dry run: %s %s/%s %s%s; no writes or sends",
                            event.source, event.kind, hunt.server_name, hunt.name, location)
                return
            relay_key = event.relay_key
            if self.record_hunts and event.kind == "hunt":
                try:
                    if self.dedup.claim(f"{event.source.upper()}:{relay_key}"):
                        self.repository.record(hunt)
                except Exception:
                    LOGGER.exception("Hunt log failed: source=%s key=%s", event.source, relay_key)
            for target, prefix, sender in legacy_targets:
                self._dispatch(target, sender, hunt, prefix + relay_key)
            if official is not None:
                key = f"qq-official:sonar:{official.group_id}:hunt:{relay_key}"
                self._dispatch("official", official, hunt, key, hashed=False)
        finally:
            self.repository.close_connections()
