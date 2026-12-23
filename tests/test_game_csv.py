import csv
import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from backend.game_csv import download_game, load_game
from backend.game_quest import GameQuest, GameQuestEdge
from backend.game_weather import (
    GameWeather, GameWeatherAlias, GameWeatherRate, GameWeatherRateEntry, GameWeatherZone,
)


class RepositorySnapshotTests(unittest.TestCase):
    def test_archived_quests_and_game_sheets(self):
        root = Path(__file__).resolve().parents[1]
        with self.assertLogs('backend.game_csv', 'WARNING') as log:
            rows = load_game(root / 'utils/csv', bootstrap=root / 'db')
        self.assertTrue(any('石卫塔' in line for line in log.output))
        quests = {row['id']: row for row in rows[GameQuest]}
        self.assertEqual(len(quests), 5075)
        self.assertEqual(len(rows[GameQuestEdge]), 4988)
        self.assertIn(dict(quest_id=70552, prerequisite_id=70551, position=0), rows[GameQuestEdge])
        self.assertEqual(sum(q['endpoint'] for q in quests.values()), 14)
        self.assertEqual(sum(q['is_deprecated'] for q in quests.values()), 100)
        self.assertEqual(quests[70551]['language_names']['jp'], '新生祭と西風の海都')
        self.assertEqual(quests[65537]['language_names']['en'], 'A Good Adventurer Is Hard to Find')
        self.assertEqual(quests[65644]['wiki'], '冒险者入门（斧术师）')
        self.assertEqual(quests[65644]['icons'], ['061412'])
        self.assertEqual(quests[68479]['level'], 1)
        self.assertEqual(sum(bool(q.get('tooltip')) for q in quests.values()), 1162)
        self.assertFalse(quests[65536].get('tooltip'))
        self.assertNotIn('tooltip_html', quests[65644])
        self.assertNotRegex(' '.join(line for q in quests.values() for line in q.get('tooltip', [])),
                            r'[<>]|https?://|前置任务：|\{\{\{|70级')
        self.assertEqual(len(rows[GameWeatherRate]), 169)
        totals = {r['id']: 0 for r in rows[GameWeatherRate]}
        for row in rows[GameWeatherRateEntry]:
            totals[row['rate_id']] += row['weight']
        self.assertEqual({k: v for k, v in totals.items() if v != 100}, {142: 90, 167: 0, 168: 0})
        self.assertEqual({w['id']: w['name'] for w in rows[GameWeather]}[101], '红月下')
        self.assertEqual(len(rows[GameWeatherZone]), 464)
        self.assertEqual(sum(z['id'] < 0 for z in rows[GameWeatherZone]), 5)
        self.assertIn(dict(name='常风之地', zone_id=732), rows[GameWeatherAlias])
        self.assertEqual(len(rows[GameWeatherAlias]), 9)


class CsvTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.source = self.root / 'source'
        self.source.mkdir()
        self.quest_header = ['#', 'Name', 'ClassJobLevel[0]', 'EventIconType', 'Issuer{Start}',
                             'Issuer{Location}', 'PreviousQuestJoin', *(f'PreviousQuest[{i}]' for i in range(4)),
                             'SortKey', '', '']
        self.quests = [
            [70058, '\ue0be终点\ue0bf', 50, 'EventIconType#3', 4, 5, 2, 66001, 66000, 0, 0, 1, True, False],
            [66000, '甲', 1, 1, 0, 0, 1, 1, 2, 3, 4, 2, False, True],
            [66001, '乙', 1, 1, 0, 0, 1, 5, 6, 7, 255, 3, False, False],
            [66002, '', 1, 1, 0, 0, 1, 0, 0, 0, 0, 4, False, False],
        ]
        self.write('Quest', self.quest_header, self.quests)
        self.write('Weather', ['#', 'Name'], [[0, ''], [1, '晴'], [2, '雨'], [3, '']])
        self.write('PlaceName', ['#', 'Name'], [[1, '雷克兰德'], [2, ''], [3, '海岸']])
        self.write('TerritoryType', ['#', 'PlaceName', 'Map', 'WeatherRate'],
                   [[9, 1, 10, 0], [10, 1, 10, 1], [11, 2, 0, 0], [13, 3, 3, 2]])
        self.rate_header = ['#', *(f'{k}[{i}]' for i in range(8) for k in ('Weather', 'Rate'))]
        self.rates = [[0, 1, 100] + [0] * 14, [1, 1, 20, 2, 50, 1, 30] + [0] * 10,
                      [2, 3, 90] + [0] * 14, [3] + [0] * 16]
        self.write('WeatherRate', self.rate_header, self.rates)

    def write(self, sheet, header, rows):
        path = self.source / f'{sheet}.csv'
        path.parent.mkdir(exist_ok=True)
        with path.open('w', newline='', encoding='utf-8-sig') as stream:
            writer = csv.writer(stream)
            writer.writerow(header)
            writer.writerows(rows)

    def test_only_csv_translations_prerequisites_and_weights(self):
        self.write('jp/Quest', ['#', 'Name'], [[66000, '日本語']])
        self.write('en/Quest', ['#', 'Name'], [[66000, 'A, B'], [66002, 'Extra']])
        data = load_game(self.source)
        quests = {row['id']: row for row in data[GameQuest]}
        self.assertEqual(quests[66000]['language_names'], {'cn': '甲', 'jp': '日本語', 'en': 'A, B'})
        self.assertEqual(quests[66002]['name'], 'Extra')
        self.assertEqual(quests[70058]['name'], '终点')
        self.assertTrue(quests[70058]['endpoint'])
        self.assertTrue(quests[70058]['is_deprecated'])
        self.assertEqual(quests[70058]['quest_type'], 3)
        self.assertEqual(data[GameQuestEdge], [dict(quest_id=70058, prerequisite_id=66001, position=0),
                                               dict(quest_id=70058, prerequisite_id=66000, position=1)])
        self.assertNotIn('wiki', quests[66000])
        self.assertNotIn(GameWeatherAlias, data)
        self.assertEqual(data[GameWeatherZone], [dict(id=10, name='雷克兰德', map_id=10, rate_id=1),
                                                 dict(id=13, name='海岸', map_id=3, rate_id=2)])
        self.assertIn(dict(id=3, name=''), data[GameWeather])
        self.assertEqual([(r['weather_id'], r['weight']) for r in data[GameWeatherRateEntry] if r['rate_id'] == 1],
                         [(1, 20), (2, 50), (1, 30)])

    def archive(self, model, key, **fields):
        data = [dict(model=f'ffxivbot.{model.lower()}', pk=key, fields=fields)]
        (self.root / f'{model}.json').write_text(json.dumps(data), encoding='utf-8')

    def test_editorial_and_supplement_fields(self):
        self.archive('PlotQuest', 66000, name='手工修正', language_names='{"cn":"旧译","jp":"日文"}',
                     quest_type=3, pre_quests=[66001], endpoint=False, endpoint_desc='', is_deprecated=True,
                     tooltip_html='<p><img alt="123456.png" src="https://bad.example/" onerror="bad()">'
                                  '<a href="https://ff14.huijiwiki.com/wiki/任务:链接">错名</a> 99级</p>'
                                  '<p>前置任务：假<br/>仍不显示</p><p>版本 2.0<script>alert(1)</script></p>'
                                  '<p>&lt;img onerror=bad()&gt;</p><p>开始位置：<span>某地</span></p>')
        self.archive('Weather', 1, name='旧天气')
        self.archive('WeatherRate', 0, rate='[]')
        self.archive('Territory', 7, name='海岸', mapid=3, weather_rate=1, nickname='["岸"]')
        data = load_game(self.source, bootstrap=self.root)
        q = next(q for q in data[GameQuest] if q['id'] == 66000)
        self.assertEqual(q['name_override'], '手工修正')
        self.assertEqual(q['language_names'], {'cn': '甲', 'jp': '日文'})
        self.assertFalse(q['is_deprecated'])
        self.assertEqual(q['wiki'], '链接')
        self.assertEqual(q['icons'], ['123456'])
        self.assertEqual(q['tooltip'], ['版本 2.0', '开始位置： 某地'])
        self.assertFalse(any(e['quest_id'] == 66000 for e in data[GameQuestEdge]))
        self.assertIn(dict(name='岸', zone_id=13), data[GameWeatherAlias])
        self.assertEqual(data[GameWeatherZone][-1]['override_rate_id'], 1)
        self.write('TerritoryType', ['#', 'PlaceName', 'Map', 'WeatherRate'], [[13, 3, 3, 2], [15, 3, 3, 1]])
        with self.assertLogs('backend.game_csv', 'WARNING'), self.assertRaisesRegex(ValueError, 'Ambiguous'):
            load_game(self.source, bootstrap=self.root)

    def test_shifted_cn_quest_flags(self):
        header = self.quest_header + [''] * 7
        types = ['uint32'] * len(self.quest_header) + [
            'bit&08', 'bit&10', 'byte', 'byte', 'uint16', 'bit&20', 'bit&40',
        ]
        row = [66000, '甲', 1, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, True, False, 3, 0, 5, True, False]
        keys = ['key', *range(len(header) - 1)]
        self.write('Quest', keys, [header, types, row])
        quest = load_game(self.source)[GameQuest][0]
        self.assertEqual(quest['quest_type'], 3)
        self.assertTrue(quest['is_deprecated'])
        types[-2] = 'uint32'
        self.write('Quest', keys, [header, types, row])
        with self.assertRaisesRegex(ValueError, 'flag layout'):
            load_game(self.source)

    def test_invalid_references_cycles_and_schema(self):
        for previous, error in [(66003, 'missing prerequisite'), (66000, 'Duplicate'), (70058, 'cycle')]:
            with self.subTest(previous=previous):
                self.quests[0][7] = previous
                self.write('Quest', self.quest_header, self.quests)
                with self.assertRaisesRegex(ValueError, error):
                    load_game(self.source)
        self.write('Quest', self.quest_header, self.quests * 2)
        with self.assertRaisesRegex(ValueError, 'Duplicate ID'):
            load_game(self.source)
        self.write('Quest', ['#', 'Name'], [[66000, '甲']])
        with self.assertRaises(ValueError):
            load_game(self.source)

    def test_invalid_weather(self):
        for weather, weight, error in [(4, 100, 'unknown weather'), (1, 101, 'integer'), (1, 51, 'exceeds')]:
            with self.subTest(weather=weather, weight=weight):
                self.write('WeatherRate', self.rate_header, [[0, weather, weight, 1, 50 if weight == 51 else 0] + [0] * 12])
                with self.assertRaisesRegex(ValueError, error):
                    load_game(self.source)

    def manifest(self) -> Path:
        path = self.root / 'sums'
        path.write_text(''.join(f'{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.relative_to(self.source)}\n'
                                for f in self.source.rglob('*.csv')), encoding='ascii')
        return path

    def test_pinned_download_and_offline_recheck(self):
        self.write('en/Quest', ['#', 'Name'], [[66000, 'Alpha']])
        self.write('jp/Quest', ['#', 'Name'], [[66000, '日本語']])
        revision = 'a' * 40
        dest = self.root / 'versions' / 'one'
        sources = {'thewakingsands/ffxiv-datamining-cn': '', 'xivapi/ffxiv-datamining': 'en',
                   'AinaSnow/FFXIV-Datamining': 'jp'}

        def serve(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.host, 'raw.githubusercontent.com')
            repo, file = request.url.path.lstrip('/').split('/' + revision + '/')
            body = (self.source / sources[repo] / file.removeprefix('csv/')).read_bytes()
            return httpx.Response(200, stream=httpx.ByteStream(body))

        client = httpx.Client(transport=httpx.MockTransport(serve))
        with patch('backend.game_csv.httpx.Client', return_value=client):
            download_game(dest, revision=revision, checksums=self.manifest(), en_revision=revision, jp_revision=revision)
        row = next(q for q in load_game(dest)[GameQuest] if q['id'] == 66000)
        self.assertEqual(row['language_names']['jp'], '日本語')
        with self.assertRaises(FileExistsError):
            download_game(dest, revision=revision, checksums=self.manifest(), en_revision=revision, jp_revision=revision)
        (dest / 'Weather.csv').write_text('#,Name\n1,changed\n')
        with self.assertRaisesRegex(ValueError, 'Checksum mismatch'):
            load_game(dest)

    def test_reject_unsafe_or_incomplete_download_without_publication(self):
        sums = self.manifest()
        dest = self.root / 'version'
        for revision in ('master', 'https://attacker/', '../' + 'a' * 37):
            with self.assertRaisesRegex(ValueError, 'commit SHA'):
                download_game(dest, revision=revision, checksums=sums)
        for status, headers, error in [(302, {'location': 'https://attacker/'}, 'HTTP'),
                                       (200, {'content-length': str(2**30)}, 'integer'),
                                       (200, {}, 'Checksum mismatch')]:
            def serve(request: httpx.Request) -> httpx.Response:
                return httpx.Response(status, headers=headers, stream=httpx.ByteStream(b'bad'))

            client = httpx.Client(transport=httpx.MockTransport(serve))
            with patch('backend.game_csv.httpx.Client', return_value=client), self.assertRaisesRegex(ValueError, error):
                download_game(dest, revision='b' * 40, checksums=sums)
            self.assertFalse(dest.exists())
        sums.write_text('f' * 64 + '  ../Quest.csv\n')
        with self.assertRaisesRegex(ValueError, 'checksum entry'):
            download_game(dest, revision='b' * 40, checksums=sums)
