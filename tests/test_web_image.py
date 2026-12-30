import hashlib
import os
import unittest
from datetime import UTC, datetime, timedelta
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, insert, select, update
from sqlalchemy.pool import StaticPool

from backend.database import Base, session_scope
from backend.gallery import GalleryImage, GalleryPendingFile, GalleryUploadAttempt, GalleryUploadBan
from backend.gallery_media import convert
from backend.identity import User
from backend.web_account import require_user
from backend.web_image import PAGE, router


def png(color='black'):
    source = BytesIO()
    Image.new('RGB', (10, 8), color).save(source, 'PNG')
    return source.getvalue()


class GalleryTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
        self.addCleanup(self.engine.dispose)
        tables = Base.metadata.tables
        models = (User, GalleryImage, GalleryUploadBan, GalleryPendingFile, GalleryUploadAttempt)
        Base.metadata.create_all(self.engine, tables=[tables[m.__tablename__] for m in models])
        self.app = FastAPI()
        self.app.state.engine = self.engine
        self.app.include_router(router, prefix='/api')
        self.client = TestClient(self.app, headers={'Origin': 'https://example.org'})
        self.addCleanup(self.client.close)
        self.enterContext(patch.dict(os.environ, OTTERBOT_WEB_ORIGIN='https://example.org',
                                     SEE_API_KEY='test', OTTERBOT_ADMIN_USER_IDS=''))
        self.owner = uuid4()
        with self.engine.begin() as db:
            db.execute(insert(User).values(id=self.owner))
        self.app.dependency_overrides[require_user] = lambda: self.owner
        self.path = '/api/image?category=sky&public_consent=true'

    def test_gallery_admin(self):
        with session_scope(self.engine) as session:
            session.add_all(GalleryImage(category='sky', owner_id=owner, url=f'https://example.org/{n}',
                                         review_status='legacy') for n, owner in enumerate([None, uuid4()]))
            session.add(GalleryImage(category='sky', owner_id=uuid4(), url='https://example.org/pending'))
        with patch.dict(os.environ, OTTERBOT_ADMIN_USER_IDS=f'{uuid4()}, {self.owner}'):
            result = self.client.get('/api/image').json()
            self.assertTrue(result['admin'])
            self.assertEqual([(i['mine'], i['can_delete']) for i in result['items']], [(False, True)] * 2)
            self.assertEqual(self.client.get('/api/image?mine=true').json()['items'], [])
            self.assertEqual(self.client.delete('/api/image/1', headers={'Origin': 'https://other.org'}).status_code, 403)
            self.assertEqual(self.client.delete('/api/image/1').status_code, 204)
            self.assertEqual(self.client.delete('/api/image/1').status_code, 404)
            with patch.dict(os.environ, OTTERBOT_ADMIN_USER_IDS=str(uuid4())):
                self.assertEqual(self.client.delete('/api/image/2').status_code, 404)
            self.assertEqual(self.client.delete('/api/image/2').status_code, 204)
            self.assertEqual(self.client.get('/api/image').json()['items'], [])

    @patch.dict(os.environ, SEE_API_KEY='')
    def test_access_and_ownership(self):
        with session_scope(self.engine) as session:
            session.add_all(GalleryImage(category='sky', owner_id=owner, url=f'https://example.org/{n}',
                                         review_status='legacy') for n, owner in enumerate([None, uuid4(), self.owner]))
        result = self.client.get('/api/image').json()
        self.assertFalse(result['admin'])
        self.assertEqual([item['mine'] for item in result['items']], [True, False, False])
        self.assertEqual([item['can_delete'] for item in result['items']], [True, False, False])
        self.assertEqual(set(result['items'][0]), {'mine', 'can_delete', 'url', 'category', 'id',
                                                   'width', 'height', 'frame_count', 'duration_ms', 'is_animated'})
        self.assertFalse(result['upload'])
        self.assertFalse(result['upload_banned'])
        self.assertEqual(self.client.post(self.path).status_code, 503)
        self.assertEqual(self.client.delete('/api/image/3', headers={'Origin': 'https://other.org'}).status_code, 403)
        for i in (1, 2):
            self.assertEqual(self.client.delete(f'/api/image/{i}').status_code, 404)
        self.assertEqual(self.client.delete('/api/image/3').status_code, 204)
        self.assertEqual(self.client.get('/api/image?mine=true').json()['items'], [])
        self.app.dependency_overrides.clear()
        self.assertEqual(self.client.get('/api/image').status_code, 401)
        self.assertEqual(self.client.post(self.path).status_code, 401)
        self.assertEqual(self.client.delete('/api/image/1').status_code, 401)

    def test_only_mine_includes_unpublished_images_and_review_details(self):
        states = ('legacy', 'approved', 'pending', 'rejected')
        reviewed = datetime(2026, 1, 2, tzinfo=UTC)
        other, reviewer = uuid4(), uuid4()
        with session_scope(self.engine) as session:
            for owner in (self.owner, other):
                for status in states:
                    decided = status in ('approved', 'rejected')
                    session.add(GalleryImage(
                        owner_id=owner, category=f'海边-{status}', url=f'https://example.org/{owner}/{status}',
                        review_status=status, review_version=int(decided), reviewed_by=reviewer if decided else None,
                        reviewed_at=reviewed if decided else None, rejection_reason='画面模糊' if status == 'rejected' else None,
                    ))

        for sort in ('latest', 'random'):
            with self.subTest(sort=sort):
                for filters in ({}, {'keyword': '海边'}, {'category': '海边-rejected'}):
                    page = self.client.get('/api/image', params={'sort': sort, **filters}).json()
                    expected = [] if 'category' in filters else [1, 2, 5, 6]
                    self.assertCountEqual([i['id'] for i in page['items']], expected)
                    self.assertEqual(page['categories'], ['海边-approved', '海边-legacy'] if expected else [])
                    self.assertIsNone(page['next'])

                params = {'sort': sort, 'mine': True}
                mine = self.client.get('/api/image', params=params).json()['items']
                self.assertEqual({i['id']: i['review_status'] for i in mine}, dict(enumerate(states, 1)))
                for index, status in enumerate(states, 1):
                    page = self.client.get('/api/image', params={**params, 'status': status}).json()
                    self.assertEqual([i['id'] for i in page['items']], [index])
                    item = page['items'][0]
                    self.assertEqual(item['rejection_reason'], '画面模糊' if status == 'rejected' else None)
                    self.assertEqual(item['reviewed_at'] is not None, status in ('approved', 'rejected'))
                    self.assertNotIn('reviewed_by', item)
                    self.assertNotIn('review_version', item)

        for query in ('status=pending', 'mine=false&status=rejected', 'mine=true&status=unknown'):
            self.assertEqual(self.client.get('/api/image?' + query).status_code, 422)
        self.assertEqual(self.client.delete('/api/image/7').status_code, 404)
        self.assertEqual(self.client.delete('/api/image/3').status_code, 204)

    def test_keyword_search(self):
        with session_scope(self.engine) as session:
            session.add_all(GalleryImage(category=category, url=f'https://example.org/{i}', owner_id=owner,
                                         review_status='legacy')
                            for i, (category, owner) in enumerate([
                                ('水獭Sky', self.owner), ('水獭%_照', None), ('水獭AB照', None), ('海边', None),
                            ]))

        def matches(keyword, **params):
            response = self.client.get('/api/image', params={'keyword': keyword, **params})
            self.assertEqual(response.status_code, 200)
            data = response.json()
            categories = [item['category'] for item in data['items']]
            self.assertEqual(data['categories'], sorted(set(categories)))
            return categories

        self.assertEqual(matches(' 獭 '), ['水獭AB照', '水獭%_照', '水獭Sky'])
        self.assertEqual(matches('sky'), ['水獭Sky'])
        self.assertEqual(matches('%_'), ['水獭%_照'])
        self.assertEqual(matches('獭', mine=True), ['水獭Sky'])
        self.assertEqual(matches('獭', before=3), ['水獭%_照', '水獭Sky'])
        self.assertEqual(matches('不存在'), [])
        self.app.dependency_overrides.clear()
        self.assertEqual(self.client.get('/api/image?keyword=sky').status_code, 401)

    def test_categories_only_include_visible_page_not_cursor_lookahead(self):
        with session_scope(self.engine) as session:
            session.add_all(GalleryImage(category=f'分类{i:04}', url=f'https://example.org/{i}', review_status='legacy')
                            for i in range(1000))
        first = self.client.get('/api/image').json()
        self.assertEqual(first['categories'], [f'分类{i:04}' for i in range(1000 - PAGE, 1000)])
        second = self.client.get('/api/image', params={'before': first['next']}).json()
        self.assertEqual(second['categories'], [f'分类{i:04}' for i in range(1000 - 2 * PAGE, 1000 - PAGE)])

    def test_cursor_with_category(self):
        with session_scope(self.engine) as session:
            session.add_all(GalleryImage(category='sky', url=f'https://example.org/{i}', review_status='legacy')
                            for i in range(PAGE + 1))
            session.add(GalleryImage(category='other', url='https://example.org/other', review_status='legacy'))
            session.add(GalleryImage(category='sky', url='https://example.org/pending'))
        for query in ('category=sky', 'keyword=ky'):
            with self.subTest(query=query):
                first = self.client.get(f'/api/image?{query}').json()
                last = self.client.get(f"/api/image?{query}&before={first['next']}").json()
                self.assertEqual([item['id'] for item in first['items'] + last['items']], list(range(PAGE + 1, 0, -1)))
                self.assertEqual(first['categories'], ['sky'])
                self.assertEqual(last['categories'], ['sky'])
                self.assertIsNone(last['next'])

    def test_shuffle_wraps_once_and_retries_the_same_page(self):
        with session_scope(self.engine) as session:
            session.add_all(GalleryImage(id=i, category='sky', owner_id=self.owner, review_status='legacy',
                                         url=f'https://example.org/{i}') for i in range(1, 101))
        path = '/api/image?sort=random'
        with patch('backend.gallery_query.randbelow', side_effect=[1, 2, 97]):
            first = self.client.get(path).json()
        ids = [item['id'] for item in first['items']]
        self.assertEqual(set(ids), {1 + (97 + 3*i) % 100 for i in range(PAGE)})
        unseen = 1 + (97 + 3*PAGE) % 100
        self.assertEqual(self.client.delete(f'/api/image/{unseen}').status_code, 204)
        with session_scope(self.engine) as session:
            session.add(GalleryImage(id=101, category='sky', url='https://example.org/new', review_status='legacy'))
        cursor = first['next']
        for _ in range(4):
            url = f'{path}&cursor={cursor}'
            page = self.client.get(url).json()
            self.assertEqual(self.client.get(url).json(), page)
            ids.extend(item['id'] for item in page['items'])
            cursor = page['next']
        self.assertIsNone(cursor)
        self.assertCountEqual(ids, set(range(1, 101)) - {unseen})
        self.assertEqual(self.client.get('/api/image?sort=latest').json()['items'][0]['id'], 101)

    def test_sparse_shuffle_respects_filters_and_ownership(self):
        expected = [n * 100003 for n in range(1, PAGE * 2 + 1)]
        with session_scope(self.engine) as session:
            session.add_all(GalleryImage(id=i, category='海%_', owner_id=self.owner, review_status='legacy',
                                         url=f'https://example.org/{i}') for i in expected)
            session.add(GalleryImage(id=1, category='海%_', url='https://example.org/other', review_status='legacy'))
            session.add(GalleryImage(id=2, category='海%_', url='https://example.org/pending'))
            session.add(GalleryImage(id=2147483647, category='海ab', owner_id=self.owner, review_status='legacy',
                                     url='https://example.org/mine'))
        for filters, wanted in [({}, [1, *expected, 2147483647]), ({'keyword': '%_'}, [1, *expected]),
                                ({'category': '海%_', 'mine': True}, expected), ({'keyword': '空'}, [])]:
            with self.subTest(filters=filters):
                params = {'sort': 'random', **filters}
                ids = []
                for _ in range(3):
                    page = self.client.get('/api/image', params=params).json()
                    ids.extend(item['id'] for item in page['items'])
                    if page['next'] is None:
                        break
                    self.assertEqual(len(page['items']), PAGE)
                    params['cursor'] = page['next']
                self.assertIsNone(page['next'])
                self.assertCountEqual(ids, wanted)

    def test_shuffle_rejects_bad_or_mixed_cursors(self):
        for params in ['sort=random&before=8', 'cursor=5.0.1.4', 'sort=random&cursor=oops',
                       'sort=random&cursor=10.0.2.1', 'sort=random&cursor=2147483648.1.1.1',
                       'sort=random&cursor=10.0.1.10', 'sort=random&cursor=0.0.1.0']:
            self.assertEqual(self.client.get('/api/image?' + params).status_code, 422)
        self.app.dependency_overrides.clear()
        self.assertEqual(self.client.get('/api/image?sort=random&cursor=10.0.1.1').status_code, 401)

    def test_upload_validation(self):
        self.assertEqual(self.client.post(self.path, content=png(), headers={'Origin': 'https://other.org'}).status_code, 403)
        self.assertEqual(self.client.post(self.path.replace('true', 'false')).status_code, 400)
        self.assertEqual(self.client.post(self.path, content=b'invalid').status_code, 422)
        self.assertEqual(self.client.post(self.path, content=b'x' * 8388609).status_code, 413)
        self.assertEqual(self.client.get('/api/image?mine=true').json()['items'], [])

    @patch('httpx.HTTPTransport.handle_request', side_effect=AssertionError('unexpected outbound request'))
    def test_upload_stays_private_until_review(self, transport):
        source = BytesIO()
        exif = Image.Exif()
        exif[315] = 'private name'
        Image.new('RGB', (10, 8)).save(source, 'JPEG', exif=exif)
        uploaded = self.client.post(self.path, content=source.getvalue())
        self.assertEqual(uploaded.status_code, 201)
        self.assertEqual(uploaded.json(), {'id': 1, 'review_status': 'pending'})
        transport.assert_not_called()
        self.assertEqual(self.client.get('/api/image').json()['items'], [])
        item, = self.client.get('/api/image?mine=true').json()['items']
        self.assertEqual((item['url'], item['review_status']), ('/api/image/1/preview', 'pending'))
        self.assertEqual((item['width'], item['height'], item['frame_count'], item['duration_ms']), (10, 8, 1, 0))
        self.assertFalse(item['is_animated'])
        self.assertIsNone(item['publish_error'])
        preview = self.client.get(item['url'])
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.headers['Content-Type'], 'image/webp')
        self.assertIn('private', preview.headers['Cache-Control'])
        self.assertIn('no-store', preview.headers['Cache-Control'])
        self.assertEqual(item['size_bytes'], len(preview.content))
        with Image.open(BytesIO(preview.content)) as photo:
            self.assertEqual(photo.format, 'WEBP')
            self.assertFalse(photo.getexif())
        with self.engine.connect() as db:
            self.assertIsNone(db.execute(select(GalleryImage.url)).scalar_one())
            file = db.execute(select(GalleryPendingFile, GalleryPendingFile.content)).one()
            self.assertEqual(file.content, preview.content)
            self.assertEqual(file.sha256, hashlib.sha256(preview.content).hexdigest())
            self.assertEqual(file.size_bytes, len(preview.content))
            self.assertAlmostEqual((file.expires_at - file.created_at).total_seconds(), 7 * 86400, delta=2)
            self.assertEqual(datetime.fromisoformat(item['expires_at']).replace(tzinfo=None), file.expires_at)

    def test_animated_preview_access_and_withdrawal(self):
        with self.engine.begin() as db:
            db.exec_driver_sql('PRAGMA foreign_keys=ON')
        source = BytesIO()
        Image.new('RGB', (8, 8), 'black').save(
            source, 'GIF', save_all=True, append_images=[Image.new('RGB', (8, 8), 'white')], duration=[100, 200],
        )
        self.assertEqual(self.client.post(self.path, content=source.getvalue()).status_code, 201)
        item, = self.client.get('/api/image?mine=true&sort=random').json()['items']
        self.assertTrue(item['is_animated'])
        self.assertEqual((item['frame_count'], item['duration_ms']), (2, 300))
        url = item['url']
        with Image.open(BytesIO(self.client.get(url).content)) as animation:
            self.assertEqual(getattr(animation, 'n_frames', 1), 2)
            for index in range(2):
                frame = self.client.get(url, params={'frame': index})
                self.assertEqual(frame.status_code, 200)
                self.assertIn('no-store', frame.headers['Cache-Control'])
                with Image.open(BytesIO(frame.content)) as still:
                    self.assertEqual((still.format, getattr(still, 'n_frames', 1)), ('WEBP', 1))
                    animation.seek(index)
                    self.assertEqual(still.convert('RGBA').tobytes(), animation.convert('RGBA').tobytes())
        self.assertEqual(self.client.get(url + '?frame=2').status_code, 404)
        for index in (-1, 150):
            self.assertEqual(self.client.get(url, params={'frame': index}).status_code, 422)
        self.app.dependency_overrides.clear()
        self.assertEqual(self.client.get(url).status_code, 401)
        other = uuid4()
        self.app.dependency_overrides[require_user] = lambda: other
        for path in (url, url + '?frame=0'):
            self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.client.delete('/api/image/1').status_code, 404)
        with patch.dict(os.environ, OTTERBOT_ADMIN_USER_IDS=str(other)):
            self.assertEqual(self.client.get(url + '?frame=1').status_code, 200)
        self.app.dependency_overrides[require_user] = lambda: self.owner
        self.assertEqual(self.client.delete('/api/image/1').status_code, 204)
        self.assertEqual(self.client.get(url).status_code, 404)
        with self.engine.connect() as db:
            self.assertIsNone(db.scalar(select(GalleryPendingFile.image_id)))
        self.assertEqual(self.client.post(self.path, content=source.getvalue()).status_code, 201)

    def test_duplicate_is_based_on_converted_bytes(self):
        self.assertEqual(self.client.post(self.path, content=png()).status_code, 201)
        # Different encoding and category, same pixels.
        source = BytesIO()
        Image.new('RGB', (10, 8)).save(source, 'PNG', compress_level=0)
        self.assertEqual(self.client.post(self.path.replace('sky', 'sea'), content=source.getvalue()).status_code, 409)
        mine = self.client.get('/api/image?mine=true').json()['items']
        self.assertEqual([i['category'] for i in mine], ['sky'])

    def test_file_caps_count_only_stored_files_including_failed_and_publishing(self):
        # 98 files overall, 9 by this owner. External pending links use no private slots.
        others = [uuid4() for _ in range(10)]
        owners = [self.owner] * 9 + [others[n % 10] for n in range(89)]
        expires = datetime.now(UTC) + timedelta(days=7)
        with self.engine.begin() as db:
            db.execute(insert(User), [{'id': owner} for owner in others])
            db.execute(insert(GalleryImage).values(category='sky', owner_id=self.owner, url='https://example.org/old'))
            db.execute(insert(GalleryImage), [
                dict(id=i, category='sky', owner_id=owner, review_status={2: 'failed', 3: 'publishing'}.get(i, 'pending'))
                for i, owner in enumerate(owners, 2)
            ])
            db.execute(insert(GalleryPendingFile), [
                dict(image_id=i, content=bytes([i]), size_bytes=1, sha256=hashlib.sha256(bytes([i])).hexdigest(),
                     expires_at=expires) for i in range(2, 100)
            ])
        self.assertEqual(self.client.post(self.path, content=png()).status_code, 201)
        self.assertEqual(self.client.post(self.path, content=png('red')).status_code, 409)
        # The last account owns eight files, so its second upload hits only the global cap.
        self.app.dependency_overrides[require_user] = lambda: others[-1]
        self.assertEqual(self.client.post(self.path, content=png('red')).status_code, 201)
        self.assertEqual(self.client.post(self.path, content=png('white')).status_code, 409)

    def test_global_byte_cap_uses_converted_content_and_allows_exact_fit(self):
        self.assertEqual(self.client.post(self.path, content=png()).status_code, 201)
        first = self.client.get('/api/image/1/preview').content
        source = png('white')
        converted = convert(BytesIO(source)).content
        exact = len(first) + len(converted)
        with patch('backend.web_image.MAX_PENDING_BYTES', exact - 1):
            self.assertEqual(self.client.post(self.path, content=source).status_code, 409)
        with patch('backend.web_image.MAX_PENDING_BYTES', exact):
            self.assertEqual(self.client.post(self.path, content=source).status_code, 201)
        mine = self.client.get('/api/image?mine=true').json()['items']
        self.assertEqual(sum(i['size_bytes'] for i in mine), exact)

    def test_rate_counts_invalid_bodies_per_user_and_recovers_after_one_minute(self):
        for _ in range(5):
            self.assertEqual(self.client.post(self.path, content=b'not a photo').status_code, 422)
        self.assertEqual(self.client.post(self.path, content=png()).status_code, 429)
        other = uuid4()
        with self.engine.begin() as db:
            db.execute(insert(User).values(id=other))
        self.app.dependency_overrides[require_user] = lambda: other
        self.assertEqual(self.client.post(self.path, content=png('white')).status_code, 201)
        self.app.dependency_overrides[require_user] = lambda: self.owner
        with self.engine.begin() as db:
            db.execute(update(GalleryUploadAttempt).where(GalleryUploadAttempt.owner_id == self.owner)
                       .values(created_at=datetime.now(UTC) - timedelta(seconds=61)))
        self.assertEqual(self.client.post(self.path, content=png()).status_code, 201)
