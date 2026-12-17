import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexus.state import Store, Blocked
from nexus.broker import Broker, run_checks
from nexus.engine import Engine
from nexus.models import MockModel


class ExtendedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.store = Store(self.base / 'state')
        self.addCleanup(self.store.close)
        self.broker = Broker(self.base / 'work', self.store)

    def test_generated_python_never_executes(self):
        malicious = "import os\nos.system('echo unsafe')\n"
        check = {'kind': 'arithmetic', 'path': 'x.py', 'function': 'add',
                 'cases': [{'args': [1, 2], 'expected': 3}]}
        with self.assertRaises(Blocked):
            run_checks([check], lambda p: malicious)

    def test_revisions_bounded(self):
        model = MockModel()
        with patch.object(model, 'critic', return_value={'status': 'REVISE', 'reason': 'redo'}) as critic:
            result = Engine(self.store, self.broker, model).run('goal')
        self.assertEqual(result['status'], 'BLOCKED')
        # SPRINT 18-C2: the first try plus at most 3 content repairs.
        self.assertEqual(critic.call_count, 4)
        self.assertEqual(result['repair']['content'], 3)
        self.assertFalse((self.broker.root / 'add.py').exists())

    def test_approved_plan_resume(self):
        model = MockModel()
        plan = model.worker('goal', 'task')
        plan['actions'][0]['risk'] = 'high'
        with patch.object(model, 'worker', return_value=plan):
            first = Engine(self.store, self.broker, model).run('goal')
        self.assertEqual(first['status'], 'BLOCKED')
        row = self.store.db.execute('SELECT id FROM approvals').fetchone()
        self.store.approve(row[0])
        result = Engine(self.store, self.broker, model).resume(first['id'])
        self.assertEqual(result['status'], 'COMPLETED')

    def test_hardlink_denied(self):
        outside = self.base / 'outside.txt'
        outside.write_text('private')
        os.link(outside, self.broker.root / 'link.txt')
        with self.assertRaises(Blocked):
            self.broker.read('link.txt')

    def test_cli_mock_runs_without_network_or_install(self):
        proc = subprocess.run([sys.executable, '-m', 'nexus', '--state', str(self.base / 'cli-state'),
            '--workspace', str(self.base / 'cli-work'), 'run', '덧셈'], capture_output=True, timeout=15)
        self.assertEqual(proc.returncode, 0, proc.stderr.decode(errors='replace'))
        self.assertEqual(json.loads(proc.stdout)['status'], 'COMPLETED')

    def test_skill_trial_register_and_rollback(self):
        import importlib.util
        self.assertIsNotNone(importlib.util.find_spec('nexus.skills'), 'skill registry missing')
        from nexus.skills import register, rollback
        skill = {'id': 'add', 'version': 1, 'role': 'worker', 'input': 'none', 'output': 'add.py',
                 'permissions': ['workspace_write', 'python_version'], 'dependencies': [],
                 'plan': MockModel().worker('goal', 'task')}
        result = register(self.store, skill)
        self.assertEqual(result['status'], 'ACTIVE')
        self.assertTrue(self.store.recall('skills', 'add')['value']['test_evidence'])
        rollback(self.store, 'add')
        self.assertEqual(self.store.recall('skills', 'add')['value']['status'], 'DISABLED')

    def test_wrong_workspace_rollback_blocked(self):
        task = Engine(self.store, self.broker, MockModel()).run('goal')
        other = Broker(self.base / 'other', self.store)
        (other.root / 'add.py').write_bytes((self.broker.root / 'add.py').read_bytes())
        with self.assertRaises(Blocked):
            other.rollback(task['id'])
        self.assertTrue((other.root / 'add.py').exists())

    def test_backslash_alias_denied(self):
        with self.assertRaises(Blocked):
            self.broker.path('dir\\x.txt')

    def test_expired_approval_blocks_write(self):
        import time
        ident = self.store.create('goal')
        action = {'kind': 'write', 'path': 'file.txt', 'text': 'content', 'risk': 'high'}
        approval = self.store.request_approval(ident, action)
        self.store.approve(approval)
        with self.store.db:
            self.store.db.execute('UPDATE approvals SET expires=?', (time.time()-1,))
        with self.assertRaises(Blocked):
            self.broker.execute(ident, action)
        self.assertFalse((self.broker.root / 'file.txt').exists())

    def test_provider_cannot_switch_on_resume(self):
        from nexus.models import Router
        router = Router(self.store)
        plan = MockModel().worker('goal', 'task')
        plan['actions'][0]['risk'] = 'high'
        with patch.object(router, 'worker', return_value=plan):
            task = Engine(self.store, self.broker, router).run('goal')
        approval = self.store.db.execute('SELECT id FROM approvals').fetchone()[0]
        self.store.approve(approval)
        switched = Engine(self.store, self.broker, Router(self.store, {'mode': 'nvidia'})).resume(task['id'])
        self.assertEqual(switched['status'], 'BLOCKED')
        self.assertIn('공급자', switched['next_action'])

    def test_failed_skill_upgrade_preserves_active_version(self):
        from nexus.skills import register
        skill = {'id': 'add', 'version': 1, 'role': 'worker', 'input': 'none', 'output': 'add.py',
                 'permissions': ['workspace_write', 'python_version'], 'dependencies': [],
                 'plan': MockModel().worker('goal', 'task')}
        register(self.store, skill)
        skill['version'] = 2
        skill['plan']['actions'][0]['text'] = 'def add(a, b):\n    return a - b\n'
        with self.assertRaises(Blocked):
            register(self.store, skill)
        self.assertEqual(self.store.recall('skills', 'add')['value']['version'], 1)

    def test_registered_skill_runs_and_cannot_use_undeclared_command(self):
        from nexus.skills import register, run
        skill = {'id': 'add', 'version': 1, 'role': 'worker', 'input': 'none', 'output': 'add.py',
                 'permissions': ['workspace_write', 'python_version'], 'dependencies': [],
                 'plan': MockModel().worker('goal', 'task')}
        register(self.store, skill)
        result = run(self.store, self.broker, 'add')
        self.assertEqual(result['status'], 'COMPLETED')
        self.assertEqual((self.broker.root / 'add.py').read_text(), skill['plan']['actions'][0]['text'])
        skill['version'] = 2
        skill['plan']['actions'][1]['name'] = 'desktop_status'
        with self.assertRaises(Blocked):
            register(self.store, skill)

    def test_kill_stops_running_fixed_command(self):
        import threading
        real_popen = subprocess.Popen
        def slow_process(*args, **kwargs):
            return real_popen([sys.executable, '-I', '-c', 'import time; time.sleep(10)'], **kwargs)
        timer = threading.Timer(.15, lambda: (self.store.root / 'STOP').touch())
        timer.start()
        self.addCleanup(timer.join)
        with patch('nexus.broker.subprocess.Popen', side_effect=slow_process):
            with self.assertRaises(Blocked):
                self.broker.execute('task', {'kind': 'command', 'name': 'python_version'})

    def test_restart_after_write_before_cursor_save(self):
        actual = self.broker.execute
        def interrupted(task, action):
            actual(task, action)
            raise KeyboardInterrupt
        engine = Engine(self.store, self.broker, MockModel())
        with patch.object(self.broker, 'execute', side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                engine.run('goal')
        task = self.store.tasks()[0]
        self.assertEqual(task['cursor'], 0)
        result = engine.resume(task['id'])
        self.assertEqual(result['status'], 'COMPLETED')
        self.broker.rollback(task['id'])
        self.assertFalse((self.broker.root / 'add.py').exists())

    def test_source_subdirectory_cannot_be_workspace(self):
        import nexus
        with self.assertRaises(Blocked):
            Broker(Path(nexus.__file__).parent, self.store)

    def test_fixable_validation_classification(self):
        from nexus.engine import _fixable_validation
        # Content defects a Worker can repair while keeping the approved paths and checks.
        self.assertTrue(_fixable_validation('Container development check failed: test failed'))
        self.assertTrue(_fixable_validation('Missing required check files: test_x.py'))
        self.assertTrue(_fixable_validation('Python test must define a unittest.TestCase subclass: test_x.py'))
        self.assertTrue(_fixable_validation('Python test must import the program module under test: test_x.py'))
        self.assertTrue(_fixable_validation('Python test file has a syntax error: bad'))
        self.assertTrue(_fixable_validation('Python 검증 실패: SyntaxError: bad character (line 7)'))
        # Policy, contract and infrastructure failures are for a human, never an auto-retry.
        self.assertFalse(_fixable_validation('Invalid development check schema'))
        self.assertFalse(_fixable_validation('Check target is missing from the supplied snapshot'))
        self.assertFalse(_fixable_validation('작업 수정 횟수 소진'))

    def test_python_test_structure_failure_retries_within_budget(self):
        bad = {'summary': 'x', 'actions': [
            {'kind': 'write', 'path': 'test_prog.py', 'text': 'def test_x():\n    assert True\n', 'risk': 'low'}],
            'checks': [{'kind': 'python_test', 'path': 'test_prog.py'}]}
        model = MockModel()
        # The repeat is a strategy problem: the worker gets the first try plus 3
        # bounded content repairs, then the task stops honestly.
        with patch.object(model, 'worker', side_effect=[bad] * 4):
            engine = Engine(self.store, self.broker, model)
            first = engine.run('goal')
            self.assertEqual(first['status'], 'BLOCKED')
            self.assertEqual(first['attempts'], 4)
            self.assertEqual((first['repair']['content'], first['repair']['strategy']), (3, 2))
            rows = [json.loads(line) for line in
                    (self.store.root / 'events.jsonl').read_text(encoding='utf-8').splitlines()]
            reasons = [row['data']['reason'] for row in rows if row['kind'] == 'revision_requested']
            self.assertTrue(any('unittest' in reason for reason in reasons))

    def test_invalid_worker_plan_can_retry_within_bound(self):
        model = MockModel()
        with patch.object(model, 'worker', return_value={'summary': 'bad', 'actions': [], 'checks': []}):
            first = Engine(self.store, self.broker, model).run('goal')
        self.assertEqual(first['status'], 'BLOCKED')
        result = Engine(self.store, self.broker, model).resume(first['id'])
        self.assertEqual(result['status'], 'COMPLETED')
        self.assertEqual(result['attempts'], 2)

    def test_global_stop_blocks_skill_registration(self):
        from nexus.skills import register
        self.store.stop()
        skill = {'id': 'add', 'version': 1, 'role': 'worker', 'input': 'none', 'output': 'add.py',
                 'permissions': ['workspace_write', 'python_version'], 'dependencies': [],
                 'plan': MockModel().worker('goal', 'task')}
        with self.assertRaises(Blocked):
            register(self.store, skill)
        self.assertIsNone(self.store.recall('skills', 'add'))

    def test_clear_stop_waits_for_active_runner_to_release_lock(self):
        other = Store(self.store.root)
        try:
            with self.store.lock():
                other.stop()
                with self.assertRaises(Blocked):
                    other.clear_stop()
                self.assertTrue((self.store.root / 'STOP').exists())
            other.clear_stop()
            self.assertFalse((self.store.root / 'STOP').exists())
        finally:
            other.close()


if __name__ == '__main__':
    unittest.main()
