import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from utils.bird.config import load_settings


class ConfigTests(unittest.TestCase):
    def test_environment_credentials_and_config_relative_guild_path(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            path.write_text(json.dumps({
                "mqtt": {"username": "file-user", "password": "file-password"},
                "guild": {"config": "guild.yaml", "area_channels": {"1": ["100", "100", "200"]}},
            }))
            with patch.dict(os.environ, {"BIRD_MQTT_USERNAME": "env-user", "BIRD_MQTT_PASSWORD": "env-password"}, clear=True):
                settings = load_settings(path)
            self.assertEqual(settings.mqtt["username"], "env-user")
            self.assertEqual(settings.mqtt["password"], "env-password")
            self.assertEqual(settings.guild_config, Path(directory) / "guild.yaml")
            self.assertEqual(settings.area_channels, {"1": ("100", "200")})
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
