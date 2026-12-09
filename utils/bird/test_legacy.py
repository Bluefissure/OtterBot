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
                       "拉诺西亚", "咕噜", "珂露西亚岛", "80S", "1")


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
        sender.renderer = Mock()
        sender.renderer.render.return_value = b"image", None
        self.assertEqual(sender.send(hunt()), 2)
        sender.renderer.render.assert_called_once()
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
        sender.renderer = Mock()
        self.assertEqual(sender.send(hunt()), 0)
        sender.renderer.render.assert_not_called()

    def test_group_sends_text_when_the_map_is_unavailable(self):
        sender = GroupSender.__new__(GroupSender)
        sender.channel_layer = SimpleNamespace(send=AsyncMock())
        sender._recipients = Mock(return_value=iter((("a", 10),)))
        sender.renderer = Mock()
        sender.renderer.render.return_value = None, "Reported territory"
        self.assertEqual(sender.send(hunt()), 1)
        request = json.loads(sender.channel_layer.send.await_args.args[1]["text"])
        self.assertEqual(request["params"]["message"],
                         format_message(hunt(), territory_name="Reported territory"))

    def test_fate_message_without_coordinates_has_the_sonar_category(self):
        from utils.bird.legacy import DjangoRepository

        event = HuntEvent(101, 1042, 1922, 0, None, None, 1192, "fate")
        server = Mock()
        server.objects.filter.return_value.first.return_value = SimpleNamespace(pk=1, areaId=1)
        monster = Mock()
        with patch.dict(sys.modules, {"ffxivbot.models": SimpleNamespace(Server=server, Monster=monster)}):
            report = DjangoRepository().resolve(event)
        self.assertEqual(report.rank, "松鼠")
        self.assertIn("亩鼠米卡", format_message(report))
        self.assertIn("-FATE-", format_message(report))
        self.assertNotIn("(0.0, 0.0)", format_message(report))
        monster.objects.assert_not_called()


class GuildDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.sender = GuildSender.__new__(GuildSender)
        self.sender.renderer = Mock()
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

        def image(event):
            threads.append(threading.get_ident())
            return b"image", None

        self.sender.renderer.render.side_effect = image
        self.assertEqual(self.sender.send(hunt()), 3)
        self.assertEqual(threads, [threading.get_ident()])
        calls = self.sender._client.api.post_message.await_args_list
        self.assertEqual([call.kwargs["channel_id"] for call in calls], ["100", "200", "300"])
        for call in calls:
            self.assertEqual(call.kwargs["content"], format_message(hunt(), guild=True).strip())
            self.assertIs(call.kwargs["file_image"], calls[0].kwargs["file_image"])

    def test_one_channel_failure_does_not_block_other_channels(self):
        self.sender._client.api.post_message.side_effect = [RuntimeError("channel gone"), None, None]
        self.sender.renderer.render.return_value = b"image", None
        with self.assertLogs("utils.bird.legacy", level="ERROR"):
            self.assertEqual(self.sender.send(hunt()), 2)
        self.assertEqual(self.sender._client.api.post_message.await_count, 3)

    def test_map_failure_sends_text_without_an_attachment(self):
        self.sender.renderer.render.side_effect = OSError("map unavailable")
        with self.assertLogs("utils.bird.legacy", level="WARNING"):
            self.assertEqual(self.sender.send(hunt()), 3)
        for call in self.sender._client.api.post_message.await_args_list:
            self.assertEqual(call.kwargs["content"], format_message(hunt(), guild=True).strip())
            self.assertNotIn("file_image", call.kwargs)
