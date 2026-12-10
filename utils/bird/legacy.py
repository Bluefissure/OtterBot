"""Adapters for the current Django/Channels and QQ Guild deployment."""

import asyncio
import base64
import json
import logging
import threading
import time
from concurrent.futures import Future, TimeoutError
from dataclasses import dataclass
from itertools import chain
from typing import Optional

import yaml

from .protocol import HuntEvent
from .special_fates import SPECIAL_FATES

LOGGER = logging.getLogger(__name__)
DC_LABELS = {"1": "鸟", "6": "猪", "7": "猫", "8": "狗"}
INSTANCE_LABELS = {0: "", 1: "①", 2: "②", 3: "③"}


@dataclass(frozen=True)
class HuntDetails:
    event: HuntEvent
    server_pk: int
    monster_pk: Optional[int]
    server_name: str
    monster_name: str
    territory_name: str
    rank: str
    area_id: str


def format_message(hunt, *, guild=False, territory_name=None):
    dc = DC_LABELS.get(str(hunt.area_id), str(hunt.area_id))
    kind = "FATE" if hunt.event.kind == "fate" else "S"
    tag = f"雀-{dc}-{hunt.server_name}-{kind}" if guild else f"雀-{kind}-{dc}-{hunt.server_name}"
    instance = INSTANCE_LABELS.get(hunt.event.instance_id, str(hunt.event.instance_id))
    coordinates = ""
    if hunt.event.map_x is not None and hunt.event.map_y is not None:
        coordinates = f" ({hunt.event.map_x:.1f}, {hunt.event.map_y:.1f})"
    territory = territory_name or hunt.territory_name
    subject = f"{hunt.monster_name} {territory}" if territory else hunt.monster_name
    return f"[{tag}] {subject}{coordinates} {instance}\n"


def _render_map(renderer, hunt):
    try:
        return renderer.render(hunt.event)
    except (OSError, ValueError, OverflowError):
        LOGGER.warning("Bird map unavailable: territory=%s", hunt.event.territory_id,
                       exc_info=True)
        return None, None


class DjangoRepository:
    def close_connections(self):
        from django.db import close_old_connections
        close_old_connections()

    def resolve(self, event):
        from ffxivbot.models import Monster, Server
        world = Server.objects.filter(worldId=event.world_id).first()
        if world is None:
            LOGGER.warning("World %s not found; skipping", event.world_id)
            return None
        if event.kind == "fate":
            rank, name = SPECIAL_FATES[event.monster_key]
            return HuntDetails(event, world.pk, None, str(world), name, "", rank, str(world.areaId))
        monster = Monster.objects.select_related("territory").filter(key=event.monster_key).first()
        if monster is None:
            LOGGER.info("Monster %s not found; skipping", event.monster_key)
            return None
        return HuntDetails(event, world.pk, monster.pk, str(world), str(monster),
                           str(monster.territory), monster.rank, str(world.areaId))

    def record(self, hunt):
        from ffxivbot.models import HuntLog
        log = HuntLog.objects.create(server_id=hunt.server_pk, monster_id=hunt.monster_pk,
                                     instance_id=hunt.event.instance_id, log_type="bird",
                                     time=int(time.time()))
        LOGGER.info("Recorded Bird hunt: id=%s key=%s", log.pk, hunt.event.relay_key)


class GroupSender:
    def __init__(self, renderer):
        from channels.layers import get_channel_layer
        self.channel_layer = get_channel_layer()
        self.renderer = renderer

    def _recipients(self, hunt):
        from ffxivbot.models import QQBot, Server
        world = Server.objects.get(pk=hunt.server_pk)
        for group in world.sonar_sub_by_groups.all():
            try:
                if hunt.rank not in json.loads(group.sonar_sub_ranks):
                    continue
                bots = json.loads(group.bots)
                if not bots:
                    continue
                bot = QQBot.objects.get(user_id=bots[0])
                if bot.sonar_sub_groups.filter(group_id=group.group_id).exists():
                    yield bot.api_channel_name, group.group_id
            except QQBot.DoesNotExist:
                continue
            except Exception:
                LOGGER.exception("Cannot resolve group recipient: group=%s", group.group_id)

    def send(self, hunt):
        from asgiref.sync import async_to_sync
        recipients = iter(self._recipients(hunt))
        first = next(recipients, None)
        if first is None:
            return 0
        image, territory_name = _render_map(self.renderer, hunt)
        message = format_message(hunt, territory_name=territory_name)
        if image:
            encoded = base64.b64encode(image).decode("ascii")
            message += f"[CQ:image,file=base64://{encoded}]"
        count = 0
        for channel, group_id in chain((first,), recipients):
            try:
                data = {"action": "send_group_msg",
                        "params": {"group_id": group_id, "message": message}}
                async_to_sync(self.channel_layer.send)(
                    channel, {"type": "send.event", "text": json.dumps(data)})
                count += 1
            except Exception:
                LOGGER.exception("Group enqueue failed: group=%s", group_id)
        return count


class GuildSender:
    def __init__(self, config_path, area_channels, world_channels, renderer):
        with open(config_path) as stream:
            credentials = yaml.safe_load(stream)
        if not isinstance(credentials, dict) or not all(
            credentials.get(key) for key in ("appid", "secret")
        ):
            raise ValueError("Guild configuration requires appid and secret")
        self._credentials = credentials
        self.area_channels = area_channels
        self.world_channels = world_channels
        self.renderer = renderer
        self._ready = Future()
        self._thread = None
        self._loop = None
        self._task = None
        self._client = None

    def channels_for(self, hunt):
        return tuple(dict.fromkeys(chain(
            self.area_channels.get(str(hunt.area_id), ()),
            self.world_channels.get(str(hunt.event.world_id), ()),
        )))

    def start(self, timeout=30):
        self._thread = threading.Thread(target=self._run, name="bird-guild", daemon=True)
        self._thread.start()
        try:
            self._ready.result(timeout=timeout)
        except Exception:
            self.close()
            raise

    def _run(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            import botpy
            sender = self

            class Client(botpy.Client):
                async def on_ready(self):
                    LOGGER.info("QQ Guild bot ready")
                    if not sender._ready.done():
                        sender._ready.set_result(None)

            self._client = Client(intents=botpy.Intents(public_guild_messages=True), bot_log=False)

            async def run():
                async with self._client:
                    await self._client.start(appid=self._credentials["appid"],
                                             secret=self._credentials["secret"])

            self._task = loop.create_task(run())
            loop.run_until_complete(self._task)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            if not self._ready.done():
                self._ready.set_exception(exc)
            LOGGER.exception("QQ Guild client stopped unexpectedly")
        finally:
            if not self._ready.done():
                self._ready.set_exception(RuntimeError("QQ Guild client stopped before ready"))
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            if self._client is not None:
                loop.run_until_complete(self._client.close())
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()

    def send(self, hunt):
        channels = self.channels_for(hunt)
        if not channels:
            return 0
        if self._thread is None or not self._thread.is_alive() or not self._ready.done():
            raise RuntimeError("QQ Guild client is not ready")
        image, territory_name = _render_map(self.renderer, hunt)
        future = asyncio.run_coroutine_threadsafe(
            self._send_channels(channels, format_message(
                hunt, guild=True, territory_name=territory_name).strip(), image),
            self._loop,
        )
        try:
            return future.result(timeout=60)
        except TimeoutError:
            future.cancel()
            raise

    async def _send_channels(self, channels, message, image):
        count = 0
        attachment = {"file_image": image} if image else {}
        for channel_id in channels:
            try:
                await self._client.api.post_message(channel_id=channel_id, content=message,
                                                    **attachment)
                count += 1
                LOGGER.info("QQ Guild message sent: channel=%s message=%s", channel_id, message)
            except Exception:
                LOGGER.exception("QQ Guild send failed: channel=%s", channel_id)
        return count

    def close(self):
        if self._thread is None:
            return
        if self._loop is not None and self._task is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._task.cancel)
        self._thread.join(timeout=10)
        if self._thread.is_alive():
            LOGGER.error("QQ Guild thread did not stop within 10 seconds")
