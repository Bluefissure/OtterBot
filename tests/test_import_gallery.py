import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import psycopg

from backend.config import Settings
from backend.import_gallery import _parse, restore


class InputTests(unittest.TestCase):
    def test_legacy_hosts_are_preserved_and_matched_exactly(self):
        for host in ('cdn.sa.net', 'vip1.loli.io', 'vip1.loli.net', 'vip2.loli.io', 'vip2.loli.net'):
            with self.subTest(host=host):
                url = f'https://{host}/demo.png'
                self.assertEqual(_parse(json.dumps({'url': url, 'key': '分类'}).encode()), (url, '分类'))

        for url in ('http://cdn.sa.net/demo.png', 'https://cdn.sa.net.example.org/demo.png',
                    'https://cdnXsa.net/demo.png', 'https://sub.vip1.loli.io/demo.png',
                    'https://vip3.loli.net/demo.png', 'https://vip12.loli.io/demo.png',
                    'https://vip2.loli.net:443/demo.png', 'https://vip1.loli.net@localhost/demo.png',
                    'https://vip2.loli.io/demo.png?x=1', 'https://cdn.sa.net/demo.png#part'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                _parse(json.dumps({'url': url, 'key': '分类'}).encode())

    def test_only_sanitized_links_and_fields(self):
        row = {'url': 'https://i.loli.io/demo.png', 'key': '分类'}
        self.assertEqual(_parse(json.dumps(row).encode()), ('https://i.loli.net/demo.png', '分类'))
        for extra in ({'owner_id': None}, {'review_status': 'approved'}, {'img_hash': 'x'}, {'key': ''}, {'name': 'x'},
                      {'url': 'https://gallery.invalid/a?secret=x'}, {'url': 'file:///a'},
                      {'url': 'https://i.loli.net@localhost/a'}, {'url': 'https://gallery.invalid/../a'}):
            with self.assertRaises(ValueError):
                _parse(json.dumps(row | extra).encode())


@unittest.skipUnless(os.getenv('OTTERBOT_TEST_POSTGRES') == '1', 'isolated PostgreSQL required')
class ImportTests(unittest.TestCase):
    def setUp(self):
        cfg = Settings()
        self.database = cfg.postgres_db
        self.db = self.enterContext(psycopg.connect(
            host=cfg.postgres_host, port=cfg.postgres_port, dbname=self.database, user=cfg.postgres_user,
            password=cfg.postgres_password.get_secret_value(), autocommit=True, connect_timeout=5,
        ))
        self.db.execute('''CREATE TEMP TABLE gallery_images (id serial PRIMARY KEY, url varchar(1024) UNIQUE,
                           category varchar(32) NOT NULL, owner_id uuid, review_status varchar(8) NOT NULL DEFAULT 'pending')''')
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.source = folder / 'sample.jsonl'
        self.receipt = folder / 'receipt.json'
        rows = [{'url': f'https://gallery.invalid/{x}.png', 'key': x}
                for x in ('a', 'b', 'b', 'c')]
        self.source.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        self.db.execute("""INSERT INTO gallery_images(url,category,owner_id,review_status)
                           VALUES ('https://gallery.invalid/a.png','原分类',gen_random_uuid(),'rejected')""")

    def test_replay_and_rollback_only_new_rows(self):
        args = self.db, self.source, self.database
        self.assertEqual(restore(*args), {'rows': 4, 'duplicates': 1, 'missing': 2, 'existing': 1})
        self.assertEqual(restore(*args, apply=self.receipt)['inserted'], 2)
        second = self.receipt.with_suffix('.second')
        self.assertEqual(restore(*args, apply=second)['inserted'], 0)
        self.assertEqual(restore(*args, rollback=second), {'rolled_back': 0})
        imported = self.db.execute('SELECT category, review_status FROM gallery_images WHERE owner_id IS NULL ORDER BY category')
        self.assertEqual(imported.fetchall(), [('b', 'pending'), ('c', 'pending')])
        self.assertEqual(restore(*args, rollback=self.receipt), {'rolled_back': 2})
        original = self.db.execute('SELECT category, owner_id IS NOT NULL, review_status FROM gallery_images')
        self.assertEqual(original.fetchall(), [('原分类', True, 'rejected')])

    def test_stale_batch_rolls_back_nothing(self):
        args = self.db, self.source, self.database
        restore(*args, apply=self.receipt)
        self.db.execute("UPDATE gallery_images SET category='changed' WHERE category='b'")
        with self.assertRaises(ValueError):
            restore(*args, rollback=self.receipt)
        self.assertEqual(self.db.execute('SELECT count(*) FROM gallery_images').fetchall(), [(3,)])

    def test_rollback_preserves_reviewed_batch(self):
        args = self.db, self.source, self.database
        restore(*args, apply=self.receipt)
        self.db.execute("UPDATE gallery_images SET review_status='approved' WHERE category='b'")
        with self.assertRaises(ValueError):
            restore(*args, rollback=self.receipt)
        imported = self.db.execute('SELECT category, review_status FROM gallery_images WHERE owner_id IS NULL ORDER BY category')
        self.assertEqual(imported.fetchall(), [('b', 'approved'), ('c', 'pending')])

    def test_preflight_and_failed_writes_do_not_change_gallery(self):
        args = self.db, self.source, self.database
        with self.assertRaises(ValueError):
            restore(self.db, self.source, 'other_database', apply=self.receipt)
        with self.assertRaises(FileExistsError):
            restore(*args, apply=self.source)
        with self.source.open('a') as stream:
            stream.write('{"url":"https://gallery.invalid/a.png","key":"different"}\n')
        with self.assertRaises(ValueError):
            restore(*args, apply=self.receipt)
        self.assertEqual(self.db.execute('SELECT count(*) FROM gallery_images').fetchall(), [(1,)])
