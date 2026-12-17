"""SPRINT 41 / PHASE 4: experience retrieval tests."""
import tempfile
import time
import unittest

from nexus import organization
from nexus.state import Blocked, Store


class SharedMemorySearchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def put(self, name, value, *, ttl=3600):
        return organization.share_memory(
            self.store, scope='team:T3', name=name, value=value,
            source='test', confidence=0.9, ttl=ttl)

    def test_search_returns_verified_lesson_for_the_type(self):
        self.put('exp-A-T3', {'verified': True, 'fix': '5개 절로 나눈다',
                             'applies_when': ['블로그 초안']})
        self.put('exp-B-T3', {'verified': True, 'fix': '표를 넣는다',
                             'applies_when': ['계획 문서']})
        rows = organization.search_shared_memory(
            self.store, scope='team:T3', prefix='exp-A-', verified_only=True)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['value']['fix'], '5개 절로 나눈다')

    def test_unverified_lesson_is_not_returned(self):
        self.put('exp-Z-T3', {'verified': False, 'fix': '잘못된 규칙',
                             'applies_when': ['x']})
        rows = organization.search_shared_memory(
            self.store, scope='team:T3', prefix='exp-Z-', verified_only=True)
        self.assertEqual(rows, [])

    def test_expired_lesson_is_not_returned(self):
        self.put('exp-Y-T3', {'verified': True, 'fix': '오래된 규칙',
                             'applies_when': ['x']}, ttl=60)
        self.store.db.execute(
            "UPDATE memories SET expires=? WHERE name='exp-Y-T3'",
            (time.time() - 1,))
        self.store.db.commit()
        self.assertEqual(organization.search_shared_memory(
            self.store, scope='team:T3', prefix='exp-Y-'), [])

    def test_lesson_without_conditions_is_not_verified_searchable(self):
        self.put('exp-C-T3', {'verified': True, 'fix': '조건 없음'})
        self.assertEqual(organization.search_shared_memory(
            self.store, scope='team:T3', prefix='exp-C-',
            verified_only=True), [])

    def test_secret_values_are_refused(self):
        with self.assertRaises(Blocked):
            self.put('exp-S-T3', {'verified': True, 'fix': 'sk-abcdefghijklmn'})

    def test_unknown_scope_is_refused(self):
        with self.assertRaises(Blocked):
            organization.search_shared_memory(self.store, scope='team:T9')


if __name__ == '__main__':
    unittest.main()
