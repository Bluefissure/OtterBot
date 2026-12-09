"""Non-secret defaults; credentials live in ignored files or the environment."""

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = APP_ROOT / "utils" / "secret" / "bird_config.json"
DEFAULT_CATALOG_URL = "https://nest.garlandtools.cn/catalog"


def _routes(value):
    if not isinstance(value, dict):
        raise ValueError("Channel routes must be objects of ID -> channel ID lists")
    result = {}
    for key, channels in value.items():
        if not isinstance(channels, list) or any(
            not isinstance(channel, str) or not channel.isdecimal() for channel in channels
        ):
            raise ValueError("Channel routes must contain lists of numeric strings")
        result[str(key)] = tuple(dict.fromkeys(channels))
    return result


@dataclass(frozen=True)
class Settings:
    mqtt: dict = field(repr=False)
    redis_host: str
    redis_port: int
    redis_db: int
    guild_config: Path
    area_channels: dict
    world_channels: dict
    catalog_url: str
    map_cache_dir: Path


def load_settings(path=DEFAULT_CONFIG):
    path = Path(path).expanduser().resolve()
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    mqtt = data.get("mqtt", {})
    username = os.environ.get("BIRD_MQTT_USERNAME", mqtt.get("username"))
    password = os.environ.get("BIRD_MQTT_PASSWORD", mqtt.get("password"))
    if not username or not password:
        raise ValueError("Set BIRD_MQTT_USERNAME/PASSWORD or mqtt credentials in --config")
    guild = data.get("guild", {})
    guild_config = Path(os.environ.get("BIRD_GUILD_CONFIG", guild.get(
        "config", str(APP_ROOT / "utils" / "secret" / "qqbot_public_conf.yaml")
    ))).expanduser()
    if not guild_config.is_absolute():
        guild_config = path.parent / guild_config
    redis = data.get("redis", {})
    maps = data.get("maps", {})
    cache_dir = Path(maps.get("cache_dir", "bird-map-cache")).expanduser()
    if not cache_dir.is_absolute():
        cache_dir = path.parent / cache_dir
    return Settings(
        mqtt={
            "host": mqtt.get("host", "tree.garlandtools.cn"),
            "port": int(mqtt.get("port", 443)),
            "websocket_path": mqtt.get("websocket_path", "/mqtt"),
            "username": username,
            "password": password,
        },
        redis_host=redis.get("host", "redis" if os.environ.get("IS_DOCKER") == "Docker" else "localhost"),
        redis_port=int(redis.get("port", 6379)),
        redis_db=int(redis.get("db", 0)),
        guild_config=guild_config.resolve(),
        area_channels=_routes(guild.get("area_channels", {})),
        world_channels=_routes(guild.get("world_channels", {})),
        catalog_url=maps.get("catalog_url", DEFAULT_CATALOG_URL),
        map_cache_dir=cache_dir.resolve(),
    )
