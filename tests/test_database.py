import io
import os
import unittest
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from psycopg.errors import LockNotAvailable
from sqlalchemy import Column, Integer, MetaData, Table, inspect, select
from sqlalchemy.exc import OperationalError

from backend.config import Settings
from backend.database import Base, make_engine, session_scope


ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


class OfflineMigrationTests(unittest.TestCase):
    def test_upgrade_emits_versioned_postgresql_sql(self):
        output = io.StringIO()
        config = Config(str(ALEMBIC_INI), output_buffer=output)
        command.upgrade(config, "head", sql=True)
        sql = output.getvalue()
        self.assertIn("CREATE TABLE alembic_version", sql)
        self.assertIn("INSERT INTO alembic_version", sql)
        self.assertIn("COMMIT;", sql)


@unittest.skipUnless(
    os.environ.get("OTTERBOT_TEST_POSTGRES") == "1",
    "Set OTTERBOT_TEST_POSTGRES=1 with an isolated PostgreSQL database",
)
class PostgresTests(unittest.TestCase):
    def setUp(self):
        self.engine = make_engine(Settings())
        self.addCleanup(self.engine.dispose)

    def test_upgrade_reaches_head_with_mapped_tables(self):
        config = Config(str(ALEMBIC_INI))
        head = ScriptDirectory.from_config(config).get_current_head()
        command.upgrade(config, "head")
        with self.engine.connect() as connection:
            self.assertEqual(MigrationContext.configure(connection).get_current_revision(), head)
            self.assertEqual(set(inspect(connection).get_table_names()), {"alembic_version", *Base.metadata.tables})

    def test_web_lock_budget_does_not_poison_next_checkout(self):
        engine = make_engine(Settings(), web=True)
        self.addCleanup(engine.dispose)
        with self.engine.begin() as holder:
            holder.exec_driver_sql("SELECT pg_advisory_xact_lock(423, 719)")
            with self.assertRaises(OperationalError) as caught, engine.begin() as waiter:
                waiter.exec_driver_sql("SELECT pg_advisory_xact_lock(423, 719)")
            self.assertIsInstance(caught.exception.orig, LockNotAvailable)
        with engine.begin() as recovered:
            self.assertTrue(recovered.exec_driver_sql("SELECT pg_try_advisory_xact_lock(423, 719)").scalar_one())

    def test_session_commits_success_and_rolls_back_exception(self):
        records = Table(
            f"test_session_{uuid4().hex}", MetaData(), Column("id", Integer, primary_key=True)
        )
        records.create(self.engine)
        self.addCleanup(records.drop, self.engine)

        with session_scope(self.engine) as session:
            session.execute(records.insert().values(id=1))

        with self.assertRaisesRegex(RuntimeError, "abort transaction"):
            with session_scope(self.engine) as session:
                session.execute(records.insert().values(id=2))
                raise RuntimeError("abort transaction")

        with self.engine.connect() as connection:
            self.assertEqual(connection.scalars(select(records.c.id)).all(), [1])
