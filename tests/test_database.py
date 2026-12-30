import io
import os
import unittest
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from uuid import uuid4

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from psycopg.errors import LockNotAvailable
from sqlalchemy import Column, Integer, MetaData, Table, create_engine, delete, inspect, insert, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.schema import CreateSchema

from backend.config import Settings
from backend.database import Base, make_engine, session_scope
from backend.gallery import (
    GalleryBanLog, GalleryImage, GalleryPendingFile, GalleryReviewLog, GalleryUploadAttempt, GalleryUploadBan,
)
from backend.identity import User


ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


def exercise_gallery_upgrade(test, db):
    Base.metadata.tables[User.__tablename__].create(db)
    migration = import_module('backend.migrations.versions.0024_gallery_review')
    private = import_module('backend.migrations.versions.0025_gallery_private')
    with Operations.context(MigrationContext.configure(db)):
        import_module('backend.migrations.versions.0008_web_sessions_gallery').upgrade()
        db.exec_driver_sql("INSERT INTO gallery_images (category, url) VALUES ('old', 'https://example.org/old')")
        migration.upgrade()
        db.exec_driver_sql("INSERT INTO gallery_images (category, url) VALUES ('new', 'https://example.org/new')")
        rows = db.execute(select(GalleryImage.category, GalleryImage.review_status, GalleryImage.review_version)
                          .order_by(GalleryImage.id))
        test.assertEqual(rows.all(), [('old', 'legacy', 0), ('new', 'pending', 0)])
        for model in (GalleryReviewLog, GalleryUploadBan, GalleryBanLog):
            test.assertEqual(db.execute(select(model)).all(), [])
        reviewer = uuid4()
        db.exec_driver_sql("INSERT INTO gallery_images (category, url, review_status, review_version, rejection_reason) "
                           "VALUES ('reviewed', 'https://example.org/reviewed', 'rejected', 1, '重复投稿')")
        db.execute(insert(GalleryReviewLog).values(image_id=3, reviewer_id=reviewer, previous_status='pending',
                                                  new_status='rejected', reason='重复投稿'))
        private.upgrade()
        rows = db.execute(select(GalleryImage.url, GalleryImage.review_status, GalleryImage.review_version,
                                 GalleryImage.rejection_reason, GalleryImage.width, GalleryImage.height,
                                 GalleryImage.frame_count, GalleryImage.duration_ms).order_by(GalleryImage.id))
        test.assertEqual(rows.all(), [
            ('https://example.org/old', 'legacy', 0, None, None, None, 1, 0),
            ('https://example.org/new', 'pending', 0, None, None, None, 1, 0),
            ('https://example.org/reviewed', 'rejected', 1, '重复投稿', None, None, 1, 0),
        ])
        test.assertEqual(db.execute(select(GalleryReviewLog.image_id, GalleryReviewLog.reviewer_id,
                                           GalleryReviewLog.new_status)).one(), (3, reviewer, 'rejected'))
        for model in (GalleryPendingFile, GalleryUploadAttempt):
            test.assertEqual(db.execute(select(model)).all(), [])
        db.execute(insert(GalleryImage).values(category='private', review_status='publishing'))
        db.execute(insert(GalleryPendingFile).values(image_id=4, content=b'webp', size_bytes=4, sha256='0' * 64,
                                                    expires_at=datetime.now(UTC) + timedelta(days=7)))
        with test.assertRaises(RuntimeError):
            private.downgrade()
        test.assertEqual(db.scalar(select(GalleryPendingFile.content)), b'webp')
        db.execute(delete(GalleryImage).where(GalleryImage.id == 4))
        test.assertIsNone(db.scalar(select(GalleryPendingFile.image_id)))
        private.downgrade()
        migration.downgrade()
        test.assertEqual(db.scalars(select(GalleryImage.category).order_by(GalleryImage.id)).all(),
                         ['old', 'new', 'reviewed'])


class OfflineMigrationTests(unittest.TestCase):
    def test_gallery_grandfathers_only_existing_images(self):
        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        with engine.begin() as db:
            db.exec_driver_sql('PRAGMA foreign_keys=ON')
            exercise_gallery_upgrade(self, db)

    def test_upgrade_emits_versioned_postgresql_sql(self):
        output = io.StringIO()
        config = Config(str(ALEMBIC_INI), output_buffer=output)
        command.upgrade(config, "head", sql=True)
        sql = output.getvalue()
        self.assertIn("CREATE TABLE alembic_version", sql)
        self.assertIn("INSERT INTO alembic_version", sql)
        self.assertIn("CREATE TABLE gallery_pending_files", sql)
        self.assertIn("content BYTEA", sql)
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

    def test_gallery_grandfathers_only_existing_images(self):
        schema = 'gallery_upgrade_' + uuid4().hex
        with self.engine.connect() as db:
            # Roll back the entire schema when this connection closes.
            db.execute(CreateSchema(schema))
            db.exec_driver_sql(f'SET LOCAL search_path TO {schema}')
            exercise_gallery_upgrade(self, db)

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
