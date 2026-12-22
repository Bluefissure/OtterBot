import hashlib
import logging
import re
import time
from io import BytesIO
from urllib.parse import urlsplit

import redis
import requests
from django.db import DatabaseError
from django.db.models import Q
from PIL import Image as PILImage

from ffxivbot.models import Image, QQUser
from .QQUtils import reply_message_action


UPLOAD_URL = "https://s.ee/api/v1/file/upload"
MAX_IMAGE_BYTES = 20 * 1024 * 1024
REPEATED = "Image upload repeated limit, this image exists at: "


class GalleryError(Exception):
    """A safe message for the QQ reply, never an upstream response or URL."""


def _qq_image(cq):
    image = re.search(r"\[CQ:image,([^\]]+)\]", cq)
    if not image:
        raise GalleryError("未发现图片信息")
    fields = dict(part.split("=", 1) for part in image[1].split(",") if "=" in part)
    url = (fields.get("url") or fields.get("file", "")).replace("&#44;", ",").replace("&amp;", "&")
    try:
        parts = urlsplit(url)
    except ValueError:
        raise GalleryError("无法识别 QQ 图片地址，请直接发送原图。") from None
    # CQ fields come from the sender. Never follow them to an arbitrary host.
    if parts.scheme not in ("http", "https") or not re.fullmatch(
        r"(?:[a-z0-9-]+\.)+qpic\.cn|multimedia\.nt\.qq\.com(?:\.cn)?", parts.netloc.lower()
    ):
        raise GalleryError("无法识别 QQ 图片地址，请直接发送原图。")
    try:
        with requests.get(url, stream=True, timeout=5, allow_redirects=False) as response:
            if response.status_code != 200:
                raise GalleryError("QQ 图片下载失败，请重新发送原图。")
            body = BytesIO()
            for chunk in response.iter_content(65536):
                if body.tell() + len(chunk) > MAX_IMAGE_BYTES:
                    raise GalleryError("图片超过 20 MiB，无法上传。")
                body.write(chunk)
    except requests.RequestException:
        raise GalleryError("QQ 图片下载失败，请重新发送原图。") from None
    try:
        with PILImage.open(body, formats=("JPEG", "PNG", "WEBP", "GIF", "BMP")) as image:
            extension = image.format.lower()
            image.verify()
    except (OSError, ValueError, SyntaxError, PILImage.DecompressionBombError):
        raise GalleryError("无法读取图片，请发送 JPG、PNG、WebP、GIF 或 BMP。") from None
    # S.EE preserves the supplied filename. A fixed 'smfile' would make /image del ambiguous.
    name = hashlib.sha256(body.getbuffer()).hexdigest()[:24] + "." + extension
    body.seek(0)
    return name, body


def _upload(name, body, token):
    try:
        response = requests.post(
            UPLOAD_URL,
            headers={"Authorization": token},
            files={"smfile": (name, body, "image/" + name.rsplit(".", 1)[1])},
            timeout=30,
            allow_redirects=False,
        )
    except requests.RequestException:
        raise GalleryError("图床连接失败，未确认上传结果，请稍后再试。") from None
    if response.status_code in (401, 403):
        raise GalleryError("图床认证失败，请联系管理员检查 S.EE API Key。")
    if response.status_code == 429:
        raise GalleryError("图床请求过于频繁，请稍后再试。")
    if response.status_code == 413:
        raise GalleryError("图片超过图床大小限制。")
    if not 200 <= response.status_code < 300:
        raise GalleryError(f"图床上传失败（HTTP {response.status_code}），请稍后再试。")
    try:
        result = response.json()
    except ValueError:
        raise GalleryError("图床返回了无效响应，请联系管理员。") from None
    if not isinstance(result, dict):
        raise GalleryError("图床返回了无效响应，请联系管理员。")
    data = result.get("data")
    if result.get("success") is not True:
        message = result.get("message")
        if isinstance(message, str) and message.startswith(REPEATED):
            url = message[len(REPEATED):].strip()
            return {"url": url, "path": urlsplit(url).path, "hash": "null"}
        raise GalleryError("图床未接受图片，请检查图片格式和图床额度。")
    if not isinstance(data, dict):
        raise GalleryError("图床未返回图片信息。")
    return data


def _save_image(data, name, category, user, bot):
    url, path, img_hash = (data.get(k) for k in ("url", "path", "hash"))
    if not all(isinstance(v, str) and v for v in (url, path, img_hash)):
        raise GalleryError("图床返回的图片信息不完整。")
    try:
        parts = urlsplit(url)
    except ValueError:
        raise GalleryError("图床返回的图片地址无效。") from None
    if parts.scheme != "https" or not parts.netloc or not path.startswith("/"):
        raise GalleryError("图床返回的图片地址无效。")
    for field, value in (("url", url), ("path", path), ("img_hash", img_hash)):
        if len(value) > Image._meta.get_field(field).max_length:
            raise GalleryError("图床返回的图片信息超出图库字段长度，请联系管理员。")
    # S.EE upload responses may omit both timestamps; history uses created_at.
    timestamp = data.get("created_at") or data.get("timestamp")
    if not isinstance(timestamp, int) or not 0 < timestamp <= 2147483647:
        timestamp = int(time.time())
    return Image.objects.get_or_create(
        path=path,
        defaults=dict(domain=f"https://{parts.netloc}", key=category, name=name,
                      img_hash=img_hash, timestamp=timestamp, url=url, add_by=user, add_by_bot=bot),
    )


def _add_image(args, user, bot, config):
    if not user.able_to_upload_image:
        return f"[CQ:at,qq={user.user_id}] 您由于触犯规则无权上传图片"
    category = args[1].strip("$")
    if not category or len(category) > Image._meta.get_field("key").max_length:
        return "请选择 1 至 16 个字符的图片类别。"
    token = config.get("SEE_API_KEY") or config.get("SMMS_TOKEN")
    if not token:
        return "图库未配置 S.EE API Key，请联系管理员。"
    name, body = _qq_image(args[2])
    # Serialize identical content across workers, not just identical temporary QQ URLs.
    with redis.Redis(host="localhost", port=6379).lock(
        f"image-upload-{name}", timeout=60, blocking_timeout=5
    ):
        img = Image.objects.filter(name=name).first()
        created = False
        if img is None:
            data = _upload(name, body, token)
            img, created = _save_image(data, name, category, user, bot)
    if not created:
        return f'图片"{img.name}"已存在于类别"{img.key}"之中，无法重复上传'
    return f'图片"{img.name}"上传至类别"{img.key}"成功'


def _random_image(category):
    get_info = "info" in category
    category = category.lstrip("$").replace("info", "", 1)
    candidates = Image.objects.filter(key=category).order_by("?")[:10]
    if not candidates:
        return f'未找到类别"{category}"的图片'
    for img in candidates:
        url = img.get_url()
        try:
            response = requests.head(url, timeout=3)
        except requests.RequestException:
            continue
        # A transient CDN error is not evidence of deletion. Only /image del removes records.
        if response.status_code >= 400 and response.status_code != 405:
            continue
        msg = f"[CQ:image,cache=0,file={url}]"
        if get_info:
            msg += f"\n{img.name}\nCategory:{img.key}\nUploaded by:{img.add_by}"
        return msg
    return "图片暂时无法访问，请稍后再试。"


def _image_command(receive, bot, config):
    args = receive["message"].replace("/image", "", 1).split(maxsplit=2)
    if not args or args[0] == "help":
        return (
            "禁止上传R18/NSFW图片：\n/image upload $category $image : 给类别$category上传图片"
            "\n/image $category : 随机返回一张$category的图片\n/image del $name : 删除名为$name的图片"
            "\n查看图库：https://xn--v9x.net/image/\nPowered by https://s.ee"
        )
    if args[0] == "upload":
        if len(args) < 3:
            return "您输入的参数个数不足：\n/image upload $category $image : 给类别$category上传图片"
        user, _ = QQUser.objects.get_or_create(user_id=receive["user_id"])
        return _add_image(args, user, bot, config)
    if args[0] == "del":
        if len(args) < 2:
            return "您输入的参数个数不足：\n/image del $name : 删除名为$name的图片"
        user, _ = QQUser.objects.get_or_create(user_id=receive["user_id"])
        count, _ = Image.objects.filter(
            Q(add_by=user) | Q(add_by_bot__owner_id=user.user_id), name=args[1]
        ).delete()
        if not count:
            return f'未找到名为"{args[1]}"的图片或您无权删除这张图片'
        return f'图片"{args[1]}"删除完毕'
    return _random_image(args[0])


def QQCommand_image(*args, **kwargs):
    receive = kwargs["receive"]
    try:
        msg = _image_command(receive, kwargs["bot"], kwargs["global_config"])
    except GalleryError as exc:
        msg = str(exc)
    except (DatabaseError, redis.RedisError) as exc:
        logging.error("Gallery storage failure: %s", type(exc).__name__)
        msg = "图库暂时不可用，请稍后再试。"
    return [reply_message_action(receive, msg)]
