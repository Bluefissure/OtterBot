"""Bird's wire protocol, independent of storage and delivery frameworks."""

import json
import math
import re
from dataclasses import dataclass
from typing import Optional

HUNT_TOPIC = "h/+/+/+"
_ID = re.compile(r"[0-9]+\Z")


@dataclass(frozen=True)
class HuntEvent:
    datacenter_id: int
    world_id: int
    monster_key: int
    instance_id: int
    x: float
    y: float

    @property
    def map_x(self) -> float:
        return self.x / 100.0

    @property
    def map_y(self) -> float:
        return self.y / 100.0

    @property
    def relay_key(self) -> str:
        return f"{self.world_id}_{self.monster_key}_{self.instance_id}"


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


def parse_message(topic: str, payload: bytes) -> Optional[HuntEvent]:
    parts = topic.split("/")
    if parts[0] != "h":
        return None
    if len(parts) != 4:
        raise ValueError("Expected h/datacenter_id/world_id/monster_id")
    datacenter_id, world_id, monster_key = (
        _integer(value, name, 1)
        for value, name in zip(parts[1:], ("datacenter", "world", "monster"))
    )
    try:
        data = json.loads(payload)
    except (ValueError, UnicodeError) as exc:
        raise ValueError("Invalid hunt JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("Expected hunt object")
    coordinates = data.get("c")
    if coordinates is None:
        return None  # HP-only updates do not locate a hunt.
    if not isinstance(coordinates, dict) or not {"x", "y"} <= coordinates.keys():
        raise ValueError("Expected c.x and c.y")
    return HuntEvent(
        datacenter_id=datacenter_id,
        world_id=world_id,
        monster_key=monster_key,
        instance_id=_integer(data.get("i", 0), "instance"),
        x=_coordinate(coordinates["x"]),
        y=_coordinate(coordinates["y"]),
    )
