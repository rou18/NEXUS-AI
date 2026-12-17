"""SPRINT 45 P0-03: owner reclaim uses a real process identity, not a PID.

A PID is reused by the OS. These tests start real operating-system processes
and prove the three answers the review asked for: a dead owner comes back at
once, a live owner keeps its lease, and an owner that cannot be inspected (a
different process at the same id, or no permission) is never reclaimed on a
guess.
"""
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import psutil

from nexus import task_board
from nexus.board_engine import Bridge
from nexus.task_board import Board, OWNER_GONE, owner_token


def fields(**extra):
    value = {'title': '업무', 'detail': '', 'team': 'dev',
             'status': '대기', 'priority': '보통'}
    value.update(extra)
    return value


class OwnerIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.board = Board(self.root / 'board.db')
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.board.close)
        self.host = socket.gethostname()

    # -- helpers -------------------------------------------------------
    def make(self):
        task = self.board.create(fields())
        self.board.queue(task['id'])
        return task['id']

    def claim(self, ident, owner, seconds=3600):
        leases = self.board.claim_leases(owner=owner, lease_seconds=seconds)
        self.assertIn(ident, leases)
        return leases[ident]

    def child(self):
        """A real second process with a known pid and creation time."""
        process = subprocess.Popen(
            [sys.executable, '-c', 'import time; time.sleep(60)'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (process.kill(), process.wait()))
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                created = int(psutil.Process(process.pid).create_time())
                return process.pid, created
            except psutil.NoSuchProcess:
                time.sleep(0.05)
        self.fail('자식 프로세스가 시작되지 않았습니다')

    # -- tests ---------------------------------------------------------
    def test_the_token_carries_host_pid_and_creation_time(self):
        token = owner_token()
        prefix = 'board-engine@%s#%d' % (self.host, os.getpid())
        self.assertTrue(token.startswith(prefix + '@'), token)
        self.assertEqual(int(token.rsplit('@', 1)[1]),
                         int(psutil.Process().create_time()))

    def test_a_dead_local_owner_is_reclaimed_before_the_lease_ends(self):
        ident = self.make()
        self.claim(ident, 'board-engine@%s#999999' % self.host)
        self.assertEqual(self.board.expire_leases(), [])
        self.assertEqual(self.board.reclaim_stale_owners(), [ident])
        self.assertEqual(self.board.execution(ident)['state'], 'queued')

    def test_a_live_owner_keeps_its_lease(self):
        ident = self.make()
        pid, created = self.child()
        self.claim(ident, 'board-engine@%s#%d@%d' % (self.host, pid, created))
        self.assertEqual(self.board.reclaim_stale_owners(), [])
        self.assertEqual(self.board.execution(ident)['state'], 'running')

    def test_a_reused_pid_with_another_creation_time_is_a_dead_owner(self):
        ident = self.make()
        pid, created = self.child()
        # Same live id, but the recorded process started at another time.
        self.claim(ident, 'board-engine@%s#%d@%d'
                   % (self.host, pid, created - 3600))
        self.assertEqual(self.board.reclaim_stale_owners(), [ident])
        self.assertEqual(self.board.execution(ident)['state'], 'queued')

    def test_a_token_without_creation_time_keeps_the_lease(self):
        ident = self.make()
        pid, _ = self.child()
        self.claim(ident, 'board-engine@%s#%d' % (self.host, pid))
        self.assertEqual(self.board.reclaim_stale_owners(), [])
        self.assertEqual(self.board.execution(ident)['state'], 'running')

    def test_a_foreign_host_owner_is_left_to_the_lease(self):
        ident = self.make()
        self.claim(ident, 'board-engine@other-host#999999@1')
        self.assertEqual(self.board.reclaim_stale_owners(), [])
        self.assertEqual(self.board.execution(ident)['state'], 'running')

    def test_an_unreadable_process_is_not_reclaimed(self):
        ident = self.make()
        self.claim(ident, 'board-engine@%s#999999@1' % self.host)
        with patch.object(task_board, '_process_alive', return_value=None):
            self.assertEqual(self.board.reclaim_stale_owners(), [])
        self.assertEqual(self.board.execution(ident)['state'], 'running')
        # When the process can be inspected again, the same row is reclaimed.
        self.assertEqual(self.board.reclaim_stale_owners(), [ident])

    def test_permission_denied_reports_unknown(self):
        ident = os.getpid()
        with patch('psutil.Process', side_effect=psutil.AccessDenied(ident)):
            self.assertIsNone(task_board._process_alive(999999, 1))

    def test_a_dead_owner_with_a_creation_time_is_reclaimed(self):
        ident = self.make()
        # Own pid with a wrong creation time: the recorded process is gone.
        self.claim(ident, 'board-engine@%s#%d@1'
                   % (self.host, os.getpid()))
        self.assertEqual(self.board.reclaim_stale_owners(), [ident])

    def test_a_late_result_from_the_old_owner_is_refused(self):
        ident = self.make()
        lease = self.claim(ident, 'board-engine@%s#999999' % self.host)
        self.assertEqual(self.board.reclaim_stale_owners(), [ident])
        value = self.board.sync(ident, engine_status='DONE', state='done',
                                lease_id=lease)
        self.assertIsNone(value)
        self.assertNotEqual(self.board.execution(ident)['engine_status'],
                            'DONE')
        kinds = [row['kind'] for row in self.board.events(ident)]
        self.assertIn('lease_expired', kinds)

    def test_concurrent_reclaim_requeues_once(self):
        ident = self.make()
        self.claim(ident, 'board-engine@%s#999999' % self.host)
        found, lock = [], threading.Lock()

        def run():
            value = self.board.reclaim_stale_owners()
            with lock:
                found.extend(value)

        threads = [threading.Thread(target=run) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(found, [ident])
        events = [row for row in self.board.events(ident)
                  if row['kind'] == 'lease_expired']
        self.assertEqual(len(events), 1)
        self.assertEqual(self.board.execution(ident)['state'], 'queued')

    def test_a_requeued_row_is_claimable_again(self):
        ident = self.make()
        self.claim(ident, 'board-engine@%s#999999' % self.host)
        self.board.reclaim_stale_owners()
        leases = self.board.claim_leases(owner=owner_token())
        self.assertIn(ident, leases)
        self.assertEqual(self.board.execution(ident)['state'], 'running')

    def test_the_bridge_reclaims_with_its_real_identity(self):
        ident = self.make()
        dead = 'board-engine@%s#999999' % self.host
        self.claim(ident, dead)
        bridge = Bridge(self.board, self.root / 'state', self.root,
                        {'mode': 'local', 'local_model': 'm'}, interval=.01,
                        retry_seconds=0)
        bridge.dispatch_once()
        kinds = [row['kind'] for row in self.board.events(ident)]
        self.assertIn('lease_expired', kinds)
        row = self.board.db.execute(
            'SELECT owner FROM execution_outbox WHERE task=?',
            (ident,)).fetchone()
        self.assertNotEqual(row['owner'], dead)


if __name__ == '__main__':
    unittest.main()
