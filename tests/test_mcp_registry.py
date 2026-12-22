from contextlib import redirect_stderr, redirect_stdout
from dataclasses import FrozenInstanceError
from datetime import timedelta
from hashlib import sha256
from io import StringIO
import json
import os
import unittest
from uuid import UUID, uuid4

from sqlalchemy import event, func, insert, select, update
from sqlalchemy.exc import IntegrityError

from backend import catalog, identity, mcp_admin
from backend.config import Settings
from backend.database import Base, make_engine
from backend.mcp_registry import (
    MCPAPIKey, MCPClient, MCPPermission, MCPUsageLog, Principal, audit, authenticate,
)


@unittest.skipUnless(os.getenv("OTTERBOT_TEST_POSTGRES") == "1", "Requires isolated PostgreSQL")
class MCPRegistryTests(unittest.TestCase):
    def setUp(self):
        self.engine = make_engine(Settings())
        self.addCleanup(self.engine.dispose)
        schema = f"mcp_{uuid4().hex}"
        with self.engine.begin() as db:
            db.exec_driver_sql(f"CREATE SCHEMA {schema}")
        self.addCleanup(self.drop_schema, schema)

        @event.listens_for(self.engine, "begin")
        def select_schema(db):
            db.exec_driver_sql(f"SET LOCAL search_path TO {schema}")

        with self.engine.begin() as db:
            Base.metadata.create_all(db)
            self.owner = str(db.scalar(insert(identity.User).returning(identity.User.id)))
        self.client = self.cli("register", "--owner", self.owner, "--name", "Test client",
                               "--client-type", "agent", "--tier", "partner",
                               "--description", "Read history", "--external-app-id", "example")["id"]

    def drop_schema(self, schema):
        with self.engine.begin() as db:
            db.exec_driver_sql(f"DROP SCHEMA {schema} CASCADE")

    def cli(self, *args, fails=False):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = mcp_admin.main(list(args), engine=self.engine)
        if fails:
            self.assertNotEqual(code, 0)
            self.assertFalse(out.getvalue())
            self.assertTrue(err.getvalue())
            return
        self.assertEqual(code, 0, err.getvalue())
        self.assertFalse(err.getvalue())
        result = json.loads(out.getvalue())
        if args[0] in ("issue", "rotate"):
            self.assertEqual(out.getvalue().count(result["token"]), 1)
        return result

    def test_approval_permissions_and_disable(self):
        pending, = self.cli("list-clients")
        self.assertEqual(pending["owner_id"], self.owner)
        self.assertEqual(pending["external_app_id"], "example")
        self.assertEqual(pending["status"], "pending")
        self.assertIsNone(pending["approved_at"])
        self.cli("issue", self.client, fails=True)
        self.cli("approve", self.client)
        key = self.cli("issue", self.client)
        token = key["token"]
        empty = Principal(UUID(self.client), "partner", frozenset())
        self.assertEqual(authenticate(self.engine, token), empty)
        self.cli("grant", self.client, "hunt_history")
        principal = authenticate(self.engine, token)
        self.assertEqual(principal, Principal(UUID(self.client), "partner", frozenset({"hunt_history"})))
        with self.assertRaises(FrozenInstanceError):
            setattr(principal, "tier", "internal")
        active, = self.cli("list-clients")
        self.assertEqual(active["tools"], ["hunt_history"])
        self.assertIsNotNone(active["approved_at"])
        self.cli("revoke", self.client, "hunt_history")
        self.assertEqual(authenticate(self.engine, token), empty)
        self.cli("disable", self.client)
        self.assertIsNone(authenticate(self.engine, token))
        self.cli("approve", self.client, fails=True)
        self.cli("issue", self.client, fails=True)
        self.cli("rotate", key["id"], fails=True)
        listed, = self.cli("list-keys", self.client)
        self.assertEqual(listed["expires_at"], key["expires_at"])
        disabled, = self.cli("list-clients")
        self.assertEqual(disabled["approved_at"], active["approved_at"])

    def test_bearer_storage_redaction_and_last_used(self):
        self.cli("approve", self.client)
        key = self.cli("issue", self.client)
        token = key["token"]
        self.assertTrue(token.startswith(key["prefix"]))
        self.assertLess(len(key["prefix"]), len(token))
        with self.engine.connect() as db:
            stored = db.execute(select(MCPAPIKey)).mappings().one()
            self.assertEqual(stored["token_hash"], sha256(token.encode()).digest())
            self.assertFalse(token in str(stored))
        for invalid in ("", token + "\n", "Bearer " + token, "非密钥", token[:-1] + ("A" if token[-1] != "A" else "B")):
            self.assertIsNone(authenticate(self.engine, invalid))
        listed, = self.cli("list-keys", self.client)
        self.assertIsNone(listed["last_used_at"])
        self.assertEqual(set(listed), {"id", "prefix", "created_at", "expires_at", "revoked_at", "last_used_at"})
        self.assertFalse(token in str(listed))
        self.assertIsNotNone(authenticate(self.engine, token))
        used, = self.cli("list-keys", self.client)
        self.assertIsNotNone(used["last_used_at"])

    def test_rotation_overlap_expiry_and_independent_revocation(self):
        self.cli("approve", self.client)
        old = self.cli("issue", self.client, "--ttl-days", "1")
        other = self.cli("issue", self.client)
        self.cli("rotate", old["id"], "--overlap-seconds", "-1", fails=True)
        self.cli("issue", self.client, "--ttl-days", "0", fails=True)
        new = self.cli("rotate", old["id"], "--overlap-seconds", "600")
        keys = {row["id"]: row for row in self.cli("list-keys", self.client)}
        self.assertEqual(set(keys), {old["id"], other["id"], new["id"]})
        self.assertLess(keys[old["id"]]["expires_at"], old["expires_at"])
        for key in (old, other, new):
            self.assertIsNotNone(authenticate(self.engine, key["token"]))
        self.cli("rotate", old["id"], "--overlap-seconds", "3600")
        listed = {row["id"]: row for row in self.cli("list-keys", self.client)}
        self.assertEqual(listed[old["id"]]["expires_at"], keys[old["id"]]["expires_at"])
        with self.engine.begin() as db:
            db.execute(update(MCPAPIKey).where(MCPAPIKey.id == UUID(old["id"])).values(
                expires_at=func.now() - timedelta(seconds=1),
            ))
        self.assertIsNone(authenticate(self.engine, old["token"]))
        self.cli("rotate", old["id"], fails=True)
        self.cli("revoke-key", other["id"])
        self.assertIsNone(authenticate(self.engine, other["token"]))
        self.cli("rotate", other["id"], fails=True)
        self.assertIsNotNone(authenticate(self.engine, new["token"]))
        replacement = self.cli("rotate", new["id"], "--overlap-seconds", "0")
        self.assertIsNone(authenticate(self.engine, new["token"]))
        self.assertIsNotNone(authenticate(self.engine, replacement["token"]))

    def test_permanent_keys_rotate_privately_and_still_obey_revocation(self):
        self.cli("approve", self.client)
        old = self.cli("issue", self.client, "--no-expiry")
        self.assertIsNone(old["expires_at"])
        self.assertIsNotNone(authenticate(self.engine, old["token"]))
        with self.engine.begin() as db:
            db.execute(update(MCPAPIKey).where(MCPAPIKey.id == UUID(old["id"])).values(note="仅所有者"))
        new = self.cli("rotate", old["id"], "--no-expiry")
        self.assertIsNone(new["expires_at"])
        self.assertNotIn("note", new)
        listed = {row["id"]: row for row in self.cli("list-keys", self.client)}
        self.assertNotIn("note", listed[new["id"]])
        with self.engine.connect() as db:
            remaining = db.scalar(select(MCPAPIKey.expires_at - func.now()).where(MCPAPIKey.id == UUID(old["id"])))
            self.assertTrue(remaining is not None and timedelta(0) < remaining <= timedelta(hours=1))
            self.assertEqual(db.scalar(select(MCPAPIKey.note).where(MCPAPIKey.id == UUID(new["id"]))), "仅所有者")
        self.assertIsNotNone(authenticate(self.engine, old["token"]))
        self.cli("rotate", old["id"], "--no-expiry", "--overlap-seconds", "7200")
        listed_again = {row["id"]: row for row in self.cli("list-keys", self.client)}
        self.assertEqual(listed_again[old["id"]]["expires_at"], listed[old["id"]]["expires_at"])
        self.cli("revoke-key", new["id"])
        self.assertIsNone(authenticate(self.engine, new["token"]))
        self.cli("rotate", new["id"], "--no-expiry", fails=True)
        permanent = self.cli("issue", self.client, "--no-expiry")
        finite = self.cli("rotate", permanent["id"], "--overlap-seconds", "0")
        self.assertIsNotNone(finite["expires_at"])
        self.assertIsNone(authenticate(self.engine, permanent["token"]))
        last = self.cli("issue", self.client, "--no-expiry")
        self.cli("disable", self.client)
        self.assertIsNone(authenticate(self.engine, last["token"]))
        self.cli("rotate", last["id"], "--no-expiry", fails=True)
        keys = {row["id"]: row for row in self.cli("list-keys", self.client)}
        self.assertIsNone(keys[last["id"]]["expires_at"])

    def test_database_rejects_invalid_registration_and_scopes(self):
        self.cli("register", "--owner", str(uuid4()), "--name", "Unknown", "--client-type", "official", fails=True)
        with self.engine.begin() as db:
            client = insert(MCPClient).values(owner_id=UUID(self.owner), name="MCP", client_type="official")
            for invalid in (client.values(name="  "), client.values(client_type="other"),
                            client.values(status="approved"), client.values(tier="root"),
                            insert(MCPPermission).values(client_id=UUID(self.client), tool="unknown")):
                with self.assertRaises(IntegrityError), db.begin_nested():
                    db.execute(invalid)

    def test_audit_only_records_usage_metadata(self):
        client_id = UUID(self.client)
        outcomes = [("hunt_history", status, 15) for status in ("ok", "error", "limited")]
        outcomes.append(("unknown", "forbidden", 0))
        for tool, status, elapsed in outcomes:
            audit(self.engine, client_id, tool, status, elapsed)
        with self.assertRaises(ValueError):
            audit(self.engine, client_id, "hunt_history", "Bearer sensitive", 0)
        with self.assertRaises(ValueError):
            audit(self.engine, client_id, "hunt_history(args)", "ok", 0)
        with self.engine.connect() as db:
            rows = db.execute(select(MCPUsageLog).order_by(MCPUsageLog.id)).mappings().all()
            self.assertEqual([(row["tool"], row["status"], row["elapsed_ms"]) for row in rows], outcomes)
            for row in rows:
                self.assertEqual(row["client_id"], client_id)
                self.assertEqual(set(row), {"id", "client_id", "tool", "status", "elapsed_ms", "created_at"})
