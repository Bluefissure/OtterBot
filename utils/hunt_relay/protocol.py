"""Shared hunt event and Bird's MQTT wire decoder."""

import json
import math
import re
from dataclasses import dataclass
from typing import Optional

HUNT_TOPIC = "h/+/+/+"
_ID = re.compile(r"[0-9]+\Z")


@dataclass(frozen=True)
class HuntEvent:
    world_id: int
    target_id: int
    instance_id: int
    map_x: float
    map_y: float
    source: str = "bird"
    kind: str = "hunt"
    datacenter_id: Optional[int] = None
    zone_id: Optional[int] = None
    full_health: bool = False

    @property
    def relay_key(self) -> str:
        return f"{self.world_id}_{self.target_id}_{self.instance_id}"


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
    if parts[0] != "h":
        return None
    if len(parts) != 4:
        raise ValueError("Expected h/datacenter_id/world_id/monster_id")
    datacenter_id, world_id, target_id = (
        _integer(value, name, 1)
        for value, name in zip(parts[1:], ("datacenter", "world", "monster"))
    )
    data = _hunt_object(payload)
    coordinates = data.get("c")
    if coordinates is None:
        return None  # HP-only updates do not locate a hunt.
    if not isinstance(coordinates, dict) or not {"x", "y"} <= coordinates.keys():
        raise ValueError("Expected c.x and c.y")
    return HuntEvent(
        world_id=world_id,
        target_id=target_id,
        instance_id=_integer(data.get("i", 0), "instance"),
        map_x=_coordinate(coordinates["x"]) / 100.0,
        map_y=_coordinate(coordinates["y"]) / 100.0,
        datacenter_id=datacenter_id,
    )
