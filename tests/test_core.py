import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from nexus.state import Store, Blocked
    from nexus.broker import Broker
    from nexus.models import Router, MockModel
    from nexus.engine import Engine
except ImportError:
    Store = None


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(Store, 'PHASE 1 core is not implemented')
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.store = Store(self.base / 'control')
        self.addCleanup(self.store.close)
        self.broker = Broker(self.base / 'workspace', self.store)

    def test_mock_end_to_end_and_persistent_evidence(self):
        task = Engine(self.store, self.broker, MockModel()).run('덧셈 함수를 만들고 검증')
        self.assertEqual(task['status'], 'COMPLETED')
        self.assertIn('return a + b', (self.broker.root / 'add.py').read_text())
        self.assertTrue(task['evidence']['checks'])
        self.assertEqual(self.store.task(task['id'])['status'], 'COMPLETED')

    def test_paths_and_commands_fail_closed(self):
        for path in ['../outside', 'C:/Windows/x', '/outside', '.env', '.git/config',
                     'ok.txt:stream', 'CON', 'a/../../x', 'file.']:
            with self.subTest(path=path), self.assertRaises(Blocked):
                self.broker.path(path)
        with self.assertRaises(Blocked):
            self.broker.execute('x', {'kind': 'command', 'name': 'powershell'})
        self.assertFalse((self.base / 'outside').exists())

    def test_approval_bound_to_action_one_use_and_expiry(self):
        action = {'kind': 'write', 'path': 'x.txt', 'text': 'x', 'risk': 'high'}
        task = self.store.create('approval')
        with self.assertRaises(Blocked):
            self.broker.execute(task, action)
        aid = self.store.request_approval(task, action)
        self.store.approve(aid, ttl=60)
        changed = dict(action, text='changed')
        with self.assertRaises(Blocked):
            self.broker.execute(task, changed)
        self.broker.execute(task, action)
        with self.assertRaises(Blocked):
            self.broker.execute(task, action)
        self.assertEqual((self.broker.root / 'x.txt').read_text(), 'x')

    def test_kill_switch_and_resume(self):
        engine = Engine(self.store, self.broker, MockModel())
        self.store.stop()
        task = engine.run('덧셈')
        self.assertEqual(task['status'], 'BLOCKED')
        self.assertFalse((self.broker.root / 'add.py').exists())
        self.store.clear_stop()
        task = Engine(self.store, self.broker, MockModel()).resume(task['id'])
        self.assertEqual(task['status'], 'COMPLETED')

    def test_critic_block_prevents_writes(self):
        model = MockModel()
        with patch.object(model, 'critic', return_value={'status': 'BLOCK', 'reason': 'unsafe'}):
            task = Engine(self.store, self.broker, model).run('덧셈')
        self.assertEqual(task['status'], 'BLOCKED')
        self.assertFalse((self.broker.root / 'add.py').exists())

    def test_rollback_restores_original(self):
        (self.broker.root / 'add.py').write_text('original', encoding='utf-8')
        task = Engine(self.store, self.broker, MockModel()).run('덧셈')
        self.broker.rollback(task['id'])
        self.assertEqual((self.broker.root / 'add.py').read_text(), 'original')
        self.assertEqual(self.store.task(task['id'])['status'], 'ROLLED_BACK')

    def test_rollback_conflict_does_not_overwrite_user_edit(self):
        task = Engine(self.store, self.broker, MockModel()).run('덧셈')
        (self.broker.root / 'add.py').write_text('human edit', encoding='utf-8')
        with self.assertRaises(Blocked):
            self.broker.rollback(task['id'])
        self.assertEqual((self.broker.root / 'add.py').read_text(), 'human edit')

    def test_live_disabled_without_cost_attestation(self):
        router = Router(self.store, {'mode': 'nvidia'})
        with self.assertRaises(Blocked):
            router.worker('goal', 'id')

    def test_budget_reservations_survive_restart(self):
        self.store.reserve('task', 100, daily=1, task_tokens=200, remaining=1)
        other = Store(self.base / 'control')
        self.addCleanup(other.close)
        with self.assertRaises(Blocked):
            other.reserve('other', 100, daily=1, task_tokens=200, remaining=1)

    def test_memory_revision_and_expiry(self):
        self.store.remember('profile', 'language', 'ko', source='user', confidence=1, ttl=60)
        self.store.remember('profile', 'language', 'en', source='user', confidence=1, ttl=60)
        self.assertEqual(self.store.recall('profile', 'language')['value'], 'en')
        self.store.remember('profile', 'old', 'expired', source='test', confidence=.5, ttl=-1)
        self.assertIsNone(self.store.recall('profile', 'old'))

    def test_model_cannot_change_control_files(self):
        with self.assertRaises(Blocked):
            self.broker.execute('task', {'kind': 'write', 'path': '../control/STOP', 'text': ''})
        with self.assertRaises(Blocked):
            Broker(self.store.root, self.store)

    def test_audit_redacts_secrets(self):
        self.store.event('task', 'test', {'api_key': 'never-log-this', 'message': 'Bearer abcdefghijklmnop'})
        text = (self.store.root / 'events.jsonl').read_text()
        self.assertNotIn('never-log-this', text)
        self.assertNotIn('abcdefghijklmnop', text)


if __name__ == '__main__':
    unittest.main()
