import asyncio
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, event, insert, select, update

from backend import web_groups
from backend.catalog import World
from backend.config import Settings
from backend.database import Base, make_engine
from backend.fate_groups import FateGroupSubscription
from backend.identity import HuntSubscription, OfficialGroup, QQIdentity, User
from backend.web_account import require_user

URL = '/api/account/groups'
WRITE = URL + '/1/subscriptions'
BODY = {'world_id': 2, 'rank': 'S', 'enabled': True}
BATCH = {'world_ids': [2, 3], 'rank': 'S', 'enabled': True}
GROUP = 'a' * 32
FATE = {'target_id': 505, 'previous_world_ids': [], 'world_ids': [22]}
FATE_BATCH = {'kind': 'fate', 'changes': [FATE]}


@unittest.skipUnless(os.getenv('OTTERBOT_TEST_POSTGRES') == '1', 'isolated PostgreSQL required')
class GroupTests(unittest.TestCase):
    def setUp(self):
        engine = self.engine = make_engine(Settings())
        self.addCleanup(engine.dispose)
        schema = 'groups_' + uuid4().hex
        with engine.begin() as db:
            db.exec_driver_sql(f'CREATE SCHEMA {schema}')

        @self.addCleanup
        def cleanup():
            with engine.begin() as db:
                db.exec_driver_sql(f'DROP SCHEMA {schema} CASCADE')

        @event.listens_for(engine, 'begin')
        def scope(db):
            db.exec_driver_sql(f'SET LOCAL search_path TO {schema}')

        Base.metadata.create_all(engine)
        self.user = uuid4()
        with engine.begin() as db:
            db.execute(insert(User).values(id=self.user))
            db.execute(insert(QQIdentity).values(kind='union', user_id=self.user, issuer='scope', subject='owner'))
            db.execute(insert(OfficialGroup).values(id=1, app_id='bot', group_openid=GROUP,
                       union_issuer='scope', owner_union_openid='owner'))
            db.execute(insert(World).values(id=2, name='测试', area_id=1, group_id=1, alter_names='[]', world_id=22))
        self.app = FastAPI(lifespan=web_groups.qq_lifespan)
        self.app.state.engine = engine
        self.app.include_router(web_groups.router, prefix='/api')
        self.enterContext(patch.dict(os.environ, QQ_APP_ID='bot', QQ_APP_SECRET='test',
                                      OTTERBOT_GROUP_UNION_ISSUER='scope', OTTERBOT_QQ_CONNECT_APP_ID='website',
                                      OTTERBOT_WEB_ORIGIN='https://test.invalid'))
        self.app.dependency_overrides[require_user] = lambda: self.user
        self.result: dict[str, object] = {'group_openid': GROUP, 'owner_union_openid': 'owner'}
        self.calls = 0
        self.tokens = 0
        self.enterContext(patch.object(web_groups, 'qq_http_client', return_value=httpx.AsyncClient(
            base_url='https://api.bot.qq.com', transport=httpx.MockTransport(lambda req: self.qq(req)))))
        self.client = self.enterContext(TestClient(self.app, headers={'origin': 'https://test.invalid'}))

    def qq(self, req):
        if req.url.path == '/app/getAppAccessToken':
            self.tokens += 1
            return httpx.Response(200, json={'access_token': 'test', 'expires_in': '7200'})
        self.assertEqual(req.url.path, f'/v2/groups/{GROUP}/info')
        self.assertEqual(req.headers['authorization'], 'QQBot test')
        self.calls += 1
        return httpx.Response(200, json=self.result)

    def add_worlds(self, *ids):
        with self.engine.begin() as db:
            db.execute(insert(World), [
                dict(id=key, name=str(key), world_id=key + 100, area_id=2, group_id=1, alter_names='[]')
                for key in ids
            ])

    def test_legacy_over_limit_group_can_still_revoke(self):
        ids = list(range(3, 69))
        self.add_worlds(*ids)
        with self.engine.begin() as db:
            db.execute(insert(HuntSubscription), [dict(official_group_id=1, world_id=i, rank='S', enabled=True) for i in ids])
        shrink = {'rank': 'S', 'previous_world_ids': ids, 'world_ids': ids[1:]}
        self.assertEqual(self.client.put(WRITE, json={'kind': 'hunt', 'changes': [shrink]}).status_code, 204)
        expand = {'rank': 'S', 'previous_world_ids': ids[1:], 'world_ids': ids}
        self.assertEqual(self.client.put(WRITE, json={'kind': 'hunt', 'changes': [expand]}).status_code, 422)

    def test_fate_batch_uses_game_ids_and_preserves_unchanged_tracking(self):
        self.add_worlds(3)
        self.assertEqual(self.client.put(WRITE, json=BODY).status_code, 204)
        add = {'kind': 'fate', 'changes': [FATE, FATE | {'target_id': 196, 'world_ids': [103, 22]}]}
        self.assertEqual(self.client.put(WRITE, json=add).status_code, 204)
        self.assertEqual(self.calls, 2)
        data = self.client.get(URL).json()
        self.assertEqual([w['id'] for w in data['fate_worlds']], [22, 103])
        self.assertEqual([e['fate_id'] for e in data['fate_catalog'] if e['target_id'] == 505], [505, 506])
        self.assertEqual(data['groups'][0]['subscriptions'], [{'world_id': 2, 'rank': 'S'}])
        self.assertEqual(data['groups'][0]['fate_subscriptions'], [
            {'world_id': 22, 'target_id': 196}, {'world_id': 22, 'target_id': 505},
            {'world_id': 103, 'target_id': 196},
        ])
        sub = FateGroupSubscription
        since = select(sub.subscribed_at).where(sub.target_id == 505, sub.world_id == 22)
        with self.engine.connect() as db:
            original = db.scalar(since)
        edit = {'kind': 'fate', 'changes': [
            FATE | {'previous_world_ids': [22], 'world_ids': [22, 103]},
            {'target_id': 196, 'previous_world_ids': [22, 103], 'world_ids': []},
        ]}
        for _ in range(2):
            self.assertEqual(self.client.put(WRITE, json=edit).status_code, 204)
        self.assertEqual(self.client.put(WRITE, json=add).status_code, 409)
        with self.engine.connect() as db:
            self.assertEqual(db.scalar(since), original)
            self.assertCountEqual(db.execute(select(sub.target_id, sub.world_id)).all(), [(505, 22), (505, 103)])
        hunt = {'kind': 'hunt', 'changes': [{'rank': 'S', 'previous_world_ids': [2], 'world_ids': [3]}]}
        self.assertEqual(self.client.put(WRITE, json=hunt).status_code, 204)
        data = self.client.get(URL).json()['groups'][0]
        self.assertEqual(data['subscriptions'], [{'world_id': 3, 'rank': 'S'}])
        self.assertEqual(data['fate_subscriptions'], [{'world_id': w, 'target_id': 505} for w in [22, 103]])

    def test_fate_batch_rejects_implicit_targets_duplicates_and_invalid_worlds_atomically(self):
        for payload in (FATE_BATCH | {'version': '7.0'}, {'kind': 'hunt', 'changes': [FATE]},
                        {'kind': 'fate', 'changes': [FATE, FATE]}, {'kind': 'fate', 'changes': []},
                        {'kind': 'fate', 'changes': [FATE | {'world_ids': [22, 22]}]},
                        {'kind': 'fate', 'changes': [FATE | {'target_id': True}]},
                        {'kind': 'fate', 'changes': [FATE | {'world_ids': list(range(1, 66))}]}):
            self.assertEqual(self.client.put(WRITE, json=payload).status_code, 422)
        self.assertEqual(self.calls, 0)
        for bad in ({'target_id': 506}, {'target_id': 999999}, {'target_id': 196, 'world_ids': [2]}):
            body = {'kind': 'fate', 'changes': [FATE, FATE | bad]}
            self.assertEqual(self.client.put(WRITE, json=body).status_code, 422)
        self.assertEqual(self.client.get(URL).json()['groups'][0]['fate_subscriptions'], [])

    def test_fate_subscriptions_are_private_to_current_live_owner(self):
        self.assertEqual(self.client.put(WRITE, json=FATE_BATCH).status_code, 204)
        other = URL + '/2/subscriptions'
        with self.engine.begin() as db:
            db.execute(insert(OfficialGroup).values(id=2, app_id='bot', group_openid='b' * 32,
                       union_issuer='scope', owner_union_openid='other'))
            db.execute(insert(FateGroupSubscription).values(official_group_id=2, target_id=196, world_id=22))
        self.assertEqual(self.client.put(other, json=FATE_BATCH).status_code, 404)
        self.assertEqual(self.client.put(WRITE, json=FATE_BATCH,
                         headers={'origin': 'https://wrong.invalid'}).status_code, 403)
        result = self.client.get(URL).json()['groups']
        self.assertEqual([g['id'] for g in result], ['1'])
        self.assertEqual(result[0]['fate_subscriptions'], [{'world_id': 22, 'target_id': 505}])
        self.result['owner_union_openid'] = 'other'
        self.assertEqual(self.client.put(WRITE, json=FATE_BATCH).status_code, 404)
        self.assertEqual(self.client.get(URL).json()['groups'], [])
        self.app.dependency_overrides.clear()
        self.assertEqual(self.client.put(WRITE, json=FATE_BATCH).status_code, 401)

    def test_batch_input_rejected_before_qq(self):
        for ids in ([], list(range(1, 66)), [2, 2], [0], [-1], [2**63], [True], [2.0], ['2'], [None], 2, None):
            with self.subTest(ids=ids):
                self.assertEqual(self.client.put(WRITE, json=BATCH | {'world_ids': ids}).status_code, 422)
        for body in (BATCH | BODY, BODY | {'world_id': None}, {'rank': 'S', 'enabled': True},
                     BATCH | {'rank': 'A'}, BATCH | {'enabled': 1}):
            with self.subTest(body=body):
                self.assertEqual(self.client.put(WRITE, json=body).status_code, 422)
        self.assertEqual(self.calls, 0)

    def test_full_batch_and_overlapping_retries_verify_once_per_request(self):
        ids = list(range(2, 66))
        self.add_worlds(*ids[1:])
        for batch in (ids, ids, [3, 2]):
            self.assertEqual(self.client.put(WRITE, json=BATCH | {'world_ids': batch}).status_code, 204)
        self.assertEqual(self.calls, 3)
        data = self.client.get(URL).json()
        self.assertEqual(data['worlds'][1], {'id': 3, 'name': '3', 'area': 2})
        self.assertEqual(data['groups'][0]['subscriptions'], [{'world_id': key, 'rank': 'S'} for key in ids])

    def test_batch_validates_all_worlds_and_rank_before_changing_any(self):
        self.add_worlds(3, 4)
        with self.engine.begin() as db:
            db.execute(update(World).where(World.id == 4).values(world_id=0))
        self.assertEqual(self.client.put(WRITE, json=BODY).status_code, 204)
        for change in ({'world_ids': [3, 4]}, {'world_ids': [3, 999]}, {'rank': '90S'},
                       {'world_ids': [2, 999], 'enabled': False}):
            self.assertEqual(self.client.put(WRITE, json=BATCH | change).status_code, 422)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(select(HuntSubscription.world_id, HuntSubscription.rank,
                                               HuntSubscription.enabled)).all(), [(2, 'S', True)])

    def test_batch_close_preserves_history_without_creating_disabled_rows(self):
        self.add_worlds(3, 4)
        self.assertEqual(self.client.put(WRITE, json=BATCH).status_code, 204)
        with self.engine.begin() as db:
            db.execute(insert(HuntSubscription).values(official_group_id=1, world_id=2, rank='90S', enabled=True))
            db.execute(update(World).where(World.id == 3).values(world_id=0))
        close = BATCH | {'world_ids': [2, 3, 4], 'enabled': False}
        for _ in range(2):
            self.assertEqual(self.client.put(WRITE, json=close).status_code, 204)
        self.assertEqual(self.client.put(WRITE, json=BATCH | {'world_ids': [2]}).status_code, 204)
        with self.engine.connect() as db:
            self.assertCountEqual(db.execute(select(HuntSubscription.world_id, HuntSubscription.rank,
                                                    HuntSubscription.enabled)).all(),
                                  [(2, 'S', True), (2, '90S', True), (3, 'S', False)])

    def test_concurrent_overlapping_batches_enable_each_world_once(self):
        self.add_worlds(3, 4)
        both_verified = asyncio.Event()
        original = self.qq

        async def verify(req):
            response = original(req)
            if req.method == 'GET':
                if self.calls == 2:
                    both_verified.set()
                await asyncio.wait_for(both_verified.wait(), timeout=2)
            return response

        with patch.object(self, 'qq', verify), ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(self.client.put, WRITE, json=BATCH | {'world_ids': ids})
                        for ids in ([2, 3], [3, 4])]
            self.assertEqual([req.result(timeout=5).status_code for req in requests], [204, 204])
        self.assertEqual(self.calls, 2)
        self.assertEqual(self.client.get(URL).json()['groups'][0]['subscriptions'],
                         [{'world_id': key, 'rank': 'S'} for key in (2, 3, 4)])

    def test_only_delivery_worlds_can_be_enabled_but_old_subscriptions_can_close(self):
        with self.engine.begin() as db:
            for key, game in [(3, 22), (4, 0), (5, -1)]:
                db.execute(insert(World).values(id=key, name=str(key), world_id=game,
                                                area_id=1, group_id=1, alter_names='[]'))
                db.execute(insert(HuntSubscription).values(official_group_id=1, world_id=key,
                                                           rank='S', enabled=True))
        data = self.client.get(URL).json()
        self.assertEqual(data['worlds'], [{'id': 2, 'name': '测试', 'area': 1}])
        self.assertEqual([data['versions'][r] for r in ('90', '100')], ['6.0', '7.0'])
        self.assertEqual([s['world_id'] for s in data['groups'][0]['subscriptions']], [3, 4, 5])
        for key in (3, 4, 5):
            body = BODY | {'world_id': key}
            self.assertEqual(self.client.put(WRITE, json=body | {'enabled': False}).status_code, 204)
            self.assertEqual(self.client.put(WRITE, json=body).status_code, 422)
        self.assertEqual(self.client.get(URL).json()['groups'][0]['subscriptions'], [])

    def test_slow_and_mismatched_groups_do_not_disclose_or_block_verified_group(self):
        with self.engine.begin() as db:
            for key, letter in [(2, 'b'), (3, 'c'), (4, 'd')]:
                db.execute(insert(OfficialGroup).values(id=key, app_id='bot', group_openid=letter * 32,
                           union_issuer='scope', owner_union_openid='owner'))
        calls = []
        cancelled = []

        async def respond(req):
            if req.method == 'POST':
                return httpx.Response(200, json={'access_token': 'test', 'expires_in': 7200})
            group = req.url.path.split('/')[3]
            calls.append(group)
            if group == GROUP:
                try:
                    await asyncio.sleep(3)
                finally:
                    cancelled.append(group)
            return httpx.Response(200, json={
                'group_openid': GROUP if group.startswith('c') else group,
                'owner_union_openid': 'other' if group.startswith('d') else 'owner',
                'group_name': 'verified' if group.startswith('b') else 'hidden',
            })

        with patch.object(self, 'qq', respond), patch.object(web_groups, '_VERIFY_SECONDS', 0.6):
            result = self.client.get(URL)
            self.assertTrue(result.json()['partial'])
            self.assertEqual([g['id'] for g in result.json()['groups']], ['2'])
            self.assertNotIn('hidden', result.text)
            self.assertCountEqual(calls, [letter * 32 for letter in 'abcd'])
            self.assertEqual(cancelled, [GROUP])
            self.assertEqual(self.client.put(URL + '/3/subscriptions', json=BODY).status_code, 503)
            self.assertEqual(self.client.put(URL + '/4/subscriptions', json=BODY).status_code, 404)
            self.assertEqual(self.client.put(WRITE, json=BODY).status_code, 503)
            self.assertEqual(cancelled, [GROUP, GROUP])

    def test_live_recheck_transfer_and_settings(self):
        self.use_connect()
        result = self.client.get(URL)
        self.assertNotIn('openid', result.text)
        self.assertEqual(result.json()['groups'], [{
            'id': '1', 'role': 'owner', 'subscriptions': [], 'fate_subscriptions': [], 'group_name': None,
            'group_member_num': None, 'group_finger_memo': None, 'group_class_text': None, 'group_tags': None,
        }])
        self.assertEqual(self.client.put(WRITE, json=BODY).status_code, 204)
        self.assertEqual(self.client.get(URL).json()['groups'][0]['subscriptions'], [{'world_id': 2, 'rank': 'S'}])
        self.assertEqual(self.client.put(WRITE, json=BODY | {'enabled': False}).status_code, 204)
        self.result['owner_union_openid'] = 'other'
        self.assertEqual(self.client.put(WRITE, json=BODY).status_code, 404)
        self.assertEqual(self.client.get(URL).json()['groups'], [])
        self.assertEqual(self.calls, 6)
        self.assertEqual(self.tokens, 1)
        with self.engine.connect() as db:
            self.assertIs(db.scalar(select(HuntSubscription.enabled)), False)

    def test_standalone_router_and_secret_rotation(self):
        self.assertEqual(self.client.get(URL).status_code, 200)
        with patch.dict(os.environ, QQ_APP_SECRET='rotated'):
            self.assertEqual(self.client.get(URL).status_code, 200)
        standalone = FastAPI()
        standalone.state.engine = self.engine
        standalone.include_router(web_groups.router, prefix='/api')
        standalone.dependency_overrides[require_user] = lambda: self.user
        with patch.object(web_groups, 'qq_http_client', return_value=httpx.AsyncClient(
                base_url='https://api.bot.qq.com', transport=httpx.MockTransport(self.qq))) as factory:
            with TestClient(standalone) as client:
                self.assertEqual(client.get(URL).status_code, 200)
            self.assertTrue(factory.return_value.is_closed)
        self.assertEqual((self.tokens, self.calls), (3, 3))

    def use_connect(self):
        os.environ['OTTERBOT_QQ_CONNECT_APP_ID'] = 'scope'
        with self.engine.begin() as db:
            db.execute(update(QQIdentity).values(kind='connect'))

    def test_connect_requires_explicit_link_and_matching_website(self):
        self.use_connect()
        for issuer, website in [('', 'scope'), ('scope', ''), ('scope', 'other'), ('other', 'scope'),
                                ('other', 'other')]:
            with self.subTest(issuer=issuer, website=website), patch.dict(
                os.environ, OTTERBOT_GROUP_UNION_ISSUER=issuer, OTTERBOT_QQ_CONNECT_APP_ID=website,
            ):
                self.assertEqual(self.client.get(URL).json()['groups'], [])
                self.assertEqual(self.client.put(WRITE, json=BODY).status_code, 404)
        self.assertEqual(self.calls, 0)

    def test_agreeing_bindings_verify_once_and_conflict_denies_both_users(self):
        self.use_connect()
        other = uuid4()
        with self.engine.begin() as db:
            db.execute(insert(User).values(id=other))
            db.execute(insert(QQIdentity).values(kind='union', user_id=self.user, issuer='scope', subject='owner'))
        self.assertEqual([g['id'] for g in self.client.get(URL).json()['groups']], ['1'])
        self.assertEqual(self.client.put(WRITE, json=BODY).status_code, 204)
        with self.engine.begin() as db:
            db.execute(update(QQIdentity).where(QQIdentity.kind == 'union').values(user_id=other))
        for user in (self.user, other):
            self.user = user
            self.assertEqual(self.client.get(URL).json()['groups'], [])
            self.assertEqual(self.client.put(WRITE, json=BODY | {'enabled': False}).status_code, 404)
        self.assertEqual(self.calls, 2)
        with self.engine.connect() as db:
            self.assertIs(db.scalar(select(HuntSubscription.enabled)), True)

    def test_connect_rechecked_after_qq_before_disclosure_or_write(self):
        self.use_connect()
        original = self.qq

        def revoke(req):
            result = original(req)
            if req.method == 'GET':
                with self.engine.begin() as db:
                    db.execute(insert(QQIdentity).values(kind='union', user_id=self.user,
                                                         issuer='scope', subject='different'))
            return result

        with patch.object(self, 'qq', revoke):
            self.assertEqual(self.client.get(URL).json()['groups'], [])
            with self.engine.begin() as db:
                db.execute(delete(QQIdentity).where(QQIdentity.kind == 'union'))
            self.add_worlds(3)
            self.assertEqual(self.client.put(WRITE, json=BATCH).status_code, 404)
        self.assertEqual(self.calls, 2)
        with self.engine.connect() as db:
            self.assertIsNone(db.scalar(select(HuntSubscription.enabled)))

    def test_profile_is_live_owner_only_and_does_not_control_authorization(self):
        profile = {'group_name': '合成测试群', 'group_member_num': 17, 'group_finger_memo': '',
                   'group_class_text': '', 'group_tags': []}
        self.result.update(profile, owner_openid='private', union_group_openid='private')
        expected = {'id': '1', 'role': 'owner', 'subscriptions': [], 'fate_subscriptions': []}
        self.assertEqual(self.client.get(URL).json()['groups'], [expected | profile])
        self.assertEqual(self.calls, 1)
        self.result.update(group_name='新群名', group_member_num=0, group_finger_memo='简介',
                           group_class_text='游戏', group_tags=['测试'])
        self.assertEqual(self.client.get(URL).json()['groups'], [
            expected | {k: self.result[k] for k in profile}
        ])
        self.result.update(group_name=42, group_member_num=True, group_finger_memo=None,
                           group_class_text=[], group_tags=['测试', 2])
        self.assertEqual(self.client.get(URL).json()['groups'], [expected | dict.fromkeys(profile)])
        self.assertEqual(self.client.put(WRITE, json=BODY).status_code, 204)
        self.result.update(profile, owner_union_openid='new-owner')
        self.assertEqual(self.client.get(URL).json()['groups'], [])
        self.assertEqual(self.client.put(WRITE, json=BODY).status_code, 404)
        self.assertEqual(self.calls, 6)

    def test_no_fallback_on_incomplete_or_wrong_qq_response(self):
        self.use_connect()
        for response in ({'code': 11253}, {'group_openid': GROUP, 'owner_openid': 'owner',
                                         'unionid': 'owner', 'role': 'admin'},
                         {'group_openid': 'another', 'owner_union_openid': 'owner'}):
            self.result = dict(response)
            self.assertEqual(self.client.get(URL).status_code, 503)
            self.assertEqual(self.client.put(WRITE, json=BODY).status_code, 503)
        with self.engine.connect() as db:
            self.assertIsNone(db.scalar(select(HuntSubscription.enabled)))

    def test_scope_membership_login_and_origin(self):
        self.assertEqual(self.client.put(WRITE, headers={'origin': 'https://wrong.invalid'}, json=BODY).status_code, 403)
        for kind, issuer in [('connect', 'scope'), ('group_member', 'scope'), ('union', 'wrong')]:
            with self.engine.begin() as db:
                db.execute(update(QQIdentity).values(kind=kind, issuer=issuer))
            self.assertEqual(self.client.get(URL).json()['groups'], [])
            self.assertEqual(self.client.put(WRITE, json=BODY).status_code, 404)
        self.app.dependency_overrides.clear()
        self.assertEqual(self.client.get(URL).status_code, 401)
        self.assertEqual(self.client.put(WRITE, json=BODY).status_code, 401)
        self.assertEqual(self.calls, 0)
