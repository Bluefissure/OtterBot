"""Bird's wire protocol, independent of storage and delivery frameworks."""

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
    datacenter_id: int
    world_id: int
    monster_key: int
    instance_id: int
    x: Optional[float]
    y: Optional[float]
    territory_id: int = 0
    kind: str = "hunt"

    @property
    def map_x(self) -> Optional[float]:
        return self.x / 100.0 if self.x is not None else None

    @property
    def map_y(self) -> Optional[float]:
        return self.y / 100.0 if self.y is not None else None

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
    if parts[0] not in ("h", "f"):
        return None
    is_fate = parts[0] == "f"
    if len(parts) != 4:
        raise ValueError("Expected h|f/datacenter_id/world_id/target_id")
    datacenter_id = _integer(parts[1], "datacenter", 1)
    world_id = _integer(parts[2], "world", 0 if is_fate else 1)
    monster_key = _integer(parts[3], "target", 1)
    if is_fate and (world_id == 0 or monster_key not in SPECIAL_FATES):
        return None
    try:
        data = json.loads(payload)
    except (ValueError, UnicodeError) as exc:
        raise ValueError("Invalid hunt JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("Expected hunt object")
    if _integer(data.get("hp", 0 if is_fate else 100), "HP") == 0:
        return None  # Hunt kills and completed FATEs are not new sightings.
    coordinates = data.get("c")
    if coordinates is None and not is_fate:
        return None  # HP-only updates do not locate a hunt.
    if coordinates is not None and (
        not isinstance(coordinates, dict) or not {"x", "y"} <= coordinates.keys()
    ):
        raise ValueError("Expected c.x and c.y")
    return HuntEvent(
        datacenter_id=datacenter_id,
        world_id=world_id,
        monster_key=monster_key,
        instance_id=_integer(data.get("i", 0), "instance"),
        x=_coordinate(coordinates["x"]) if coordinates is not None else None,
        y=_coordinate(coordinates["y"]) if coordinates is not None else None,
        territory_id=_integer(data.get("m", 0), "territory"),
        kind="fate" if is_fate else "hunt",
    )
