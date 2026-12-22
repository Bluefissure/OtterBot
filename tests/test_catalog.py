import os
import unittest
from uuid import uuid4

from sqlalchemy import insert
from sqlalchemy.exc import IntegrityError

from backend.catalog import SOURCES, HuntHistory
from backend.config import Settings
from backend.database import make_engine


@unittest.skipUnless(os.getenv('OTTERBOT_TEST_POSTGRES') == '1', 'Requires isolated PostgreSQL')
class CatalogTests(unittest.TestCase):
    def test_target_rejects_private_sources_and_instance_maintenance(self):
        engine = make_engine(Settings())
        self.addCleanup(engine.dispose)
        with engine.connect() as db:
            schema = f'catalog_{uuid4().hex}'
            db.exec_driver_sql(f'CREATE SCHEMA {schema}')
            db.exec_driver_sql(f'SET LOCAL search_path TO {schema}')
            for table, _ in SOURCES:
                table.create(db)
            for source, instance in [('kill', None), ('Manual', None), ('maintain', 1)]:
                with self.subTest(source=source), self.assertRaises(IntegrityError), db.begin_nested():
                    db.execute(insert(HuntHistory).values(id=1, source=source, instance_id=instance, time=10))
