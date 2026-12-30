import re
import struct
from dataclasses import dataclass
from io import BytesIO
from zlib import crc32

from fastapi import HTTPException
from PIL import GifImagePlugin, Image, WebPImagePlugin

LIMIT = 8 * 1024 * 1024
MAX_FRAMES = 300
MAX_PIXELS = 2_500_000
TOTAL_PIXELS = 100_000_000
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
    # Even discarded frames must be decoded to apply disposal and partial updates.
    if count > 1:
        if count > 600 or pixels > 5_000_000 or pixels * count > 200_000_000:
            raise HTTPException(422, "动图超出自动压缩范围（600 帧、每帧 500 万像素、总计 2 亿像素），请先压缩。")
    elif pixels > 16_000_000:
        raise HTTPException(422, "静态图片不能超过 1600 万像素。")


# Inspect animation headers before Pillow allocates canvases or decodes any frames.
# GIF can enlarge its logical screen (and allocate disposal buffers) even on open.
def _gif(data: memoryview) -> tuple[list[int], bytes | None]:
    width, height, flags = struct.unpack_from("<HHB", data, 6)
    _check_size(width, height)
    pos = 13 + (3 << ((flags & 7) + 1) if flags & 128 else 0)
    delays = []
    delay = 100
    clean = BytesIO()
    keep = 0
    while data[pos] != 0x3B:
        start = pos
        strip = False
        if data[pos] == 0x21:
            if data[pos + 1] == 0xF9:
                if data[pos + 2] != 4 or data[pos + 7] != 0:
                    raise ValueError
                delay = struct.unpack_from("<H", data, pos + 4)[0] * 10
            else:
                # Preserve only standard looping instructions, not comments or application metadata.
                strip = not (data[pos:pos + 16] == b"\x21\xff\x0bNETSCAPE2.0\x03\x01"
                             and data[pos + 18] == 0)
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
        if strip:
            clean.write(data[keep:start])
            keep = pos
    if not delays:
        raise ValueError
    if keep or pos + 1 != len(data):
        clean.write(data[keep:pos + 1])
        return delays, clean.getvalue()
    return delays, None


def media_type(content: bytes) -> str:
    if content.startswith(b"GIF"):
        return "image/gif"
    if content.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if content.startswith(b"\x89PNG"):
        return "image/png"
    if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return "image/webp"
    raise ValueError("Unknown gallery file format")


def _animation(source: Image.Image, delays: list[int], body: BytesIO) -> Media:
    duration = sum(delays)
    if duration > 20_000:
        raise HTTPException(422, "动图每轮播放不能超过 20 秒。")
    scale = min(1.0, (MAX_PIXELS / (source.width * source.height)) ** 0.5)
    width, height = max(1, int(source.width * scale)), max(1, int(source.height * scale))
    count = min(len(delays), MAX_FRAMES, TOTAL_PIXELS // (width * height))
    if count == len(delays) and scale == 1:
        # Validate every frame, but keep original palettes, disposal and compressed pixels.
        for index in range(count):
            source.seek(index)
            source.load()
        return Media(body.getvalue(), width, height, count, duration)

    # Decode intervening frames for disposal. Only encode selected full canvases.
    indices = [i * (len(delays) - 1) // (count - 1) for i in range(count)] + [len(delays)]
    out = BytesIO()
    for n, index in enumerate(indices[:-1]):
        source.seek(index)
        rgba = source.convert("RGBA")
        if rgba.size != (width, height):
            rgba = rgba.resize((width, height), Image.Resampling.BILINEAR)
        tile = rgba.convert("RGB").quantize(colors=255, method=Image.Quantize.FASTOCTREE)
        tile.putpalette((tile.getpalette() or [])[:765] + [0, 0, 0])
        tile.paste(255, mask=rgba.getchannel("A").point(lambda a: 255 if a < 128 else 0))
        if not n:
            header = {"background": 255, "transparency": 255}
            if "loop" in source.info:
                header["loop"] = source.info["loop"]
            out.writelines(GifImagePlugin._get_global_header(tile, header))
        GifImagePlugin._write_frame_data(out, tile, (0, 0), {
            "duration": sum(delays[index:indices[n + 1]]), "disposal": 2,
            "transparency": 255, "include_color_table": n > 0,
        })
        if out.tell() >= LIMIT:
            raise HTTPException(413, "GIF 自动压缩后仍超过 8 MiB，请缩小尺寸或缩短时长。")
    out.write(b";")
    return Media(out.getvalue(), width, height, count, duration)


# Skip escaped bytes and restart markers inside each JPEG scan, including progressive scans.
_SCAN_END = re.compile(rb"\xff[^\x00\xff\xd0-\xd7]")


def _jpeg(data: bytes, orientation: bytes) -> bytes:
    out = BytesIO()
    pos = keep = 2
    while True:
        start = pos
        if data[pos] != 255:
            raise ValueError
        while data[pos] == 255:
            pos += 1
        marker = data[pos]
        pos += 1
        if marker == 0xD9:
            if keep == 2 and pos == len(data):
                return data
            out.write(memoryview(data)[keep:pos])
            return b"\xff\xd8" + out.getvalue()
        length = struct.unpack_from(">H", data, pos)[0]
        end = pos + length
        if length < 2 or end > len(data):
            raise ValueError
        # Keep ICC and decoder hints, but discard APP metadata, thumbnails and comments.
        if marker == 0xFE or 0xE0 <= marker <= 0xEF:
            payload = pos + 2
            if marker == 0xE2 and data.startswith(b"ICC_PROFILE\0", payload, end):
                pass
            elif marker == 0xEE and length == 14 and data.startswith(b"Adobe", payload, end):
                pass
            elif marker == 0xE0 and length == 16 and data.startswith(b"JFIF\0", payload, end):
                pass
            else:
                out.write(memoryview(data)[keep:start])
                if orientation and marker == 0xE1 and data.startswith(b"Exif\0\0", payload, end):
                    out.write(b"\xff\xe1" + struct.pack(">H", len(orientation) + 2) + orientation)
                    orientation = b""
                keep = end
        pos = end
        if marker == 0xDA:
            match = _SCAN_END.search(data, pos)
            if not match:
                raise ValueError
            pos = match.start()


def _chunks(data: bytes, orientation: bytes, *, png: bool) -> bytes:
    pos = 8 if png else 12
    keep = 0
    out = BytesIO()
    while pos < len(data):
        if png:
            size, kind = struct.unpack_from(">I4s", data, pos)
            end = pos + 12 + size
        else:
            kind, size = struct.unpack_from("<4sI", data, pos)
            end = pos + 8 + size + (size & 1)
        if end > len(data):
            raise ValueError
        if png and kind == b"IEND":
            pos = end
            break
        if kind in (b"eXIf", b"EXIF", b"XMP ", b"tEXt", b"zTXt", b"iTXt", b"tIME"):
            out.write(memoryview(data)[keep:pos])
            keep = end
        pos = end
    if not keep and pos == len(data) and not orientation:
        return data
    if png:
        if data[pos - 8:pos - 4] != b"IEND":
            raise ValueError
        out.write(memoryview(data)[keep:pos])
        if not orientation:
            return out.getvalue()
        # Put the replacement eXIf immediately after IHDR, before compressed pixels.
        tiff = orientation[6:]
        chunk = struct.pack(">I", len(tiff)) + b"eXIf" + tiff
        content = out.getvalue()
        return content[:33] + chunk + struct.pack(">I", crc32(chunk[4:])) + content[33:]
    out.write(memoryview(data)[keep:pos])
    if orientation:
        out.write(struct.pack("<4sI", b"EXIF", len(orientation)) + orientation)
    if data[12:16] == b"VP8X":
        out.seek(20)
        out.write(bytes([(data[20] & ~0x0C) | (8 if orientation else 0)]))
    with out.getbuffer() as buf:
        struct.pack_into("<I", buf, 4, len(buf) - 8)
    return out.getvalue()


def _private_static(source: Image.Image, data: bytes) -> Media:
    width, height = source.size
    direction = source.getexif().get(274)
    orientation = b""
    if isinstance(direction, int) and 2 <= direction <= 8:
        exif = Image.Exif()
        exif[274] = direction
        orientation = exif.tobytes()
        if direction >= 5:
            width, height = height, width
    if source.format == "JPEG":
        data = _jpeg(data, orientation)
    elif source.format in ("PNG", "WEBP"):
        data = _chunks(data, orientation, png=source.format == "PNG")
    if len(data) > LIMIT:
        raise HTTPException(413, "处理后的图片不能超过 8 MiB。")
    return Media(data, width, height, 1, 0)


def convert(body: BytesIO) -> Media:
    try:
        delays = []
        cleaned = None
        with body.getbuffer() as data:
            if len(data) > LIMIT:
                raise HTTPException(413, "图片大小不能超过 8 MiB。")
            if data[:6] in (b"GIF87a", b"GIF89a"):
                delays, cleaned = _gif(data)
            elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
                size = WebPImagePlugin._get_size(bytes(data[:30]))
                if not size or struct.unpack_from("<I", data, 4)[0] + 8 != len(data):
                    raise ValueError
                _check_size(*size)
                if data[12:16] == b"VP8X" and data[20] & 2:
                    raise HTTPException(422, "动图仅支持 GIF，不支持动态 WebP。")
        if cleaned is not None:
            body = BytesIO(cleaned)
        with Image.open(body, formats=("JPEG", "PNG", "GIF", "WEBP")) as source:
            if source.format == "PNG" and getattr(source, "custom_mimetype", None) == "image/apng":
                raise HTTPException(422, "动图仅支持 GIF，不支持 APNG。")
            if getattr(source, "n_frames", 1) != (len(delays) or 1):
                raise ValueError
            _check_size(*source.size, len(delays) or 1)
            if len(delays) > 1:
                return _animation(source, delays, body)
            source.load()
            return _private_static(source, body.getvalue())
    except (OSError, ValueError, SyntaxError, EOFError, IndexError, KeyError, OverflowError,
            struct.error, Image.DecompressionBombError):
        raise HTTPException(422, INVALID) from None


def frame(content: bytes, index: int) -> bytes:
    with Image.open(BytesIO(content), formats=("GIF", "WEBP", "JPEG", "PNG")) as source:
        count = getattr(source, "n_frames", 1)
        if not 0 <= index < count:
            raise HTTPException(404, "图片帧不存在。")
        if count == 1:
            return content
        source.seek(index)
        out = BytesIO()
        source.convert("RGBA").save(out, "PNG", compress_level=1)
        return out.getvalue()
