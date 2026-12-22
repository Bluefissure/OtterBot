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
        self.client = TestClient(app)
        web_quest._catalog.cache_clear()
        self.addCleanup(web_quest._catalog.cache_clear)
        self.addCleanup(self.client.close)

    def test_namesakes_keep_distinct_prerequisites(self):
        response = self.client.get('/api/quest')
        self.assertEqual(response.status_code, 200)
        data = {q['id']: q for q in response.json()}
        self.assertEqual(data[65621]['name'], data[65644]['name'])
        self.assertEqual(data[65621]['pre'], [65575])
        self.assertEqual(data[65644]['pre'], [65643])
        self.assertEqual(data[65644]['wiki'], '冒险者入门（斧术师）')
        self.assertTrue(data[65621]['main'])
        self.assertFalse(data[65539]['main'])
        self.assertTrue(all(p in data for q in data.values() for p in q['pre']))

    def test_missing_source_is_retryable(self):
        with patch.object(web_quest, '_SOURCE', Path('missing-quest-file.json')):
            self.assertEqual(self.client.get('/api/quest').status_code, 503)
        self.assertEqual(self.client.get('/api/quest').status_code, 200)
