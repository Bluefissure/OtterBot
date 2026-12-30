"""Sonar WebSocket ingestion using the shared hunt event."""

import asyncio
import logging
import ssl
import threading
from typing import Optional, Union

import websockets
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus, InvalidURI

from .protocol import FateEvent, HuntEvent, _coordinate, _hunt_object, _integer, _progress
from .sonar_catalog import SONAR_HUNT_IDS, SONAR_WORLD_IDS
from .special_fates import FATE_NAMES

LOGGER = logging.getLogger(__name__)


def parse_sonar_message(raw: Union[str, bytes]) -> Optional[HuntEvent]:
    data = _hunt_object(raw)
    message_type = data.get("Type")
    if message_type not in ("Hunt", "Fate"):
        return None

    world_id = _integer(data.get("WorldId"), "world", 1)
    if world_id not in SONAR_WORLD_IDS:
        return None
    is_fate = message_type == "Fate"
    target_id = _integer(data.get("Id"), "target", 1)
    if target_id not in (FATE_NAMES if is_fate else SONAR_HUNT_IDS):
        return None

    coordinates = data.get("Coords")
    if not isinstance(coordinates, dict) or not {"X", "Y"} <= coordinates.keys():
        raise ValueError("Expected Coords.X and Coords.Y")
    instance = _integer(data.get("InstanceId"), "instance")
    x = _coordinate(coordinates["X"]) * 0.02 + 21.5
    y = _coordinate(coordinates["Y"]) * 0.02 + 21.5
    if is_fate:
        # Hunt HP is not a FATE progress measurement.
        progress = data.get("Progress")
        return FateEvent(world_id, target_id, instance, x, y, source="sonar",
                         zone_id=_integer(data.get("ZoneId"), "zone", 1),
                         progress=None if progress is None else _progress(progress))
    current_hp, max_hp = data.get("CurrentHp"), data.get("MaxHp")
    full_health = (type(current_hp) is int and type(max_hp) is int
                   and max_hp > 0 and current_hp == max_hp)
    return HuntEvent(world_id, target_id, instance, x, y, source="sonar", full_health=full_health)


class SonarListener:
    def __init__(self, url, handler):
        self.url = url
        self.handler = handler
        self._lock = threading.RLock()
        self._stopped = False
        self._running = None

    def stop(self):
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            if self._running is not None:
                loop, task = self._running
                loop.call_soon_threadsafe(task.cancel)

    def run(self, duration=None) -> int:
        return asyncio.run(self._run(duration))

    async def _run(self, duration):
        with self._lock:
            if self._stopped:
                return 0
            if self._running is not None:
                raise RuntimeError("Sonar listener is already running")
            self._running = asyncio.get_running_loop(), asyncio.current_task()
        try:
            return await asyncio.wait_for(self._listen(), timeout=duration)
        except asyncio.TimeoutError:
            return 0
        except asyncio.CancelledError:
            if not self._stopped:
                raise
            return 0
        finally:
            with self._lock:
                self._running = None

    async def _listen(self):
        delay = 1
        while not self._stopped:
            try:
                async with websockets.connect(self.url, open_timeout=10, close_timeout=1) as socket:
                    LOGGER.info("Sonar WebSocket connected")
                    delay = 1
                    async for raw in socket:
                        await self._handle(raw)
            except InvalidStatus as exc:
                status = exc.response.status_code
                if status != 429 and not 500 <= status < 600:
                    LOGGER.error("Sonar WebSocket connection rejected: HTTP %s", status)
                    return 1
                LOGGER.warning("Sonar WebSocket returned HTTP %s; reconnecting", status)
            except (InvalidURI, InvalidHandshake, ssl.SSLCertVerificationError) as exc:
                LOGGER.error("Sonar WebSocket connection rejected: %s", type(exc).__name__)
                return 1
            except (ConnectionClosed, OSError, asyncio.TimeoutError) as exc:
                LOGGER.warning("Sonar WebSocket interrupted; reconnecting: %s", type(exc).__name__)
            if self._stopped:
                break
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)
        return 0

    async def _handle(self, raw):
        try:
            event = parse_sonar_message(raw)
        except ValueError as exc:
            LOGGER.warning("Skipping malformed Sonar message: %s", exc)
            return
        if event is not None:
            try:
                await asyncio.to_thread(self.handler, event)
            except Exception:
                LOGGER.exception("Sonar hunt processing failed")
