"""Render SilverDasher maps locally from the same catalog as the website."""

import json
import logging
import math
import re
import threading
import time
from contextlib import suppress
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

from PIL import Image, ImageDraw, ImageFont

from .config import APP_ROOT

LOGGER = logging.getLogger(__name__)
FONT_PATH = APP_ROOT / "ffxivbot" / "handlers" / "resources" / "font" / "msyh.ttc"
MAP_SIZE = 1024
FLAG_ASSET = "mapicons/ori/60561.png"  # The overlay's hunt flag.
CATALOG_TTL = 24 * 60 * 60
RETRY_DELAY = 5 * 60


def _name(names):
    for language in ("chs", "en", "ja", "tc"):
        text = names.get(language)
        if text:
            return " ".join(re.sub(r"<[^>]*>", "", text).split())
    return ""


def _pixel(x, y, size_factor):
    # The catalog and MQTT event are already in display coordinates.
    scale = (size_factor if size_factor and size_factor > 0 else 100) / 100
    return tuple(round((coordinate - 1) * scale / 41 * MAP_SIZE) for coordinate in (x, y))


def _image(data):
    with Image.open(BytesIO(data), formats=["PNG"]) as image:
        if max(image.size) > 2 * MAP_SIZE:
            raise ValueError("Oversized map asset")
        return image.convert("RGBA")


class HuntMapRenderer:
    def __init__(self, catalog_url, cache_dir):
        self.catalog_url = catalog_url.rstrip("/")
        self.cache_dir = Path(cache_dir)
        self._lock = threading.Lock()
        self._asset_locks = {}
        self._retry_at = {}
        self._catalogs = {}

    def _download(self, relative):
        with urlopen(f"{self.catalog_url}/{relative}", timeout=5) as response:
            return response.read()

    def _save(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = NamedTemporaryFile(dir=path.parent, delete=False)
        temporary = Path(stream.name)
        try:
            with stream:
                stream.write(data)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)

    def _cached(self, relative, decode, max_age=None):
        with self._lock:
            lock = self._asset_locks.setdefault(relative, threading.Lock())
        with lock:
            path = self.cache_dir / relative
            saved = None
            with suppress(OSError, ValueError):
                saved = decode(path.read_bytes())
                if max_age is None or time.time() - path.stat().st_mtime < max_age:
                    return saved
            if self._retry_at.get(relative, 0) > time.monotonic():
                return saved
            try:
                data = self._download(relative)
                fresh = decode(data)
            except (OSError, HTTPException, ValueError) as exc:
                LOGGER.warning("Bird map refresh failed error=%s", type(exc).__name__)
                self._retry_at[relative] = time.monotonic() + RETRY_DELAY
                return saved
            try:
                self._save(path, data)
            except OSError as exc:
                LOGGER.warning("Bird map cache failed error=%s", type(exc).__name__)
                self._retry_at[relative] = time.monotonic() + RETRY_DELAY
            return fresh

    def _catalog(self, name, key):
        with self._lock:
            entry = self._catalogs.get(name)
            if entry is not None and time.monotonic() < entry[0]:
                return entry[1]

        def decode(data):
            document = json.loads(data)
            try:
                return {row[key]: row for row in document["data"]}
            except (KeyError, TypeError) as exc:
                raise ValueError(f"Invalid catalog fixture {name}") from exc

        relative = f"{name}.json"
        rows = self._cached(relative, decode, CATALOG_TTL)
        with self._lock:
            retry_at = self._retry_at.get(relative, 0)
            expires = retry_at if retry_at > time.monotonic() else time.monotonic() + CATALOG_TTL
            self._catalogs[name] = expires, rows or {}
        return rows or {}

    def render(self, event):
        if not event.zone_id:
            return None, None
        territory = self._catalog("territory", "id").get(event.zone_id, {})
        territory_name = _name(territory.get("name") or {})
        zone = territory.get("map") or {}
        map_image = zone.get("image") or ""
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", map_image):
            return None, territory_name
        size_factor = zone.get("sizeFactor")
        coords = event.map_x, event.map_y
        if event.kind == "fate" and None in coords:
            fate = self._catalog("fate", "id").get(event.target_id, {})
            positions = {(row["x"], row["y"]) for row in fate.get("positions", [])
                         if row.get("territory") == event.zone_id
                         and row.get("mapImage") == map_image}
            if len(positions) == 1:
                coords = positions.pop()
        if None in coords:
            return None, territory_name
        x, y = _pixel(*coords, size_factor)
        if not (0 <= x < MAP_SIZE and 0 <= y < MAP_SIZE):
            return None, territory_name
        flag = self._cached(FLAG_ASSET, _image)
        if flag is None:
            return None, territory_name
        image = self._cached(f"maps/{MAP_SIZE}/{map_image}.png", _image)
        if image is None:
            return None, territory_name
        if image.size != (MAP_SIZE, MAP_SIZE):
            image = image.resize((MAP_SIZE, MAP_SIZE), Image.Resampling.LANCZOS)
        draw = ImageDraw.Draw(image)
        font = None

        group = self._catalog("mapmarker", "mapImage").get(map_image, {})
        for marker in group.get("markers", []):
            icon = marker.get("icon")
            if not isinstance(icon, int) or icon <= 0:
                continue
            coords = marker.get("x"), marker.get("y")
            if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in coords):
                continue
            mx, my = _pixel(*coords, size_factor)
            if not (0 <= mx < MAP_SIZE and 0 <= my < MAP_SIZE):
                continue
            sprite = self._cached(f"mapicons/ori/{icon}.png", _image)
            if sprite is None:
                continue
            sprite.thumbnail((26, 26), Image.Resampling.LANCZOS)
            image.alpha_composite(sprite, (mx - sprite.width // 2, my - sprite.height // 2))
            if marker.get("dataType") == 3:
                label = _name(marker.get("name") or {})
                if label and FONT_PATH.is_file():
                    if font is None:
                        font = ImageFont.truetype(str(FONT_PATH), size=20)
                    draw.text((mx, my + 15), label, font=font, anchor="mt", fill="white",
                              stroke_width=2, stroke_fill="#282019")

        # Center the flag on the position, as in MapWindow.vue.
        image.alpha_composite(flag, (x - flag.width // 2, y - flag.height // 2))
        output = BytesIO()
        image.convert("RGB").save(output, format="JPEG", quality=88)
        return output.getvalue(), territory_name
