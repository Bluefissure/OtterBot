import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, delete, event, insert, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend import web_quest
from backend.database import Base
from backend.game_csv import load_game
from backend.game_quest import GameQuest, GameQuestEdge
from backend.game_version import GameVersion


def _database() -> Engine:
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    tables = [Base.metadata.tables[m.__tablename__] for m in (GameVersion, GameQuest, GameQuestEdge)]
    Base.metadata.create_all(engine, tables=tables)
    return engine


def _client(engine: Engine) -> TestClient:
    app = FastAPI()
    app.state.engine = engine
    app.include_router(web_quest.router, prefix='/api')
    return TestClient(app, base_url='http://testserver/api/quest/')


_VERSION = dict(id=1, revision=1, version='v1', digest='a' * 64)


class QuestTests(unittest.TestCase):
    client: TestClient

    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1]
        rows = load_game(root / 'utils/csv', bootstrap=root / 'db')
        engine = _database()
        cls.addClassCleanup(engine.dispose)
        with Session(engine) as db, db.begin():
            db.execute(insert(GameQuest), rows[GameQuest])
            db.execute(insert(GameQuestEdge), rows[GameQuestEdge])
            db.execute(insert(GameVersion), _VERSION)
        cls.client = cls.enterClassContext(_client(engine))

    def test_search_pages_distinguish_namesakes(self):
        first, second = [self.client.get('search', params={'q': '冒险者入门', 'page': p}).json()
                         for p in (1, 2)]
        self.assertEqual(first['total'], 8)
        self.assertEqual(len(first['items']), 6)
        data = {q['id']: q for q in first['items'] + second['items']}
        self.assertEqual(len(data), 8)
        self.assertEqual(data[65621]['prerequisites'], ['欢迎来到森林之都'])
        self.assertEqual(data[65644]['prerequisites'], ['欢迎来到海洋之都'])
        self.assertEqual(data[65644]['wiki'], '冒险者入门（斧术师）')
        self.assertEqual(self.client.get('search', params={'q': '#65644'}).json()['items'], [data[65644]])
        self.assertEqual(self.client.get('search?q=65621&kind=side').json()['total'], 0)
        self.assertFalse(self.client.get('search?q=65539&kind=side').json()['items'][0]['main'])
        self.assertTrue(all(q['main'] for q in self.client.get('search?kind=main').json()['items']))

    def test_multilingual_search_and_archive_only_edge(self):
        for term in ['Close to Home', '冒険者への手引き']:
            result = self.client.get('search', params={'q': term}).json()
            self.assertIn(65621, [q['id'] for q in result['items']])
        nodes = self.client.get('70551/path/70552').json()['nodes']
        self.assertEqual([n['id'] for n in nodes], [70551, 70552])

    def test_no_bulk_response_and_bounded_neighborhood(self):
        self.assertEqual(self.client.get('http://testserver/api/quest').status_code, 404)
        self.assertEqual(self.client.get('search').json()['items'], [])
        for url in ['search?page=0', 'search?kind=invalid', '65621?depth=0', '65621?depth=11', '65621?direction=no']:
            self.assertEqual(self.client.get(url).status_code, 422, url)
        self.assertEqual(self.client.get('999999').status_code, 404)
        graph = self.client.get('65621?direction=pre').json()
        self.assertEqual(graph['next_count'], 3)
        self.assertEqual({n['id']: n['next'] for n in graph['nodes']}, {65575: [65621], 65621: []})
        nodes = self.client.get('65621?direction=next&depth=1').json()['nodes']
        self.assertEqual({n['id'] for n in nodes}, {65621, 65564, 65568, 65570})
        self.assertNotIn(65737, [x for n in nodes for x in n['next']])
        self.assertEqual({n['id'] for n in self.client.get('65621').json()['nodes']},
                         {65575, 65621, 65564, 65568, 65570, 65737})

    def test_path_preserves_merging_branches_not_siblings(self):
        nodes = self.client.get('65575/path/65737').json()['nodes']
        data = {n['id']: n for n in nodes}
        self.assertEqual(set(data), {65575, 65621, 65659, 65660, 65564, 65737})
        self.assertEqual(data[65621]['next'], [65564])
        self.assertEqual(data[65737]['column'], 3)
        for n in nodes:
            for successor in n['next']:
                self.assertLess(n['column'], data[successor]['column'])

    def test_path_can_span_more_than_ten_steps(self):
        nodes = self.client.get('66130/path/70717').json()['nodes']
        self.assertEqual(nodes[0]['id'], 66130)
        self.assertEqual(nodes[-1]['id'], 70717)
        self.assertGreater(nodes[-1]['column'], 10)

    def test_same_unreachable_reverse_and_unknown_endpoints(self):
        nodes = self.client.get('65621/path/65621').json()['nodes']
        self.assertEqual([n['id'] for n in nodes], [65621])
        for url in ['65737/path/65575', '65644/path/65621']:
            self.assertEqual(self.client.get(url).json()['nodes'], [])
        for url in ['999999/path/65621', '65621/path/999999']:
            self.assertEqual(self.client.get(url).status_code, 404)

    def test_version_progress_uses_main_boundaries_not_visible_depth(self):
        progress = self.client.get('65621?direction=pre&depth=1').json()['progress']
        self.assertEqual(progress['id'], 70058)
        self.assertGreater(progress['remaining'], 10)
        self.assertEqual(self.client.get('65621?kind=side').json()['progress'], progress)
        self.assertEqual(self.client.get('69409').json()['progress']['remaining'], 1)
        end = self.client.get('70058').json()['progress']
        self.assertEqual((end['remaining'], end['percentage']), (0, 100))
        self.assertIn('2.0', end['version'])
        self.assertEqual(self.client.get('66711').json()['progress']['id'], 65964)
        self.assertIsNone(self.client.get('70717').json()['progress'])

    def test_kind_filters_traversal_preserving_anchors(self):
        main = self.client.get('65621?kind=main').json()
        self.assertEqual(main['next_count'], 1)
        self.assertTrue(all(n['main'] for n in main['nodes']))
        side = self.client.get('65621?kind=side').json()
        self.assertEqual(side['nodes'][0]['next'], [65568, 65570])
        self.assertTrue(all(not n['main'] for n in side['nodes'][1:]))
        self.assertEqual(self.client.get('65621/path/65737?kind=side').json()['nodes'], [])
        self.assertEqual([n['id'] for n in self.client.get('65621/path/65737?kind=main').json()['nodes']],
                         [65621, 65564, 65737])
        for url in ['65621?kind=no', '65621/path/65737?kind=no']:
            self.assertEqual(self.client.get(url).status_code, 422)

    def test_tooltip_contains_text_not_external_markup(self):
        node = self.client.get('65621').json()['nodes'][0]
        text = ' '.join(node['tooltip'])
        for fragment in ['1级', '版本 3.1', '缪恩', '格里达尼亚新街']:
            self.assertIn(fragment, text)
        self.assertEqual(node['icons'], ['061412'])
        self.assertEqual(node['tooltip'][-2], '开始位置： 缪恩 «魔女咖啡馆总管»')
        self.assertTrue(node['tooltip'][-1].startswith('格里达尼亚新街'))
        self.assertEqual(self.client.get('65644').json()['nodes'][0]['icons'], ['061412'])
        self.assertNotIn('<', text)
        self.assertNotIn('https://', text)
        # The archived heading said 70; ClassJobLevel[0] is 1.
        eastern = self.client.get('68479').json()['nodes'][0]['tooltip']
        self.assertEqual(eastern[0], '诗在东方 1级')
        self.assertNotIn('70级', ' '.join(eastern))

    def test_missing_wiki_details_use_catalog_prerequisites_outside_view(self):
        node = self.client.get('65539?direction=next').json()['nodes'][0]
        self.assertEqual(node['tooltip'], ['首席园艺工弗弗茶 1级'])
        self.assertEqual(node['prerequisites'], ['如何加入园艺工行会'])
        quest = self.client.get('65912').json()['nodes'][0]
        self.assertIn('制裁侵略者！ 10级', quest['tooltip'])
        self.assertNotIn('协助弯枝牧场', ' '.join(quest['tooltip']))
        self.assertEqual(quest['prerequisites'], ['弯枝牧场的邀请'])
        parents = self.client.get('65912?direction=pre&depth=1').json()['nodes'][1:]
        self.assertEqual([(p['id'], p['name']) for p in parents], [(65712, '弯枝牧场的邀请')])
        self.assertIn('黑衣森林中央林区 (X: 20.3, Y: 22)', quest['tooltip'])


class QuestPublicationTests(unittest.TestCase):
    def setUp(self):
        self.engine = _database()
        self.addCleanup(self.engine.dispose)
        self.client = self.enterContext(_client(self.engine))

    def test_unpublished_empty_and_failed_database_do_not_fall_back(self):
        self.assertEqual(self.client.get('65621?depth=11').status_code, 422)
        for url in ['search', 'search?q=冒险者入门', '65621', '65621/path/65737']:
            self.assertEqual(self.client.get(url).status_code, 503)
        with self.engine.begin() as db:
            db.execute(insert(GameVersion), _VERSION)
        self.assertEqual(self.client.get('65621').status_code, 503)
        with self.engine.begin() as db:
            db.execute(insert(GameQuest).values(id=65621, name='本地任务'))
        self.assertEqual(self.client.get('65621').json()['nodes'][0]['name'], '本地任务')
        Base.metadata.tables[GameVersion.__tablename__].drop(self.engine)
        self.assertEqual(self.client.get('65621').status_code, 503)

    def test_publication_refreshes_names_edges_and_details_and_isolates_engines(self):
        with self.engine.begin() as db:
            db.execute(insert(GameVersion), _VERSION)
            db.execute(insert(GameQuest), [dict(id=1, name='原名'), dict(id=2, name='后续')])
            db.execute(insert(GameQuestEdge).values(quest_id=2, prerequisite_id=1))
        self.assertEqual(self.client.get('1').json()['nodes'][0]['next'], [2])
        self.assertEqual(self.client.get('search?q=原名').json()['total'], 1)
        self.assertEqual(len(self.client.get('1/path/2').json()['nodes']), 2)
        other = _database()
        self.addCleanup(other.dispose)
        with other.begin() as db:
            db.execute(insert(GameVersion), _VERSION)
            db.execute(insert(GameQuest).values(id=1, name='另一个目录'))
        with _client(other) as client:
            self.assertEqual(client.get('1').json()['nodes'][0]['name'], '另一个目录')
        self.assertEqual(self.client.get('1').json()['nodes'][0]['name'], '原名')
        with self.engine.begin() as db:
            db.execute(update(GameQuest).where(GameQuest.id == 1).values(
                name='游戏名', name_override='修正名', aliases=['别称'], level=72, tooltip=['补充说明']))
            db.execute(delete(GameQuestEdge))
            db.execute(update(GameVersion).values(revision=2, digest='b' * 64))
        self.assertEqual(self.client.get('search?q=原名').json()['total'], 0)
        for term in ['修正名', '游戏名', '别称']:
            self.assertEqual(self.client.get('search', params={'q': term}).json()['items'][0]['name'], '修正名')
        self.assertEqual(self.client.get('1/path/2').json()['nodes'], [])
        node = self.client.get('1').json()['nodes'][0]
        self.assertEqual(node['tooltip'], ['修正名 72级', '补充说明'])
        self.assertEqual(node['next'], [])

    def test_late_revision_and_concurrent_publication(self):
        directory = self.enterContext(TemporaryDirectory())
        engine = create_engine(f'sqlite:///{directory}/quests.db')
        self.addCleanup(engine.dispose)
        with engine.begin() as db:
            db.exec_driver_sql('PRAGMA journal_mode=WAL')
            for model in (GameVersion, GameQuest, GameQuestEdge):
                Base.metadata.tables[model.__tablename__].create(db)
            db.execute(insert(GameVersion), _VERSION)
            db.execute(insert(GameQuest).values(id=1, name='v1', level=1))

        client = self.enterContext(_client(engine))
        worker = self.enterContext(ThreadPoolExecutor(max_workers=4))
        readers = Barrier(3, timeout=5)
        paused, resume = Event(), Event()
        builds = []

        @event.listens_for(engine, 'after_cursor_execute')
        def synchronize(conn, cursor, statement, parameters, context, many):
            if 'name_override' in statement and statement.startswith('SELECT'):
                builds.append(statement)
            if not statement.startswith('SELECT') or 'revision' not in statement:
                return
            if not paused.is_set():
                paused.set()
                if not resume.wait(5):
                    raise TimeoutError
            elif not builds:
                readers.wait()

        old = worker.submit(client.get, '1')
        self.assertTrue(paused.wait(5))
        with engine.begin() as db:
            db.execute(update(GameVersion).values(revision=2))
            db.execute(update(GameQuest).values(name='v2', level=2))
        responses = [worker.submit(client.get, '1') for _ in range(3)]
        try:
            for future in responses:
                self.assertEqual(future.result(timeout=10).json()['nodes'][0]['tooltip'], ['v2 2级'])
        finally:
            resume.set()
        self.assertEqual(old.result(timeout=10).json()['nodes'][0]['tooltip'], ['v2 2级'])
        self.assertEqual(len(builds), 1)

        # A warm reader may finish using its original snapshot, including details.
        paused.clear()
        resume.clear()
        warm = worker.submit(client.get, '1')
        self.assertTrue(paused.wait(5))
        try:
            with engine.begin() as db:
                db.execute(update(GameVersion).values(revision=3))
                db.execute(update(GameQuest).values(name='v3', level=3))
            self.assertEqual(client.get('1').json()['nodes'][0]['tooltip'], ['v3 3级'])
        finally:
            resume.set()
        self.assertEqual(warm.result(timeout=10).json()['nodes'][0]['tooltip'], ['v2 2级'])
        self.assertEqual(len(builds), 2)

    def test_graph_and_path_limits(self):
        with self.engine.begin() as db:
            db.execute(insert(GameVersion), _VERSION)
            db.execute(insert(GameQuest), [dict(id=i, name=f'任务{i}') for i in range(1, 1602)])
            db.execute(insert(GameQuestEdge), [
                dict(quest_id=i, prerequisite_id=i - 1 if i <= 1201 else 1201)
                for i in range(2, 1602)
            ])
        self.assertEqual(self.client.get('1/path/1201').status_code, 422)
        self.assertEqual(self.client.get('1201?direction=next').status_code, 422)
        self.assertEqual(len(self.client.get('1/path/1200').json()['nodes']), 1200)
