"""Shared hunt event and Bird's MQTT wire decoder."""

import json
import math
import re
from dataclasses import dataclass
from typing import Optional

from .special_fates import SPECIAL_FATES

HUNT_TOPIC = "h/+/+/+"
_ID = re.compile(r"[0-9]+\Z")


@dataclass(frozen=True)
class HuntEvent:
    world_id: int
    target_id: int
    instance_id: int
    map_x: Optional[float]
    map_y: Optional[float]
    source: str = "bird"
    kind: str = "hunt"
    datacenter_id: Optional[int] = None
    zone_id: Optional[int] = None
    full_health: bool = False

    @property
    def relay_key(self) -> str:
        return f"{self.world_id}_{self.target_id}_{self.instance_id}"


@dataclass(frozen=True)
class FateEvent(HuntEvent):
    kind: str = "fate"
    progress: Optional[int] = None


def _progress(value) -> int:
    percent = _integer(value, "progress")
    if percent > 100:
        raise ValueError("Invalid progress")
    return percent


def _integer(value, name: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not _ID.fullmatch(str(value)):
        raise ValueError(f"Invalid {name}")
    result = int(value)
    if result < minimum:
        raise ValueError(f"Invalid {name}")
    return result


def _coordinate(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("Invalid coordinate")
    try:
        result = float(value)
    except (ValueError, OverflowError) as exc:
        raise ValueError("Invalid coordinate") from exc
    if not math.isfinite(result):
        raise ValueError("Invalid coordinate")
    return result


def _hunt_object(raw) -> dict:
    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid hunt JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("Expected hunt object")
    return data


def parse_message(topic: str, payload: bytes) -> Optional[HuntEvent]:
    parts = topic.split("/")
    if parts[0] not in ("h", "f"):
        return None
    is_fate = parts[0] == "f"
    if len(parts) != 4:
        raise ValueError("Expected h|f/datacenter_id/world_id/target_id")
    datacenter_id = _integer(parts[1], "datacenter", 1)
    world_id = _integer(parts[2], "world", 0 if is_fate else 1)
    target_id = _integer(parts[3], "target", 1)
    if is_fate and (world_id == 0 or target_id not in SPECIAL_FATES):
        return None
    data = _hunt_object(payload)
    if is_fate and "hp" not in data:
        return None
    if not is_fate and _integer(data.get("hp", 100), "HP") == 0:
        return None
    coordinates = data.get("c")
    if coordinates is None and not is_fate:
        return None  # HP-only updates do not locate a hunt.
    if coordinates is not None and (
        not isinstance(coordinates, dict) or not {"x", "y"} <= coordinates.keys()
    ):
        raise ValueError("Expected c.x and c.y")
    instance = _integer(data.get("i", 0), "instance")
    x = _coordinate(coordinates["x"]) / 100.0 if coordinates is not None else None
    y = _coordinate(coordinates["y"]) / 100.0 if coordinates is not None else None
    zone = _integer(data.get("m", 0), "territory") or None
    if is_fate:
        return FateEvent(world_id, target_id, instance, x, y, datacenter_id=datacenter_id,
                         zone_id=zone, progress=100 - _progress(data["hp"]))
    return HuntEvent(world_id, target_id, instance, x, y, datacenter_id=datacenter_id, zone_id=zone)
