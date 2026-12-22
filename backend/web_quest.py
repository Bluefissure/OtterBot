import json
import re
from collections import deque
from html import unescape
from dataclasses import dataclass, field
from functools import cache
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import unquote

from fastapi import APIRouter, HTTPException, Query

router = APIRouter(prefix='/quest')
_SOURCE = Path(__file__).resolve().parents[1] / 'db' / 'PlotQuest.json'
_WIKI = re.compile(r'href="https://ff14\.huijiwiki\.com/wiki/([^"#]+)"')
_PAGE_SIZE = 6
_MAX_NODES = 400
_MAX_PATH_NODES = 1200
Kind = Literal['all', 'main', 'side']


def _tooltip(html: str) -> list[str]:
    # Keep paragraph boundaries only. No markup, attributes or remote resources.
    lines = []
    for paragraph in re.split(r'</p>|<br\s*/?>', html):
        text = ' '.join(unescape(re.sub(r'<[^>]*>', ' ', paragraph)).split())
        # Archived prerequisites can name retired quests. Resolve them from graph IDs instead.
        if text and not text.startswith('前置任务：'):
            lines.append(text[:240])
    return lines[:8]


@dataclass(slots=True)
class _Quest:
    id: int
    name: str
    wiki: str
    main: bool
    retired: bool
    pre: list[int]
    endpoint: bool
    description: str
    tooltip: list[str]
    icons: list[str]
    next: list[int] = field(default_factory=list)

    def matches(self, kind: Kind) -> bool:
        return kind == 'all' or self.main == (kind == 'main')

    def summary(self) -> dict:
        return dict(id=self.id, name=self.name, wiki=self.wiki, main=self.main, retired=self.retired)


@cache
def _catalog() -> dict[int, _Quest]:
    quests: dict[int, _Quest] = {}
    try:
        for row in json.loads(_SOURCE.read_bytes()):
            fields = row['fields']
            match = _WIKI.search(fields['tooltip_html'])
            title = unquote(match[1]) if match else ''
            wiki = title[3:] if title.startswith('任务:') and '{' not in title else ''
            quests[row['pk']] = _Quest(
                row['pk'], fields['name'], wiki if wiki != fields['name'] else '',
                fields['quest_type'] == 3, fields['is_deprecated'], fields['pre_quests'],
                fields['endpoint'], fields['endpoint_desc'], _tooltip(fields['tooltip_html']),
                re.findall(r'<img\b[^>]*\balt="([0-9]{6})\.png"', fields['tooltip_html'])[:1],
            )
        for quest in quests.values():
            for parent in quest.pre:
                quests[parent].next.append(quest.id)
    except (OSError, ValueError, KeyError, TypeError):
        raise HTTPException(503, '任务资料暂不可用') from None
    return quests


@router.get('/search')
def search(
    q: Annotated[str, Query(max_length=128)] = '',
    kind: Literal['all', 'main', 'side'] = 'all',
    page: Annotated[int, Query(ge=1)] = 1,
) -> dict:
    term = q.strip().removeprefix('#')
    if not term and kind == 'all':
        return {'items': [], 'total': 0}
    quests = _catalog()
    start = (page - 1) * _PAGE_SIZE
    items = []
    total = 0
    for quest in quests.values():
        if not quest.matches(kind):
            continue
        if term not in quest.name and term not in quest.wiki and term != str(quest.id):
            continue
        if start <= total < start + _PAGE_SIZE:
            items.append(dict(**quest.summary(), prerequisites=[quests[i].name for i in quest.pre]))
        total += 1
    return {'items': items, 'total': total}


def _progress(quests: dict[int, _Quest], root: _Quest) -> dict | None:
    if not root.main:
        return None

    # Nearest version boundary, independent of the visible neighborhood.
    def distance(backwards: bool):
        queue = deque([(root, 0)])
        seen = {root.id}
        while queue:
            quest, steps = queue.popleft()
            if quest.endpoint and (not backwards or steps):
                return quest, steps
            neighbors = quest.pre if backwards else quest.next
            main = [quests[i] for i in neighbors if quests[i].main]
            if backwards and not main:
                return quest, steps + 1
            for other in main:
                if other.id not in seen:
                    seen.add(other.id)
                    queue.append((other, steps + 1))
        return None

    end = distance(False)
    if not end:
        return None
    target, remaining = end
    start = distance(True) if remaining else None
    done = start[1] if start else 1
    return dict(id=target.id, name=target.name, version=target.description,
                remaining=remaining, percentage=round(100 * done / (done + remaining), 1))


def _result(quests: dict[int, _Quest], root: _Quest, columns: dict[int, int], kind: Kind) -> dict:
    nodes = []
    for key, column in columns.items():
        quest = quests[key]
        node = dict(**quest.summary(), tooltip=quest.tooltip, icons=quest.icons, column=column,
                    next=[n for n in quest.next if n in columns])
        node['prerequisites'] = [quests[i].name for i in quest.pre]
        nodes.append(node)
    return dict(nodes=nodes, pre_count=sum(quests[i].matches(kind) for i in root.pre),
                next_count=sum(quests[i].matches(kind) for i in root.next))


@router.get('/{quest_id}/path/{end_id}')
def path(quest_id: int, end_id: int, kind: Kind = 'all') -> dict:
    quests = _catalog()
    if quest_id not in quests or end_id not in quests:
        raise HTTPException(404, '未找到起点或终点任务')
    root = quests[quest_id]

    # Stop at A when walking backwards from B. Only visit these ancestors on the way forward.
    ancestors = {end_id}
    pending = [end_id]
    while pending:
        current = pending.pop()
        if current == quest_id:
            continue
        for parent in quests[current].pre:
            if parent not in ancestors and (parent == quest_id or quests[parent].matches(kind)):
                ancestors.add(parent)
                pending.append(parent)
    if quest_id not in ancestors:
        return _result(quests, root, {}, kind)

    route = {quest_id}
    pending = [quest_id]
    while pending:
        current = pending.pop()
        for child in quests[current].next:
            if child in ancestors and child not in route:
                route.add(child)
                if len(route) > _MAX_PATH_NODES:
                    raise HTTPException(422, '路径过长，请选择中间任务分段查询')
                pending.append(child)

    # A join must appear after every incoming branch, even if a shorter route also exists.
    order = TopologicalSorter({i: [p for p in quests[i].pre if p in route] for i in sorted(route)})
    columns: dict[int, int] = {}
    try:
        for i in order.static_order():
            columns[i] = max((columns[p] + 1 for p in quests[i].pre if p in route), default=0)
    except CycleError:
        raise HTTPException(503, '任务资料存在循环依赖') from None
    return _result(quests, root, columns, kind)


@router.get('/{quest_id}')
def graph(
    quest_id: int,
    depth: Annotated[int, Query(ge=1, le=10)] = 2,
    direction: Literal['both', 'pre', 'next'] = 'both',
    kind: Kind = 'all',
) -> dict:
    quests = _catalog()
    root = quests.get(quest_id)
    if root is None:
        raise HTTPException(404, '未找到任务')

    # Traverse each side separately: siblings of an ancestor are not prerequisites.
    columns = {quest_id: 0}
    for side, step in (('pre', -1), ('next', 1)):
        if direction not in ('both', side):
            continue
        layer = [root]
        for distance in range(1, depth + 1):
            following = []
            for quest in layer:
                for neighbor in quest.pre if side == 'pre' else quest.next:
                    if neighbor in columns or not quests[neighbor].matches(kind):
                        continue
                    if len(columns) >= _MAX_NODES:
                        raise HTTPException(422, '任务图过大，请降低深度')
                    columns[neighbor] = distance * step
                    following.append(quests[neighbor])
            if not following:
                break
            layer = following
    return dict(**_result(quests, root, columns, kind), progress=_progress(quests, root))
