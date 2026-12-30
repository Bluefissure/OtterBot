import asyncio
import hashlib
import os
import unittest
from datetime import UTC, datetime, timedelta
from io import BytesIO
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from PIL import Image
from sqlalchemy import insert, select, update
from sqlalchemy.schema import CreateSchema, DropSchema

from backend import gallery_publish as worker
from backend.config import Settings
from backend.database import Base, make_engine
from backend.gallery import GalleryImage, GalleryPendingFile, GalleryUploadAttempt
from backend.identity import User


URL = 'https://i.see.you/example.webp'


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    def test_provider_contract(self):
        for status in ({'code': 200}, {'code': 0}, {'success': True}):
            response = httpx.Response(200, json={**status, 'data': {'url': URL}})
            self.assertEqual(worker._uploaded(response), URL)
        for status in ({'code': -1}, {'code': False}, {'code': 200, 'success': False}):
            with self.assertRaises(worker._PublishError):
                worker._uploaded(httpx.Response(200, json={**status, 'data': {'url': URL}}))
        for status_code in (401, 403, 413, 429):
            with self.assertRaises(worker._PublishError):
                worker._uploaded(httpx.Response(status_code))
        for url in ('http://i.see.you/file', 'https://user@i.see.you/file', 'https://', 'https://i.see.you/' + 'x' * 1024):
            with self.assertRaises(worker._PublishError):
                worker._uploaded(httpx.Response(200, json={'code': 200, 'data': {'url': url}}))

    async def test_animation_requires_identical_bytes_on_exact_host_without_auth_or_redirect(self):
        out = BytesIO()
        still = Image.new('RGB', (2, 2), 'red')
        still.save(out, 'WEBP', save_all=True, append_images=[Image.new('RGB', (2, 2), 'blue')], duration=150)
        animated = out.getvalue()
        job = worker._Job(1, uuid4(), hashlib.sha256(animated).hexdigest(), len(animated), True, False)
        calls = []

        def serve(request):
            calls.append(request)
            return response

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            for url in ('https://i.see.you.invalid/a', 'https://i.see.you:444/a', 'https://127.0.0.1/a'):
                with self.assertRaises(worker._PublishError):
                    await worker._verify(client, url, job)
            self.assertFalse(calls)
            response = httpx.Response(200, content=animated)
            await worker._verify(client, URL, job)
            self.assertNotIn('Authorization', calls[0].headers)
            out = BytesIO()
            still.save(out, 'WEBP')
            for response in (httpx.Response(200, content=out.getvalue()), httpx.Response(200, content=animated + b'x'),
                             httpx.Response(200, content=b'x' * len(animated)),
                             httpx.Response(302, headers={'Location': 'http://127.0.0.1/'})):
                with self.assertRaises(worker._PublishError):
                    await worker._verify(client, URL, job)
            self.assertEqual(len(calls), 5)


@unittest.skipUnless(os.getenv('OTTERBOT_TEST_POSTGRES') == '1', 'Requires isolated PostgreSQL')
class GalleryWorkerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = make_engine(Settings())
        self.addCleanup(engine.dispose)
        schema = 'gallery_worker_' + uuid4().hex
        with engine.begin() as db:
            db.execute(CreateSchema(schema))
        self.addCleanup(self.drop_schema, engine, schema)
        self.engine = engine.execution_options(schema_translate_map={None: schema})
        models = (User, GalleryImage, GalleryPendingFile, GalleryUploadAttempt)
        Base.metadata.create_all(self.engine, tables=[Base.metadata.tables[m.__tablename__] for m in models])
        self.enterContext(patch.dict(os.environ, SEE_API_KEY='test'))
        self.now = datetime.now(UTC)

    @staticmethod
    def drop_schema(engine, schema):
        with engine.begin() as db:
            db.execute(DropSchema(schema, cascade=True))

    def enqueue(self, image_id, *, status='publishing', expired=False, frames=1):
        out = BytesIO()
        first = Image.new('RGB', (4, 4), (image_id, 0, 0))
        if frames > 1:
            first.save(out, 'GIF', save_all=True, append_images=[Image.new('RGB', (4, 4), 'blue')], duration=100)
        else:
            first.save(out, 'WEBP', lossless=True)
        content = out.getvalue()
        with self.engine.begin() as db:
            db.execute(insert(GalleryImage).values(id=image_id, category='sky', review_status=status,
                                                   frame_count=frames, reviewed_by=uuid4()))
            db.execute(insert(GalleryPendingFile).values(
                image_id=image_id, content=content, size_bytes=len(content), sha256=hashlib.sha256(content).hexdigest(),
                expires_at=self.now + timedelta(days=-1 if expired else 1)))
        return content

    def state(self, image_id):
        with self.engine.connect() as db:
            return db.execute(select(GalleryImage.review_status, GalleryImage.url, GalleryImage.review_version,
                                     GalleryPendingFile.content, GalleryPendingFile.error)
                              .outerjoin(GalleryPendingFile).where(GalleryImage.id == image_id)).one()

    async def test_two_lifespans_share_three_slots_and_isolate_job_failures(self):
        app = FastAPI()
        app.state.engine = self.engine
        contents = [self.enqueue(i) for i in range(1, 5)]
        self.enqueue(5, status='pending')
        with self.engine.begin() as db:
            db.execute(insert(GalleryImage).values(id=6, category='import', url=URL, review_status='legacy'))
        started, release = asyncio.Event(), asyncio.Event()
        requests = []

        async def serve(request):
            body = await request.aread()
            index = next(i for i, data in enumerate(contents, 1) if data in body)
            requests.append(index)
            if len(requests) == 3:
                started.set()
            await release.wait()
            if index == 1:
                return httpx.Response(403, text='private provider error')
            return httpx.Response(200, json={'code': 200, 'data': {'url': f'{URL}/{index}'}})

        client = httpx.AsyncClient
        self.enterContext(patch.object(worker, 'POLL_SECONDS', 0.02))
        self.enterContext(patch.object(httpx, 'AsyncClient', side_effect=lambda **kw: client(
            transport=httpx.MockTransport(serve), **kw)))
        async with asyncio.timeout(5), worker.gallery_lifespan(app), worker.gallery_lifespan(app):
            await started.wait()
            self.assertEqual(worker._claim(self.engine), [])
            self.assertCountEqual(requests, [1, 2, 3])
            self.assertEqual(self.state(1)[:4], ('publishing', None, 0, contents[0]))
            release.set()
            while any(self.state(i)[0] == 'publishing' for i in range(1, 5)):
                await asyncio.sleep(0.01)
        self.assertCountEqual(requests, [1, 2, 3, 4])
        self.assertEqual(self.state(1)[:4], ('failed', None, 1, contents[0]))
        self.assertNotIn('private', self.state(1)[4])
        for i in range(2, 5):
            self.assertEqual(self.state(i), ('approved', f'{URL}/{i}', 1, None, None))
        self.assertEqual(self.state(5)[0], 'pending')
        self.assertEqual(self.state(6)[:2], ('legacy', URL))

    async def test_uncertain_upload_and_retry_only_use_authenticated_exact_filename(self):
        content = self.enqueue(1)
        filename = hashlib.sha256(content).hexdigest()[:24] + '.webp'
        calls = []

        async def serve(request):
            self.assertEqual(request.headers['Authorization'], 'test')
            calls.append(request.method)
            if request.method == 'POST':
                self.assertEqual(str(request.url), 'https://s.ee/api/v1/file/upload')
                body = await request.aread()
                self.assertIn(filename.encode(), body)
                self.assertIn(b'image/webp', body)
                self.assertIn(content, body)
                raise httpx.ReadTimeout('private diagnostic')
            self.assertEqual(str(request.url), 'https://s.ee/api/v1/files?page=1')
            return httpx.Response(200, json={'code': 0, 'data': files})

        files = [{'filename': 'other.webp', 'url': URL + '/other'}]
        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            first, = worker._claim(self.engine)
            await worker._deliver(self.engine, client, first)
            self.assertEqual(self.state(1), ('failed', None, 1, content, worker.UNCERTAIN))
            self.assertEqual(worker._claim(self.engine), [])
            with self.engine.begin() as db:
                db.execute(update(GalleryImage).values(review_status='publishing'))
            files.append({'filename': filename, 'url': URL})
            second, = worker._claim(self.engine)
            await worker._deliver(self.engine, client, second)
        self.assertEqual(calls, ['POST', 'GET', 'GET'])
        self.assertEqual(self.state(1), ('approved', URL, 2, None, None))

    async def test_untrusted_duplicate_and_changed_animation_never_release_private_bytes(self):
        contents = [self.enqueue(i, frames=2) for i in (1, 2)]
        calls = []

        def serve(request):
            calls.append(request.url.host)
            if request.method == 'POST':
                return httpx.Response(200, json={'message': worker.REPEATED + URL, 'success': False})
            if request.url.host == 's.ee':
                return httpx.Response(200, json={'code': 200, 'data': files})
            self.assertNotIn('Authorization', request.headers)
            return httpx.Response(200, content=b'static')

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
            first, second = worker._claim(self.engine)
            files = []
            await worker._deliver(self.engine, client, first)
            self.assertEqual(calls, ['s.ee', 's.ee'])
            files.append({'filename': second.sha256[:24] + '.gif', 'url': URL})
            await worker._deliver(self.engine, client, second)
            self.assertEqual(calls[-1], 'i.see.you')
        for i, content in enumerate(contents, 1):
            self.assertEqual(self.state(i)[:4], ('failed', None, 1, content))

    def test_expired_claim_fails_and_fences_late_completion_even_after_retry(self):
        content = self.enqueue(1)
        first, = worker._claim(self.engine)
        with self.engine.begin() as db:
            db.execute(update(GalleryPendingFile).values(claimed_at=self.now - timedelta(minutes=5)))
        self.assertEqual(worker._claim(self.engine), [])
        self.assertEqual(self.state(1), ('failed', None, 1, content, worker.UNCERTAIN))
        with self.engine.begin() as db:
            db.execute(update(GalleryImage).values(review_status='publishing'))
        second, = worker._claim(self.engine)
        worker._finish(self.engine, first, URL)
        self.assertEqual(self.state(1)[:4], ('publishing', None, 1, content))
        worker._finish(self.engine, second, URL + '/retry')
        self.assertEqual(self.state(1), ('approved', URL + '/retry', 2, None, None))

    def test_sweep_expires_only_pending_and_cleans_old_attempts_without_key(self):
        os.environ['SEE_API_KEY'] = ''
        self.enqueue(1, status='pending', expired=True)
        self.enqueue(2, status='pending')
        self.enqueue(3, status='failed', expired=True)
        self.enqueue(4, expired=True)
        with self.engine.begin() as db:
            for i, seconds in enumerate((90, 10), 1):
                db.execute(insert(GalleryUploadAttempt).values(id=i, owner_id=uuid4(),
                                                              created_at=self.now - timedelta(seconds=seconds)))
        worker._expire(self.engine)
        self.assertEqual(self.state(1), ('expired', None, 1, None, None))
        for i, status in enumerate(('pending', 'failed', 'publishing'), 2):
            self.assertEqual(self.state(i)[0], status)
            self.assertIsNotNone(self.state(i)[3])
        with self.engine.connect() as db:
            self.assertEqual(db.scalars(select(GalleryUploadAttempt.id)).all(), [2])
