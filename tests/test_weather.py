import unittest
from unittest.mock import patch

from backend.weather import fishing_windows, weather_forecast


ZONE = '利姆萨·罗敏萨下层甲板'
DAY = 1799998200


class WeatherTests(unittest.TestCase):
    def test_current_period_and_forecast_targets(self):
        with patch('backend.weather.time', return_value=DAY + 1399):
            rows = weather_forecast(ZONE, 4)
            # Independent unsigned JS forecast targets for this day: 18, 78, 34, 70.
            self.assertEqual([row['weather'] for row in rows], ['阴云', '晴朗', '碧空', '晴朗'])
            self.assertEqual(rows[0]['end_timestamp'], DAY + 1400)
            self.assertEqual(weather_forecast('常风之地')[0]['territory'], '优雷卡常风之地')

    def test_wrap_and_previous_weather(self):
        with patch('backend.weather.time', return_value=DAY + 17 * 175):
            rows = fishing_windows(ZONE, '', 22, 2, limit=2)
            self.assertEqual([(r['start_timestamp'], r['end_timestamp']) for r in rows],
                             [(DAY + 3850, DAY + 4200), (DAY + 4200, DAY + 4550)])
            filtered = fishing_windows(ZONE, '晴朗', 22, 2, '碧空', 1)
            self.assertEqual(filtered, rows[1:])
            self.assertEqual(fishing_windows(ZONE, '', 1, 1, limit=1)[0]['start_timestamp'], DAY + 17 * 175)

    def test_invalid_inputs(self):
        for args in [(ZONE, 0), (ZONE, 13), ('not a zone', 1)]:
            with self.assertRaises(ValueError):
                weather_forecast(*args)
        with self.assertRaises(ValueError):
            fishing_windows(ZONE, '', 24, 1)
        with self.assertRaises(ValueError):
            fishing_windows(ZONE, 'unknown', 0, 24)
