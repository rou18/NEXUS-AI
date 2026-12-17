"""P1-4 기반: 24시간 자율 운영 상태 및 스케줄러 단위 테스트."""
import tempfile
import unittest
from pathlib import Path

from nexus.autonomous import autonomous_status, run_autonomous_scheduler_tick
from nexus.state import Blocked, Store


class AutonomousOperationTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_autonomous_status_healthy(self):
        status = autonomous_status(self.store)
        self.assertEqual(status['schema'], 1)
        self.assertEqual(status['status'], 'HEALTHY')
        self.assertEqual(status['free_model_policy'], 'strict_zero_cost_fail_closed')
        self.assertEqual(status['cooldowns'], [])

    def test_autonomous_scheduler_tick(self):
        tick = run_autonomous_scheduler_tick(self.store)
        self.assertEqual(tick['status'], 'IDLE_OR_READY')

    def test_stop_blocks_autonomous_status(self):
        (Path(self.temp.name) / 'STOP').touch()
        with self.assertRaises(Blocked):
            autonomous_status(self.store)

    def test_cli_autonomous_status(self):
        from nexus.__main__ import main
        root = Path(self.temp.name)
        res, code = main(['--state', str(root), '--workspace', str(root / 'work'), 'autonomous-status'])
        self.assertEqual(code, 0)
        self.assertEqual(res['status'], 'HEALTHY')


if __name__ == '__main__':
    unittest.main()
