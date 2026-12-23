"""Normalize game sheets for import. Only an explicit bootstrap reads legacy fixtures."""

import argparse
import csv
import hashlib
import json
import logging
import re
import time
from collections import defaultdict
from collections.abc import Iterator
from graphlib import TopologicalSorter
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import unquote

import httpx

from backend.game_quest import GameQuest, GameQuestEdge
from backend.game_weather import (
    GameWeather, GameWeatherAlias, GameWeatherRate, GameWeatherRateEntry, GameWeatherZone,
)

type Row = dict[str, Any]
type GameData = dict[type, list[Row]]

_LOG = logging.getLogger(__name__)
_SHEETS = {
    'Quest.csv': 'plotquest', 'Weather.csv': 'weather', 'WeatherRate.csv': 'weather',
    'TerritoryType.csv': 'territory', 'PlaceName.csv': 'territory',
}
_ENDPOINTS = {
    70058: '重生之境主线任务(2.0)', 65964: '第七星历主线任务(2.x)',
    67205: '苍穹之禁城主线任务(3.0)', 67783: '龙诗战争终章主线任务(3.1-3.3)',
    67895: '龙诗战争尾声主线任务(3.4-3.56)', 68089: '红莲之狂潮主线任务(4.0)',
    68721: '解放战争战后主线任务(4.x)', 69190: '暗影之逆焰主线任务(5.0)',
    69318: '拂晓回归主线任务(5.1-5.3)', 69602: '末日序曲主线任务(5.4-5.55)',
    70000: '晓月之终途主线任务(6.0)', 70136: '崭新的冒险主线任务(6.1-6.2)',
    70289: '崭新的冒险主线任务(6.4-6.5)', 70495: '金曦之遗辉主线任务(7.0)',
    70786: '金曦之遗辉终章主线任务(7.1)',
}
_PREVIOUS = tuple(f'PreviousQuest[{n}]' for n in range(4))
# These byte values in PreviousQuest slots are not quest IDs.
_NON_QUEST = frozenset((*range(8), 255))
_STORY_WEATHER = {'雷克兰德', '珂露西亚岛', '安穆·艾兰', '伊尔美格', '拉凯提卡大森林', '黑风海', '水晶都', '游末邦'}


def _number(value: object, limit: int = 2**31 - 1) -> int:
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or not 0 <= value <= limit:
        raise ValueError(f'Expected an integer in 0..{limit}, got {value!r}')
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or '\x00' in value:
        raise ValueError('Expected non-empty text')
    return value.strip()


def _sheet(path: Path, *columns: str) -> Iterator[tuple[int, dict[str, str]]]:
    """Read only named columns. Quest has >1500 cells and many repeated blank headers."""
    with path.open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.reader(stream, strict=True)
        try:
            header = next(reader, [])
            if header[:1] == ['key']:
                width = len(header)
                header = next(reader, [])
                types = next(reader, [])
                if len(header) != width or len(types) != width:
                    raise ValueError('Malformed key/header/type rows')
                # Newer CN sheets grew before the final flags, but still label the old
                # offsets. Only relocate when the complete typed suffix identifies it.
                if 'IsDeprecated' in columns and 'IsDeprecated' not in header:
                    sort = header.index('SortKey')
                    if types[sort:sort + 2] != ['uint16', 'bit&20']:
                        tail = ['bit&08', 'bit&10', 'byte', 'byte', 'uint16', 'bit&20', 'bit&40']
                        if types[-7:] != tail or any(header[-7:]) or sort >= width - 7:
                            raise ValueError('Unrecognized Quest flag layout')
                        header[header.index('EventIconType')] = ''
                        header[-5] = 'EventIconType'
                        header[-2] = 'IsDeprecated'
            if header[:1] != ['#'] or header.count('#') != 1:
                raise ValueError('Expected # ID column')
            if 'IsDeprecated' in columns and 'IsDeprecated' not in header:
                # The legacy extract names neither of the two flag bits after SortKey.
                index = header.index('SortKey') + 1
                if index >= len(header) or header[index]:
                    raise ValueError('Missing deprecated flag after SortKey')
                header[index] = 'IsDeprecated'
            for key in columns:
                if header.count(key) != 1:
                    raise ValueError(f'Expected exactly one {key} column')
            selected = {key: header.index(key) for key in columns}
            seen: set[int] = set()
            for cells in reader:
                if len(cells) != len(header):
                    raise ValueError('Wrong column count')
                identity = _number(cells[0])
                if identity in seen:
                    raise ValueError(f'Duplicate ID {identity}')
                seen.add(identity)
                yield identity, {key: cells[i].strip() for key, i in selected.items()}
            if not seen:
                raise ValueError('Empty sheet')
        except (ValueError, csv.Error) as exc:
            raise ValueError(f'{path}:{reader.line_num}: {exc}') from exc


def _fixture(directory: Path, model: str) -> Iterator[tuple[int, Row]]:
    path = directory / f'{model}.json'
    with path.open(encoding='utf-8') as stream:
        objects = json.load(stream)
    if not isinstance(objects, list) or not objects:
        raise ValueError(f'{path}: expected non-empty fixture')
    seen: set[int] = set()
    for obj in objects:
        if not isinstance(obj, dict) or obj.get('model') != f'ffxivbot.{model.lower()}' or not isinstance(obj.get('fields'), dict):
            raise ValueError(f'{path}: malformed fixture')
        key = _number(obj.get('pk'))
        if key in seen:
            raise ValueError(f'{path}: duplicate ID {key}')
        seen.add(key)
        yield key, obj['fields']


class _Supplement(HTMLParser):
    """Extract only paragraph text, the primary Wiki title and one numeric icon ID."""

    def __init__(self) -> None:
        super().__init__()
        self.wiki = ''
        self.icons: list[str] = []
        self.lines: list[str] = []
        self.parts: list[str] = []
        self.paragraph = 0
        self.in_paragraph = False
        self.blocked = ''
        self.prerequisite = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.blocked:
            return
        if tag in ('script', 'style', 'iframe', 'template', 'svg', 'object', 'noscript'):
            self.blocked = tag
        elif tag == 'p':
            self.paragraph += 1
            self.in_paragraph = True
            self.prerequisite = False
        elif tag == 'br':
            self._flush()
        elif self.paragraph == 1 and self.in_paragraph:
            if tag == 'a' and not self.wiki:
                url = dict(attrs).get('href') or ''
                prefix = 'https://ff14.huijiwiki.com/wiki/'
                if url.startswith(prefix):
                    title = unquote(url[len(prefix):]).strip()
                    if re.fullmatch(r'任务:[^<>\x00-\x1f{}\[\]#?\\]+', title):
                        self.wiki = title[3:]
            elif tag == 'img' and not self.icons:
                icon = re.fullmatch(r'([0-9]{6})\.png', dict(attrs).get('alt') or '')
                if icon:
                    self.icons.append(icon[1])

    def handle_data(self, data: str) -> None:
        if self.in_paragraph and not self.blocked:
            self.parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self.blocked:
            if tag == self.blocked:
                self.blocked = ''
        elif tag == 'p':
            self._flush()
            self.in_paragraph = False

    def _flush(self) -> None:
        text = ' '.join(' '.join(self.parts).split())
        self.parts.clear()
        if text.startswith(('前置任务：', '前置任务:')):
            self.prerequisite = True
        if self.prerequisite or not text:
            return
        if self.paragraph == 1 and (self.wiki or self.icons or re.search(r'\d+\s*级$', text)):
            return  # Game data owns the title and level.
        if re.search(r'[<>\x00]|\{\{|\}\}|://', text):
            return
        if len(text) > 240 or len(self.lines) >= 8:
            raise ValueError('Oversized archived quest supplement')
        self.lines.append(text)


def _quest_name(name: str) -> str:
    return name.replace('\ue0be', '').replace('\ue0bf', '').strip()


def _quests(directory: Path, path: Path, bootstrap: Path | None) -> GameData:
    quests: dict[int, Row] = {}
    graph: dict[int, list[int]] = {}
    if bootstrap is not None:
        for key, fields in _fixture(bootstrap, 'PlotQuest'):
            languages = json.loads(fields['language_names'])
            if not isinstance(languages, dict) or not isinstance(fields['pre_quests'], list):
                raise ValueError(f'Invalid archived quest {key}')
            if type(fields['is_deprecated']) is not bool or type(fields['endpoint']) is not bool:
                raise ValueError(f'Invalid archived flags for quest {key}')
            name = _text(fields['name'])
            row: Row = dict(id=key, name=name, quest_type=_number(fields['quest_type']),
                           is_deprecated=fields['is_deprecated'], endpoint=fields['endpoint'],
                           endpoint_desc=fields['endpoint_desc'],
                           language_names={_text(k): _text(v) for k, v in languages.items()})
            # A distinct display name is an editorial correction, not an old translation.
            if 'cn' in languages and languages['cn'] != name:
                row['name_override'] = name
            html = fields['tooltip_html']
            if html and '{{{' not in html:
                supplement = _Supplement()
                supplement.feed(html)
                supplement.close()
                row.update(wiki=supplement.wiki, tooltip=supplement.lines, icons=supplement.icons)
            quests[key] = row
            graph[key] = [_number(i) for i in fields['pre_quests']]

    translations: dict[int, dict[str, str]] = defaultdict(dict)
    for lang in ('en', 'jp'):
        source = directory / lang / 'Quest.csv'
        if source.exists():
            for key, values in _sheet(source, 'Name'):
                if name := _quest_name(values['Name']):
                    translations[key][lang] = name

    for key, values in _sheet(path, 'Name', 'EventIconType', 'ClassJobLevel[0]', 'Issuer{Start}',
                              'Issuer{Location}', 'PreviousQuestJoin', 'IsDeprecated', *_PREVIOUS):
        name = _quest_name(values['Name'])
        extra = translations.pop(key, {})
        if not name and (key in quests or not extra):
            if key in quests:
                quests[key]['language_names'].update(extra)
            continue
        if key in _NON_QUEST or values['IsDeprecated'] not in ('True', 'False'):
            raise ValueError(f'Invalid quest ID or deprecated flag: {key}')
        row = quests.setdefault(key, {'id': key, 'language_names': {}})
        names = row['language_names']
        names.update(extra)
        if name:
            names['cn'] = _text(name)
        row.update(name=name or next(iter(extra.values())),
                   quest_type=_number(values['EventIconType'].removeprefix('EventIconType#') or '0'),
                   level=_number(values['ClassJobLevel[0]'], 65535),
                   issuer_id=_number(values['Issuer{Start}'], 2**32 - 1),
                   issuer_location_id=_number(values['Issuer{Location}'], 2**32 - 1),
                   previous_quest_join=_number(values['PreviousQuestJoin'], 255),
                   is_deprecated=values['IsDeprecated'] == 'True')
        if key in _ENDPOINTS and not row.get('endpoint'):
            row.update(endpoint=True, endpoint_desc=_ENDPOINTS[key])
        graph[key] = [i for col in _PREVIOUS if (i := _number(values[col])) not in _NON_QUEST]
    for key, extra in translations.items():
        if key not in quests:
            raise ValueError(f'Translation has no corresponding quest: {key}')
        quests[key]['language_names'].update(extra)
    if not quests:
        raise ValueError('No named quests')
    edges: list[Row] = []
    for quest, parents in graph.items():
        if len(set(parents)) != len(parents) or any(i not in quests for i in parents):
            raise ValueError(f'Duplicate or missing prerequisite for {quest}: {parents}')
        edges.extend(dict(quest_id=quest, prerequisite_id=i, position=n) for n, i in enumerate(parents))
    TopologicalSorter(graph).prepare()
    return {GameQuest: list(quests.values()), GameQuestEdge: edges}


def _weather(paths: dict[str, Path], bootstrap: Path | None) -> GameData:
    names = {key: row['Name'] for key, row in _sheet(paths['Weather.csv'], 'Name')}
    rates: dict[int, list[tuple[int, int]]] = {}
    slots = [(f'Weather[{i}]', f'Rate[{i}]') for i in range(8)]
    for key, row in _sheet(paths['WeatherRate.csv'], *(k for pair in slots for k in pair)):
        rates[key] = [(_number(row[w]), _number(row[r], 100)) for w, r in slots]
    if bootstrap is not None:
        for key, fields in _fixture(bootstrap, 'Weather'):
            names.setdefault(key, fields['name'])
        for key, fields in _fixture(bootstrap, 'WeatherRate'):
            if key not in rates:
                rates[key] = [(_number(i), _number(w, 100)) for i, w in json.loads(fields['rate'])]

    entries: list[Row] = []
    referenced: set[int] = set()
    for key, pairs in rates.items():
        if sum(weight for _, weight in pairs) > 100:
            raise ValueError(f'WeatherRate {key} exceeds 100')
        for position, (weather, weight) in enumerate(pairs):
            if not weight:
                continue
            if not weather or weather not in names:
                raise ValueError(f'WeatherRate {key}: unknown weather {weather}')
            referenced.add(weather)
            entries.append(dict(rate_id=key, position=position, weather_id=weather, weight=weight))
    weather_rows = [dict(id=key, name=name) for key, name in names.items() if name or key in referenced]
    if not weather_rows:
        raise ValueError('No weather data')

    places = {key: row['Name'] for key, row in _sheet(paths['PlaceName.csv'], 'Name')}
    candidates: dict[str, list[Row]] = defaultdict(list)
    for key, row in _sheet(paths['TerritoryType.csv'], 'PlaceName', 'Map', 'WeatherRate'):
        place = _number(row['PlaceName'])
        if not place:
            continue
        rate = _number(row['WeatherRate'])
        if place not in places or rate not in rates:
            raise ValueError(f'TerritoryType {key}: unknown place {place} or rate {rate}')
        name = places[place]
        if not name:
            continue
        candidates[name].append(dict(id=key, name=name, map_id=_number(row['Map']), rate_id=rate))
    zones: dict[str, Row] = {}
    conflicts = 0
    for name, options in candidates.items():
        # Some story instances in Norvrandt have permanent weather. Prefer the field zone.
        if name in _STORY_WEATHER:
            options = [o for o in options if not any(w == 100 for _, w in rates[o['rate_id']])]
            if not options:
                raise ValueError(f'No field weather for {name}')
        chosen = min(options, key=lambda o: o['id'])
        if len(options) > 1:
            conflicts += 1
            _LOG.debug('%s: TerritoryType candidates %s; selected %s', name, [o['id'] for o in options], chosen['id'])
        zones[name] = chosen
    if conflicts:
        _LOG.warning('%d duplicate territory names: selected lowest eligible TerritoryType ID (details at DEBUG)', conflicts)
    if not zones:
        raise ValueError('No named territories')
    data: GameData = {GameWeather: weather_rows, GameWeatherRate: [{'id': i} for i in rates],
                      GameWeatherRateEntry: entries}
    aliases: dict[str, int] = {}
    if bootstrap is not None:
        historical: set[str] = set()
        for pk, fields in _fixture(bootstrap, 'Territory'):
            name = _text(fields['name'])
            if name in historical or not pk:
                raise ValueError(f'Ambiguous archived territory: {name}')
            historical.add(name)
            rate = fields['weather_rate']
            if rate is not None and _number(rate) not in rates:
                raise ValueError(f'Unknown archived rate for {name}')
            map_id = _number(fields['mapid'])
            nicknames = json.loads(fields['nickname'])
            if not isinstance(nicknames, list):
                raise ValueError(f'Invalid aliases for {name}')
            if name not in zones:
                if rate is None:
                    raise ValueError(f'Archived territory has no weather rate: {name}')
                zones[name] = dict(id=-pk, name=name, map_id=map_id, rate_id=rate)
            else:
                # A different instance of the same name is not a manual correction.
                zone = zones[name]
                options = candidates[name]
                override = rate is not None and not any(o['rate_id'] == rate for o in options)
                if (override or nicknames) and (map_id != zone['map_id'] or sum(o['map_id'] == map_id for o in options) != 1):
                    raise ValueError(f'Ambiguous archived territory mapping: {name}')
                if override:
                    zone['override_rate_id'] = rate
                elif rate is not None and rate != zone['rate_id']:
                    _LOG.warning('%s: archived instance rate %s differs from selected CSV rate %s', name, rate, zone['rate_id'])
            for alias in nicknames:
                alias = _text(alias)
                if alias in aliases:
                    raise ValueError(f'Duplicate weather alias: {alias}')
                aliases[alias] = zones[name]['id']
        if aliases.keys() & zones.keys():
            raise ValueError('Weather alias conflicts with a territory name')
    data[GameWeatherZone] = list(zones.values())
    if bootstrap is not None:
        data[GameWeatherAlias] = [dict(name=name, zone_id=key) for name, key in aliases.items()]
    return data


def load_game(directory: Path, *, bootstrap: Path | None = None) -> GameData:
    """Load a complete snapshot in FK order; absent editorial columns are not updates."""
    if (directory / 'REVISIONS').exists():
        _verify_snapshot(directory)
    root = directory / 'cn' if (directory / 'cn').is_dir() else directory
    nested = (root / 'plotquest' / 'Quest.csv').exists()
    paths = {file: (root / folder if nested else root) / file for file, folder in _SHEETS.items()}
    try:
        return _quests(directory, paths['Quest.csv'], bootstrap) | _weather(paths, bootstrap)
    except (KeyError, TypeError) as exc:
        raise ValueError(f'Malformed game data: {exc}') from exc


_REPOSITORIES = {
    'cn': 'thewakingsands/ffxiv-datamining-cn',
    'en': 'xivapi/ffxiv-datamining',
    'jp': 'AinaSnow/FFXIV-Datamining',
}
_MAX_BYTES = 64 * 1024 * 1024


def _sources(revisions: dict[str, str]) -> dict[str, str]:
    if 'cn' not in revisions or not revisions.keys() <= _REPOSITORIES.keys():
        raise ValueError('Expected cn and optional en/jp revisions')
    urls: dict[str, str] = {}
    for lang, revision in revisions.items():
        if not re.fullmatch('[a-f0-9]{40}', revision):
            raise ValueError(f'{lang}: expected a full lowercase Git commit SHA')
        base = f'https://raw.githubusercontent.com/{_REPOSITORIES[lang]}/{revision}'
        if lang == 'cn':
            urls.update((file, f'{base}/{file}') for file in _SHEETS)
        else:
            prefix = 'csv/' if lang == 'en' else ''
            urls[f'{lang}/Quest.csv'] = f'{base}/{prefix}Quest.csv'
    return urls


def _checksums(path: Path, sources: dict[str, str]) -> dict[str, str]:
    checksums = {}
    for line in path.read_text(encoding='ascii').splitlines():
        match = re.fullmatch(r'([a-fA-F0-9]{64}) [ *](.+)', line)
        if not match or match[2] not in sources or match[2] in checksums:
            raise ValueError('Invalid, duplicate or unexpected checksum entry')
        checksums[match[2]] = match[1].lower()
    if checksums.keys() != sources.keys():
        raise ValueError('Missing checksums')
    return checksums


def _verify_snapshot(directory: Path) -> None:
    revisions = {}
    for line in (directory / 'REVISIONS').read_text(encoding='ascii').splitlines():
        lang, revision = line.split()
        if lang in revisions:
            raise ValueError(f'Duplicate revision: {lang}')
        revisions[lang] = revision
    sources = _sources(revisions)
    for extra in ('cn', 'plotquest', 'en/Quest.csv', 'jp/Quest.csv'):
        if (directory / extra).exists() and extra not in sources:
            raise ValueError(f'Unexpected source in pinned snapshot: {extra}')
    for file, checksum in _checksums(directory / 'SHA256SUMS', sources).items():
        with (directory / file).open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != checksum:
                raise ValueError(f'Checksum mismatch: {file}')


def _fetch(client: httpx.Client, url: str, target: Path, checksum: str) -> None:
    deadline = time.monotonic() + 120
    digest = hashlib.sha256()
    size = 0
    with client.stream('GET', url) as response:
        if response.status_code != 200 or response.headers.get('content-encoding', 'identity') != 'identity':
            raise ValueError(f'Unexpected HTTP response for {target.name}: {response.status_code}')
        length = response.headers.get('content-length')
        if length is not None:
            _number(length, _MAX_BYTES)
        with target.open('xb') as stream:
            for chunk in response.iter_raw():
                size += len(chunk)
                if size > _MAX_BYTES or time.monotonic() > deadline:
                    raise ValueError(f'Download exceeded limits: {target.name}')
                digest.update(chunk)
                stream.write(chunk)
    if digest.hexdigest() != checksum:
        raise ValueError(f'Checksum mismatch: {target.name}')


def download_game(destination: Path, *, revision: str, checksums: Path,
                  en_revision: str | None = None, jp_revision: str | None = None) -> None:
    """Publish one immutable source directory after verifying every sheet and foreign key."""
    revisions = {'cn': revision}
    if en_revision is not None:
        revisions['en'] = en_revision
    if jp_revision is not None:
        revisions['jp'] = jp_revision
    sources = _sources(revisions)
    expected = _checksums(checksums, sources)
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as temp:
        stage = Path(temp)
        with httpx.Client(timeout=20, follow_redirects=False, trust_env=False,
                          headers={'Accept-Encoding': 'identity'}) as client:
            for file, url in sources.items():
                target = stage / file
                target.parent.mkdir(exist_ok=True)
                _fetch(client, url, target, expected[file])
        load_game(stage)
        (stage / 'REVISIONS').write_text(''.join(f'{k} {v}\n' for k, v in revisions.items()), encoding='ascii')
        (stage / 'SHA256SUMS').write_text(''.join(f'{v}  {k}\n' for k, v in expected.items()), encoding='ascii')
        stage.rename(destination)


def main() -> None:
    parser = argparse.ArgumentParser(description='Download and verify a pinned game CSV snapshot')
    parser.add_argument('destination', type=Path, help='New version directory (must not exist)')
    parser.add_argument('--revision', required=True, help='Full commit SHA of the Chinese sheets')
    parser.add_argument('--en-revision', help='Full commit SHA for optional English quest names')
    parser.add_argument('--jp-revision', help='Full commit SHA for optional Japanese quest names')
    parser.add_argument('--checksums', type=Path, required=True, help='Trusted sha256sum file for all requested sheets')
    try:
        download_game(**vars(parser.parse_args()))
    except (OSError, ValueError, httpx.HTTPError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
