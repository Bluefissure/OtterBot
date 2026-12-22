"""Weather changes at 00:00, 08:00 and 16:00 Eorzea time."""

import json
from functools import cache
from pathlib import Path
from time import time

_HOUR = 175
_PERIOD = 8 * _HOUR
_DAY = 24 * _HOUR


def _rows(name):
    with (Path(__file__).resolve().parents[1] / 'db' / f'{name}.json').open(encoding='utf-8') as stream:
        return {row['pk']: row['fields'] for row in json.load(stream)}


@cache
def _catalog():
    names = {key: row['name'] for key, row in _rows('Weather').items()}
    rates = {}
    for key, row in _rows('WeatherRate').items():
        choices = [names[weather] for weather, weight in json.loads(row['rate']) if weather for _ in range(weight)]
        if len(choices) == 100:
            rates[key] = choices
    zones = {}
    for row in _rows('Territory').values():
        if row['weather_rate'] in rates:
            for name in (row['name'], *json.loads(row['nickname'])):
                zones.setdefault(name, (row['name'], rates[row['weather_rate']]))
    return zones, set(names.values())


def _weather(choices, timestamp):
    day, offset = divmod(timestamp, _DAY)
    base = day * 100 + (offset // _HOUR + 8) % 24
    # FF14 forecast target uses unsigned 32-bit shifts at the period boundary.
    step = ((base << 11) ^ base) & 0xFFFFFFFF
    return choices[((step >> 8) ^ step) % 100]


def _zone(territory, limit):
    if not 1 <= limit <= 12:
        raise ValueError('limit must be 1..12')
    zone = _catalog()[0].get(territory.strip())
    if not zone:
        raise ValueError('Unknown territory or missing weather rates')
    return zone


def weather_forecast(territory: str, limit: int = 3) -> list[dict]:
    """Current and next weather periods for a Chinese zone name. Unix seconds, end exclusive; limit 1–12."""
    name, choices = _zone(territory, limit)
    start = int(time()) // _PERIOD * _PERIOD
    return [dict(territory=name, weather=_weather(choices, t), start_timestamp=t, end_timestamp=t + _PERIOD)
            for t in range(start, start + limit * _PERIOD, _PERIOD)]


def fishing_windows(territory: str, weather: str, start_hour: int, end_hour: int,
                    previous_weather: str = '', limit: int = 3) -> list[dict]:
    """Match Chinese weather and ET hours in next 7 real days. Empty weather means any. Hours wrap,
    equal hours mean all day. Unix seconds, end exclusive; limit 1–12. Not a fish species lookup."""
    name, choices = _zone(territory, limit)
    if not 0 <= start_hour < 24 or not 0 <= end_hour <= 24:
        raise ValueError('Invalid Eorzea hour')
    if {weather, previous_weather} - _catalog()[1] - {''}:
        raise ValueError('Unknown weather')
    now = int(time())
    until = now + 7 * 86400
    duration = ((end_hour - start_hour) % 24 or 24) * _HOUR
    windows = []
    for t in range(now // _PERIOD * _PERIOD, until, _PERIOD):
        current = _weather(choices, t)
        previous = _weather(choices, t - _PERIOD)
        if (weather and current != weather) or (previous_weather and previous != previous_weather):
            continue
        day = t // _DAY * _DAY
        for base in (day - _DAY, day):
            opening = base + (0 if duration == _DAY else start_hour * _HOUR)
            start, end = max(now, t, opening), min(until, t + _PERIOD, opening + duration)
            if start < end:
                windows.append(dict(territory=name, weather=current, previous_weather=previous,
                                    start_timestamp=start, end_timestamp=end))
                if len(windows) == limit:
                    return windows
    return windows
