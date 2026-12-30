import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert
from sqlalchemy.pool import StaticPool

from backend import web_fate
from backend.catalog import World
from backend.database import Base
from backend.email_auth import digest
from backend.fate_catalog import CATALOG
from backend.fate_store import FateOccurrence
from backend.identity import User
from backend.web_account import SESSION
from backend.web_session import WebSession

NOW = 1_800_000_000


class WebFateTests(unittest.TestCase):
    def setUp(self):
        engine = self.engine = create_engine('sqlite://', poolclass=StaticPool,
                                             connect_args={'check_same_thread': False})
        self.addCleanup(engine.dispose)
        for model in (User, WebSession, World, FateOccurrence):
            Base.metadata.tables[model.__tablename__].create(engine)
        uid = uuid4()
        with engine.begin() as db:
            db.execute(insert(User).values(id=uid))
            db.execute(insert(WebSession).values(token_hash=digest('valid'), user_id=uid,
                                                 expires_at=datetime.now(UTC) + timedelta(hours=1)))
            db.execute(insert(World).values(group_id=1, area_id=1, alter_names='[]'), [
                dict(id=7, name='甲', world_id=1060), dict(id=1060, name='乙', world_id=1044),
            ])
        app = FastAPI()
        app.state.engine = engine
        app.include_router(web_fate.router, prefix='/api')
        self.client = self.enterContext(TestClient(app, base_url='https://qa.invalid'))
        self.client.cookies.set(SESSION, 'valid')
        self.enterContext(patch('backend.web_fate.time', return_value=NOW))
        self.enterContext(patch('backend.fate_query.time', return_value=NOW))

    def record(self, fate_id, age, *, world=1060, line=1, status='active', **details):
        with self.engine.begin() as db:
            db.execute(insert(FateOccurrence).values(
                world_id=world, instance=line, fate_id=fate_id, first_seen=NOW - age, last_seen=NOW - age,
                source='bird', zone='', status=status, **details,
            ))

    def clock(self, **params):
        response = self.client.post('/api/fate', json=params)
        self.assertEqual(response.status_code, 200, response.text[:120])
        self.assertEqual(response.headers['cache-control'], 'private, no-store')
        return response.json()

    def test_login_and_filters(self):
        self.assertEqual(self.clock()['total'], 12)
        self.assertEqual(self.clock()['world_ids'], [1060])
        self.assertEqual(self.clock(target_ids=[])['rows'], [])
        self.assertEqual(self.clock(world_ids=[1060, 1044], version='7.0')['total'], 4)
        for bad in ({'world_ids': []}, {'world_ids': [1060, 1060]}, {'target_ids': [506]},
                    {'version': 'latest'}, {'query': 'x' * 257}, {'limit': 501}, {'offset': -1}):
            self.assertEqual(self.client.post('/api/fate', json=bad).status_code, 422)
        self.assertEqual(self.client.post('/api/fate', json={'world_ids': [7]}).status_code, 404)
        self.client.cookies.clear()
        for response in (self.client.get('/api/fate/catalog'), self.client.post('/api/fate', json={}),
                         self.client.get('/api/fate/events?world_id=1060'), self.client.post('/api/fate/alerts', json={})):
            self.assertEqual(response.status_code, 401)

    def test_last_confirmed_completion_is_line_specific(self):
        self.record(505, 200, status='completed', ended_at=NOW - 200)
        self.record(506, 1000, status='completed', ended_at=NOW - 1000)
        self.record(506, 60, status='failed', ended_at=NOW - 60)
        self.record(506, 10, line=2, progress=99, ends_at=NOW + 5)
        self.record(506, 4, world=1044, status='completed', ended_at=NOW - 4)
        data = self.clock(target_ids=[505])
        self.assertEqual(data['next_expiry'], NOW + 5)
        active, failed = data['rows']
        self.assertEqual((active['instance'], active['progress'], active['window_start']), (2, 99, None))
        self.assertEqual((failed['last_completed'], failed['status']), (NOW - 1000, 'failed'))
        self.assertEqual(failed['window_start'], NOW - 1000 + CATALOG[506]['window_min'])
        self.assertEqual(failed['window_end'], NOW - 1000 + CATALOG[506]['window_max'])
        self.assertEqual(self.clock(view='active', query='贝希摩斯')['rows'], [active])

    def test_expiry_and_sort_are_global_before_paging(self):
        self.record(505, 4, status='completed', ended_at=NOW - 4)
        self.record(506, 4, ends_at=NOW + 50)
        self.record(506, 3, line=2, ends_at=NOW + 5)
        self.record(506, 2, line=3)
        data = self.clock(view='active', sort='desc', limit=1)
        self.assertEqual(data['total'], 3)
        self.assertEqual(data['next_expiry'], NOW + 5)
        self.assertEqual(data['rows'][0]['instance'], 1)
        self.assertEqual(self.clock(view='active', limit=1)['rows'][0]['instance'], 2)
        self.assertEqual(self.clock(view='active', offset=2)['rows'][0]['instance'], 3)
        self.assertEqual(self.clock(query=CATALOG[505]['name'], world_ids=[1044])['rows'][0]['fate_id'], 505)

    def test_late_preliminary_does_not_hide_active_final(self):
        self.record(506, 30, progress=99)
        self.record(505, 2, progress=5)
        row, = self.clock(view='active')['rows']
        self.assertEqual((row['fate_id'], row['progress']), (506, 99))

    def test_history_and_silence_are_not_success(self):
        self.record(196, 950)
        self.record(197, 2, ends_at=NOW)
        self.record(197, 1, line=2, progress=84)
        rows = self.clock(view='history', query='奥丁', sort='asc', limit=1, offset=1)
        self.assertEqual(rows['total'], 3)
        self.assertEqual(rows['rows'][0]['status'], 'unknown')
        self.assertIsNone(rows['rows'][0]['ended_at'])
        self.assertEqual(self.clock(view='history', query=CATALOG[196]['name'])['total'], 3)
        self.assertEqual(self.clock(view='history', query='%')['total'], 0)
        self.assertEqual(self.clock(view='active', query=CATALOG[197]['zone'])['total'], 1)
        self.assertEqual(self.clock(view='active')['next_expiry'], NOW + 899)

    def test_realtime_only_incomplete_final_and_not_stale(self):
        self.record(505, 5, alerted_at=NOW - 5)
        self.record(506, 5, alerted_at=NOW - 5, progress=99)
        self.record(506, 1, world=1044, alerted_at=NOW - 1)
        self.record(506, 60, line=2, alerted_at=NOW - 60)
        self.record(506, 3, line=3, status='completed', alerted_at=NOW - 3)
        self.record(1922, 3)
        args = dict(world_ids=[1060], since=NOW - 200)
        result = self.client.post('/api/fate/alerts', json=args).json()['rows']
        self.assertEqual([(r['world_id'], r['fate_id'], r['progress']) for r in result], [(1060, 506, 99)])
        for edit in ({'since': NOW - 5}, {'target_ids': [1922]}, {'version': '7.0'}, {'query': '雷马'}):
            self.assertEqual(self.client.post('/api/fate/alerts', json={**args, **edit}).json()['rows'], [])
