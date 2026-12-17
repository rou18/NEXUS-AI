"""SPRINT 39 / P1-09: claim and lease recovery with two real OS processes.

SPRINT 38 measured two threads and two SQLite connections in one process. These
tests use two separate Python interpreters against one temporary board database,
so file locking, SQLite's own locking and process death are real. Only temporary
databases are used; no operational data is touched.
"""
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from nexus.task_board import Board


CLAIM = r"""
import sys, time
from nexus.task_board import Board
board = Board(sys.argv[1])
start_at = float(sys.argv[2])
while time.time() < start_at:
    time.sleep(0.001)
claimed = board.claim(owner=sys.argv[3], now=start_at, lease_seconds=30)
print(','.join(str(row) for row in claimed), flush=True)
board.close()
"""

CLAIM_AND_DIE = r"""
import sys
from nexus.task_board import Board
board = Board(sys.argv[1])
claimed = board.claim(owner=sys.argv[2], now=float(sys.argv[3]),
                      lease_seconds=10)
print(','.join(str(row) for row in claimed), flush=True)
# Exit without releasing the lease: a killed executor.
"""

RECLAIM = r"""
import sys
from nexus.task_board import Board
board = Board(sys.argv[1])
now = float(sys.argv[2])
expired = board.expire_leases(now=now)
claimed = board.claim(owner=sys.argv[3], now=now, lease_seconds=30)
print(';'.join([','.join(str(row) for row in expired),
                ','.join(str(row) for row in claimed)]), flush=True)
board.close()
"""


class MultiProcessClaimTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = self.root / 'board.db'
        self.board = Board(self.db)
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.board.close)

    def spawn(self, code, *args):
        return subprocess.Popen(
            [sys.executable, '-X', 'utf8', '-c', code, str(self.db), *args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding='utf-8')

    def register(self):
        task = self.board.create({'title': '실제 프로세스 경쟁', 'detail': '',
                                  'team': 'dev', 'status': '대기',
                                  'priority': '높음'})
        self.board.queue(task['id'])
        return task['id']

    def test_two_processes_claim_one_task_exactly_once(self):
        ident = self.register()
        start_at = str(time.time() + 1.0)
        first = self.spawn(CLAIM, start_at, 'process-a')
        second = self.spawn(CLAIM, start_at, 'process-b')
        outputs, errors = [], []
        for process in (first, second):
            out, err = process.communicate(timeout=60)
            self.assertEqual(process.returncode, 0, err)
            outputs.append(out.strip())
            errors.append(err)
        claimed = [int(value) for out in outputs for value in out.split(',')
                   if value.strip()]
        self.assertEqual(sorted(claimed), [ident])
        execution = self.board.execution(ident)
        self.assertEqual(execution['outbox']['status'], 'claimed')
        self.assertIn(execution['outbox']['owner'], ('process-a', 'process-b'))

    def test_a_killed_process_loses_its_lease_to_a_live_one(self):
        ident = self.register()
        start_at = time.time()
        holder = self.spawn(CLAIM_AND_DIE, 'dead-process', str(start_at))
        out, err = holder.communicate(timeout=60)
        self.assertEqual(holder.returncode, 0, err)
        self.assertEqual(out.strip(), str(ident))
        self.assertEqual(self.board.execution(ident)['outbox']['status'],
                         'claimed')
        later = start_at + 11
        survivor = self.spawn(RECLAIM, str(later), 'live-process')
        out, err = survivor.communicate(timeout=60)
        self.assertEqual(survivor.returncode, 0, err)
        expired, claimed = out.strip().split(';')
        self.assertEqual(expired, str(ident))
        self.assertEqual(claimed, str(ident))
        execution = self.board.execution(ident)
        self.assertEqual(execution['outbox']['owner'], 'live-process')
        kinds = [event['kind'] for event in self.board.events(ident)]
        self.assertIn('lease_expired', kinds)
        self.assertEqual(execution['outbox']['leases_expired'], 1)

    def test_a_stale_owner_cannot_report_after_the_lease_moved(self):
        ident = self.register()
        now = time.time()
        first = self.board.claim(owner='process-a', now=now, lease_seconds=10)
        self.assertEqual(first, [ident])
        stale_lease = self.board.execution(ident)['outbox']['lease_id']
        self.board.expire_leases(now=now + 11)
        self.assertEqual(self.board.claim(owner='process-b', now=now + 11,
                                          lease_seconds=30), [ident])
        self.assertIsNone(self.board.finish(ident, 'done', board_status='완료',
                                            lease_id=stale_lease))
        self.assertEqual(self.board.get(ident)['status'], '대기')


if __name__ == '__main__':
    unittest.main()
