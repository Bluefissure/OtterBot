import struct
import unittest
from io import BytesIO
from unittest.mock import patch
from zlib import crc32

from fastapi import HTTPException
from PIL import Image

from backend.gallery_media import LIMIT, convert, frame


def encode(fmt, *images, **kwargs):
    body = BytesIO()
    if len(images) > 1:
        kwargs.update(save_all=True, append_images=images[1:])
    images[0].save(body, fmt, **kwargs)
    return body


def png_chunk(kind, content):
    return struct.pack('>I', len(content)) + kind + content + struct.pack('>I', crc32(kind + content))


class MediaTests(unittest.TestCase):
    def rejected(self, body, detail='', code=422):
        with self.assertRaises(HTTPException) as caught:
            convert(body)
        self.assertEqual(caught.exception.status_code, code)
        self.assertIn(detail, caught.exception.detail)

    def test_static_formats_strip_metadata_and_apply_orientation(self):
        exif = Image.Exif()
        exif[274] = 6
        exif[315] = 'private name'
        for fmt in ('JPEG', 'PNG', 'WEBP', 'GIF'):
            with self.subTest(fmt=fmt):
                body = encode(fmt, Image.new('RGB', (12, 8), 'blue'), exif=exif, icc_profile=b'private profile')
                media = convert(body)
                size = (12, 8) if fmt == 'GIF' else (8, 12)
                self.assertEqual((media.width, media.height, media.frame_count, media.duration_ms), (*size, 1, 0))
                with Image.open(BytesIO(media.content)) as image:
                    self.assertEqual(image.format, 'WEBP')
                    self.assertEqual(image.size, size)
                    self.assertFalse(image.getexif())
                    self.assertNotIn('icc_profile', image.info)
                    self.assertNotIn('xmp', image.info)
                    with Image.open(BytesIO(frame(media.content, 0))) as still:
                        self.assertEqual(still.tobytes(), image.tobytes())

    def test_transparency_and_frame_range(self):
        for fmt in ('GIF', 'PNG', 'WEBP'):
            with self.subTest(fmt=fmt):
                image = Image.new('RGBA', (3, 2))
                image.putpixel((2, 1), (10, 20, 30, 255))
                media = convert(encode(fmt, image))
                with Image.open(BytesIO(media.content)) as result:
                    alpha = result.getchannel('A')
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
            self.assertEqual(clip.info['loop'], 1)
        for index, visible in enumerate(({0}, {0, 1}, {0, 2}, {0, 3})):
            with Image.open(BytesIO(frame(media.content, index))) as still:
                alpha = still.getchannel('A')
                self.assertEqual({x for x in range(4) if alpha.getpixel((x, 0))}, visible)

    def test_animation_timing_loop_and_lossless_random_access(self):
        images = [Image.new('RGB', (8, 6), color) for color in ('red', 'blue', 'green')]
        for fmt in ('GIF', 'PNG', 'WEBP'):
            with self.subTest(fmt=fmt):
                body = encode(fmt, *images, duration=[20, 80, 140], loop=3, lossless=True)
                media = convert(body)
                self.assertEqual((media.width, media.height, media.frame_count, media.duration_ms), (8, 6, 3, 240))
                with Image.open(BytesIO(media.content)) as clip:
                    self.assertEqual(clip.info['loop'], 4 if fmt == 'GIF' else 3)
                    self.assertEqual(getattr(clip, 'n_frames'), 3)
                    for index in (2, 0, 1):
                        clip.seek(index)
                        clip.load()
                        self.assertEqual(clip.info['duration'], [20, 80, 140][index])
                        with Image.open(BytesIO(frame(media.content, index))) as still:
                            self.assertEqual(still.format, 'WEBP')
                            self.assertEqual(getattr(still, 'n_frames'), 1)
                            self.assertEqual(still.convert('RGB').tobytes(), images[index].tobytes())

    def test_apng_excludes_poster_and_composites_partial_alpha(self):
        poster = Image.new('RGBA', (3, 2), 'red')
        blue = Image.new('RGBA', poster.size, (0, 0, 255, 128))
        overlay = Image.new('RGBA', poster.size, (0, 255, 0, 128))
        body = encode('PNG', poster, blue, overlay, default_image=True, loop=0,
                      duration=[70, 80], blend=[1, 1])
        media = convert(body)
        self.assertEqual((media.frame_count, media.duration_ms), (2, 150))
        with Image.open(BytesIO(media.content)) as clip:
            self.assertEqual(clip.info['loop'], 0)
            self.assertEqual(clip.tobytes(), blue.tobytes())
            clip.seek(1)
            self.assertEqual(clip.tobytes(), Image.alpha_composite(blue, overlay).tobytes())

    def test_apng_fractional_delays_round_cumulative_time(self):
        images = [Image.new('RGB', (2, 2), color) for color in ('red', 'blue', 'green')]
        data = bytearray(encode('PNG', *images, duration=20).getvalue())
        pos = 0
        for _ in images:
            pos = data.index(b'fcTL', pos) + 4
            struct.pack_into('>HH', data, pos + 20, 1, 60)
            data[pos - 8:pos + 30] = png_chunk(b'fcTL', data[pos:pos + 26])
        media = convert(BytesIO(data))
        self.assertEqual(media.duration_ms, 50)
        with Image.open(BytesIO(media.content)) as clip:
            for index, delay in enumerate((17, 16, 17)):
                clip.seek(index)
                clip.load()
                self.assertEqual(clip.info['duration'], delay)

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
        for w, h, count, detail in ((4001, 4000, 0, '1600 万'), (1001, 1000, 2, '100 万'),
                                    (1000, 1000, 21, '2000 万'), (1, 1, 151, '150 帧')):
            with self.subTest(w=w, count=count):
                ihdr = png_chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0))
                actl = png_chunk(b'acTL', struct.pack('>II', count, 0))
                self.rejected(BytesIO(b'\x89PNG\r\n\x1a\n' + ihdr + actl), detail)
        huge = struct.pack('<4sI4s4sII', b'RIFF', 22, b'WEBP', b'VP8X', 10, 2) + b'\xff' * 6
        self.rejected(BytesIO(huge), '16383')
        # A tiny GIF logical screen with an oversized first disposal rectangle.
        gif = b'GIF89a\x01\0\x01\0\0\0\0!\xf9\x04\x08\0\0\0\0,\0\0\0\0\xff\xff\xff\xff\0\x02\0;'
        self.rejected(BytesIO(gif))

    def test_animation_limits_are_inclusive(self):
        colors = [Image.new('RGB', (2, 2), color) for color in ('red', 'blue')]
        media = convert(encode('GIF', *(colors * 75), duration=100))
        self.assertEqual((media.frame_count, media.duration_ms), (150, 15000))
        self.rejected(encode('GIF', *(colors * 75 + colors[:1]), duration=20), '150 帧')
        for fmt in ('GIF', 'PNG', 'WEBP'):
            with self.subTest(fmt=fmt):
                self.rejected(encode(fmt, *colors, duration=[7500, 7510]), '15 秒')

    def test_rejects_both_input_and_converted_size(self):
        self.rejected(BytesIO(bytes(LIMIT + 1)), '8 MiB', 413)
        images = [Image.new('RGB', (16, 16), color) for color in ('red', 'blue')]
        body = encode('GIF', *images, duration=100)
        with patch('backend.gallery_media.LIMIT', body.tell()):
            self.rejected(body, '转换后', 413)
