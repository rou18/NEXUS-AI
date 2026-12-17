import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexus.local import MODEL
from nexus.local_ai import chat_json
from nexus.local_cache import Cache, cache_key
from nexus.state import Blocked, Store

SCHEMA = {'type': 'object'}


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root)
        self.addCleanup(self.store.close)

    def key(self, user='같은 요청', temperature=0.0):
        return cache_key(model=MODEL, system='system', user=user, schema=SCHEMA,
                         max_tokens=800, temperature=temperature, num_ctx=4096)

    def test_key_is_deterministic_and_refuses_sampling(self):
        self.assertEqual(self.key(), self.key())
        self.assertNotEqual(self.key(), self.key(user='다른 요청'))
        with self.assertRaises(Blocked):
            self.key(temperature=0.7)

    def test_cache_returns_a_verified_hit(self):
        cache = Cache(self.root)
        key = self.key()
        self.assertIsNone(cache.get(key))
        cache.put(key, {'answer': '근거 있는 응답'}, model=MODEL)
        self.assertEqual(cache.get(key), {'answer': '근거 있는 응답'})
        self.assertEqual(cache.stats()['entries'], 1)
        # An edited entry no longer matches its own key and is ignored.
        path = cache.path(key)
        payload = json.loads(path.read_text(encoding='utf-8'))
        payload['value'] = {'answer': '변조됨'}
        path.write_text(json.dumps(payload), encoding='utf-8')
        self.assertIsNone(cache.get(key))

    def test_stale_entries_are_ignored(self):
        now = [1000.0]
        cache = Cache(self.root, ttl=60, clock=lambda: now[0])
        key = self.key()
        cache.put(key, {'answer': 'x'})
        now[0] += 30
        self.assertIsNotNone(cache.get(key))
        now[0] += 31
        self.assertIsNone(cache.get(key))

    def test_second_identical_call_avoids_the_model(self):
        calls = []

        def fake_request(path, payload, store):
            calls.append(path)
            if path == '/api/show':
                return {'details': {'format': 'gguf'}, 'capabilities': ['completion']}
            return {'done': True, 'done_reason': 'stop', 'eval_count': 3,
                    'message': {'content': json.dumps({'answer': '근거 있는 응답'})}}

        with patch('nexus.local_ai.request', fake_request):
            first = chat_json(self.store, task_id='t', model=MODEL, system='s',
                              user='u', schema=SCHEMA, cache=True)
            second = chat_json(self.store, task_id='t', model=MODEL, system='s',
                               user='u', schema=SCHEMA, cache=True)
        self.assertEqual(first, {'answer': '근거 있는 응답'})
        self.assertEqual(second, first)
        self.assertEqual(calls.count('/api/chat'), 1)
        self.assertEqual(calls.count('/api/show'), 1)
        kinds = [row['kind'] for row in self.store.db.execute(
            "SELECT kind FROM events WHERE task='t'")]
        self.assertIn('local_cache_hit', kinds)
        self.assertIn('local_cache_store', kinds)


if __name__ == '__main__':
    unittest.main()
