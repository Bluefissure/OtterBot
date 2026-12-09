"""Non-secret defaults; credentials live in ignored files or the environment."""

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

APP_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIGS = {
    source: APP_ROOT / "utils" / "secret" / f"{source}_config.json"
    for source in ("bird", "sonar")
}
DEFAULT_SONAR_URL = "wss://api.ffxivsonar.com/feed/relay"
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
    mqtt: Optional[dict] = field(repr=False)
    sonar_url: Optional[str]
    redis_host: str
    redis_port: int
    redis_db: int
    guild_config: Path
    area_channels: dict
    world_channels: dict
    fate_area_channels: dict
    fate_world_channels: dict
    catalog_url: str
    map_cache_dir: Path


def load_settings(path=None, *, source="bird"):
    path = Path(path or DEFAULT_CONFIGS[source]).expanduser().resolve()
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    mqtt_settings = None
    sonar_url = None
    if source == "bird":
        mqtt = data.get("mqtt", {})
        username = os.environ.get("BIRD_MQTT_USERNAME", mqtt.get("username"))
        password = os.environ.get("BIRD_MQTT_PASSWORD", mqtt.get("password"))
        if not username or not password:
            raise ValueError("Set BIRD_MQTT_USERNAME/PASSWORD or mqtt credentials in --config")
        mqtt_settings = {
            "host": mqtt.get("host", "tree.garlandtools.cn"),
            "port": int(mqtt.get("port", 443)),
            "websocket_path": mqtt.get("websocket_path", "/mqtt"),
            "username": username,
            "password": password,
        }
    else:
        sonar_url = os.environ.get("SONAR_API", data.get("sonar_url", DEFAULT_SONAR_URL))
        url = urlsplit(sonar_url)
        if url.scheme != "wss" or not url.hostname or url.username is not None:
            raise ValueError("Sonar relay requires a wss:// URL without embedded credentials")
    guild = data.get("guild", {})
    guild_config = Path(os.environ.get(f"{source.upper()}_GUILD_CONFIG", guild.get(
        "config", str(APP_ROOT / "utils" / "secret" / "qqbot_public_conf.yaml")
    ))).expanduser()
    if not guild_config.is_absolute():
        guild_config = path.parent / guild_config
    redis = data.get("redis", {})
    maps = data.get("maps", {}) if source == "bird" else {}
    cache_dir = Path(maps.get("cache_dir", "bird-map-cache")).expanduser()
    if not cache_dir.is_absolute():
        cache_dir = path.parent / cache_dir
    return Settings(
        mqtt=mqtt_settings,
        sonar_url=sonar_url,
        redis_host=redis.get("host", "redis" if os.environ.get("IS_DOCKER") == "Docker" else "localhost"),
        redis_port=int(redis.get("port", 6379)),
        redis_db=int(redis.get("db", 0)),
        guild_config=guild_config.resolve(),
        area_channels=_routes(guild.get("area_channels", {})),
        world_channels=_routes(guild.get("world_channels", {})),
        fate_area_channels=_routes(guild.get("fate_area_channels", {})),
        fate_world_channels=_routes(guild.get("fate_world_channels", {})),
        catalog_url=maps.get("catalog_url", DEFAULT_CATALOG_URL),
        map_cache_dir=cache_dir.resolve(),
    )
