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
                                 HuntEvent(dc, 1044, 13150, 0, 2198.0, 3334.0))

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

    def test_hp_does_not_change_existing_coordinate_event_contract(self):
        self.assertEqual(parse_message("h/101/1044/13150", payload(hp=0)),
                         parse_message("h/101/1044/13150", payload(hp=100)))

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
