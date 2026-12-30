import base64
import unittest
from io import BytesIO
from unittest.mock import patch

import httpx
from mcp import MCPError, types
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image
from sqlalchemy import create_engine, insert
from sqlalchemy.pool import StaticPool

from backend.database import Base
from backend.gallery import GalleryImage
from backend.identity import User
from backend.mcp_gallery import _download, register

URL = 'https://i.loli.net/test.png'


class GalleryTools(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
        self.addCleanup(engine.dispose)
        self.engine = engine
        tables = [Base.metadata.tables[m.__tablename__] for m in (User, GalleryImage)]
        Base.metadata.create_all(engine, tables=tables)
        with engine.begin() as db:
            db.execute(insert(GalleryImage), [
                dict(category='Sky%', url=URL, review_status='legacy'),
                dict(category='skyline', url='https://example.org/x', review_status='approved'),
                dict(category='待审核', url='https://i.loli.net/pending.png', review_status='pending'),
                dict(category='未通过', url='https://i.loli.net/rejected.png', review_status='rejected'),
            ])
        self.server = MCPServer('test')
        register(self.server, engine)
        self.transport = self.enterContext(patch('backend.mcp_gallery.httpx.AsyncHTTPTransport'))
        self.send = self.transport.return_value.__aenter__.return_value.handle_async_request

    async def call(self, name, args):
        result = await self.server.call_tool(name, args)
        assert isinstance(result, types.CallToolResult)
        self.assertFalse(result.is_error, result.content)
        return result

    async def test_filters_and_metadata(self):
        call = self.call
        expected = {'id': 1, 'category': 'Sky%', 'url': URL}
        for args in ({'keyword': '%'}, {'keyword': 'SKY', 'before': 2}, {'category': 'Sky%'}):
            result = await call('gallery_search', args)
            self.assertEqual(result.structured_content, {'result': [expected]})
        self.assertEqual((await call('gallery_random', {'category': 'Sky%'})).structured_content, expected)
        self.assertEqual((await call('gallery_image', {'image_id': 1})).structured_content, expected)
        self.transport.assert_not_called()

    async def test_unpublished_images_are_missing_even_by_id_and_preview(self):
        approved = {'id': 2, 'category': 'skyline', 'url': 'https://example.org/x'}
        result = await self.call('gallery_search', {})
        self.assertEqual(result.structured_content, {'result': [approved, {'id': 1, 'category': 'Sky%', 'url': URL}]})
        self.assertEqual((await self.call('gallery_image', {'image_id': 2})).structured_content, approved)
        self.assertEqual((await self.call('gallery_random', {'category': 'skyline'})).structured_content, approved)
        for image_id, category in [(3, '待审核'), (4, '未通过')]:
            with self.subTest(image_id=image_id):
                result = await self.call('gallery_search', {'category': category})
                self.assertEqual(result.structured_content, {'result': []})
                with self.assertRaisesRegex(MCPError, 'Image not found'):
                    await self.server.call_tool('gallery_random', {'category': category})
                for preview in (False, True):
                    with self.assertRaisesRegex(MCPError, 'Image not found'):
                        await self.server.call_tool('gallery_image', {'image_id': image_id, 'include_image': preview})
        self.transport.assert_not_called()

    async def test_bounds(self):
        for name, args in [('gallery_search', {'limit': 25}), ('gallery_search', {'before': 0}),
                           ('gallery_random', {'category': 'x' * 33}), ('gallery_image', {'image_id': 99}),
                           ('gallery_image', {'image_id': 2, 'include_image': True})]:
            with self.assertRaises((ToolError, MCPError)):
                await self.server.call_tool(name, args)
        self.transport.assert_not_called()

    async def test_preview(self):
        body = BytesIO()
        Image.new('RGB', (20, 10), 'red').save(body, 'PNG')
        self.send.return_value = httpx.Response(200, stream=httpx.ByteStream(body.getvalue()))
        result = await self.call('gallery_image', {'image_id': 1, 'include_image': True})
        preview = result.content[1]
        assert isinstance(preview, types.ImageContent)
        with Image.open(BytesIO(base64.b64decode(preview.data))) as image:
            self.assertEqual((image.format, image.size), ('JPEG', (20, 10)))
        self.assertEqual(str(self.send.call_args.args[0].url), URL)
        uploaded = 'https://i.see.you/2026/12/abc-123.webp'
        self.send.return_value = httpx.Response(200, stream=httpx.ByteStream(body.getvalue()))
        self.assertIsInstance(await _download(uploaded), types.ImageContent)
        self.assertEqual(str(self.send.call_args.args[0].url), uploaded)

    async def test_animation_is_marked_and_only_first_frame_is_returned(self):
        engine = self.engine
        with engine.begin() as db:
            db.execute(insert(GalleryImage).values(
                id=5, category='动画', url='https://i.see.you/clip.webp', review_status='approved', frame_count=2))
        body = BytesIO()
        first, second = (Image.new('RGB', (10, 8), color) for color in ('red', 'blue'))
        first.save(body, 'WEBP', save_all=True, append_images=[second], duration=100, lossless=True)
        self.send.return_value = httpx.Response(200, stream=httpx.ByteStream(body.getvalue()))
        result = await self.call('gallery_image', {'image_id': 5, 'include_image': True})
        self.assertTrue(result.structured_content['is_animated'])
        self.assertEqual(result.structured_content['frame_count'], 2)
        preview = result.content[1]
        assert isinstance(preview, types.ImageContent)
        with Image.open(BytesIO(base64.b64decode(preview.data))) as poster:
            self.assertEqual(poster.format, 'JPEG')
            pixel = poster.getpixel((5, 4))
            assert isinstance(pixel, tuple)
            red, _, blue = pixel
            self.assertGreater(red, blue)

    async def test_download_limits(self):
        for url in ('http://i.loli.net/x', 'https://a@i.loli.net/x', 'https://i.loli.net/../x',
                    'https://i.see.you.evil.invalid/x', 'https://i.see.you/../x', 'https://i.see.you/x?token=y',
                    'https://i.loli.net.evil.invalid/x', 'https://gallery.invalid/x'):
            with self.assertRaises(ValueError):
                await _download(url)
        self.transport.assert_not_called()
        for status, data in [(302, b''), (200, b'bad'), (200, b'12345')]:
            self.send.return_value = httpx.Response(status, stream=httpx.ByteStream(data), headers={'Location': URL})
            with patch('backend.mcp_gallery.MAX_BYTES', 4), self.assertRaises((ValueError, OSError)):
                await _download(URL)
        self.assertEqual(self.send.await_count, 3)
        body = BytesIO()
        Image.new('1', (4001, 4000)).save(body, 'PNG')
        self.send.return_value = httpx.Response(200, stream=httpx.ByteStream(body.getvalue()))
        with self.assertRaises(ValueError):
            await _download('https://i.see.you/oversized.png')
        self.send.side_effect = TimeoutError(URL)
        with self.assertRaises(MCPError) as error:
            await self.server.call_tool('gallery_image', {'image_id': 1, 'include_image': True})
        self.assertNotIn(URL, str(error.exception))
