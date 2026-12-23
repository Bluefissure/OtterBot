import csv
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.catalog import Territory
from backend.database import Base
from backend.game_quest import GameQuest, GameQuestEdge
from backend.game_version import GameVersion
from backend.game_weather import GameWeatherAlias, GameWeatherRateEntry, GameWeatherZone
from backend.import_game import import_game


class GameImportTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        self.addCleanup(self.engine.dispose)
        tables = [t for t in Base.metadata.tables.values() if t.name.startswith('game_') or t.name == 'territories']
        Base.metadata.create_all(self.engine, tables=tables)
        self.source = Path(self.enterContext(TemporaryDirectory()))
        self.write('Weather', ['#', 'Name'], [[1, '晴'], [2, '雨']])
        self.write('PlaceName', ['#', 'Name'], [[1, '河岸']])
        self.write('TerritoryType', ['#', 'PlaceName', 'Map', 'WeatherRate'], [[7, 1, 2, 1]])
        self.rate_header = ['#', *(f'{name}[{i}]' for i in range(8) for name in ('Weather', 'Rate'))]
        self.write('WeatherRate', self.rate_header, [[1, 1, 70, 2, 30] + [0] * 12, [2, 2, 100] + [0] * 14])
        self.quest_header = ['#', 'Name', 'EventIconType', 'ClassJobLevel[0]', 'Issuer{Start}',
                             'Issuer{Location}', 'PreviousQuestJoin', *(f'PreviousQuest[{i}]' for i in range(4)),
                             'IsDeprecated']
        self.quests = [[65537, '起点', 3, 2, 0, 0, 1, 0, 0, 0, 0, False],
                       [65538, '交汇', 3, 3, 0, 0, 1, 65537, 0, 0, 0, False],
                       [65539, '旧支线', 1, 4, 0, 0, 1, 65538, 0, 0, 0, False]]
        self.write('Quest', self.quest_header, self.quests)

    def write(self, sheet, fields, rows):
        with (self.source / f'{sheet}.csv').open('w', encoding='utf-8', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(fields)
            writer.writerows(rows)

    def test_preview_replay_and_version_only_publication(self):
        preview = import_game(self.engine, self.source, version='one')
        self.assertEqual(preview['tables']['game_quest']['missing'], 3)
        with Session(self.engine) as session:
            self.assertIsNone(session.get(GameVersion, 1))
            self.assertIsNone(session.get(GameQuest, 65537))
        first = import_game(self.engine, self.source, version='one', apply=True)
        self.assertEqual(first['digest'], preview['digest'])
        self.write('Quest', self.quest_header, reversed(self.quests))
        replay = import_game(self.engine, self.source, version='one', apply=True)
        self.assertFalse(replay['publish'])
        self.assertEqual(replay['revision'], 1)
        self.assertEqual(import_game(self.engine, self.source, version='two', apply=True)['revision'], 2)
        with Session(self.engine) as session:
            self.assertEqual(session.get_one(GameVersion, 1).version, 'two')
            self.assertEqual(session.get_one(GameQuest, 65538).name, '交汇')

    def test_bootstrap_replay_and_offline_upgrade(self):
        archive = self.source / 'archive'
        archive.mkdir()
        html = ('<p><img alt="001234.png"><a href="https://ff14.huijiwiki.com/wiki/任务:旧名">旧名</a>99级</p>'
                '<p>补充<script>unsafe</script></p><p>前置任务：旧任务</p>')
        for model, key, fields in (
            ('PlotQuest', 65537, dict(name='旧名', language_names='{"cn":"旧名","en":"Start","jp":"開始"}',
                                     quest_type=1, is_deprecated=True, endpoint=True, endpoint_desc='标记',
                                     pre_quests=[], tooltip_html=html)),
            ('Weather', 1, dict(name='旧晴')),
            ('WeatherRate', 1, dict(rate='[[1,100]]')),
            ('Territory', 99, dict(name='河岸', mapid=2, weather_rate=2, nickname='["江边"]')),
        ):
            fixture = [dict(model=f'ffxivbot.{model.lower()}', pk=key, fields=fields)]
            (archive / f'{model}.json').write_text(json.dumps(fixture), encoding='utf-8')
        import_game(self.engine, self.source, version='one', bootstrap=archive, apply=True)
        replay = import_game(self.engine, self.source, version='one', bootstrap=archive, apply=True)
        self.assertFalse(replay['publish'])
        self.assertEqual(replay['revision'], 1)
        (self.source / 'en').mkdir()
        self.write('en/Quest', ['#', 'Name'], [[65537, 'Beginning']])
        self.assertTrue(import_game(self.engine, self.source, version='two', bootstrap=archive)['publish'])
        with self.assertRaisesRegex(ValueError, 'Bootstrap'):
            import_game(self.engine, self.source, version='two', bootstrap=archive, apply=True)
        archive.rename(self.source / 'offline')
        import_game(self.engine, self.source, version='two', apply=True)
        with Session(self.engine) as session:
            self.assertEqual(session.get_one(GameVersion, 1).revision, 2)
            quest = session.get_one(GameQuest, 65537)
            self.assertEqual((quest.name, quest.quest_type, quest.level, quest.is_deprecated), ('起点', 3, 2, False))
            self.assertEqual(quest.language_names, {'cn': '起点', 'en': 'Beginning', 'jp': '開始'})
            self.assertEqual((quest.wiki, quest.icons, quest.tooltip), ('旧名', ['001234'], ['补充']))
            self.assertEqual((quest.endpoint, quest.endpoint_desc), (True, '标记'))
            self.assertEqual(session.get_one(GameWeatherAlias, '江边').zone_id, 7)
            self.assertEqual(session.get_one(GameWeatherZone, 7).override_rate_id, 2)

    def test_update_preserves_manual_fields_mirror_and_missing_owners(self):
        import_game(self.engine, self.source, version='one', apply=True)
        with Session(self.engine) as session, session.begin():
            quest = session.get_one(GameQuest, 65538)
            quest.language_names = {'en': 'Crossing', 'jp': '交差点'}
            quest.name_override, quest.aliases = '人工', ['别名']
            quest.wiki, quest.tooltip, quest.icons = '旧标题', ['补充'], ['123456']
            quest.endpoint, quest.endpoint_desc = True, '终点'
            session.get_one(GameWeatherZone, 7).override_rate_id = 2
            session.add(GameWeatherAlias(name='江边', zone_id=7))
            session.add(Territory(id=7, name='镜像', nickname='旧别名', map_id=99, weather_rate_id=77))
        self.quests[1][1] = '新名'
        self.quests[1][7] = 0
        self.write('Quest', self.quest_header, self.quests[:2])
        self.write('WeatherRate', self.rate_header, [[1] + [0] * 16])
        self.write('PlaceName', ['#', 'Name'], [[1, '新河岸']])
        preview = import_game(self.engine, self.source, version='two')
        self.assertEqual(preview['tables']['game_quest_edge']['removed'], 1)
        self.assertEqual(preview['tables']['game_weather_rate_entry']['removed'], 2)
        self.assertEqual(preview['tables']['game_quest']['extra'], 1)
        import_game(self.engine, self.source, version='two', apply=True)
        self.assertFalse(import_game(self.engine, self.source, version='two')['publish'])
        with Session(self.engine) as session:
            q = session.get_one(GameQuest, 65538)
            self.assertEqual((q.name, q.name_override, q.aliases), ('新名', '人工', ['别名']))
            self.assertEqual((q.wiki, q.tooltip, q.icons), ('旧标题', ['补充'], ['123456']))
            self.assertEqual((q.endpoint, q.endpoint_desc), (True, '终点'))
            self.assertEqual(q.language_names['jp'], '交差点')
            self.assertEqual(q.language_names['en'], 'Crossing')
            self.assertEqual(session.get_one(GameQuest, 65539).name, '旧支线')
            self.assertEqual(session.execute(select(GameQuestEdge.quest_id, GameQuestEdge.prerequisite_id)).all(),
                             [(65539, 65538)])
            self.assertEqual(session.scalars(select(GameWeatherRateEntry.rate_id)).all(), [2])
            zone = session.get_one(GameWeatherZone, 7)
            self.assertEqual((zone.name, zone.override_rate_id), ('新河岸', 2))
            self.assertEqual(session.get_one(GameWeatherAlias, '江边').zone_id, 7)
            mirror = session.get_one(Territory, 7)
            self.assertEqual((mirror.name, mirror.map_id, mirror.weather_rate_id), ('镜像', 99, 77))

    def test_database_failure_rolls_back_preceding_tables_and_version(self):
        first = import_game(self.engine, self.source, version='one', apply=True)
        self.quests[0][1] = '变更'
        self.write('Quest', self.quest_header, self.quests)
        self.write('WeatherRate', self.rate_header, [[1, 2, 100] + [0] * 14])
        with self.engine.begin() as connection:
            connection.exec_driver_sql("""CREATE TRIGGER reject_rate BEFORE UPDATE ON game_weather_rate_entry
                                          BEGIN SELECT RAISE(ABORT, 'reject rate'); END""")
        with self.assertRaisesRegex(IntegrityError, 'reject rate'):
            import_game(self.engine, self.source, version='two', apply=True)
        with Session(self.engine) as session:
            version = session.get_one(GameVersion, 1)
            self.assertEqual((version.version, version.revision, version.digest), ('one', 1, first['digest']))
            self.assertEqual(session.get_one(GameQuest, 65537).name, '起点')
            self.assertEqual(session.get_one(GameWeatherRateEntry, (1, 1)).weight, 30)

    def test_invalid_sources_never_publish(self):
        for invalid in (self.quests * 2, self.quests[1:], [self.quests[0][:4] + [2**64] + self.quests[0][5:]]):
            self.write('Quest', self.quest_header, invalid)
            with self.assertRaises(ValueError):
                import_game(self.engine, self.source, version='bad', apply=True)
        with Session(self.engine) as session:
            self.assertIsNone(session.get(GameVersion, 1))
            self.assertIsNone(session.get(GameQuest, 65537))
