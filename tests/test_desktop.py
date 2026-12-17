import copy
import json
import os
import unittest
from unittest.mock import patch

from nexus.state import Blocked
try:
    from nexus import desktop
except ImportError:
    desktop = None


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(desktop, 'Read-only desktop adapter is missing')
        self.snapshot = {'hwnd': 123, 'pid': 42, 'created': 1000,
                         'rect': [0, 0, 800, 600], 'foreground': 987, 'last_input': 500}
        self.tree = {'controls': [{'depth': 0, 'type': 50032, 'enabled': True,
                                  'offscreen': False, 'password': False,
                                  'rect': [0, 0, 800, 600]}], 'truncated': False}

    def test_monitor_bounds_preserve_negative_coordinates(self):
        self.assertEqual(desktop._virtual_bounds([
            {'rect': [-1920, -200, 0, 880]}, {'rect': [0, 0, 2560, 1440]}]),
            [-1920, -200, 2560, 1440])

    def test_requires_explicit_integer_window_and_process(self):
        for hwnd, pid in [(0, 42), (123, 0), (True, 42), ('123;whoami', 42), (123, -1)]:
            with self.subTest(hwnd=hwnd, pid=pid), self.assertRaises(Blocked):
                desktop.inspect_window(hwnd, pid)

    def test_discards_result_when_user_or_target_changes(self):
        for key, value in [('foreground', 888), ('last_input', 501), ('created', 1001),
                           ('pid', 43), ('rect', [1, 0, 801, 600])]:
            changed = dict(self.snapshot, **{key: value})
            with self.subTest(key=key), patch.object(desktop, '_window_snapshot', side_effect=[self.snapshot, changed]), patch.object(desktop, '_uia', return_value=self.tree), self.assertRaises(Blocked):
                desktop.inspect_window(123, 42)

    def test_safe_control_structure_and_no_names_or_values(self):
        with patch.object(desktop, '_window_snapshot', return_value=self.snapshot), patch.object(desktop, '_uia', return_value=self.tree):
            result = desktop.inspect_window(123, 42)
        self.assertEqual(result['controls'][0]['type'], 50032)
        self.assertTrue(result['read_only'])
        for field in ['name', 'value', 'text']:
            unsafe = copy.deepcopy(self.tree)
            unsafe['controls'][0][field] = 'private content'
            with self.subTest(field=field), patch.object(desktop, '_window_snapshot', return_value=self.snapshot), patch.object(desktop, '_uia', return_value=unsafe), self.assertRaises(Blocked):
                desktop.inspect_window(123, 42)

    def test_stop_callback_blocks_inspection(self):
        def stop():
            raise Blocked('stop')
        with self.assertRaises(Blocked):
            desktop.inspect_window(123, 42, check_stop=stop)

    @unittest.skipUnless(os.name == 'nt', 'Windows metadata integration')
    def test_actual_monitors_are_nonempty_without_window_content(self):
        result = desktop.desktop_status()
        self.assertGreater(len(result['monitors']), 0)
        self.assertEqual(set(result), {'available', 'read_only', 'monitors', 'virtual_bounds', 'idle_ms'})
        for monitor in result['monitors']:
            self.assertGreater(monitor['rect'][2], monitor['rect'][0])
            self.assertGreater(monitor['rect'][3], monitor['rect'][1])
        self.assertNotIn('title', json.dumps(result))


if __name__ == '__main__':
    unittest.main()
