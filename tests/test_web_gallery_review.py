import os
import unittest
from datetime import UTC, datetime
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool

from backend import web_admin, web_image
from backend.database import Base
from backend.gallery import (
    GalleryBanLog, GalleryImage, GalleryPendingFile, GalleryReviewLog, GalleryUploadAttempt, GalleryUploadBan,
)
from backend.identity import User
from backend.web_account import require_user


GALLERY = '/api/admin/gallery'
UPLOAD = '/api/image?category=sky&public_consent=true'
EMPTY_STORAGE = {'count': 0, 'bytes': 0, 'max_count': 100, 'max_bytes': 100 * 1024 * 1024}


class GalleryReviewTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
        self.addCleanup(self.engine.dispose)
        models = (User, GalleryImage, GalleryReviewLog, GalleryUploadBan, GalleryBanLog,
                  GalleryPendingFile, GalleryUploadAttempt)
        Base.metadata.create_all(self.engine, tables=[Base.metadata.tables[m.__tablename__] for m in models])
        self.admin, self.owner = uuid4(), uuid4()
        self.enterContext(patch.dict(os.environ, OTTERBOT_ADMIN_USER_IDS=str(self.admin),
                                     OTTERBOT_WEB_ORIGIN='https://admin.test', SEE_API_KEY='test'))
        self.app = FastAPI()
        self.app.state.engine = self.engine
        self.app.include_router(web_admin.router, prefix='/api')
        self.app.include_router(web_image.router, prefix='/api')
        self.app.dependency_overrides[require_user] = lambda: self.admin
        self.client = TestClient(self.app, headers={'Origin': 'https://admin.test'})
        self.addCleanup(self.client.close)
        with self.engine.begin() as db:
            db.execute(insert(User), [{'id': self.admin}, {'id': self.owner}])
            db.execute(insert(GalleryImage).values(id=1, owner_id=self.owner, category='海边', url='https://example.org/1'))
            db.execute(insert(GalleryImage).values(id=2, category='山', url='https://example.org/2', review_status='legacy'))

    def review(self, image_id, status, version, reason=None, *, expected=200):
        response = self.client.post(f'{GALLERY}/{image_id}/review', json={
            'status': status, 'version': version, 'reason': reason,
        })
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def submit(self, color='black'):
        source = BytesIO()
        Image.new('RGB', (8, 6), color).save(source, 'PNG')
        with patch.dict(self.app.dependency_overrides, {require_user: lambda: self.owner}):
            response = self.client.post(UPLOAD, content=source.getvalue())
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()['id']

    def test_private_approval_queues_once_and_locks_publication(self):
        image_id = self.submit()
        url = f'/api/image/{image_id}/preview'
        item, = [i for i in self.client.get(GALLERY).json()['items'] if i['id'] == image_id]
        self.assertEqual((item['id'], item['url'], item['width'], item['height']), (image_id, url, 8, 6))
        content = self.client.get(url).content
        self.assertEqual(item['size_bytes'], len(content))
        self.assertTrue(item['expires_at'])
        self.assertIsNone(item['publish_error'])
        self.review(image_id, 'approved', 1, expected=409)
        queued = self.review(image_id, 'approved', 0)
        self.assertEqual((queued['review_status'], queued['review_version'], queued['reviewed_by']),
                         ('publishing', 1, str(self.admin)))
        self.assertEqual(self.client.get(GALLERY + '?status=publishing').json()['items'], [queued])
        self.review(image_id, 'approved', 0, expected=409)
        self.review(image_id, 'rejected', 1, '分类不符', expected=409)
        self.review(image_id, 'pending', 1, expected=409)
        self.assertEqual(self.client.delete(f'/api/image/{image_id}').status_code, 409)
        with patch.dict(self.app.dependency_overrides, {require_user: lambda: self.owner}):
            mine, = self.client.get('/api/image?mine=true&status=publishing').json()['items']
            self.assertFalse(mine['can_delete'])
            self.assertEqual(self.client.delete(f'/api/image/{image_id}').status_code, 409)
        self.assertEqual(self.client.get(url).content, content)
        self.assertEqual([i['id'] for i in self.client.get('/api/image').json()['items']], [2])
        stats = self.client.get(GALLERY + '/stats').json()
        self.assertEqual(stats['publishing'], 1)
        self.assertEqual(stats['storage'], EMPTY_STORAGE | {'count': 1, 'bytes': len(content)})
        log, = self.client.get(GALLERY + '/reviews').json()['items']
        self.assertEqual((log['image_id'], log['previous_status'], log['new_status']), (image_id, 'pending', 'publishing'))

    def test_mixed_batch_preserves_private_bytes_on_conflict_and_retries_failed(self):
        image_id = self.submit()
        url = f'/api/image/{image_id}/preview'
        original = self.client.get(url).content
        self.review(image_id, 'approved', 0)
        with self.engine.begin() as db:
            db.execute(update(GalleryImage).where(GalleryImage.id == image_id)
                       .values(review_status='failed', review_version=2))
            db.execute(update(GalleryPendingFile).where(GalleryPendingFile.image_id == image_id)
                       .values(error='图床暂不可用'))
        failed, = self.client.get(GALLERY + '?status=failed').json()['items']
        self.assertEqual((failed['publish_error'], failed['url']), ('图床暂不可用', url))
        self.assertEqual(self.client.get(GALLERY + '/stats').json()['failed'], 1)
        with patch.dict(self.app.dependency_overrides, {require_user: lambda: self.owner}):
            mine, = self.client.get('/api/image?mine=true&status=failed').json()['items']
            self.assertEqual((mine['publish_error'], mine['url']), ('图床暂不可用', url))
        self.review(image_id, 'approved', 1, expected=409)
        path = GALLERY + '/batch'
        items = [{'id': image_id, 'version': 2}, {'id': 1, 'version': 1}]
        reject = {'items': items, 'status': 'rejected', 'reason': '分类不符'}
        self.assertEqual(self.client.post(path, json=reject).status_code, 409)
        self.assertEqual(self.client.get(url).content, original)
        self.assertEqual(self.client.get(GALLERY + '/reviews').json()['total'], 1)
        items[1]['version'] = 0
        self.assertEqual(self.client.post(path, json={'items': items, 'status': 'approved'}).json(), {'count': 2})
        queued, = self.client.get(GALLERY + '?status=publishing').json()['items']
        self.assertEqual((queued['id'], queued['review_version']), (image_id, 3))
        self.assertEqual(self.client.get(url).content, original)
        self.assertEqual([i['id'] for i in self.client.get('/api/image').json()['items']], [2, 1])

    def test_cannot_publish_after_deadline_before_sweep(self):
        image_id = self.submit()
        with self.engine.begin() as db:
            db.execute(update(GalleryPendingFile).where(GalleryPendingFile.image_id == image_id)
                       .values(expires_at=datetime(2020, 1, 1, tzinfo=UTC)))
        self.review(image_id, 'approved', 0, expected=409)
        self.assertEqual(self.client.get(GALLERY + '/reviews').json()['total'], 0)
        self.assertEqual(self.client.get(GALLERY + '/stats').json()['publishing'], 0)

    def test_rejected_and_expired_private_images_have_no_preview_or_reopen(self):
        image_id = self.submit()
        rejected = self.review(image_id, 'rejected', 0, '图片模糊')
        self.assertEqual(rejected['rejection_reason'], '图片模糊')
        with self.engine.begin() as db:
            db.execute(insert(GalleryImage).values(id=4, owner_id=self.owner, category='海边', review_status='expired',
                                                   review_version=1))
        self.assertEqual(self.client.get(GALLERY + '/stats').json()['expired'], 1)
        self.assertEqual(self.client.get(GALLERY + '/stats').json()['storage'], EMPTY_STORAGE)
        for status, row_id in [('rejected', image_id), ('expired', 4)]:
            item, = self.client.get(GALLERY, params={'status': status}).json()['items']
            self.assertEqual(item['id'], row_id)
            for key in ('url', 'size_bytes', 'expires_at', 'publish_error'):
                self.assertIsNone(item[key])
            self.assertEqual(self.client.get(f'/api/image/{row_id}/preview').status_code, 404)
            self.review(row_id, 'pending', 1, expected=409)
            with patch.dict(self.app.dependency_overrides, {require_user: lambda: self.owner}):
                mine, = self.client.get('/api/image', params={'mine': True, 'status': status}).json()['items']
                self.assertIsNone(mine['url'])
                self.assertEqual(self.client.get(f'/api/image/{row_id}/preview?frame=0').status_code, 404)
        replacement = self.submit()
        self.assertEqual(self.client.get(f'/api/image/{replacement}/preview').status_code, 200)

    def test_batch_rejection_releases_pending_and_failed_files(self):
        first, second = self.submit(), self.submit('white')
        with self.engine.begin() as db:
            db.execute(update(GalleryImage).where(GalleryImage.id == second)
                       .values(review_status='failed', review_version=2))
        response = self.client.post(GALLERY + '/batch', json={
            'items': [{'id': first, 'version': 0}, {'id': second, 'version': 2}],
            'status': 'rejected', 'reason': '分类不符',
        })
        self.assertEqual(response.json(), {'count': 2})
        with self.engine.connect() as db:
            self.assertIsNone(db.scalar(select(GalleryPendingFile.image_id)))
        rejected = self.client.get(GALLERY + '?status=rejected').json()['items']
        self.assertCountEqual([(item['id'], item['url']) for item in rejected], [(first, None), (second, None)])

    def test_admin_only_and_same_origin(self):
        path = f'{GALLERY}/1/review'
        body = {'status': 'approved', 'version': 0}
        self.assertEqual(self.client.post(path, json=body, headers={'Origin': 'https://other.test'}).status_code, 403)
        self.app.dependency_overrides[require_user] = lambda: self.owner
        for code in (403, 401):
            for suffix in ('', '/stats', '/reviews'):
                self.assertEqual(self.client.get(GALLERY + suffix).status_code, code)
            self.assertEqual(self.client.post(path, json=body).status_code, code)
            self.app.dependency_overrides.clear()
        self.app.dependency_overrides[require_user] = lambda: self.admin
        self.assertEqual(self.client.get(GALLERY + '/reviews').json()['total'], 0)
        self.assertEqual(self.client.get(GALLERY).json()['items'][0]['review_version'], 0)

    def test_batch_and_ban_permissions(self):
        bans = GALLERY + '/bans'
        writes = [
            ('POST', GALLERY + '/batch', {'items': [{'id': 1, 'version': 0}], 'status': 'approved'}),
            ('POST', bans, {'owner_ids': [str(self.owner)], 'reason': '重复投稿'}),
            ('DELETE', f'{bans}/{self.owner}', None),
        ]
        for method, path, body in writes:
            response = self.client.request(method, path, json=body, headers={'Origin': 'https://other.test'})
            self.assertEqual(response.status_code, 403)
        self.app.dependency_overrides[require_user] = lambda: self.owner
        for code in (403, 401):
            self.assertEqual(self.client.get(bans).status_code, code)
            for method, path, body in writes:
                self.assertEqual(self.client.request(method, path, json=body).status_code, code)
            self.app.dependency_overrides.clear()

    def test_batch_is_atomic_for_stale_versions_and_ineligible_images(self):
        path = GALLERY + '/batch'
        items = [{'id': 1, 'version': 0}, {'id': 2, 'version': 0}]
        approve = {'items': items, 'status': 'approved'}
        for invalid in ([], items * 2, [{'id': n, 'version': 0} for n in range(1, 102)]):
            self.assertEqual(self.client.post(path, json=approve | {'items': invalid}).status_code, 422)
        for invalid in ({'status': 'pending'}, {'reason': '不适用'}, {'status': 'rejected', 'reason': '  '}):
            self.assertEqual(self.client.post(path, json=approve | invalid).status_code, 422)
        stale = [items[0], {'id': 2, 'version': 1}]
        self.assertEqual(self.client.post(path, json=approve | {'items': stale}).status_code, 409)
        missing = [items[0], {'id': 99, 'version': 0}]
        self.assertEqual(self.client.post(path, json=approve | {'items': missing}).status_code, 409)
        self.assertEqual(self.client.get(GALLERY + '/reviews').json()['total'], 0)
        self.assertEqual(self.client.post(path, json=approve).json(), {'count': 2})
        self.review(1, 'pending', 1)
        reject = {'items': [{'id': 1, 'version': 2}, {'id': 2, 'version': 1}], 'status': 'rejected', 'reason': '重复投稿'}
        self.assertEqual(self.client.post(path, json=reject).status_code, 409)
        self.review(2, 'pending', 1)
        reject['items'] = [{'id': i, 'version': 2} for i in (1, 2)]
        self.assertEqual(self.client.post(path, json=reject).json(), {'count': 2})
        rows = self.client.get(GALLERY + '?status=rejected').json()['items']
        self.assertCountEqual([(r['id'], r['review_version'], r['rejection_reason']) for r in rows],
                              [(1, 3, '重复投稿'), (2, 3, '重复投稿')])
        logs = self.client.get(GALLERY + '/reviews').json()['items']
        self.assertEqual(len(logs), 6)
        for image_id, initial in [(1, 'pending'), (2, 'legacy')]:
            self.assertEqual([(r['previous_status'], r['new_status'], r['reason']) for r in logs
                              if r['image_id'] == image_id], [
                ('pending', 'rejected', '重复投稿'), ('approved', 'pending', None), (initial, 'approved', None),
            ])

    def test_ban_blocks_attempts_without_changing_images_and_unban_restores_upload(self):
        bans = GALLERY + '/bans'
        owner = str(self.owner)
        body = {'owner_ids': [owner], 'reason': '重复投稿'}
        for invalid in ([], [None], [owner, owner], [str(uuid4()) for _ in range(101)]):
            self.assertEqual(self.client.post(bans, json=body | {'owner_ids': invalid}).status_code, 422)
        self.assertEqual(self.client.post(bans, json=body | {'reason': '   '}).status_code, 422)
        # The admin has an account but no uploads. No partial ban should survive.
        missing = self.client.post(bans, json=body | {'owner_ids': [owner, str(self.admin)]})
        self.assertEqual(missing.status_code, 409)
        self.assertEqual(self.client.get(bans).json()['total'], 0)
        self.assertEqual(self.client.post(bans, json=body).json(), {'count': 1})
        self.assertEqual(self.client.post(bans, json=body).json(), {'count': 0})
        page = self.client.get(bans).json()
        self.assertEqual((page['total'], page['page']), (1, 1))
        ban, = page['items']
        self.assertEqual((ban['owner_id'], ban['reason'], ban['actor_id']), (owner, '重复投稿', str(self.admin)))
        self.assertTrue(ban['created_at'])
        self.assertEqual(self.client.get(GALLERY + '/reviews').json()['total'], 0)
        self.assertTrue(self.client.get('/api/image').json()['upload'])
        self.app.dependency_overrides[require_user] = lambda: self.owner
        mine = self.client.get('/api/image?mine=true').json()
        self.assertTrue(mine['upload_banned'])
        self.assertFalse(mine['upload'])
        self.assertEqual([(i['id'], i['review_status']) for i in mine['items']], [(1, 'pending')])
        source = BytesIO()
        Image.new('RGB', (8, 8)).save(source, 'PNG')
        denied = self.client.post(UPLOAD, content=source.getvalue())
        self.assertEqual(denied.status_code, 403)
        self.assertTrue(denied.json()['detail'])
        with self.engine.connect() as db:
            self.assertIsNone(db.scalar(select(GalleryUploadAttempt.owner_id)))
        self.app.dependency_overrides[require_user] = lambda: self.admin
        self.assertEqual(self.client.delete(f'{bans}/{owner}').status_code, 204)
        self.assertEqual(self.client.delete(f'{bans}/{owner}').status_code, 404)
        self.assertEqual(self.client.get(bans).json()['total'], 0)
        with self.engine.connect() as db:
            logs = db.execute(select(GalleryBanLog.actor_id, GalleryBanLog.owner_id, GalleryBanLog.banned)
                              .order_by(GalleryBanLog.id))
            self.assertEqual(logs.all(), [(self.admin, self.owner, True), (self.admin, self.owner, False)])
        self.app.dependency_overrides[require_user] = lambda: self.owner
        restored = self.client.get('/api/image').json()
        self.assertTrue(restored['upload'])
        self.assertFalse(restored['upload_banned'])
        self.assertEqual(self.client.post(UPLOAD, content=source.getvalue()).status_code, 201)
        with self.engine.connect() as db:
            self.assertEqual(db.execute(select(GalleryUploadAttempt.owner_id)).scalar_one(), self.owner)

    def test_category_filters_before_paging_and_combines_with_owner(self):
        with self.engine.begin() as db:
            db.execute(insert(GalleryImage), [
                dict(category='海边日落', url=f'https://example.org/sunset/{i}', owner_id=self.admin)
                for i in range(web_admin.PAGE_SIZE)
            ] + [dict(category='100%海边', url='https://example.org/literal', owner_id=self.owner)])
        def queue(**params):
            return self.client.get(GALLERY, params=params).json()

        self.assertCountEqual(queue()['categories'], ['海边', '海边日落', '100%海边'])
        self.assertEqual(queue(category=' 海边 ')['total'], 1)
        self.assertEqual(queue(keyword='海边', page=2)['total'], web_admin.PAGE_SIZE + 2)
        self.assertEqual(queue(keyword='海边', owner_id=str(self.owner))['total'], 2)
        self.assertEqual(queue(keyword='%', owner_id=str(self.owner))['items'][0]['category'], '100%海边')
        self.assertEqual(queue(category='海边', owner_id=str(self.admin))['total'], 0)
        self.assertEqual(queue(category='山')['total'], 0)
        self.assertEqual(queue(status='legacy', category='山')['total'], 1)

    def test_queue_order_pagination_and_filters(self):
        size = web_admin.PAGE_SIZE
        with self.engine.begin() as db:
            db.execute(insert(GalleryImage), [
                dict(id=i, category='旧图', url=f'https://example.org/{i}', created_at=datetime(2020, 1, 1, tzinfo=UTC))
                for i in range(3, size + 3)
            ])
        first = self.client.get(GALLERY)
        self.assertIn('no-store', first.headers['Cache-Control'])
        page = first.json()
        self.assertEqual((page['page'], page['page_size'], page['total']), (1, size, size + 1))
        self.assertEqual([i['id'] for i in page['items']], list(range(3, size + 3)))
        second = self.client.get(GALLERY + '?page=2').json()
        self.assertEqual(second['page'], 2)
        owner = self.client.get(GALLERY, params={'owner_id': str(self.owner)}).json()
        self.assertEqual(owner['total'], 1)
        self.assertEqual(owner['items'], second['items'])
        item, = owner['items']
        self.assertTrue(item['created_at'])
        self.assertEqual(item, {
            'id': 1, 'owner_id': str(self.owner), 'url': 'https://example.org/1', 'category': '海边',
            'created_at': item['created_at'], 'review_status': 'pending', 'review_version': 0,
            'reviewed_by': None, 'reviewed_at': None, 'rejection_reason': None,
            'width': None, 'height': None, 'frame_count': 1, 'duration_ms': 0, 'is_animated': False,
            'size_bytes': None, 'expires_at': None, 'publish_error': None,
        })
        self.assertEqual(self.client.get(GALLERY + '?status=legacy').json()['items'][0]['id'], 2)
        self.assertEqual(self.client.get(GALLERY + '/stats').json(), {
            'legacy': 1, 'pending': size + 1, 'approved': 0, 'rejected': 0,
            'publishing': 0, 'failed': 0, 'expired': 0, 'storage': EMPTY_STORAGE,
        })
        for suffix in ('?page=0', '?status=invalid', '?owner_id=invalid', '/reviews?page=0', '/reviews?image_id=0'):
            self.assertEqual(self.client.get(GALLERY + suffix).status_code, 422)

    def test_invalid_reviews_never_change_queue_or_history(self):
        path = f'{GALLERY}/1/review'
        approve = {'status': 'approved', 'version': 0}
        for invalid in ({'status': 'rejected'}, {'status': 'approved'}, {'status': 'legacy', 'version': 0},
                        approve | {'version': -1}, approve | {'version': True}, approve | {'reason': '多余'},
                        approve | {'reviewer_id': str(self.owner)}, {'status': 'rejected', 'version': 0}):
            self.assertEqual(self.client.post(path, json=invalid).status_code, 422)
        for reason in ('', ' \t\n　', '图' * 501, '内容\0违规'):
            self.review(1, 'rejected', 0, reason, expected=422)
        self.review(1, 'pending', 0, '多余', expected=422)
        self.review(1, 'pending', 0, expected=409)
        self.review(2, 'pending', 0, expected=409)
        self.review(99, 'approved', 0, expected=404)
        self.assertEqual(self.client.get(GALLERY + '/reviews').json()['items'], [])
        self.assertEqual(self.review(1, 'rejected', 0, '图' * 500)['rejection_reason'], '图' * 500)

    def test_reopen_prevents_stale_decisions_and_preserves_history_after_deletion(self):
        def public_ids():
            return [i['id'] for i in self.client.get('/api/image').json()['items']]

        self.assertEqual(public_ids(), [2])
        approved = self.review(1, 'approved', 0)
        self.assertEqual((approved['review_status'], approved['review_version']), ('approved', 1))
        self.assertEqual(approved['reviewed_by'], str(self.admin))
        self.assertTrue(approved['reviewed_at'])
        self.assertEqual(public_ids(), [2, 1])
        self.review(1, 'rejected', 1, '不可直接改判', expected=409)
        self.review(1, 'pending', 0, expected=409)
        reopened = self.review(1, 'pending', 1)
        self.assertEqual((reopened['review_status'], reopened['review_version']), ('pending', 2))
        self.assertEqual(public_ids(), [2])
        # The original pending status is back, but the old review form must still lose.
        self.review(1, 'approved', 0, expected=409)
        rejected = self.review(1, 'rejected', 2, '  图片模糊  ')
        self.assertEqual(rejected['rejection_reason'], '图片模糊')
        self.assertEqual(self.client.get(GALLERY + '?status=rejected').json()['items'], [rejected])
        self.review(1, 'approved', 3, expected=409)
        self.app.dependency_overrides[require_user] = lambda: self.owner
        mine, = self.client.get('/api/image?mine=true&status=rejected').json()['items']
        self.assertEqual((mine['rejection_reason'], mine['reviewed_at']), ('图片模糊', rejected['reviewed_at']))
        self.app.dependency_overrides[require_user] = lambda: self.admin
        reopened = self.review(1, 'pending', 3)
        for key in ('reviewed_by', 'reviewed_at', 'rejection_reason'):
            self.assertIsNone(reopened[key])
        self.review(2, 'rejected', 0, '分类不符')
        self.assertEqual(public_ids(), [])
        self.assertEqual(self.client.get(GALLERY + '/stats').json(), {
            'legacy': 0, 'pending': 1, 'approved': 0, 'rejected': 1,
            'publishing': 0, 'failed': 0, 'expired': 0, 'storage': EMPTY_STORAGE,
        })
        self.assertEqual(self.client.delete('/api/image/1').status_code, 204)
        self.review(1, 'approved', 4, expected=404)
        logs = self.client.get(GALLERY + '/reviews').json()
        self.assertEqual(logs['total'], 5)
        latest = logs['items'][0]
        self.assertEqual((latest['image_id'], latest['owner_id'], latest['previous_status']), (2, None, 'legacy'))
        history = self.client.get(GALLERY + '/reviews?image_id=1').json()
        self.assertEqual(history['total'], 4)
        self.assertEqual(history['items'], logs['items'][1:])
        self.assertEqual([(r['previous_status'], r['new_status'], r['reason']) for r in history['items']], [
            ('rejected', 'pending', None), ('pending', 'rejected', '图片模糊'),
            ('approved', 'pending', None), ('pending', 'approved', None),
        ])
        for row in history['items']:
            self.assertEqual((row['image_id'], row['owner_id'], row['reviewer_id']), (1, str(self.owner), str(self.admin)))
            self.assertTrue(row['created_at'])
            self.assertNotIn('url', row)

    def test_review_rolls_back_if_audit_write_fails(self):
        with self.engine.begin() as db:
            db.exec_driver_sql("""CREATE TRIGGER refuse_audit BEFORE INSERT ON gallery_review_logs
                                  BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END""")
        with self.assertRaisesRegex(IntegrityError, 'audit unavailable'):
            self.review(1, 'approved', 0)
        item, = self.client.get(GALLERY).json()['items']
        self.assertEqual((item['id'], item['review_version'], item['reviewed_by']), (1, 0, None))
        self.assertEqual(self.client.get(GALLERY + '/reviews').json()['items'], [])

    def test_legacy_approval_and_paged_history(self):
        self.review(2, 'approved', 0)
        size = web_admin.PAGE_SIZE
        with self.engine.begin() as db:
            db.execute(insert(GalleryReviewLog), [
                dict(image_id=3, reviewer_id=self.admin, previous_status='pending', new_status='approved',
                     created_at=datetime(2020, 1, 1, tzinfo=UTC)) for _ in range(size)
            ])
        first = self.client.get(GALLERY + '/reviews').json()
        second = self.client.get(GALLERY + '/reviews?page=2').json()
        self.assertEqual((first['page_size'], first['total'], second['page']), (size, size + 1, 2))
        self.assertEqual([r['id'] for r in first['items']], [1, *range(size + 1, 2, -1)])
        self.assertEqual([r['id'] for r in second['items']], [2])
