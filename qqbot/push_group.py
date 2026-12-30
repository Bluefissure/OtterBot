import argparse
import os
import re
import sys
from base64 import b64encode
from email.utils import parsedate_to_datetime
from time import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import requests
import yaml
from dotenv import dotenv_values
from PIL import Image

if __package__:
    from .QQBot import QQBot
else:
    from QQBot import QQBot


ROOT = Path(__file__).resolve().parent
_GROUP_OPENID = re.compile(r"[0-9a-fA-F]{32}")
_CACHE_FILE = re.compile(r"[0-9a-f]{64}\.(?:png|jpe?g)")


class PushError(Exception):
    status: int | None = None
    retry_after: float | None = None


def _retry_after(value):
    if not value:
        return None
    try:
        if value.isascii() and value.isdigit():
            return float(int(value))
        return max(0, parsedate_to_datetime(value).timestamp() - time())
    except (ValueError, TypeError, OverflowError, OSError):
        return None


class UncertainPushError(PushError, TimeoutError):
    """The request may have succeeded. Never retry it automatically."""


def _read_config(path):
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        raise PushError(f"无法读取 {path.name}") from None
    if not isinstance(data, dict):
        raise PushError(f"{path.name} 必须是 YAML 映射")
    return data


def _response_field(response, key, operation):
    try:
        data = response.json()
    except ValueError:
        data = None
    field = data.get(key) if isinstance(data, dict) else None
    if 200 <= response.status_code < 300 and isinstance(field, str) and field:
        return field
    code = data.get("code") if isinstance(data, dict) else None
    error_code = f"，错误码 {code}" if str(code).isdigit() else ""
    raise PushError(f"{operation}失败：HTTP {response.status_code}{error_code}")


def _https_url(url, name):
    try:
        parsed = urlsplit(url)
    except ValueError:
        raise PushError(f"{name} 必须是有效的 HTTPS URL") from None
    if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None:
        raise PushError(f"{name} 必须是有效的 HTTPS URL")
    return parsed


def _image_markdown(settings, root, stream, target):
    relay = settings.get("relay_url")
    if not isinstance(relay, str) or not relay:
        raise PushError("push_targets.yaml 缺少 relay_url")
    base = _https_url(relay, "relay_url")
    if base.query or base.fragment:
        raise PushError("relay_url 不能包含查询参数或片段")
    relay = relay.rstrip("/")
    token = os.environ.get("QBOT_RELAY_TOKEN")
    if not token and root is not None:
        token = dotenv_values(root / ".push.env").get("QBOT_RELAY_TOKEN")
    if not token:
        raise PushError("图片推送需要 QBOT_RELAY_TOKEN")

    try:
        with Image.open(stream, formats=("PNG", "JPEG")) as image:
            width, height = image.size
            media_type = Image.MIME[image.format]
        stream.seek(0)
        encoded = b64encode(stream.read()).decode("ascii")
    except (OSError, Image.DecompressionBombError):
        raise PushError("无法读取图片：只支持有效的 PNG 或 JPEG") from None

    destination = None
    try:
        with requests.Session() as session:
            if target:
                _https_url(target, "--link")
                destination = f"{relay}/redirect?{urlencode({'url': target})}"
                check = session.get(destination, timeout=5, allow_redirects=False)
                if check.status_code != 307:
                    raise PushError(f"图片跳转未获中转放行：HTTP {check.status_code}")
            stored = session.post(
                f"{relay}/image",
                headers={"Authorization": f"Bearer {token}"},
                json={"base64": f"data:{media_type};base64,{encoded}"},
                timeout=(4, 15),
                allow_redirects=False,
            )
    except requests.RequestException as exc:
        raise PushError(f"图片中转请求失败：{type(exc).__name__}；未发送群消息") from None

    filename = _response_field(stored, "file", "图片缓存")
    if not _CACHE_FILE.fullmatch(filename):
        raise PushError("图片中转返回了无效的文件名")
    scale = min(1, 360 / max(width, height))
    dimensions = f"#{max(1, round(width * scale))}px #{max(1, round(height * scale))}px"
    url = f"{relay}/image?{urlencode({'file': filename})}"
    embedded = f"![图片 {dimensions}]({url})"
    return f"[{embedded}]({destination})" if destination else embedded


class GroupPush:
    def __init__(self, root=None, *, environment=False):
        self._bot = None
        if environment:
            for key in ("QQ_APP_ID", "QQ_APP_SECRET", "QBOT_RELAY_URL", "QBOT_RELAY_TOKEN"):
                if not os.environ.get(key, "").strip():
                    raise PushError(f"缺少 {key}")
            relay = os.environ["QBOT_RELAY_URL"]
            _https_url(relay, "QBOT_RELAY_URL")
            self.root = None
            self.settings = {"relay_url": relay}
            self._config = {"app_id": os.environ["QQ_APP_ID"], "app_secret": os.environ["QQ_APP_SECRET"]}
        else:
            self.root = ROOT if root is None else root
            self.settings = _read_config(self.root / "push_targets.yaml")
            self._config = None

    def _bot_config(self):
        if self._config is None:
            self._config = _read_config(self.root / "config.yaml")
        return self._config

    @property
    def app_id(self):
        return str(self._bot_config()["app_id"])

    def group_id(self, alias):
        groups = self.settings.get("groups")
        target = groups.get(alias) if isinstance(groups, dict) else None
        if not isinstance(target, str) or not _GROUP_OPENID.fullmatch(target):
            raise PushError(f"群别名 {alias!r} 未配置有效的 group_openid")
        return target

    def image_markdown(self, stream, target=None):
        return _image_markdown(self.settings, self.root, stream, target)

    def send(self, group_id, *, text=None, markdown=None):
        payload = {"markdown": {"content": markdown, "force_verify_image_resource": True}} if markdown else None
        try:
            if self._bot is None:
                self._bot = QQBot(self._bot_config())
            else:
                self._bot._refresh_token()
        except (KeyError, ValueError, requests.RequestException):
            raise PushError("QQ 机器人鉴权失败；未发送群消息") from None
        try:
            response = self._bot.send_group_message(group_id, content=text, markdown=payload)
        except requests.RequestException as exc:
            raise UncertainPushError(f"QQ 发送结果未知：{type(exc).__name__}；未重试") from None
        try:
            return _response_field(response, "id", "QQ 群推送")
        except PushError as exc:
            if 400 <= response.status_code < 500 and response.status_code != 408:
                exc.status = response.status_code
                exc.retry_after = _retry_after(response.headers.get("Retry-After"))
                raise
            raise UncertainPushError(str(exc)) from None


def _push(args):
    push = GroupPush()
    target = push.group_id(args.group)
    markdown = args.markdown
    if args.image:
        try:
            with args.image.open("rb") as stream:
                markdown = push.image_markdown(stream, args.link)
        except OSError:
            raise PushError("无法打开图片") from None
    return push.send(target, text=args.text, markdown=markdown)


def main(argv=None):
    parser = argparse.ArgumentParser(description="主动推送一条 QQ 群消息")
    parser.add_argument("--group", required=True, help="push_targets.yaml 中的群别名")
    content = parser.add_mutually_exclusive_group(required=True)
    content.add_argument("--text")
    content.add_argument("--markdown")
    content.add_argument("--image", type=Path)
    parser.add_argument("--link", help="点击图片后经中转打开的 HTTPS URL")
    args = parser.parse_args(argv)
    if args.link is not None and args.image is None:
        parser.error("--link 只能和 --image 一起使用")
    if any(value is not None and not value.strip() for value in (args.text, args.markdown)):
        parser.error("消息正文不能为空")
    try:
        print(_push(args))
    except PushError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
