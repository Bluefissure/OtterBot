from collections import deque
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache, partial
from graphlib import CycleError, TopologicalSorter
from itertools import islice
from threading import Lock
from typing import Literal
from weakref import WeakKeyDictionary

from fastapi import HTTPException
from sqlalchemy import Connection, Engine, select
from sqlalchemy.exc import SQLAlchemyError

from .game_quest import GameQuest, GameQuestEdge
from .game_version import GameVersion

_PAGE_SIZE = 6
_MAX_NODES = 400
_MAX_PATH_NODES = 1200
Kind = Literal['all', 'main', 'side']


@dataclass(slots=True)
class _Quest:
    id: int
    name: str
    wiki: str
    main: bool
    retired: bool
    endpoint: bool
    description: str
    names: tuple[str, ...]
    pre: list[int] = field(default_factory=list)
    next: list[int] = field(default_factory=list)

    def matches(self, kind: Kind) -> bool:
        return kind == 'all' or self.main == (kind == 'main')

    def summary(self) -> dict:
        return dict(id=self.id, name=self.name, wiki=self.wiki, main=self.main, retired=self.retired)


_Catalog = dict[int, _Quest]


class _Generation:
    def __init__(self, revision: int, quests: _Catalog):
        self.revision = revision
        self.quests = quests
        self.search = lru_cache(128)(partial(_search, quests))
        self.path = lru_cache(32)(partial(_path_columns, quests))
        self.progress = lru_cache(128)(partial(_progress, quests))


@dataclass(slots=True)
class _State:
    building: Lock = field(default_factory=Lock)
    current: _Generation | None = None


_catalogs: WeakKeyDictionary[Engine, _State] = WeakKeyDictionary()
_catalog_lock = Lock()


def _load(db: Connection) -> _Catalog:
    # Only the search and traversal index is shared; fetch tooltip details for visible nodes.
    quests: _Catalog = {}
    fields = select(
        GameQuest.id, GameQuest.name, GameQuest.name_override, GameQuest.wiki,
        GameQuest.quest_type, GameQuest.is_deprecated, GameQuest.endpoint, GameQuest.endpoint_desc,
        GameQuest.language_names, GameQuest.aliases,
    ).order_by(GameQuest.id)
    for row in db.execute(fields):
        name = row.name_override or row.name
        quests[row.id] = _Quest(
            row.id, name, row.wiki if row.wiki != name else '', row.quest_type == 3,
            row.is_deprecated, row.endpoint, row.endpoint_desc,
            tuple(dict.fromkeys((name, row.name, row.wiki, *row.language_names.values(), *row.aliases))),
        )
    if not quests:
        raise HTTPException(503, '任务资料暂不可用')
    edge = GameQuestEdge
    links = select(edge.quest_id, edge.prerequisite_id).order_by(edge.quest_id, edge.position, edge.prerequisite_id)
    for child, parent in db.execute(links):
        quests[child].pre.append(parent)
        quests[parent].next.append(child)
    return quests


@contextmanager
def _snapshot(engine: Engine) -> Generator[tuple[Connection, _Generation]]:
    with _catalog_lock:
        state = _catalogs.get(engine)
        if state is None:
            state = _catalogs[engine] = _State()
    try:
        retried = False
        while True:
            # Queue outside the pool. A builder can still start during checkout.
            with state.building:
                current = state.current
            with engine.connect() as db:
                if db.dialect.name == 'postgresql':
                    db.execution_options(isolation_level='REPEATABLE READ', postgresql_readonly=True)
                elif db.dialect.name == 'sqlite':
                    db.exec_driver_sql('BEGIN')
                revision = db.scalar(select(GameVersion.revision).where(GameVersion.id == 1))
                if revision is None:
                    raise HTTPException(503, '任务资料暂不可用')
                if current is None or current.revision != revision:
                    if not state.building.acquire(blocking=False):
                        continue
                    try:
                        current = state.current
                        if current is not None and current.revision > revision:
                            # Late snapshot, or a database that stopped advancing monotonically.
                            if retried:
                                raise HTTPException(503, '任务资料暂不可用')
                            retried = True
                            continue
                        if current is None or current.revision != revision:
                            current = state.current = _Generation(revision, _load(db))
                    finally:
                        state.building.release()
                yield db, current
                return
    except SQLAlchemyError:
        raise HTTPException(503, '任务资料暂不可用') from None


def search(engine: Engine, q: str, kind: Kind = 'all', page: int = 1) -> dict:
    term = q.strip().removeprefix('#')
    with _snapshot(engine) as (_, generation):
        if not term and kind == 'all':
            return {'items': [], 'total': 0}
    return generation.search(term, kind, min(page, len(generation.quests) + 1))


def _search(quests: _Catalog, term: str, kind: Kind, page: int) -> dict:
    start = (page - 1) * _PAGE_SIZE
    items = []
    total = 0
    for quest in quests.values():
        if not quest.matches(kind):
            continue
        if term and term != str(quest.id) and not any(term in name for name in quest.names):
            continue
        if start <= total < start + _PAGE_SIZE:
            items.append(dict(**quest.summary(), prerequisites=[quests[i].name for i in quest.pre]))
        total += 1
    return {'items': items, 'total': total}


def _progress(quests: _Catalog, quest_id: int) -> dict | None:
    root = quests[quest_id]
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


def _result(db: Connection, quests: _Catalog, root: _Quest, columns: dict[int, int], kind: Kind) -> dict:
    nodes = []
    fields = select(GameQuest.id, GameQuest.level, GameQuest.tooltip, GameQuest.icons)
    details = {}
    if columns:
        details = {row.id: row for row in db.execute(fields.where(GameQuest.id.in_(columns.keys())))}
    for key, column in columns.items():
        quest = quests[key]
        row = details[key]
        level = f' {row.level}级' if row.level and row.level != 65535 else ''
        tooltip = [quest.name + level, *row.tooltip] if level or row.tooltip else []
        node = dict(**quest.summary(), tooltip=tooltip, icons=row.icons, column=column,
                    next=[n for n in quest.next if n in columns])
        node['prerequisites'] = [quests[i].name for i in quest.pre]
        nodes.append(node)
    return dict(nodes=nodes, pre_count=sum(quests[i].matches(kind) for i in root.pre),
                next_count=sum(quests[i].matches(kind) for i in root.next))


def detail(engine: Engine, quest_id: int) -> dict:
    with _snapshot(engine) as (db, generation):
        root = generation.quests.get(quest_id)
        if root is None:
            raise HTTPException(404, '未找到任务')
        row = db.execute(select(GameQuest.level, GameQuest.quest_type, GameQuest.tooltip)
                         .where(GameQuest.id == quest_id)).one()
    return dict(**root.summary(), level=None if row.level == 65535 else row.level,
                quest_type=row.quest_type, tooltip=row.tooltip, pre_count=len(root.pre),
                next_count=len(root.next), progress=generation.progress(quest_id))


def _page(quests: _Catalog, columns: dict[int, int], page: int) -> dict:
    size = 40
    start = (page - 1) * size
    nodes = []
    for key, column in islice(columns.items(), start, start + size):
        quest = quests[key]
        children = [n for n in quest.next if n in columns]
        nodes.append(dict(**quest.summary(), column=column, next=children[:size],
                          next_count=len(children)))
    return dict(nodes=nodes, total=len(columns), page=page, has_more=start + size < len(columns))


def path(engine: Engine, quest_id: int, end_id: int, kind: Kind = 'all', *, page: int | None = None) -> dict:
    with _snapshot(engine) as (db, generation):
        quests = generation.quests
        if quest_id not in quests or end_id not in quests:
            raise HTTPException(404, '未找到起点或终点任务')
        columns = generation.path(quest_id, end_id, kind)
        if page is not None:
            return _page(quests, columns, page)
        return _result(db, quests, quests[quest_id], columns, kind)


def _path_columns(quests: _Catalog, quest_id: int, end_id: int, kind: Kind) -> dict[int, int]:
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
        return {}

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
    return columns


def graph(engine: Engine, quest_id: int, depth: int = 2, direction: Literal['both', 'pre', 'next'] = 'both',
          kind: Kind = 'all', *, page: int | None = None) -> dict:
    with _snapshot(engine) as (db, generation):
        quests = generation.quests
        root = quests.get(quest_id)
        if root is None:
            raise HTTPException(404, '未找到任务')
        columns = _graph_columns(quests, root, depth, direction, kind)
        if page is not None:
            return _page(quests, columns, page)
        result = _result(db, quests, root, columns, kind)
    result['progress'] = generation.progress(quest_id)
    return result


def _graph_columns(quests: _Catalog, root: _Quest, depth: int, direction: str, kind: Kind) -> dict[int, int]:
    # Traverse each side separately: siblings of an ancestor are not prerequisites.
    columns = {root.id: 0}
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
    return columns
