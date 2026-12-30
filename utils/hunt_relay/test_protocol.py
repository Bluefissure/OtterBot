import json
import unittest

from utils.hunt_relay.protocol import HuntEvent, parse_message
from utils.hunt_relay.sonar import parse_sonar_message
from utils.hunt_relay.protocol import FateEvent
from utils.hunt_relay.special_fates import FATE_NAMES


def payload(**values):
    data = {"i": 0, "hp": 100, "m": 1190, "c": {"x": 2198, "y": 3334}}
    data.update(values)
    return json.dumps(data).encode()


class ProtocolTests(unittest.TestCase):
    def test_new_topic_uses_numeric_world_without_name_mapping(self):
        for dc in (101, 102, 999):
            with self.subTest(dc=dc):
                self.assertEqual(parse_message(f"h/{dc}/1044/13150", payload()),
                                 HuntEvent(1044, 13150, 0, 21.98, 33.34,
                                           datacenter_id=dc, zone_id=1190))

    def test_string_coordinates_instances_and_higher_instances(self):
        event = parse_message("h/101/1044/13150",
                              payload(i="4", c={"x": "2198.5", "y": "3334"}))
        self.assertEqual((event.instance_id, event.map_x, event.map_y), (4, 21.985, 33.34))
        self.assertEqual(event.relay_key, "1044_13150_4")

    def test_non_hunt_topics_and_hp_only_updates_do_not_notify(self):
        for topic in ("f/101/1044/13150", "c/101/0/3567",
                      "LuXingNiao/HuanYingQunDao/hunt/13150"):
            with self.subTest(topic=topic):
                self.assertIsNone(parse_message(topic, b"not JSON"))
        for data in (b'{"hp":20}', b'{"hp":0,"c":null}'):
            self.assertIsNone(parse_message("h/101/1044/13150", data))

    def test_bird_distinguishes_completion_from_kill_and_missing_hp(self):
        self.assertIsNone(parse_message("h/101/1044/13150", payload(hp=0)))
        topic = "f/101/1044/1432"
        self.assertEqual(parse_message(topic, payload(hp=0)).progress, 100)
        self.assertEqual(parse_message(topic, payload(hp=1)).progress, 99)
        with self.assertRaises(ValueError):
            parse_message(topic, payload(hp=101))

    def test_active_special_fate_does_not_require_coordinates(self):
        topic = "f/101/1044/1432"
        self.assertEqual(parse_message(topic, b'{"hp":50,"m":814,"i":2}'),
                         FateEvent(1044, 1432, 2, None, None, progress=50,
                                   datacenter_id=101, zone_id=814))
        self.assertIsNone(parse_message(topic, b'{"m":814}'))
        self.assertIsNone(parse_message("f/101/0/1432", b'{"hp":50}'))
        self.assertIsNone(parse_message("f/101/1044/13150", b'{"hp":50}'))

    def test_hunt_territory_can_be_missing_or_zero(self):
        topic = "h/101/1044/13150"
        expected = HuntEvent(1044, 13150, 0, 21.98, 33.34, datacenter_id=101)
        self.assertEqual(parse_message(topic, b'{"c":{"x":2198,"y":3334}}'), expected)
        self.assertEqual(parse_message(topic, payload(m=0)), expected)

    def test_malformed_topics_and_json_are_rejected(self):
        for topic in ("h/101/1044", "h/101/1044/13150/extra", "h/a/1044/13150",
                      "h/101/0/13150", "h/101/-1/13150"):
            with self.subTest(topic=topic), self.assertRaises(ValueError):
                parse_message(topic, payload())
        for data in (b"not JSON", b"[]", b"null", b"\xff"):
            with self.subTest(data=data), self.assertRaises(ValueError):
                parse_message("h/101/1044/13150", data)

    def test_bad_coordinates_never_become_zero_position(self):
        for value in ("oops", "NaN", "Infinity", float("inf"), True, None, [], {}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_message("h/101/1044/13150", payload(c={"x": value, "y": 3334}))
        for coordinates in ({}, {"x": 100}, [], "100,200"):
            with self.subTest(c=coordinates), self.assertRaises(ValueError):
                parse_message("h/101/1044/13150", payload(c=coordinates))
        for instance in (-1, True, "bad", 1.5):
            with self.subTest(instance=instance), self.assertRaises(ValueError):
                parse_message("h/101/1044/13150", payload(i=instance))


def sonar_payload(**values):
    data = {"Type": "Hunt", "WorldId": 1044, "Id": 8895, "InstanceId": 2,
            "Coords": {"X": -250, "Y": 600}}
    data.update(values)
    return json.dumps(data)


class SonarProtocolTests(unittest.TestCase):
    def test_hunt_normalizes_coordinates_and_classifies_full_health(self):
        sonar = parse_sonar_message(sonar_payload(CurrentHp=500, MaxHp=500))
        bird = parse_message("h/101/1044/8895", payload(i=2, c={"x": -250, "y": 600}))
        self.assertEqual(sonar, HuntEvent(1044, 8895, 2, 16.5, 33.5, source="sonar",
                                         full_health=True))
        self.assertEqual((bird.map_x, bird.map_y, bird.full_health), (-2.5, 6, False))
        self.assertEqual(sonar.relay_key, bird.relay_key)

    def test_partial_or_unusable_health_does_not_discard_legacy_hunt(self):
        for hp in ({}, {"CurrentHp": 250, "MaxHp": 500}, {"CurrentHp": 0, "MaxHp": 0},
                   {"CurrentHp": 0, "MaxHp": 500}, {"CurrentHp": True, "MaxHp": 1},
                   {"CurrentHp": 500.0, "MaxHp": 500}, {"CurrentHp": "500", "MaxHp": 500}):
            with self.subTest(hp=hp):
                self.assertEqual(
                    parse_sonar_message(sonar_payload(**hp)),
                    HuntEvent(1044, 8895, 2, 16.5, 33.5, source="sonar"),
                )

    def test_fate_retains_zone_and_legacy_label_without_qualifying_as_hunt(self):
        raw = sonar_payload(Type="Fate", Id=1432, ZoneId=814, CurrentHp=500, MaxHp=500)
        event = parse_sonar_message(raw.encode())
        self.assertEqual(event, FateEvent(1044, 1432, 2, 16.5, 33.5, source="sonar", zone_id=814))
        for pct in (0, 99, 100):
            self.assertEqual(parse_sonar_message(sonar_payload(
                Type="Fate", Id=1432, ZoneId=814, Progress=pct)).progress, pct)
        self.assertEqual(FATE_NAMES[event.target_id], "灾厄的古塔尼亚之深海讨伐战")

    def test_unsupported_messages_and_catalog_ids_are_ignored(self):
        for fields in ({"Type": "Heartbeat"}, {"WorldId": 1046}, {"Id": 13150},
                       {"Id": 1432}, {"Type": "Fate", "Id": 8895, "ZoneId": 814}):
            with self.subTest(fields=fields):
                self.assertIsNone(parse_sonar_message(sonar_payload(**fields)))

    def test_malformed_matched_messages_are_rejected(self):
        for raw in (b"\xff", "bad", "[]", sonar_payload(InstanceId=True),
                    sonar_payload(Coords=None), sonar_payload(Coords={"X": 3}),
                    sonar_payload(Coords={"X": 3, "Y": "NaN"}),
                    sonar_payload(Type="Fate", Id=1432)):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                parse_sonar_message(raw)
