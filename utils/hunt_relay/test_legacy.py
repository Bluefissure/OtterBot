import asyncio
import json
import sys
import threading
import unittest
from concurrent.futures import Future
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, mock_open, patch

from utils.hunt_relay.legacy import DjangoRepository, GroupSender, GuildSender, HuntDetails, format_message
from utils.hunt_relay.protocol import HuntEvent


def hunt(source="bird"):
    return HuntDetails(HuntEvent(1042, 8895, 1, 28.6, 8.69, source=source), 10, 20,
                       "拉诺西亚", "咕噜", "珂露西亚岛", 818, "80S", "1")


def fate():
    event = HuntEvent(1042, 1763, 2, 28.6, 8.69, source="sonar", kind="fate", zone_id=813)
    return HuntDetails(event, 10, None, "拉诺西亚", "兽道诸神信仰：伪神降临", "", 813, "", "1")


def bird_fate():
    report = fate()
    return replace(report, event=replace(report.event, source="bird", map_x=None, map_y=None),
                   rank="大象")


def group(group_id, ranks, bots):
    return SimpleNamespace(group_id=group_id, sonar_sub_ranks=json.dumps(ranks),
                           bots=json.dumps(bots))


def group_models(groups):
    server_model = Mock()
    server_model.objects.get.return_value.sonar_sub_by_groups.all.return_value = groups
    bot = Mock(api_channel_name="bot-channel")
    bot.sonar_sub_groups.filter.return_value.exists.return_value = True
    excluded = Mock()
    excluded.sonar_sub_groups.filter.return_value.exists.return_value = False
    bot_model = Mock()
    bot_model.DoesNotExist = LookupError
    bot_model.objects.get.side_effect = lambda user_id: {1: bot, 2: excluded}[user_id]
    return SimpleNamespace(Server=server_model, QQBot=bot_model)


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        self.repo = DjangoRepository()
        self.server = MagicMock(pk=10, areaId=1)
        self.server.__str__.return_value = "拉诺西亚"
        self.server_model = Mock()
        self.server_model.objects.filter.side_effect = lambda worldId: {
            1042: Mock(**{"first.return_value": self.server}),
        }[worldId]

    def test_hunt_resolves_target_and_records_its_origin(self):
        territory = MagicMock(mapid=818)
        territory.__str__.return_value = "珂露西亚岛"
        monster = MagicMock(pk=20, territory=territory, rank="80S")
        monster.__str__.return_value = "咕噜"
        monster_model = Mock()
        monster_model.objects.select_related.return_value.filter.side_effect = lambda key: {
            8895: Mock(**{"first.return_value": monster}),
        }[key]
        hunt_log = Mock()
        models = SimpleNamespace(Monster=monster_model, Server=self.server_model, HuntLog=hunt_log)
        with patch.dict(sys.modules, {"ffxivbot.models": models}), patch(
            "utils.hunt_relay.legacy.time.time", return_value=12345.6
        ):
            for source in ("bird", "sonar"):
                with self.subTest(source=source):
                    expected = hunt(source)
                    details = self.repo.resolve(expected.event)
                    self.assertEqual(details, expected)
                    self.repo.record(details)
                    hunt_log.objects.create.assert_called_with(
                        server_id=10, monster_id=20, instance_id=1, log_type=source, time=12345,
                    )
        self.assertEqual(hunt_log.objects.create.call_count, 2)

    def test_fate_uses_only_server_and_zone_without_hunt_log(self):
        models = SimpleNamespace(Server=self.server_model)
        expected = fate()
        with patch.dict(sys.modules, {"ffxivbot.models": models}):
            details = self.repo.resolve(expected.event)
            self.assertEqual(details, expected)
            self.repo.record(details)
            unknown = self.repo.resolve(replace(expected.event, target_id=999999))
        self.assertEqual(unknown.name, "Unknown_Fate: 999999")
        self.assertEqual(details.image_url,
                         "https://api.ffxivsonar.com/render/map?zoneid=813&flagx=28.6&flagy=8.7")

    def test_bird_fate_has_exact_category_and_no_coordinates(self):
        expected = bird_fate()
        with patch.dict(sys.modules, {"ffxivbot.models": SimpleNamespace(Server=self.server_model)}):
            details = self.repo.resolve(expected.event)
            self.repo.record(details)
        self.assertEqual(details, expected)
        self.assertEqual(format_message(details),
                         "[雀-FATE-鸟-拉诺西亚] 兽道诸神信仰：伪神降临 ②\n")


class DeliveryTests(unittest.TestCase):
    def test_existing_group_and_guild_text_contracts(self):
        self.assertEqual(format_message(hunt()),
                         "[雀-S-鸟-拉诺西亚] 咕噜 珂露西亚岛 (28.6, 8.7) ①\n")
        self.assertEqual(format_message(hunt(), guild=True),
                         "[雀-鸟-拉诺西亚-S] 咕噜 珂露西亚岛 (28.6, 8.7) ①\n")
        extra_instance = replace(hunt(), event=replace(hunt().event, instance_id=4))
        self.assertTrue(format_message(extra_instance).endswith(" 4\n"))

    def test_sonar_hunt_and_fate_captions(self):
        self.assertEqual(format_message(hunt("sonar")),
                         "[Sonar-S-鸟-拉诺西亚] 咕噜 珂露西亚岛 (28.6, 8.7) ①\n")
        self.assertEqual(format_message(hunt("sonar"), guild=True),
                         "[鸟-拉诺西亚-S] 咕噜 珂露西亚岛 (28.6, 8.7) ①\n")
        self.assertEqual(format_message(fate()),
                         "[Sonar-Fate-鸟-拉诺西亚] 兽道诸神信仰：伪神降临 (28.6, 8.7) ②\n")
        self.assertEqual(format_message(fate(), guild=True),
                         "[鸟-拉诺西亚-Fate] 兽道诸神信仰：伪神降临 (28.6, 8.7) ②\n")

    def test_rank_empty_bot_and_bot_subscription_filtering(self):
        groups = [group(10, ["80S"], [1, 999]), group(11, ["80"], [1]),
                  group(12, ["80S"], []), group(13, ["80S"], [2])]
        models = group_models(groups)
        sender = GroupSender.__new__(GroupSender)
        with patch.dict(sys.modules, {"ffxivbot.models": models}):
            for source in ("bird", "sonar"):
                with self.subTest(source=source):
                    self.assertEqual(list(sender._recipients(hunt(source))), [("bot-channel", 10)])
        self.assertEqual(
            [call.kwargs["user_id"] for call in models.QQBot.objects.get.call_args_list],
            [1, 2, 1, 2],
        )

    def test_fate_nickname_and_title_substrings_require_bot_membership(self):
        groups = [group(10, ["大象"], [1]), group(11, ["伪神降临"], [1]),
                  group(12, ["小电视", "80S"], [1]), group(13, ["大象"], [2]),
                  group(14, ["大象"], [])]
        sender = GroupSender.__new__(GroupSender)
        with patch.dict(sys.modules, {"ffxivbot.models": group_models(groups)}):
            self.assertEqual(list(sender._recipients(fate())), [("bot-channel", 10), ("bot-channel", 11)])

    def test_bird_fate_requires_exact_category_and_bot_membership(self):
        groups = [group(10, ["大象"], [1]), group(11, ["伪神降临"], [1]),
                  group(12, ["大", "80S"], [1]), group(13, ["大象"], [2])]
        sender = GroupSender.__new__(GroupSender)
        with patch.dict(sys.modules, {"ffxivbot.models": group_models(groups)}):
            self.assertEqual(list(sender._recipients(bird_fate())), [("bot-channel", 10)])

    def test_group_event_uses_cq_image_and_one_download_for_all_groups(self):
        sender = GroupSender.__new__(GroupSender)
        sender.channel_layer = SimpleNamespace(send=AsyncMock())
        sender.bird_renderer = None
        sender._recipients = Mock(return_value=iter((("a", 10), ("b", 20))))
        with patch("utils.hunt_relay.legacy.requests.get") as image:
            image.return_value.content = b"image"
            self.assertEqual(sender.send(hunt()), 2)
        image.assert_called_once_with(
            "https://api.ffxivsonar.com/render/map?mapid=818&flagx=28.6&flagy=8.7",
            timeout=15,
        )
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

    def test_bird_fate_delivery_with_and_without_map(self):
        report = bird_fate()
        for image, attachment in ((b"image", "[CQ:image,file=base64://aW1hZ2U=]"), (None, "")):
            with self.subTest(image=image):
                renderer = Mock()
                renderer.render.return_value = image, "报告区域"
                sender = GroupSender.__new__(GroupSender)
                sender.bird_renderer = renderer
                sender.channel_layer = SimpleNamespace(send=AsyncMock())
                sender._recipients = Mock(return_value=iter((("a", 10), ("b", 20))))
                with patch("utils.hunt_relay.legacy.requests.get") as download:
                    self.assertEqual(sender.send(report), 2)
                renderer.render.assert_called_once_with(report.event)
                download.assert_not_called()
                for call in sender.channel_layer.send.await_args_list:
                    request = json.loads(call.args[1]["text"])
                    self.assertEqual(request["params"]["message"],
                                     "[雀-FATE-鸟-拉诺西亚] 兽道诸神信仰：伪神降临 报告区域 ②\n"
                                     + attachment)

    def test_bird_hunt_falls_back_to_sonar_map_or_text(self):
        sender = GroupSender.__new__(GroupSender)
        sender.bird_renderer = Mock()
        sender.bird_renderer.render.return_value = None, "报告区域"
        sender.channel_layer = SimpleNamespace(send=AsyncMock())
        sender._recipients = Mock(return_value=(("a", 10),))

        with patch("utils.hunt_relay.legacy.requests.get") as download:
            download.return_value.content = b"image"
            self.assertEqual(sender.send(hunt()), 1)
        download.assert_called_once_with(
            "https://api.ffxivsonar.com/render/map?mapid=818&flagx=28.6&flagy=8.7",
            timeout=15,
        )
        request = json.loads(sender.channel_layer.send.await_args.args[1]["text"])
        self.assertEqual(request["params"]["message"],
                         "[雀-S-鸟-拉诺西亚] 咕噜 报告区域 (28.6, 8.7) ①\n"
                         "[CQ:image,file=base64://aW1hZ2U=]")

        with patch("utils.hunt_relay.legacy.requests.get", side_effect=OSError), self.assertLogs(
            "utils.hunt_relay.legacy", level="WARNING"
        ):
            self.assertEqual(sender.send(hunt()), 1)
        request = json.loads(sender.channel_layer.send.await_args.args[1]["text"])
        self.assertEqual(request["params"]["message"],
                         "[雀-S-鸟-拉诺西亚] 咕噜 报告区域 (28.6, 8.7) ①\n")

    def test_no_group_recipients_does_not_download_image(self):
        sender = GroupSender.__new__(GroupSender)
        sender.bird_renderer = Mock()
        sender._recipients = Mock(return_value=iter(()))
        with patch("utils.hunt_relay.legacy.requests.get") as image:
            self.assertEqual(sender.send(hunt()), 0)
        image.assert_not_called()
        sender.bird_renderer.render.assert_not_called()

    def test_fate_without_dedicated_guild_routes_does_not_use_hunt_routes(self):
        with patch("builtins.open", mock_open(read_data="appid: test\nsecret: test\n")):
            sender = GuildSender("test.yml", {"1": ("100",)}, {"1042": ("200",)})
        with patch("utils.hunt_relay.legacy.requests.get") as image:
            self.assertEqual(sender.send(fate()), 0)
        image.assert_not_called()


class GuildDeliveryTests(unittest.TestCase):
    def setUp(self):
        with patch("builtins.open", mock_open(read_data="appid: test\nsecret: test\n")):
            self.sender = GuildSender(
                "test.yml", {"1": ("100", "200")}, {"1042": ("200", "300")},
                fate_area_channels={"1": ("400", "500")}, fate_world_channels={"1042": ("500", "600")},
            )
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

        def image(*args, **kwargs):
            threads.append(threading.get_ident())
            return Mock(content=b"image")

        with patch("utils.hunt_relay.legacy.requests.get", side_effect=image):
            self.assertEqual(self.sender.send(hunt()), 3)
        self.assertEqual(threads, [threading.get_ident()])
        calls = self.sender._client.api.post_message.await_args_list
        self.assertEqual([call.kwargs["channel_id"] for call in calls], ["100", "200", "300"])
        for call in calls:
            self.assertEqual(call.kwargs["content"], format_message(hunt(), guild=True).strip())
            self.assertIs(call.kwargs["file_image"], calls[0].kwargs["file_image"])

    def test_bird_guild_uses_catalog_image_and_territory(self):
        report = hunt()
        self.sender.bird_renderer = Mock()
        self.sender.bird_renderer.render.return_value = b"bird map", "报告区域"
        with patch("utils.hunt_relay.legacy.requests.get") as image:
            self.assertEqual(self.sender.send(report), 3)
        self.sender.bird_renderer.render.assert_called_once_with(report.event)
        image.assert_not_called()
        for call in self.sender._client.api.post_message.await_args_list:
            self.assertEqual(call.kwargs["content"], "[雀-鸟-拉诺西亚-S] 咕噜 报告区域 (28.6, 8.7) ①")
            self.assertEqual(call.kwargs["file_image"], b"bird map")

    def test_bird_guild_map_failure_sends_text_without_attachment(self):
        self.sender.bird_renderer = Mock()
        self.sender.bird_renderer.render.side_effect = OSError("map unavailable")
        with patch("utils.hunt_relay.legacy.requests.get") as image, self.assertLogs(
            "utils.hunt_relay.legacy", level="WARNING"
        ):
            self.assertEqual(self.sender.send(hunt()), 3)
        image.assert_not_called()
        for call in self.sender._client.api.post_message.await_args_list:
            self.assertEqual(call.kwargs["content"], "[雀-鸟-拉诺西亚-S] 咕噜 珂露西亚岛 (28.6, 8.7) ①")
            self.assertNotIn("file_image", call.kwargs)

    def test_group_and_guild_share_fate_render_and_use_dedicated_routes(self):
        group_sender = GroupSender.__new__(GroupSender)
        group_sender.channel_layer = SimpleNamespace(send=AsyncMock())
        group_sender.bird_renderer = self.sender.bird_renderer = Mock()
        group_sender._recipients = Mock(return_value=iter((("bot-channel", 10),)))
        details = fate()
        with patch("utils.hunt_relay.legacy.requests.get") as image:
            image.return_value.content = b"image"
            self.assertEqual(group_sender.send(details), 1)
            self.assertEqual(self.sender.send(details), 3)
        self.sender.bird_renderer.render.assert_not_called()
        image.assert_called_once_with(
            "https://api.ffxivsonar.com/render/map?zoneid=813&flagx=28.6&flagy=8.7",
            timeout=15,
        )
        group_call = group_sender.channel_layer.send.await_args
        self.assertEqual(json.loads(group_call.args[1]["text"])["params"]["message"],
                         "[Sonar-Fate-鸟-拉诺西亚] 兽道诸神信仰：伪神降临 (28.6, 8.7) ②\n"
                         "[CQ:image,file=base64://aW1hZ2U=]")
        calls = self.sender._client.api.post_message.await_args_list
        self.assertEqual([call.kwargs["channel_id"] for call in calls], ["400", "500", "600"])
        for call in calls:
            self.assertEqual(call.kwargs["content"], "[鸟-拉诺西亚-Fate] 兽道诸神信仰：伪神降临 (28.6, 8.7) ②")
            self.assertEqual(call.kwargs["file_image"], b"image")

    def test_one_channel_failure_does_not_block_other_channels(self):
        self.sender._client.api.post_message.side_effect = [RuntimeError("channel gone"), None, None]
        with patch("utils.hunt_relay.legacy.requests.get") as image, self.assertLogs(
            "utils.hunt_relay.legacy", level="ERROR"
        ):
            image.return_value.content = b"image"
            self.assertEqual(self.sender.send(hunt()), 2)
        self.assertEqual(self.sender._client.api.post_message.await_count, 3)

    def test_sonar_download_failure_does_not_send_corrupt_image(self):
        with patch("utils.hunt_relay.legacy.requests.get") as get:
            get.return_value.raise_for_status.side_effect = RuntimeError("HTTP 503")
            with self.assertRaisesRegex(RuntimeError, "HTTP 503"):
                self.sender.send(hunt("sonar"))
        self.sender._client.api.post_message.assert_not_awaited()
