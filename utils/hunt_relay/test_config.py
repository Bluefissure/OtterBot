import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from utils.hunt_relay.__main__ import main
from utils.hunt_relay.config import load_settings


class ConfigTests(unittest.TestCase):
    def test_environment_credentials_and_config_relative_guild_path(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({
                "mqtt": {"username": "file-user", "password": "file-password"},
                "guild": {"config": "guild.yaml", "area_channels": {"1": ["100", "100", "200"]}},
                "maps": {"catalog_url": "https://catalog.example.invalid", "cache_dir": "maps"},
            }))
            with patch.dict(os.environ, {"BIRD_MQTT_USERNAME": "env-user", "BIRD_MQTT_PASSWORD": "env-password"}, clear=True):
                settings = load_settings(path)
            self.assertEqual(settings.mqtt["username"], "env-user")
            self.assertEqual(settings.mqtt["password"], "env-password")
            self.assertEqual(settings.guild_config, Path(directory) / "guild.yaml")
            self.assertEqual(settings.area_channels, {"1": ("100", "200")})
            self.assertEqual(settings.catalog_url, "https://catalog.example.invalid")
            self.assertEqual(settings.map_cache_dir, Path(directory) / "maps")
            self.assertNotIn("env-password", repr(settings))

    def test_missing_credentials_fail_instead_of_using_embedded_secrets(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "BIRD_MQTT_USERNAME/PASSWORD"):
                load_settings(Path(directory) / "missing.json")

    def test_invalid_channel_route_is_rejected_before_starting(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({"mqtt": {"username": "user", "password": "password"},
                                        "guild": {"area_channels": {"1": "100"}}}))
            with self.assertRaisesRegex(ValueError, "Channel routes"):
                load_settings(path)

    def test_sonar_uses_separate_hunt_and_fate_routes_without_mqtt_credentials(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {}, clear=True):
            path = Path(directory) / "sonar.json"
            path.write_text(json.dumps({
                "sonar_url": "wss://example.invalid/feed",
                "guild": {
                    "area_channels": {"1": ["100"]},
                    "fate_world_channels": {"1042": ["200"]},
                },
            }))
            settings = load_settings(path, source="sonar")
            self.assertEqual(settings.sonar_url, "wss://example.invalid/feed")
            self.assertIsNone(settings.mqtt)
            self.assertEqual(settings.area_channels, {"1": ("100",)})
            self.assertEqual(settings.fate_world_channels, {"1042": ("200",)})

    def test_modes_and_official_scope_must_be_explicit(self):
        for args in (
            ["--source", "sonar", "--target", "both"],
            ["--source", "sonar", "--target", "official", "--send"],
            ["--source", "bird", "--target", "official", "--group", "test", "--world", "1044", "--dry-run"],
        ):
            with self.subTest(args=args), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as stopped:
                main(args)
            self.assertEqual(stopped.exception.code, 2)
