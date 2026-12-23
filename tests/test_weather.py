import unittest
from unittest.mock import patch

from sqlalchemy import create_engine, delete, insert, update

from backend.database import Base
from backend.game_version import GameVersion
from backend.game_weather import GameWeather, GameWeatherAlias, GameWeatherRate, GameWeatherRateEntry, GameWeatherZone
from backend.weather import WeatherUnavailable, fishing_windows, weather_forecast


ZONE = '利姆萨·罗敏萨下层甲板'
DAY = 1799998200


class WeatherTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        self.addCleanup(self.engine.dispose)
        models = (GameVersion, GameWeather, GameWeatherRate, GameWeatherRateEntry, GameWeatherZone, GameWeatherAlias)
        Base.metadata.create_all(self.engine, tables=[Base.metadata.tables[m.__tablename__] for m in models])
        with self.engine.begin() as db:
            db.execute(insert(GameVersion).values(id=1, version='one', revision=1, digest='a' * 64))
            db.execute(insert(GameWeather), [
                {'id': key, 'name': name} for key, name in
                [(1, '碧空'), (2, '晴朗'), (3, '阴云'), (4, '薄雾'), (7, '小雨'), (8, '暴雨'), (9, '暴雨')]
            ])
            db.execute(insert(GameWeatherRate), [{'id': 0}, {'id': 15}, {'id': 91}])
            db.execute(insert(GameWeatherRateEntry), [
                {'rate_id': 15, 'position': i, 'weather_id': key, 'weight': weight}
                for i, (key, weight) in enumerate([(3, 20), (1, 30), (2, 30), (4, 10), (7, 10)])
            ])
            db.execute(insert(GameWeatherRateEntry).values(rate_id=0, position=0, weather_id=2, weight=100))
            db.execute(insert(GameWeatherZone), [
                {'id': 129, 'name': ZONE, 'map_id': 12, 'rate_id': 15},
                {'id': -237, 'name': '优雷卡常风之地', 'map_id': 414, 'rate_id': 0},
            ])
            db.execute(insert(GameWeatherAlias).values(name='常风之地', zone_id=-237))

    def test_current_period_and_forecast_targets(self):
        with patch('backend.weather.time', return_value=DAY + 1399):
            rows = weather_forecast(self.engine, ZONE, 4)
            # Independent unsigned JS forecast targets for this day: 18, 78, 34, 70.
            self.assertEqual([row['weather'] for row in rows], ['阴云', '晴朗', '碧空', '晴朗'])
            self.assertEqual(rows[0]['end_timestamp'], DAY + 1400)
            self.assertEqual(weather_forecast(self.engine, ' 常风之地 ')[0]['territory'], '优雷卡常风之地')
        with patch('backend.weather.time', return_value=DAY + 1400):
            self.assertEqual(weather_forecast(self.engine, ZONE, 12)[0], rows[1])

    def test_wrap_and_previous_weather(self):
        with patch('backend.weather.time', return_value=DAY + 17 * 175):
            rows = fishing_windows(self.engine, ZONE, '', 22, 2, limit=2)
            self.assertEqual([(r['start_timestamp'], r['end_timestamp']) for r in rows],
                             [(DAY + 3850, DAY + 4200), (DAY + 4200, DAY + 4550)])
            filtered = fishing_windows(self.engine, ZONE, '晴朗', 22, 2, '碧空', 1)
            self.assertEqual(filtered, rows[1:])
            self.assertEqual(fishing_windows(self.engine, ZONE, '', 1, 1, limit=1)[0]['start_timestamp'], DAY + 17 * 175)
            self.assertEqual(fishing_windows(self.engine, ZONE, '暴雨', 0, 24), [])

    @patch('backend.weather.time', return_value=DAY)
    def test_published_override_and_new_weather_visible_without_restart(self, clock):
        self.assertEqual(weather_forecast(self.engine, ZONE, 1)[0]['weather'], '阴云')
        with self.engine.begin() as db:
            db.execute(update(GameWeatherZone).where(GameWeatherZone.id == 129).values(override_rate_id=0))
            db.execute(update(GameWeather).where(GameWeather.id == 2).values(name='新晴'))
            db.execute(update(GameVersion).values(version='two', revision=2, digest='b' * 64))
        self.assertEqual(weather_forecast(self.engine, ZONE, 1)[0]['weather'], '新晴')
        self.assertEqual(fishing_windows(self.engine, ZONE, '新晴', 0, 24, '新晴', 1)[0]['previous_weather'], '新晴')
        with self.assertRaisesRegex(ValueError, 'Unknown weather'):
            fishing_windows(self.engine, ZONE, '', 0, 24, '晴朗')

    @patch('backend.weather.time', return_value=DAY)
    def test_repeated_slots_and_exclusive_weight_boundary(self, clock):
        with self.engine.begin() as db:
            db.execute(insert(GameWeatherRateEntry), [
                {'rate_id': 91, 'position': i, 'weather_id': key, 'weight': weight}
                for i, key, weight in [(2, 1, 30), (0, 1, 18), (1, 3, 52)]
            ])
            db.execute(update(GameWeatherZone).values(rate_id=91))
        rows = weather_forecast(self.engine, ZONE, 4)
        self.assertEqual([r['weather'] for r in rows], ['阴云', '碧空', '阴云', '碧空'])

    def test_unpublished_empty_and_invalid_distributions(self):
        for weight in (90, 110, 0):
            with self.subTest(total=weight), self.engine.begin() as db:
                db.execute(delete(GameWeatherRateEntry).where(GameWeatherRateEntry.rate_id == 91))
                if weight:
                    db.execute(insert(GameWeatherRateEntry), [
                        {'rate_id': 91, 'position': i, 'weather_id': 1, 'weight': weight // 2} for i in range(2)
                    ])
                db.execute(update(GameWeatherZone).values(rate_id=91))
            with self.assertRaises(WeatherUnavailable):
                weather_forecast(self.engine, ZONE)
        with self.engine.begin() as db:
            db.execute(update(GameWeatherZone).values(rate_id=0))
            db.execute(delete(GameVersion))
        with self.assertRaises(WeatherUnavailable):
            fishing_windows(self.engine, ZONE, '', 0, 24)

    def test_invalid_inputs(self):
        for args in [(ZONE, 0), (ZONE, 13), ('not a zone', 1)]:
            with self.assertRaises(ValueError):
                weather_forecast(self.engine, *args)
        for start, end in [(-1, 0), (24, 1), (0, -1), (0, 25)]:
            with self.assertRaises(ValueError):
                fishing_windows(self.engine, ZONE, '', start, end)
        with self.assertRaises(ValueError):
            fishing_windows(self.engine, ZONE, 'unknown', 0, 24)
