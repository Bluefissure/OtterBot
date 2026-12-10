import json
import unittest

from utils.bird.protocol import HuntEvent, parse_message


def payload(**values):
    data = {"i": 0, "hp": 100, "m": 1190, "c": {"x": 2198, "y": 3334}}
    data.update(values)
    return json.dumps(data).encode()


class ProtocolTests(unittest.TestCase):
    def test_new_topic_uses_numeric_world_without_name_mapping(self):
        for dc in (101, 102, 999):
            with self.subTest(dc=dc):
                self.assertEqual(parse_message(f"h/{dc}/1044/13150", payload()),
                                 HuntEvent(dc, 1044, 13150, 0, 2198.0, 3334.0, 1190))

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

    def test_kills_with_coordinates_do_not_notify(self):
        for hp in (0, "0"):
            self.assertIsNone(parse_message("h/101/1044/13150", payload(hp=hp)))

    def test_unknown_territory_keeps_the_sighting(self):
        for data in (payload(m=0), b'{"c":{"x":100,"y":200}}'):
            self.assertEqual(parse_message("h/101/1044/13150", data).territory_id, 0)

    def test_only_active_world_specific_special_fates_are_relayed(self):
        data = b'{"i":2,"hp":90,"m":1192}'
        event = parse_message("f/101/1044/1922", data)
        self.assertEqual(event, HuntEvent(101, 1044, 1922, 2, None, None, 1192, "fate"))
        self.assertEqual(event.relay_key, "1044_1922_2")
        self.assertIsNone(parse_message("f/101/1044/123", data))
        self.assertIsNone(parse_message("f/101/0/1922", data))
        self.assertIsNone(parse_message("f/101/1044/1922", b'{"m":1192,"hp":0}'))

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
