import asyncio
import json
import sys
import threading
import unittest
from concurrent.futures import Future
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from utils.bird.legacy import GroupSender, GuildSender, HuntDetails, format_message
from utils.bird.protocol import HuntEvent


def hunt():
    return HuntDetails(HuntEvent(101, 1042, 8895, 1, 2860, 869), 10, 20,
                       "拉诺西亚", "咕噜", "珂露西亚岛", 818, "80S", "1")


class DeliveryTests(unittest.TestCase):
    def test_existing_group_and_guild_text_contracts(self):
        self.assertEqual(format_message(hunt()),
                         "[雀-S-鸟-拉诺西亚] 咕噜 珂露西亚岛 (28.6, 8.7) ①\n")
        self.assertEqual(format_message(hunt(), guild=True),
                         "[雀-鸟-拉诺西亚-S] 咕噜 珂露西亚岛 (28.6, 8.7) ①\n")
        extra_instance = replace(hunt(), event=replace(hunt().event, instance_id=4))
        self.assertTrue(format_message(extra_instance).endswith(" 4\n"))

    def test_rank_empty_bot_and_bot_subscription_filtering(self):
        def group(group_id, ranks, bots):
            return SimpleNamespace(group_id=group_id, sonar_sub_ranks=json.dumps(ranks),
                                   bots=json.dumps(bots))

        groups = [group(10, ["80S"], [1, 999]), group(11, ["70S"], [1]),
                  group(12, ["80S"], []), group(13, ["80S"], [2])]
        server = Mock()
        server.objects.get.return_value.sonar_sub_by_groups.all.return_value = groups
        allowed = Mock(api_channel_name="bot-channel")
        allowed.sonar_sub_groups.filter.return_value.exists.return_value = True
        excluded = Mock()
        excluded.sonar_sub_groups.filter.return_value.exists.return_value = False
        bot_model = Mock()
        bot_model.DoesNotExist = LookupError
        bot_model.objects.get.side_effect = lambda user_id: {1: allowed, 2: excluded}[user_id]
        sender = GroupSender.__new__(GroupSender)
        with patch.dict(sys.modules, {"ffxivbot.models": SimpleNamespace(Server=server, QQBot=bot_model)}):
            self.assertEqual(list(sender._recipients(hunt())), [("bot-channel", 10)])
        self.assertEqual([call.kwargs["user_id"] for call in bot_model.objects.get.call_args_list], [1, 2])

    def test_group_event_uses_cq_image_and_one_download_for_all_groups(self):
        sender = GroupSender.__new__(GroupSender)
        sender.channel_layer = SimpleNamespace(send=AsyncMock())
        sender._recipients = Mock(return_value=iter((("a", 10), ("b", 20))))
        with patch("utils.bird.legacy._image_bytes", return_value=b"image") as image:
            self.assertEqual(sender.send(hunt()), 2)
        image.assert_called_once()
        sent = sender.channel_layer.send.await_args_list
        self.assertEqual([call.args[0] for call in sent], ["a", "b"])
        for call, group_id in zip(sent, (10, 20)):
            self.assertEqual(call.args[1]["type"], "send.event")
            self.assertEqual(json.loads(call.args[1]["text"]), {
                "action": "send_group_msg", "params": {
                    "group_id": group_id,
                    "message": format_message(hunt()) + "[CQ:image,file=base64://aW1hZ2U=]",
                },
            })

    def test_no_group_recipients_does_not_download_image(self):
        sender = GroupSender.__new__(GroupSender)
        sender._recipients = Mock(return_value=iter(()))
        with patch("utils.bird.legacy._image_bytes") as image:
            self.assertEqual(sender.send(hunt()), 0)
        image.assert_not_called()

    def test_special_fate_uses_sonar_zone_map_and_can_send_without_coordinates(self):
        from utils.bird.legacy import DjangoRepository

        event = HuntEvent(101, 1042, 1922, 0, 2070, 1840, 1192, "fate")
        server = Mock()
        server.objects.filter.return_value.first.return_value = SimpleNamespace(pk=1, areaId=1)
        monster = Mock()
        with patch.dict(sys.modules, {"ffxivbot.models": SimpleNamespace(Server=server, Monster=monster)}):
            report = DjangoRepository().resolve(event)
        self.assertEqual(report.rank, "松鼠")
        self.assertEqual(report.image_url, "https://api.ffxivsonar.com/render/map?"
                                          "zoneid=1192&flagx=20.7&flagy=18.4")
        self.assertIn("mapid=818", hunt().image_url)
        monster.objects.assert_not_called()
        without_coords = replace(report, event=replace(event, x=None, y=None))
        sender = GroupSender.__new__(GroupSender)
        sender.channel_layer = SimpleNamespace(send=AsyncMock())
        sender._recipients = Mock(return_value=iter((("a", 10),)))
        with patch("utils.bird.legacy.requests.get") as get:
            self.assertEqual(sender.send(without_coords), 1)
            get.assert_not_called()
        request = json.loads(sender.channel_layer.send.await_args.args[1]["text"])
        self.assertEqual(request["params"]["message"], format_message(without_coords))


class GuildDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.sender = GuildSender.__new__(GuildSender)
        self.sender.area_channels = {"1": ("100", "200")}
        self.sender.world_channels = {"1042": ("200", "300")}
        self.sender._ready = Future()
        self.sender._ready.set_result(None)
        self.sender._loop = asyncio.new_event_loop()
        started = threading.Event()

        def run():
            asyncio.set_event_loop(self.sender._loop)
            self.sender._loop.call_soon(started.set)
            self.sender._loop.run_forever()

        self.sender._thread = threading.Thread(target=run)
        self.sender._thread.start()
        self.assertTrue(started.wait(1))
        self.sender._client = SimpleNamespace(api=SimpleNamespace(post_message=AsyncMock()))

    def tearDown(self):
        self.sender._loop.call_soon_threadsafe(self.sender._loop.stop)
        self.sender._thread.join(2)
        self.sender._loop.close()

    def test_routing_and_image_reuse_with_download_off_event_loop(self):
        threads = []

        def image(hunt):
            threads.append(threading.get_ident())
            return b"image"

        with patch("utils.bird.legacy._image_bytes", side_effect=image):
            self.assertEqual(self.sender.send(hunt()), 3)
        self.assertEqual(threads, [threading.get_ident()])
        calls = self.sender._client.api.post_message.await_args_list
        self.assertEqual([call.kwargs["channel_id"] for call in calls], ["100", "200", "300"])
        for call in calls:
            self.assertEqual(call.kwargs["content"], format_message(hunt(), guild=True).strip())
            self.assertIs(call.kwargs["file_image"], calls[0].kwargs["file_image"])

    def test_one_channel_failure_does_not_block_other_channels(self):
        self.sender._client.api.post_message.side_effect = [RuntimeError("channel gone"), None, None]
        with patch("utils.bird.legacy._image_bytes", return_value=b"image"), self.assertLogs(
            "utils.bird.legacy", level="ERROR"
        ):
            self.assertEqual(self.sender.send(hunt()), 2)
        self.assertEqual(self.sender._client.api.post_message.await_count, 3)

    def test_download_failure_does_not_send_corrupt_image(self):
        with patch("utils.bird.legacy.requests.get") as get:
            get.return_value.raise_for_status.side_effect = RuntimeError("HTTP 503")
            with self.assertRaisesRegex(RuntimeError, "HTTP 503"):
                self.sender.send(hunt())
        self.sender._client.api.post_message.assert_not_awaited()
