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
        self.owner = uuid4()
        self.app.dependency_overrides[require_user] = lambda: self.owner
        self.path = '/api/image?category=sky&public_consent=true'

    def test_access_and_ownership(self):
        with session_scope(self.engine) as session:
            session.add_all(GalleryImage(category='sky', owner_id=owner, url=f'https://example.org/{n}')
                            for n, owner in enumerate([None, uuid4(), self.owner]))
        result = self.client.get('/api/image').json()
        self.assertEqual([item['mine'] for item in result['items']], [True, False, False])
        self.assertEqual(set(result['items'][0]), {'mine', 'url', 'category', 'id'})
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

    def test_cursor_with_category(self):
        with session_scope(self.engine) as session:
            session.add_all(GalleryImage(category='sky', url=f'https://example.org/{i}') for i in range(PAGE + 1))
            session.add(GalleryImage(category='other', url='https://example.org/other'))
        first = self.client.get('/api/image?category=sky').json()
        last = self.client.get(f"/api/image?category=sky&before={first['next']}").json()
        self.assertEqual([item['id'] for item in first['items'] + last['items']], list(range(PAGE + 1, 0, -1)))
        self.assertIsNone(last['next'])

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
