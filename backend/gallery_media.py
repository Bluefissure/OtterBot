import struct
from collections.abc import Iterator
from dataclasses import dataclass
from fractions import Fraction
from io import BytesIO
from zlib import crc32

from fastapi import HTTPException
from PIL import Image, ImageOps, PngImagePlugin, WebPImagePlugin

LIMIT = 8 * 1024 * 1024
MAX_FRAMES = 150
INVALID = "图片损坏或格式不支持，请使用 JPG、PNG、GIF 或 WebP。"


@dataclass(frozen=True, slots=True)
class Media:
    content: bytes
    width: int
    height: int
    frame_count: int
    duration_ms: int


def _check_size(width: int, height: int, count: int = 1) -> None:
    pixels = width * height
    if not pixels or max(width, height) > 16383:
        raise HTTPException(422, "图片宽高须为 1 至 16383 像素。")
    if count > MAX_FRAMES:
        raise HTTPException(422, "动图不能超过 150 帧。")
    if count > 1:
        if pixels > 1_000_000 or pixels * count > 20_000_000:
            raise HTTPException(422, "动图每帧不能超过 100 万像素，总计不能超过 2000 万像素。")
    elif pixels > 16_000_000:
        raise HTTPException(422, "静态图片不能超过 1600 万像素。")


# Inspect animation headers before Pillow allocates canvases or decodes any frames.
# GIF can enlarge its logical screen (and allocate disposal buffers) even on open.
def _gif(data: memoryview) -> list[int]:
    width, height, flags = struct.unpack_from("<HHB", data, 6)
    _check_size(width, height)
    pos = 13 + (3 << ((flags & 7) + 1) if flags & 128 else 0)
    delays = []
    delay = 100  # No graphic control extension: use the browser playback default.
    while data[pos] != 0x3B:
        if data[pos] == 0x21:  # Extension
            if data[pos + 1] == 0xF9:
                if data[pos + 2] != 4 or data[pos + 7] != 0:
                    raise ValueError
                delay = struct.unpack_from("<H", data, pos + 4)[0] * 10
            pos += 2
        elif data[pos] == 0x2C:  # Image descriptor, optional palette, LZW code size
            x, y, w, h, flags = struct.unpack_from("<HHHHB", data, pos + 1)
            if not w or not h or x + w > width or y + h > height:
                raise ValueError
            delays.append(delay)
            _check_size(width, height, len(delays))
            delay = 100
            pos += 11 + (3 << ((flags & 7) + 1) if flags & 128 else 0)
        else:
            raise ValueError
        while length := data[pos]:
            pos += 1 + length
        pos += 1
    if not delays:
        raise ValueError
    return delays


def _png(data: memoryview) -> list[Fraction]:
    width, height = struct.unpack_from(">II", data, 16)
    _check_size(width, height)
    count = 0
    delays = []
    pos = 8
    while True:
        length, kind = struct.unpack_from(">I4s", data, pos)
        start = pos + 8
        end = start + length
        if struct.unpack_from(">I", data, end)[0] != crc32(data[pos + 4:end]):
            raise ValueError
        if kind == b"IHDR":
            if pos != 8 or length != 13:
                raise ValueError
        elif kind == b"acTL":
            if count or length != 8:
                raise ValueError
            count = struct.unpack_from(">I", data, start)[0]
            if not count:
                raise ValueError
            _check_size(width, height, count)
        elif kind == b"fcTL":
            if length != 26 or len(delays) >= count:
                raise ValueError
            w, h, x, y, num, den, dispose, blend = struct.unpack_from(">IIIIHHBB", data, start + 4)
            if not w or not h or x + w > width or y + h > height:
                raise ValueError
            if dispose > 2 or blend > 1:
                raise ValueError
            delays.append(Fraction(1000 * num, den or 100))
        elif kind == b"IEND":
            if len(delays) != count:
                raise ValueError
            return delays
        pos = end + 4


def _webp(data: memoryview) -> list[int]:
    # Pillow 13's WebP decoder allocates the canvas inside Image.open().
    size = WebPImagePlugin._get_size(bytes(data[:30]))
    if not size or struct.unpack_from("<I", data, 4)[0] + 8 != len(data):
        raise ValueError
    _check_size(*size)
    delays = []
    pos = 12
    while pos < len(data):
        kind, length = struct.unpack_from("<4sI", data, pos)
        if kind == b"ANMF":
            if length < 16:
                raise ValueError
            delays.append(int.from_bytes(data[pos + 20:pos + 23], "little"))
            _check_size(*size, len(delays))
        pos += 8 + length + (length & 1)
    if pos != len(data):
        raise ValueError
    return delays


def _timing(body: BytesIO) -> list[int]:
    with body.getbuffer() as data:
        if len(data) > LIMIT:
            raise HTTPException(413, "图片大小不能超过 8 MiB。")
        if data[:6] in (b"GIF87a", b"GIF89a"):
            delays = _gif(data)
        elif data[:8] == b"\x89PNG\r\n\x1a\n":
            delays = _png(data)
        elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            delays = _webp(data)
        else:
            return []
    if len(delays) <= 1:
        return []
    # APNG delays can be rational. Round timestamps, not individual delays.
    total = 0
    times = [0]
    for delay in delays:
        total += delay
        if total > 15_000:
            raise HTTPException(422, "动图每轮播放不能超过 15 秒。")
        times.append(round(total))
    return times


def _frames(source: Image.Image, first: int, count: int) -> Iterator[Image.Image]:
    if not isinstance(source, PngImagePlugin.PngImageFile) or not source.is_animated:
        for index in range(count):
            source.seek(index)
            source.load()  # GIF and WebP decoders apply disposal before the next frame.
            yield source
        return

    # The APNG poster isn't a playback frame or a background. Decode each patch
    # without Pillow's masked paste (which also multiplies partial alpha).
    canvas = Image.new("RGBA", source.size)
    for index in range(first, first + count):
        source.seek(index)
        blend = source.blend_op
        source.blend_op = PngImagePlugin.Blend.OP_SOURCE
        source.load()
        box = source.info["bbox"]
        patch = source.crop(box).convert("RGBA")
        previous = canvas.crop(box) if source.dispose_op == PngImagePlugin.Disposal.OP_PREVIOUS else None
        if blend == PngImagePlugin.Blend.OP_OVER:
            canvas.alpha_composite(patch, box[:2])
        else:
            canvas.paste(patch, box)
        yield canvas
        if previous is not None:
            canvas.paste(previous, box)
        elif source.dispose_op == PngImagePlugin.Disposal.OP_BACKGROUND:
            canvas.paste((0, 0, 0, 0), box)


def _still(image: Image.Image, *, lossless: bool) -> bytes:
    if image.mode not in ("RGB", "RGBA"):
        image = image.convert("RGBA" if image.has_transparency_data else "RGB")
    out = BytesIO()
    image.save(out, "WEBP", lossless=lossless, quality=90, method=1 if lossless else 4,
               exif=b"", icc_profile=b"", xmp=b"")
    return out.getvalue()


def _animate(source: Image.Image, first: int, times: list[int]) -> bytes:
    loop = source.info.get("loop", 1)
    # Netscape GIF counts repeats after the initial play. WebP counts plays.
    if source.format == "GIF" and source.info.get("loop"):
        loop += 1
    if loop > 65535:
        raise HTTPException(422, "动图循环次数不能超过 65535。")
    # Mux independent full-canvas VP8L frames. Pillow's save_all encoder can
    # merge identical frames, invalidating the reviewer's frame indices.
    size = (source.width - 1).to_bytes(3, "little") + (source.height - 1).to_bytes(3, "little")
    out = BytesIO()
    out.write(b"RIFF\0\0\0\0WEBP")
    out.write(struct.pack("<4sII", b"VP8X", 10, 0x12) + size)  # alpha + animation
    out.write(struct.pack("<4sIIH", b"ANIM", 6, 0, loop))
    for i, image in enumerate(_frames(source, first, len(times) - 1)):
        payload = memoryview(_still(image, lossless=True))[12:]
        duration = times[i + 1] - times[i]
        out.write(struct.pack("<4sI", b"ANMF", 16 + len(payload)))
        out.write(bytes(6) + size + duration.to_bytes(3, "little") + b"\x02")  # replace, no blend
        out.write(payload)
        if out.tell() > LIMIT:
            raise HTTPException(413, "转换后的图片不能超过 8 MiB。")
    riff_size = out.tell() - 8
    out.seek(4)
    out.write(struct.pack("<I", riff_size))
    return out.getvalue()


def convert(body: BytesIO) -> Media:
    try:
        times = _timing(body)
        count = len(times) - 1 if times else 1
        with Image.open(body, formats=("JPEG", "PNG", "GIF", "WEBP")) as source:
            first = int(getattr(source, "default_image", False))
            _check_size(*source.size, count)
            if getattr(source, "n_frames", 1) != count + first:
                raise ValueError
            if times:
                return Media(_animate(source, first, times), *source.size, count, times[-1])
            image = next(_frames(source, first, 1))
            ImageOps.exif_transpose(image, in_place=True)
            content = _still(image, lossless=False)
            if len(content) > LIMIT:
                raise HTTPException(413, "转换后的图片不能超过 8 MiB。")
            return Media(content, *image.size, 1, 0)
    except (OSError, ValueError, SyntaxError, EOFError, IndexError, KeyError, OverflowError,
            struct.error, Image.DecompressionBombError):
        raise HTTPException(422, INVALID) from None


def frame(content: bytes, index: int) -> bytes:
    with Image.open(BytesIO(content), formats=("WEBP",)) as source:
        if not 0 <= index < getattr(source, "n_frames", 1):
            raise HTTPException(404, "图片帧不存在。")
        source.seek(index)
        return _still(source, lossless=True)
