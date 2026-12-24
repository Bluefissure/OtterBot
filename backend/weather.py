"""Weather changes at 00:00, 08:00 and 16:00 Eorzea time."""

from time import time

from sqlalchemy import Engine, func, literal, select

from backend.game_version import GameVersion
from backend.game_weather import GameWeather, GameWeatherAlias, GameWeatherRateEntry, GameWeatherZone

_HOUR = 175
_PERIOD = 8 * _HOUR
_DAY = 24 * _HOUR


class UnknownTerritory(ValueError):
    """The supplied territory has no matching forecast zone."""


class UnknownWeather(ValueError):
    """One of the weather filters is not in the catalog."""


class WeatherUnavailable(RuntimeError):
    """No published catalog or no usable distribution for the requested zone."""


def _zone(engine: Engine, territory: str, limit: int, *filters: str) -> tuple[str, list[tuple[str, int]]]:
    if not 1 <= limit <= 12:
        raise ValueError('limit must be 1..12')

    # Prefer a current sheet row over a bootstrap-only namesake, then try aliases.
    name = territory.strip()
    zone = GameWeatherZone
    entry = GameWeatherRateEntry
    canonical = (select(zone.id).where(zone.name == name).order_by(zone.id < 0, zone.id)
                 .limit(1).correlate(None).scalar_subquery())
    alias = select(GameWeatherAlias.zone_id).where(GameWeatherAlias.name == name).scalar_subquery()
    requested = set(filters) - {''}
    known = (select(func.count(GameWeather.name.distinct())).where(GameWeather.name.in_(requested))
             .correlate(None).scalar_subquery() == len(requested)) if requested else literal(True)

    # One statement: publication, alias, overrides, slots and global filter validation
    # all see the same snapshot, even under PostgreSQL READ COMMITTED.
    statement = (
        select(zone.name, GameWeather.name.label('weather'), entry.weight, known.label('known'),
               select(zone.id).correlate(None).exists().label('has_zones'))
        .select_from(GameVersion)
        .outerjoin(zone, zone.id == func.coalesce(canonical, alias))
        .outerjoin(entry, entry.rate_id == func.coalesce(zone.override_rate_id, zone.rate_id))
        .outerjoin(GameWeather, GameWeather.id == entry.weather_id)
        .where(GameVersion.id == 1).order_by(entry.position)
    )
    with engine.connect() as db:
        rows = db.execute(statement).all()
    if not rows or not rows[0].has_zones:
        raise WeatherUnavailable('Weather catalog unavailable')
    if rows[0].name is None:
        raise UnknownTerritory('Unknown territory or missing weather rates')
    if any(not row.weather for row in rows) or sum(row.weight for row in rows) != 100:
        raise WeatherUnavailable('Missing or incomplete weather rates')
    if not rows[0].known:
        raise UnknownWeather('Unknown weather')
    return rows[0].name, [(row.weather, row.weight) for row in rows]


def _weather(choices, timestamp):
    day, offset = divmod(timestamp, _DAY)
    base = day * 100 + (offset // _HOUR + 8) % 24
    # FF14 forecast target uses unsigned 32-bit shifts at the period boundary.
    step = ((base << 11) ^ base) & 0xFFFFFFFF
    target = ((step >> 8) ^ step) % 100
    for weather, weight in choices:
        if target < weight:
            return weather
        target -= weight
    raise AssertionError('Incomplete distribution')


def weather_forecast(engine: Engine, territory: str, limit: int = 3) -> list[dict]:
    name, choices = _zone(engine, territory, limit)
    start = int(time()) // _PERIOD * _PERIOD
    return [dict(territory=name, weather=_weather(choices, t), start_timestamp=t, end_timestamp=t + _PERIOD)
            for t in range(start, start + limit * _PERIOD, _PERIOD)]


def fishing_windows(engine: Engine, territory: str, weather: str, start_hour: int, end_hour: int,
                    previous_weather: str = '', limit: int = 3) -> list[dict]:
    if not 0 <= start_hour < 24 or not 0 <= end_hour <= 24:
        raise ValueError('Invalid Eorzea hour')
    name, choices = _zone(engine, territory, limit, weather, previous_weather)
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
