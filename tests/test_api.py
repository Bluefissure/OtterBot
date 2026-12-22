import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import URL
from sqlalchemy.exc import OperationalError

from backend.config import Settings
from backend.main import app


class SettingsTests(unittest.TestCase):
    def test_password_required(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValidationError) as error:
                Settings()
            self.assertEqual(error.exception.errors()[0]["loc"], ("postgres_password",))

    def test_default_url_and_redaction(self):
        password = "test@pass:/word"
        with patch.dict(os.environ, POSTGRES_PASSWORD=password, clear=True):
            settings = Settings()
        url = settings.database_url
        self.assertEqual(url.drivername, "postgresql+psycopg")
        self.assertEqual((url.host, url.port), ("localhost", 5432))
        self.assertEqual((url.username, url.database), ("otterbot", "otterbot"))
        self.assertEqual(url.password, password)
        self.assertNotIn(password, repr(settings))
        self.assertNotIn("test@pass", str(url))

    def test_environment_overrides(self):
        env = {
            "POSTGRES_HOST": "db",
            "POSTGRES_PORT": "5433",
            "POSTGRES_USER": "reader",
            "POSTGRES_PASSWORD": "secret",
            "POSTGRES_DB": "example",
        }
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(
                Settings().database_url,
                URL.create("postgresql+psycopg", "reader", "secret", "db", 5433, "example"),
            )


class HealthTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, POSTGRES_PASSWORD="test", clear=True))
        self.engine = self.enterContext(patch("backend.main.make_engine")).return_value

    def test_liveness_requires_no_connection(self):
        with TestClient(app) as client:
            response = client.get("/health/live")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"status": "ok"})
            self.engine.connect.assert_not_called()
            self.engine.dispose.assert_not_called()
        self.engine.dispose.assert_called_once_with()

    def test_readiness_queries_database(self):
        with TestClient(app) as client:
            response = client.get("/health/ready")
            self.assertEqual(response.status_code, 200)
            connection = self.engine.connect.return_value.__enter__.return_value
            connection.exec_driver_sql.assert_called_with("SELECT 1")

    def test_unavailable_database_does_not_break_liveness(self):
        self.engine.connect.side_effect = OperationalError(None, None, OSError("private detail"))
        with TestClient(app) as client:
            response = client.get("/health/ready")
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("private detail", response.text)
            self.assertEqual(client.get("/health/live").status_code, 200)
