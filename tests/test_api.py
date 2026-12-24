import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import URL
from sqlalchemy.exc import OperationalError

from backend.config import Settings
from backend.main import app
from backend.web_account import require_origin, require_user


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

    def test_readiness_tracks_upgrade_without_restart(self):
        with TestClient(app) as client:
            connection = self.engine.connect.return_value.__enter__.return_value
            connection.exec_driver_sql.return_value.scalar_one.side_effect = ["old", app.state.schema_head]
            self.assertEqual(client.get("/health/ready").status_code, 503)
            self.assertEqual(client.get("/health/live").status_code, 200)
            self.assertEqual(client.get("/health/ready").status_code, 200)

    def test_outbound_urls_not_logged(self):
        transport = httpx.MockTransport(lambda request: httpx.Response(200))
        with TestClient(app), httpx.Client(transport=transport) as client:
            with self.assertNoLogs(level="INFO"):
                client.get("https://example.invalid/groups/private-group?key=private-key")

    def test_timings_aggregate_by_route_without_identifiers_or_query(self):
        with self.assertLogs("backend.web_metrics", level="INFO") as logs, TestClient(app) as client:
            ids = [str(uuid4()), str(uuid4())]
            for client_id in ids:
                response = client.post(f"/api/developer/{client_id}/keys?secret=private-value")
                self.assertEqual(response.status_code, 403)
            self.assertEqual(client.get("/api/not-a-route/private-value").status_code, 404)
        summary = "\n".join(logs.output)
        self.assertIn("status=403 count=2", summary)
        self.assertIn("route=unmatched status=404", summary)
        for value in (*ids, "private-value"):
            self.assertNotIn(value, summary)

    def test_validation_omits_sensitive_values(self):
        overrides = {require_origin: lambda: None, require_user: uuid4}
        with patch.dict(app.dependency_overrides, overrides), TestClient(app) as client:
            for path, body, field in (
                ("/account/email/reset", {"password": "SECRET", "code": "SECRET"}, "password"),
                (f"/developer/{uuid4()}/keys/{uuid4()}/note", {"note": "SECRET" * 30, "SECRET": 1}, "note"),
            ):
                response = client.post("/api" + path, json=body)
                self.assertEqual(response.status_code, 422)
                self.assertNotIn("SECRET", response.text)
                errors = response.json()["detail"]
                self.assertIn(["body", field], [e["loc"] for e in errors])
                for error in errors:
                    self.assertEqual(set(error), {"type", "loc", "msg"})

    def test_unavailable_database_does_not_break_liveness(self):
        self.engine.connect.side_effect = OperationalError(None, None, OSError("private detail"))
        with TestClient(app) as client:
            response = client.get("/health/ready")
            self.assertEqual(response.status_code, 503)
            self.assertNotIn("private detail", response.text)
            self.assertEqual(client.get("/health/live").status_code, 200)
