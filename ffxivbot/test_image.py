from contextlib import nullcontext
from importlib import import_module
from io import BytesIO
from unittest.mock import MagicMock, patch

import requests
from django.test import TestCase
from PIL import Image as PILImage

from ffxivbot.handlers import QQCommand_image
from ffxivbot.models import Image, QQBot, QQUser


HANDLER = import_module("ffxivbot.handlers.QQCommand_image")
UPLOAD = "/image upload $测试 [CQ:image,file=img,summary=图片 消息,url=https://multimedia.nt.qq.com.cn/download?a=1&amp;b=2,file_size=72]"


class GalleryTests(TestCase):
    def setUp(self):
        self.bot = QQBot.objects.create(name="test", user_id="11", owner_id="12")
        self.user = QQUser.objects.create(user_id="13")
        self.config = {"SMMS_TOKEN": "legacy-test"}
        self.http = self.enter_patch("requests")
        self.http.RequestException = requests.RequestException
        self.enter_patch("Redis", HANDLER.redis).return_value.lock.return_value = nullcontext()
        image = BytesIO()
        PILImage.new("RGB", (2, 2)).save(image, "PNG")
        self.download = self.http.get.return_value.__enter__.return_value
        self.download.status_code = 200
        self.download.iter_content.return_value = [image.getvalue()]
        self.response = self.http.post.return_value
        self.response.status_code = 200
        self.data = {"path": "/2026/02/12/a.png", "hash": "delete-hash",
                     "url": "https://i.see.you/2026/02/12/a.png", "storename": "a.png"}
        self.response.json.return_value = {"code": 200, "success": True, "data": self.data}

    def enter_patch(self, target, module=HANDLER):
        patcher = patch.object(module, target)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def command(self, message, user_id="13"):
        receive = dict(message=message, message_id=10, message_type="private", user_id=user_id)
        reply, = QQCommand_image(receive=receive, bot=self.bot, global_config=self.config)
        return reply["params"]["message"]

    def test_upload_directly_with_missing_timestamp_and_deduplicate(self):
        with patch.object(HANDLER.time, "time", return_value=1770888888):
            self.assertIn("成功", self.command(UPLOAD))
        self.assertEqual(self.http.get.call_args.args[0], "https://multimedia.nt.qq.com.cn/download?a=1&b=2")
        args, kwargs = self.http.post.call_args
        self.assertEqual(args[0], "https://s.ee/api/v1/file/upload")
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["headers"]["Authorization"], "legacy-test")
        filename, file, mime = kwargs["files"]["smfile"]
        self.assertEqual(mime, "image/png")
        self.assertEqual(file.read(), self.download.iter_content.return_value[0])
        row = Image.objects.get()
        self.assertEqual((row.timestamp, row.url, row.name, row.key), (1770888888, self.data["url"], filename, "测试"))
        self.assertEqual((row.add_by, row.add_by_bot), (self.user, self.bot))
        self.assertIn("已存在", self.command(UPLOAD.replace("测试", "其他"), "14"))
        self.http.post.assert_called_once()
        self.assertEqual(Image.objects.get().add_by, self.user)

    def test_created_at_and_explicit_key(self):
        self.config["SEE_API_KEY"] = "new-test"
        self.data["created_at"] = 1770888123
        self.command(UPLOAD)
        self.assertEqual(Image.objects.get().timestamp, 1770888123)
        self.assertEqual(self.http.post.call_args.kwargs["headers"]["Authorization"], "new-test")

    def test_upload_status_errors_are_safe(self):
        for status, reason in [(301, "301"), (401, "认证"), (403, "认证"), (413, "大小"), (429, "频繁"), (502, "502")]:
            with self.subTest(status=status):
                self.response.status_code = status
                self.assertIn(reason, self.command(UPLOAD))
        self.response.status_code = 200
        self.response.json.side_effect = [ValueError(), {"success": False, "message": "private"},
                                          {"success": True, "data": {}}]
        for expected in ("无效响应", "未接受", "不完整"):
            reply = self.command(UPLOAD)
            self.assertIn(expected, reply)
            self.assertNotIn("private", reply)
        self.http.post.side_effect = requests.Timeout("private")
        self.assertIn("未确认", self.command(UPLOAD))
        self.assertFalse(Image.objects.exists())

    def test_bad_source_or_invalid_image_is_not_relayed(self):
        self.assertIn("无法识别", self.command(UPLOAD.replace("multimedia.nt.qq.com.cn", "example.org")))
        self.http.get.assert_not_called()
        self.download.status_code = 404
        self.assertIn("下载失败", self.command(UPLOAD))
        self.download.status_code = 200
        self.download.iter_content.return_value = [b"<html>not a picture</html>"]
        self.assertIn("无法读取", self.command(UPLOAD))
        self.http.post.assert_not_called()
        self.assertFalse(Image.objects.exists())

    def test_existing_path_does_not_change_owner(self):
        self.response.json.return_value = {"success": False, "message":
            "Image upload repeated limit, this image exists at: " + self.data["url"]}
        row = Image.objects.create(path=self.data["path"], name="old.png", key="原图", add_by=self.user)
        self.assertIn("原图", self.command(UPLOAD, "14"))
        self.assertEqual(Image.objects.get().pk, row.pk)
        self.assertEqual(Image.objects.get().add_by, self.user)

    def test_upload_permission_and_missing_configuration(self):
        self.config.clear()
        self.assertIn("未配置", self.command(UPLOAD))
        self.user.able_to_upload_image = False
        self.user.save()
        self.assertIn("无权上传", self.command(UPLOAD))
        self.http.get.assert_not_called()

    def test_404_and_timeout_preserve_records_until_authorized_deletion(self):
        self.command(UPLOAD)
        row = Image.objects.get()
        self.http.head.side_effect = [MagicMock(status_code=404), requests.Timeout(), MagicMock(status_code=200)]
        for _ in range(2):
            self.assertIn("暂时无法访问", self.command("/image 测试"))
            self.assertTrue(Image.objects.filter(pk=row.pk).exists())
        self.assertIn(row.url, self.command("/image 测试"))
        self.assertIn("无权", self.command("/image del " + row.name, "14"))
        self.assertTrue(Image.objects.filter(pk=row.pk).exists())
        self.assertIn("删除完毕", self.command("/image del " + row.name, self.bot.owner_id))
        self.assertFalse(Image.objects.exists())
