import hashlib
import unittest
import types
from unittest.mock import patch
from pathlib import Path
from nexus.state import Blocked
from nexus import devtools
import tests.test_browser_app as baseline


class BrowserRegressionTests(unittest.TestCase):
    setUp = baseline.BrowserAppTests.setUp
    run_with = baseline.BrowserAppTests.run_with
    writer = staticmethod(baseline.BrowserAppTests.writer)

    def test_failed_cleanup_is_recorded_and_blocks_success(self):
        done = types.SimpleNamespace(returncode=0, stdout='', stderr='')
        failed = types.SimpleNamespace(returncode=1, stdout='', stderr='engine cleanup failure')
        with patch.object(devtools, '_browser_image', return_value='sha256:'+'a'*64), \
                patch.object(devtools.subprocess, 'run', side_effect=[done, failed, done]), \
                patch.object(devtools, '_docker_logs', return_value=''), \
                patch.object(devtools, '_container', side_effect=self.writer({'passed':True})):
            with self.assertRaisesRegex(Blocked, 'cleanup'):
                devtools.run_browser_app({'app.py':baseline.APP}, self.store, 'cleanup')
        events = self.store.db.execute("SELECT data FROM events WHERE kind='browser_app_check'").fetchall()
        self.assertIn('engine cleanup failure', events[-1][0])

    def test_start_timeout_still_removes_both_owned_names(self):
        done = types.SimpleNamespace(returncode=0, stdout='', stderr='')
        with patch.object(devtools, '_browser_image', return_value='sha256:'+'a'*64), \
                patch.object(devtools.subprocess, 'run', side_effect=[devtools.TimeoutExpired('start',30),done,done]) as run, \
                patch.object(devtools, '_docker_logs', return_value=''):
            with self.assertRaises(Blocked):
                devtools.run_browser_app({'app.py':baseline.APP}, self.store, 'start-timeout')
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(len([cmd for cmd in commands if 'rm' in cmd]), 2)

    def test_timeout_preserves_partial_evidence(self):
        def timeout(*args, **kwargs):
            self.writer({'passed': False, 'reason': 'partial'}, screenshots=('loaded.png',))(*args, **kwargs)
            raise Blocked('Container check exceeded 300 seconds')
        with self.assertRaises(Blocked):
            self.run_with(None, container=timeout)
        saved = list((self.store.root / 'artifacts').rglob('loaded.png'))
        self.assertEqual(len(saved), 1, 'timeout discarded screenshot')
        rows = self.store.db.execute("SELECT data FROM events WHERE kind='browser_app_check'").fetchall()
        self.assertTrue(rows, 'timeout discarded event')

    def test_repeated_checks_do_not_replace_prior_evidence(self):
        payload = {'passed': True, 'interactions': [{'ok': True, 'name': 'create'}]}
        first = self.run_with(payload)
        payload['title'] = 'second run'
        second = self.run_with(payload)
        first_log = first['artifacts']['browser-log.json']
        second_log = second['artifacts']['browser-log.json']
        self.assertNotEqual(first_log['path'], second_log['path'])
        self.assertEqual(hashlib.sha256(Path(first_log['path']).read_bytes()).hexdigest(), first_log['sha256'])
