import struct
import unittest
from io import BytesIO
from unittest.mock import patch

from fastapi import HTTPException
from PIL import Image, PngImagePlugin

from backend.gallery_media import LIMIT, convert, frame


def encode(fmt, *images, **kwargs):
    body = BytesIO()
    if len(images) > 1:
        kwargs.update(save_all=True, append_images=images[1:])
    images[0].save(body, fmt, **kwargs)
    return body


class MediaTests(unittest.TestCase):
    def rejected(self, body, detail='', code=422):
        with self.assertRaises(HTTPException) as caught:
            convert(body)
        self.assertEqual(caught.exception.status_code, code)
        self.assertIn(detail, caught.exception.detail)

    def test_static_privacy_without_reencoding(self):
        exif = Image.Exif()
        exif[274] = 6
        exif[315] = 'private name'
        for fmt in ('JPEG', 'PNG', 'WEBP', 'GIF'):
            with self.subTest(fmt=fmt):
                info = PngImagePlugin.PngInfo()
                info.add_text('author', 'private name')
                info.add_text('comment', 'private name', zip=True)
                info.add_itxt('location', 'private name')
                body = encode(fmt, Image.new('RGB', (12, 8), 'blue'), exif=exif, icc_profile=b'color profile',
                              comment=b'private name', xmp=b'private name', pnginfo=info, progressive=True)
                if fmt == 'JPEG':
                    body = BytesIO(body.getvalue()[:2] + b'\xff\xed\x00\x0eprivate name' + body.getvalue()[2:])
                with patch.object(Image.Image, 'save', side_effect=AssertionError('unexpected re-encoding')):
                    media = convert(body)
                size = (12, 8) if fmt == 'GIF' else (8, 12)
                self.assertEqual((media.width, media.height, media.frame_count, media.duration_ms), (*size, 1, 0))
                self.assertNotIn(b'private name', media.content)
                with Image.open(BytesIO(media.content)) as result, Image.open(body) as original:
                    self.assertEqual(result.format, fmt)
                    self.assertEqual(result.tobytes(), original.tobytes())
                    if fmt != 'GIF':
                        self.assertEqual(dict(result.getexif()), {274: 6})
                        self.assertEqual(result.info['icc_profile'], b'color profile')
                    self.assertNotIn('comment', result.info)
                self.assertEqual(frame(media.content, 0), media.content)

    def test_transparency_and_frame_range(self):
        for fmt in ('GIF', 'PNG', 'WEBP'):
            with self.subTest(fmt=fmt):
                image = Image.new('RGBA', (3, 2))
                image.putpixel((2, 1), (10, 20, 30, 255))
                media = convert(encode(fmt, image))
                with Image.open(BytesIO(media.content)) as result:
                    alpha = result.convert('RGBA').getchannel('A')
                    self.assertEqual(alpha.getpixel((0, 0)), 0)
                    self.assertEqual(alpha.getpixel((2, 1)), 255)
        for index in (-1, 1):
            with self.assertRaises(HTTPException) as caught:
                frame(media.content, index)
            self.assertEqual(caught.exception.status_code, 404)

    def test_gif_disposal_previous_background_and_single_play(self):
        images = []
        for pos in range(4):
            image = Image.new('P', (4, 1))
            image.putpalette([0, 0, 0, 255, 0, 0, 0, 255, 0, 0, 0, 255, 255, 255, 255])
            image.putpixel((pos, 0), pos + 1)
            images.append(image)
        body = encode('GIF', *images, duration=[40, 50, 60, 70], transparency=0,
                      disposal=[1, 3, 2, 1], optimize=False)
        media = convert(body)
        self.assertEqual((media.frame_count, media.duration_ms), (4, 220))
        with Image.open(BytesIO(media.content)) as clip:
            self.assertNotIn('loop', clip.info)
        for index, visible in enumerate(({0}, {0, 1}, {0, 2}, {0, 3})):
            with Image.open(BytesIO(frame(media.content, index))) as still:
                alpha = still.getchannel('A')
                self.assertEqual({x for x in range(4) if alpha.getpixel((x, 0))}, visible)

    def test_gif_passthrough_and_unsupported_animation(self):
        images = [Image.new('RGB', (8, 6), color) for color in ('red', 'blue', 'green')]
        body = encode('GIF', *images, duration=[20, 80, 140], loop=3)
        media = convert(body)
        self.assertEqual(media.content, body.getvalue())
        self.assertEqual((media.frame_count, media.duration_ms), (3, 240))
        for fmt in ('PNG', 'WEBP'):
            self.rejected(encode(fmt, *images, duration=100), '仅支持 GIF')
        self.rejected(encode('PNG', *images, duration=100, default_image=True), '仅支持 GIF')

    def test_malformed_and_truncated(self):
        images = [Image.new('RGB', (8, 6), color) for color in ('red', 'blue')]
        for fmt in ('GIF', 'PNG', 'WEBP', 'JPEG'):
            with self.subTest(fmt=fmt):
                body = encode(fmt, *(images[:1] if fmt == 'JPEG' else images), duration=80)
                self.rejected(BytesIO(body.getvalue()[:-5]))
        self.rejected(encode('BMP', images[0]))
        self.rejected(BytesIO(b'GIF89a'))
        self.rejected(BytesIO(b'not an image'))

    def test_rejects_oversized_headers_before_decoding(self):
        # Only headers: limits must take precedence over missing pixel data.
        for w, h, count, detail in ((4001, 4000, 0, '1600 万'), (2501, 2000, 2, '500 万'),
                                    (1000, 1000, 201, '2 亿'), (1, 1, 601, '600 帧')):
            header = b'GIF89a' + struct.pack('<HHBBB', w, h, 0, 0, 0)
            self.rejected(BytesIO(header + b',\0\0\0\0\1\0\1\0\0\2\0' * count), detail)
        huge = struct.pack('<4sI4s4sII', b'RIFF', 22, b'WEBP', b'VP8X', 10, 2) + b'\xff' * 6
        self.rejected(BytesIO(huge), '16383')
        # A tiny GIF logical screen with an oversized first disposal rectangle.
        gif = b'GIF89a\x01\0\x01\0\0\0\0!\xf9\x04\x08\0\0\0\0,\0\0\0\0\xff\xff\xff\xff\0\x02\0;'
        self.rejected(BytesIO(gif))

    def test_animation_limits_are_inclusive(self):
        colors = [Image.new('RGB', (2, 2), color) for color in ('red', 'blue')]
        media = convert(encode('GIF', *(colors * 150), duration=[60] * 299 + [2060]))
        self.assertEqual((media.frame_count, media.duration_ms), (300, 20000))
        media = convert(encode('GIF', *(colors * 151), duration=50))
        self.assertEqual((media.frame_count, media.duration_ms), (300, 15100))
        with Image.open(BytesIO(frame(media.content, 299))) as last:
            self.assertEqual(last.convert('RGB').getpixel((0, 0)), (0, 0, 255))
        self.rejected(encode('GIF', *colors, duration=[10000, 10010]), '20 秒')

    def test_resize_and_drop_frames_preserve_timeline(self):
        images = [Image.new('RGBA', (80, 40), (i * 40, 0, 0, 128)) for i in range(5)]
        with patch('backend.gallery_media.MAX_PIXELS', 800), patch('backend.gallery_media.TOTAL_PIXELS', 2400):
            media = convert(encode('GIF', *images, duration=[20, 40, 60, 80, 100], loop=0))
        self.assertEqual((media.width, media.height, media.frame_count, media.duration_ms), (40, 20, 3, 300))
        with Image.open(BytesIO(media.content)) as animation:
            self.assertEqual((animation.format, animation.info['loop']), ('GIF', 0))
            for i, delay in enumerate((60, 140, 100)):
                animation.seek(i)
                animation.load()
                self.assertEqual(animation.info['duration'], delay)

    def test_rejects_both_input_and_converted_size(self):
        self.rejected(BytesIO(bytes(LIMIT + 1)), '8 MiB', 413)
        images = [Image.new('RGB', (16, 16), color) for color in ('red', 'blue')]
        body = encode('GIF', *images, duration=100)
        with patch('backend.gallery_media.LIMIT', body.tell()), patch('backend.gallery_media.MAX_PIXELS', 64):
            self.rejected(body, '压缩后', 413)
