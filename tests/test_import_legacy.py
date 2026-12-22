"""Real database exercise: temporary source tables and an isolated target schema."""

import os
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import psycopg
from alembic import command
from alembic.config import Config

from backend.config import Settings
from backend.database import make_engine
from backend.import_legacy import LegacySettings, reconcile


@unittest.skipUnless(
    os.getenv("OTTERBOT_TEST_MYSQL") == os.getenv("OTTERBOT_TEST_POSTGRES") == "1",
    "Requires isolated MySQL 5.7 and PostgreSQL 18",
)
class LegacyImportTests(unittest.TestCase):
    def setUp(self):
        self.source = self.enterContext(LegacySettings().connect())
        self.source.autocommit(True)
        self.mysql = self.enterContext(self.source.cursor())
        for table, fields in {
            "ffxivbot_server": "id int, name text, csv_name text, areaId int, groupId int, alter_names text, worldId int",
            "ffxivbot_territory": "id int, name text, nickname text, weather_rate_id int, mapid int",
            "ffxivbot_monster": "id int, name text, cn_name text, territory_id int, `rank` text, spawn_cooldown int, first_spawn_cooldown int, pop_cooldown int, first_pop_cooldown int, info text, `key` int",
            "ffxivbot_huntlog": "id int, server_id int, monster_id int, instance_id int, log_type text, `time` bigint",
        }.items():
            self.mysql.execute(f"CREATE TEMPORARY TABLE {table} ({fields}) ENGINE=InnoDB CHARSET=utf8mb4")
        for statement in (
            "INSERT INTO ffxivbot_server VALUES (7,'测试服',NULL,1,25,'[]',1044)",
            "INSERT INTO ffxivbot_territory VALUES (2,'区域','[]',NULL,5)",
            "INSERT INTO ffxivbot_monster VALUES (6,'Test','怪物',2,'S',1,2,3,4,'',600)",
            "INSERT INTO ffxivbot_huntlog VALUES (10,7,6,1,'bird',100),(11,7,6,2,'kill',101),(12,7,6,1,'Bird',102),(13,NULL,6,2,'maintain',103)",
        ):
            self.mysql.execute(statement)

        engine = make_engine(Settings())
        self.addCleanup(engine.dispose)
        schema = 'mirror_' + uuid4().hex
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA {schema}')
        self.addCleanup(self.drop_schema, engine, schema)
        config = Config(str(Path(__file__).resolve().parents[1] / 'alembic.ini'))
        with patch.dict(os.environ, PGOPTIONS=f'-c search_path={schema}'):
            command.upgrade(config, 'head')
        self.pg = self.enterContext(psycopg.connect(
            **engine.url.translate_connect_args(database='dbname', username='user'), autocommit=True,
            options=f'-c search_path={schema}',
        ))

    @staticmethod
    def drop_schema(engine, schema):
        with engine.begin() as connection:
            connection.exec_driver_sql(f'DROP SCHEMA {schema} CASCADE')

    def test_snapshot_incremental_and_prune(self):
        preview = reconcile(self.source, self.pg)
        self.assertEqual(preview['hunt_history'].missing, 2)
        self.assertEqual(self.pg.execute('SELECT * FROM worlds').fetchall(), [])
        self.assertEqual(reconcile(self.source, self.pg, apply=True), preview)
        self.assertEqual(self.pg.execute('SELECT id, monster_id, instance_id FROM hunt_history ORDER BY id').fetchall(), [(10, 6, 1), (13, None, None)])
        self.assertEqual(self.pg.execute('SELECT id FROM users').fetchall(), [])
        self.assertEqual(self.pg.execute('SELECT id FROM official_groups').fetchall(), [])
        self.assertEqual(self.pg.execute(
            'SELECT w.world_id, m.monster_key, t.map_id FROM hunt_history h '
            'JOIN worlds w ON h.world_id=w.id JOIN monsters m ON h.monster_id=m.id '
            'JOIN territories t ON m.territory_id=t.id'
        ).fetchall(), [(1044, 600, 5)])
        self.assertTrue(all(d.matches for d in reconcile(self.source, self.pg, apply=True).values()))

        self.mysql.execute("UPDATE ffxivbot_server SET name='新服' WHERE id=7")
        self.mysql.execute("INSERT INTO ffxivbot_huntlog VALUES (5,7,6,1,'manual',98)")
        delta = reconcile(self.source, self.pg, apply=True)
        self.assertEqual(delta['worlds'].changed, 1)
        self.assertEqual(delta['hunt_history'].missing, 1)
        self.assertEqual(self.pg.execute('SELECT name FROM worlds').fetchall(), [('新服',)])
        self.mysql.execute("UPDATE ffxivbot_huntlog SET log_type='kill' WHERE id=10")
        with self.assertRaisesRegex(ValueError, 'prune'):
            reconcile(self.source, self.pg, apply=True)
        self.assertEqual(reconcile(self.source, self.pg, apply=True, prune=True)['hunt_history'].extra, 1)
        self.assertEqual(self.pg.execute('SELECT id FROM hunt_history ORDER BY id').fetchall(), [(5,), (13,)])

    def test_reparent_and_swap_monster_names(self):
        self.mysql.execute("INSERT INTO ffxivbot_monster VALUES (8,'Other','怪物二',2,'A',1,2,3,4,'',601)")
        reconcile(self.source, self.pg, apply=True)
        self.mysql.execute("INSERT INTO ffxivbot_territory VALUES (9,'新区域','[]',NULL,6)")
        self.mysql.execute("UPDATE ffxivbot_monster SET territory_id=9, name=IF(id=6,'Other','Test')")
        self.mysql.execute('DELETE FROM ffxivbot_territory WHERE id=2')
        reconcile(self.source, self.pg, apply=True, prune=True)
        self.assertEqual(self.pg.execute(
            'SELECT name, territory_id FROM monsters ORDER BY id'
        ).fetchall(), [('Other', 9), ('Test', 9)])

    def test_native_accounts_and_subscriptions_are_outside_sync(self):
        reconcile(self.source, self.pg, apply=True)
        self.pg.execute("""WITH account AS (INSERT INTO users DEFAULT VALUES RETURNING id)
            INSERT INTO qq_identities (kind, issuer, subject, user_id)
            SELECT 'connect', 'web', 'example', id FROM account""")
        self.pg.execute("""WITH g AS (INSERT INTO official_groups (app_id, group_openid)
            VALUES ('app', repeat('A', 32)) RETURNING id)
            INSERT INTO hunt_subscriptions (official_group_id, world_id, rank, enabled)
            SELECT id, 7, 'S', true FROM g""")
        self.mysql.execute('DELETE FROM ffxivbot_huntlog')
        reconcile(self.source, self.pg, apply=True, prune=True)
        self.mysql.execute('DELETE FROM ffxivbot_server')
        with self.assertRaises(psycopg.errors.RestrictViolation):
            reconcile(self.source, self.pg, apply=True, prune=True)
        self.assertEqual(self.pg.execute('SELECT subject FROM qq_identities').fetchall(), [('example',)])
        self.assertEqual(self.pg.execute('SELECT world_id, enabled FROM hunt_subscriptions').fetchall(), [(7, True)])

    def test_prune_preserves_native_relay_history(self):
        reconcile(self.source, self.pg, apply=True)
        self.pg.execute("INSERT INTO hunt_history (id, world_id, monster_id, source, time) "
                        "VALUES (-1, 7, 6, 'sonar', 105)")
        self.mysql.execute("DELETE FROM ffxivbot_huntlog")
        diff = reconcile(self.source, self.pg, apply=True, prune=True)['hunt_history']
        self.assertEqual(diff.extra, 2)
        self.assertEqual(self.pg.execute('SELECT id FROM hunt_history').fetchall(), [(-1,)])
        self.mysql.execute("INSERT INTO ffxivbot_huntlog VALUES (-1,7,6,1,'manual',98)")
        with self.assertRaises(psycopg.errors.CheckViolation):
            reconcile(self.source, self.pg, apply=True)

    def test_late_fk_error_rolls_back_every_table(self):
        self.mysql.execute('UPDATE ffxivbot_huntlog SET server_id=999 WHERE id=10')
        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            reconcile(self.source, self.pg, apply=True)
        self.assertEqual(self.pg.execute('SELECT id FROM worlds').fetchall(), [])
