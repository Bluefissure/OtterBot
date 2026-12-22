import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import web_quest


class QuestTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(web_quest.router, prefix='/api')
        self.client = TestClient(app, base_url='http://testserver/api/quest/')
        web_quest._catalog.cache_clear()
        self.addCleanup(web_quest._catalog.cache_clear)
        self.addCleanup(self.client.close)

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
        self.assertEqual(web_quest._tooltip('<p><img src="x" onerror="bad()">甲 &amp; 乙</p>'), ['甲 & 乙'])

    def test_missing_wiki_details_use_catalog_prerequisites_outside_view(self):
        node = self.client.get('65539?direction=next').json()['nodes'][0]
        self.assertEqual(node['tooltip'], [])
        self.assertEqual(node['prerequisites'], ['如何加入园艺工行会'])
        quest = self.client.get('65912').json()['nodes'][0]
        self.assertIn('制裁侵略者！ 10级', quest['tooltip'])
        self.assertNotIn('协助弯枝牧场', ' '.join(quest['tooltip']))
        self.assertEqual(quest['prerequisites'], ['弯枝牧场的邀请'])
        parents = self.client.get('65912?direction=pre&depth=1').json()['nodes'][1:]
        self.assertEqual([(p['id'], p['name']) for p in parents], [(65712, '弯枝牧场的邀请')])
        self.assertIn('黑衣森林中央林区 (X: 20.3, Y: 22)', quest['tooltip'])

    def test_missing_source_is_retryable(self):
        with patch.object(web_quest, '_SOURCE', Path('missing-quest-file.json')):
            self.assertEqual(self.client.get('65621').status_code, 503)
        self.assertEqual(self.client.get('65621').status_code, 200)
