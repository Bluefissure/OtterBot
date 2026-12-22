"""Upload one generated PNG to S.EE and check its public URL without Django."""

import getpass
import hashlib
import os
import sys
from io import BytesIO
from urllib.parse import urlsplit

import requests
from PIL import Image


def main():
    key = os.environ.get('SEE_API_KEY')
    if not key:
        if not sys.stdin.isatty():
            sys.exit('请在交互终端运行，或设置 SEE_API_KEY。')
        key = getpass.getpass('S.EE API Key（不回显）: ').strip()
    if not key:
        sys.exit('未提供 API Key。')

    buf = BytesIO()
    Image.frombytes('RGB', (32, 32), os.urandom(32 * 32 * 3)).save(buf, 'PNG')
    png = buf.getvalue()
    name = hashlib.sha256(png).hexdigest()[:24] + '.png'
    with requests.Session() as client:
        client.trust_env = False
        response = client.post('https://s.ee/api/v1/file/upload',
                               headers={'Authorization': key},
                               files={'smfile': (name, png, 'image/png')},
                               timeout=30, allow_redirects=False)
        print('上传 HTTP:', response.status_code)
        if not 200 <= response.status_code < 300:
            sys.exit('上传失败，请检查 Key、权限及额度。')
        result = response.json()
        if not isinstance(result, dict) or result.get('success') is not True:
            sys.exit('图床未确认上传成功。')
        data = result.get('data')
        if not isinstance(data, dict) or not isinstance(data.get('url'), str):
            sys.exit('图床未返回图片直链。')
        url = data['url']
        parts = urlsplit(url)
        if parts.scheme != 'https' or not parts.hostname or parts.username is not None or not url.isprintable():
            sys.exit('图床返回的直链格式异常。')
        print('已上传:', url)
        client.cookies.clear()
        with client.get(url, stream=True, timeout=15, allow_redirects=False) as image:
            print('匿名直链 HTTP:', image.status_code)
            if image.status_code != 200 or image.raw.read(len(png) + 1, decode_content=True) != png:
                sys.exit('直链未返回与原图一致的 PNG。')
        print('直链验证通过：图片内容完全一致。')
        for field, limit in [('url', 128), ('path', 64), ('hash', 32)]:
            value = data.get(field)
            if not isinstance(value, str) or not value or len(value) > limit:
                sys.exit(f'上传成功，但 {field} 字段不兼容旧图库。')
        print('旧图库所需字段长度检查通过。')


if __name__ == '__main__':
    try:
        main()
    except (requests.RequestException, ValueError, OSError) as exc:
        sys.exit(f'请求或响应异常：{type(exc).__name__}。请先检查 S.EE 后台，避免重复上传。')
