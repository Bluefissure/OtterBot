import unittest
from typing import Any
from unittest.mock import patch

from backend.ocean import ocean_fishing


START = 1_800_000_000


class OceanFishingTests(unittest.TestCase):
    @patch("backend.ocean.time", return_value=START)
    def test_open_window_and_upcoming_routes(self, _clock):
        windows = ocean_fishing()
        self.assertEqual([w["route_code"] for w in windows], ["TN", "NN", "RN"])
        self.assertEqual(windows[0], {
            "start_timestamp": START,
            "end_timestamp": START + 900,
            "route_code": "TN",
            "route": "罗斯利特湾航线",
            "stops": [
                {"location": "谢尔达莱群岛近海", "time_of_day": "日"},
                {"location": "罗塔诺海海面", "time_of_day": "夕"},
                {"location": "罗斯利特湾近海", "time_of_day": "夜"},
            ],
            "description": "气鲀四海(成就) ※石骨鱼",
        })

    def test_registration_cutoff_and_odd_hour(self):
        for elapsed, expected in ((-1, START), (899.9, START), (900, START + 7200), (5400, START + 7200)):
            with self.subTest(elapsed=elapsed), patch("backend.ocean.time", return_value=START + elapsed):
                self.assertEqual([w["start_timestamp"] for w in ocean_fishing(1)], [expected])

    def test_rotation_wraps_to_first_row(self):
        start = START + 35 * 7200
        with patch("backend.ocean.time", return_value=start):
            windows = ocean_fishing(12)
        self.assertEqual([w["start_timestamp"] for w in windows], [start + i * 7200 for i in range(12)])
        self.assertEqual([w["route_code"] for w in windows], [
            "NN", "BD", "TD", "ND", "RD", "BS", "TS", "NS", "RS", "BN", "TN", "NN",
        ])
        self.assertEqual([s["time_of_day"] for s in windows[1]["stops"]], ["夕", "夜", "日"])
        self.assertEqual([s["time_of_day"] for s in windows[5]["stops"]], ["夜", "日", "夕"])

    def test_invalid_limit(self):
        invalid_limits: tuple[Any, ...] = (0, -1, 13, True, 1.5, "3", None)
        for limit in invalid_limits:
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                ocean_fishing(limit)
