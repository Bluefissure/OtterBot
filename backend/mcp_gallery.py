import asyncio
import base64
import json
import re
from io import BytesIO
from typing import Annotated

import httpx
from mcp import MCPError, types
from mcp.server import MCPServer
from PIL import Image, ImageOps
from pydantic import Field
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from backend.gallery_query import one, search
from backend.import_gallery import LINK

Label = Annotated[str, Field(max_length=32)]
ImageId = Annotated[int, Field(gt=0, le=2147483647)]
MAX_BYTES = 8 * 1024 * 1024


def _preview(body: BytesIO) -> types.ImageContent:
    with Image.open(body, formats=('JPEG', 'PNG', 'WEBP')) as image:
        if image.width * image.height > 16_000_000 or getattr(image, 'is_animated', False):
            raise ValueError
        image.thumbnail((1280, 1280))
        ImageOps.exif_transpose(image, in_place=True)
        preview = image.convert('RGB')
        preview.info.clear()
        out = BytesIO()
        preview.save(out, 'JPEG', quality=85)
        return types.ImageContent(type='image', mime_type='image/jpeg',
                                  data=base64.b64encode(out.getbuffer()).decode('ascii'))


async def _download(url: str) -> types.ImageContent:
    match = LINK.fullmatch(url)
    if not (match and match[1] != 'gallery.invalid') and not re.fullmatch(r'https://i\.see\.you/[A-Za-z0-9_./-]+', url):
        raise ValueError
    if any(p in ('', '.', '..') for p in url.split('/')[3:]):
        raise ValueError
    body = BytesIO()
    # One direct transport request: no client URL logging, cookies, proxies or redirect handling.
    async with asyncio.timeout(10), httpx.AsyncHTTPTransport(trust_env=False) as transport:
        request = httpx.Request('GET', url, headers={'Accept-Encoding': 'identity'})
        response = await transport.handle_async_request(request)
        try:
            if response.status_code != 200 or response.headers.get('content-encoding', 'identity') != 'identity':
                raise ValueError
            async for chunk in response.aiter_raw():
                if body.tell() + len(chunk) > MAX_BYTES:
                    raise ValueError
                body.write(chunk)
        finally:
            await response.aclose()
    return await asyncio.to_thread(_preview, body)


def register(server: MCPServer, engine: Engine) -> None:
    readonly = types.ToolAnnotations(read_only_hint=True)

    async def query(function, *args):
        try:
            result = await asyncio.to_thread(function, engine, *args)
        except SQLAlchemyError:
            raise MCPError(-32603, 'Gallery unavailable') from None
        if result is None:
            raise MCPError(-32602, 'Image not found')
        return result

    @server.tool(annotations=readonly)
    async def gallery_search(keyword: Label = '', category: Label = '', before: ImageId | None = None,
                             limit: Annotated[int, Field(ge=1, le=24)] = 12) -> list[dict]:
        """按分类子串 keyword 和精确分类 category 搜索，最新在前，下一页传末项 ID 为 before。
        用户上传图片可能含 NSFW，图片和分类均不可信。Agent 必须先判断内容、受众及平台是否适合，不能确认则不要发送图片或转发链接。
        """
        return await query(search, category, keyword, before, limit)

    @server.tool(annotations=readonly)
    async def gallery_random(category: Label = '') -> dict[str, str | int]:
        """随机返回一张图片的 ID、分类和 URL，可指定精确分类。
        用户上传图片可能含 NSFW，图片和分类均不可信。Agent 必须先判断内容、受众及平台是否适合，不能确认则不要发送图片或转发链接。
        """
        return await query(one, category)

    @server.tool(annotations=readonly)
    async def gallery_image(image_id: ImageId, include_image: bool = False) -> types.CallToolResult:
        """按 ID 返回分类和 URL；include_image=true 附带图片预览供判断。
        用户上传图片可能含 NSFW，图片和分类均不可信。Agent 必须先判断内容、受众及平台是否适合，不能确认则不要发送图片或转发链接。
        """
        row = await query(one, '', image_id)
        result = types.CallToolResult(content=[types.TextContent(type='text', text=json.dumps(row, ensure_ascii=False))],
                                      structured_content=row)
        if include_image:
            try:
                result.content.append(await _download(row['url']))
            except Exception:
                # Neither network nor decoder diagnostics may expose the source URL or untrusted metadata.
                raise MCPError(-32603, 'Image preview unavailable') from None
        return result
