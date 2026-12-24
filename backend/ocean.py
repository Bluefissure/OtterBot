"""FFXIV ocean fishing registration windows from the legacy /ofish rotation."""

from time import time
from typing import Annotated

from pydantic import Field


_INTERVAL = 2 * 3600
_REGISTRATION = 15 * 60
# The legacy table uses voyage numbers in China Standard Time (UTC+8).
_OFFSET = 88 + 8 * 3600 // _INTERVAL

# Each successive row of the 12-day pattern starts one code further along.
_CODES = ("BD", "TD", "ND", "RD", "BS", "TS", "NS", "RS", "BN", "TN", "NN", "RN")
_ROUTES = {
    "B": ("绯汐海航线", ("谢尔达莱群岛近海", "梅尔托尔海峡北", "绯汐海近海")),
    "T": ("罗斯利特湾航线", ("谢尔达莱群岛近海", "罗塔诺海海面", "罗斯利特湾近海")),
    "N": ("梅尔托尔海峡北航线", ("梅尔托尔海峡南", "加拉迪翁湾外海", "梅尔托尔海峡北")),
    "R": ("罗塔诺海航线", ("加拉迪翁湾外海", "梅尔托尔海峡南", "罗塔诺海海面")),
}
# The suffix denotes the time of day at the final stop.
_PHASES = {"D": "夕夜日", "S": "夜日夕", "N": "日夕夜"}
_DESCRIPTIONS = {
    "BN": "只有我最鳐摆(成就)",
    "TN": "气鲀四海(成就) ※石骨鱼",
    "NN": "八爪旅人(成就)",
    "RN": "冲分推荐 ※水母狂魔",
    "BD": "横路不通(成就) ※海洋蟾蜍",
    "TD": "气鲀四海(成就) 只有我最鳐摆(成就)",
    "ND": "※索蒂斯 ※依拉丝莫龙",
    "RD": "冲分推荐 捕鲨人(成就) ※珊瑚蝠鲼",
    "BS": "※哈弗古法 ※依拉丝莫龙",
    "TS": "※哈弗古法 ※盾齿龙",
    "NS": "龙马惊神(成就) ※珊瑚蝠鲼",
    "RS": "※索蒂斯 ※石骨鱼",
}


def ocean_fishing(limit: Annotated[int, Field(ge=1, le=12)] = 3) -> list[dict]:
    """Return 1–12 windows, including open registration, in Unix seconds [start, end)."""
    if type(limit) is not int or not 1 <= limit <= 12:
        raise ValueError("limit must be an integer from 1 to 12")

    first, elapsed = divmod(int(time()), _INTERVAL)
    if elapsed >= _REGISTRATION:
        first += 1

    windows = []
    for voyage in range(first, first + limit):
        row, column = divmod(voyage + _OFFSET, len(_CODES))
        code = _CODES[(row + column) % len(_CODES)]
        route, locations = _ROUTES[code[0]]
        start = voyage * _INTERVAL
        windows.append({
            "start_timestamp": start,
            "end_timestamp": start + _REGISTRATION,
            "route_code": code,
            "route": route,
            "stops": [
                {"location": location, "time_of_day": phase}
                for location, phase in zip(locations, _PHASES[code[1]], strict=True)
            ],
            "description": _DESCRIPTIONS[code],
        })
    return windows
