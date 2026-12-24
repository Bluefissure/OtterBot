import os
import unittest
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from backend.database import Base, session_scope
from backend.gallery import GalleryImage
from backend.identity import User
from backend.web_account import require_user
from backend.web_image import PAGE, REPEATED, router


class GalleryTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
        self.addCleanup(self.engine.dispose)
        tables = Base.metadata.tables
        Base.metadata.create_all(self.engine, tables=[tables[User.__tablename__], tables[GalleryImage.__tablename__]])
        self.app = FastAPI()
        self.app.state.engine = self.engine
        self.app.include_router(router, prefix='/api')
        self.client = TestClient(self.app, headers={'Origin': 'https://example.org'})
        self.addCleanup(self.client.close)
        self.enterContext(patch.dict(os.environ, OTTERBOT_WEB_ORIGIN='https://example.org', SEE_API_KEY=''))
        self.enterContext(patch.dict(os.environ, OTTERBOT_ADMIN_USER_IDS=''))
        self.owner = uuid4()
        self.app.dependency_overrides[require_user] = lambda: self.owner
        self.path = '/api/image?category=sky&public_consent=true'

    def test_gallery_admin(self):
        with session_scope(self.engine) as session:
            session.add_all(GalleryImage(category='sky', owner_id=owner, url=f'https://example.org/{n}')
                            for n, owner in enumerate([None, uuid4()]))
        with patch.dict(os.environ, OTTERBOT_ADMIN_USER_IDS=f'{uuid4()}, {self.owner}'):
            items = self.client.get('/api/image').json()['items']
            self.assertEqual([(i['mine'], i['can_delete']) for i in items], [(False, True)] * 2)
            self.assertEqual(self.client.get('/api/image?mine=true').json()['items'], [])
            self.assertEqual(self.client.delete('/api/image/1', headers={'Origin': 'https://other.org'}).status_code, 403)
            self.assertEqual(self.client.delete('/api/image/1').status_code, 204)
            self.assertEqual(self.client.delete('/api/image/1').status_code, 404)
            with patch.dict(os.environ, OTTERBOT_ADMIN_USER_IDS=str(uuid4())):
                self.assertEqual(self.client.delete('/api/image/2').status_code, 404)
            self.assertEqual(self.client.delete('/api/image/2').status_code, 204)
            self.assertEqual(self.client.get('/api/image').json()['items'], [])

    def test_access_and_ownership(self):
        with session_scope(self.engine) as session:
            session.add_all(GalleryImage(category='sky', owner_id=owner, url=f'https://example.org/{n}')
                            for n, owner in enumerate([None, uuid4(), self.owner]))
        result = self.client.get('/api/image').json()
        self.assertEqual([item['mine'] for item in result['items']], [True, False, False])
        self.assertEqual([item['can_delete'] for item in result['items']], [True, False, False])
        self.assertEqual(set(result['items'][0]), {'mine', 'can_delete', 'url', 'category', 'id'})
        self.assertFalse(result['upload'])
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

    def test_keyword_search(self):
        with session_scope(self.engine) as session:
            session.add_all(GalleryImage(category=category, url=f'https://example.org/{i}', owner_id=owner)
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
            session.add_all(GalleryImage(category=f'分类{i:04}', url=f'https://example.org/{i}')
                            for i in range(1000))
        first = self.client.get('/api/image').json()
        self.assertEqual(first['categories'], [f'分类{i:04}' for i in range(1000 - PAGE, 1000)])
        second = self.client.get('/api/image', params={'before': first['next']}).json()
        self.assertEqual(second['categories'], [f'分类{i:04}' for i in range(1000 - 2 * PAGE, 1000 - PAGE)])

    def test_cursor_with_category(self):
        with session_scope(self.engine) as session:
            session.add_all(GalleryImage(category='sky', url=f'https://example.org/{i}') for i in range(PAGE + 1))
            session.add(GalleryImage(category='other', url='https://example.org/other'))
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
            session.add_all(GalleryImage(id=i, category='sky', owner_id=self.owner,
                                         url=f'https://example.org/{i}') for i in range(1, 101))
        path = '/api/image?sort=random'
        with patch('backend.gallery_query.randbelow', side_effect=[1, 2, 97]):
            first = self.client.get(path).json()
        ids = [item['id'] for item in first['items']]
        self.assertEqual(set(ids), {1 + (97 + 3*i) % 100 for i in range(PAGE)})
        unseen = 1 + (97 + 3*PAGE) % 100
        self.assertEqual(self.client.delete(f'/api/image/{unseen}').status_code, 204)
        with session_scope(self.engine) as session:
            session.add(GalleryImage(id=101, category='sky', url='https://example.org/new'))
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
            session.add_all(GalleryImage(id=i, category='海%_', owner_id=self.owner,
                                         url=f'https://example.org/{i}') for i in expected)
            session.add(GalleryImage(id=1, category='海%_', url='https://example.org/other'))
            session.add(GalleryImage(id=2147483647, category='海ab', owner_id=self.owner,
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

    @patch('backend.web_image.httpx.post')
    def test_upload(self, publish):
        os.environ['SEE_API_KEY'] = 'test'
        self.assertEqual(self.client.post(self.path.replace('true', 'false')).status_code, 400)
        self.assertEqual(self.client.post(self.path, content=b'invalid').status_code, 422)
        self.assertEqual(self.client.post(self.path, content=b'x' * 8388609).status_code, 413)
        publish.assert_not_called()
        source = BytesIO()
        exif = Image.Exif()
        exif[315] = 'private name'
        Image.new('RGB', (10, 8)).save(source, 'JPEG', exif=exif)
        url = 'https://example.org/photo.webp'
        publish.return_value = httpx.Response(200, json={'success': True, 'data': {'url': url}})
        self.assertEqual(self.client.post(self.path, content=source.getvalue()).status_code, 201)
        name, content, mime = publish.call_args.kwargs['files']['smfile']
        self.assertRegex(name, r'^[0-9a-f]{24}\.webp$')
        self.assertEqual(mime, 'image/webp')
        with Image.open(BytesIO(content)) as photo:
            self.assertEqual(photo.format, 'WEBP')
            self.assertFalse(photo.getexif())
        self.assertEqual(self.client.get('/api/image?mine=true').json()['items'][0]['url'], url)
        publish.return_value = httpx.Response(200, json={'success': False, 'message': REPEATED + url})
        self.assertEqual(self.client.post(self.path, content=source.getvalue()).status_code, 409)
