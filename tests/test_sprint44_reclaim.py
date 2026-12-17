"""SPRINT 44 P0-02: a killed executor's row comes back before the lease ends.

SPRINT 41 and SPRINT 43 each left one board row `running` after a real kill:
the lease was written for 3600s, so `expire_leases` could not touch it. The
owner string now carries host and pid, and a restart proves the owner is gone.
"""
import os
import socket
import tempfile
import unittest
from pathlib import Path

from nexus.board_engine import Bridge
from nexus.task_board import Board, owner_token


def fields(**extra):
    value = {'title': '업무', 'detail': '', 'team': 'dev',
             'status': '대기', 'priority': '보통'}
    value.update(extra)
    return value


class ReclaimTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.board = Board(self.root / 'board.db')
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.board.close)

    def make(self):
        task = self.board.create(fields())
        self.board.queue(task['id'])
        return task['id']

    def test_a_dead_local_owner_is_reclaimed_before_the_lease_ends(self):
        ident = self.make()
        dead = 'board-engine@%s#999999' % socket.gethostname()
        leases = self.board.claim_leases(owner=dead, lease_seconds=3600)
        self.assertIn(ident, leases)
        self.assertEqual(self.board.execution(ident)['state'], 'running')
        self.assertEqual(self.board.expire_leases(), [])
        self.assertEqual(self.board.reclaim_stale_owners(), [ident])
        execution = self.board.execution(ident)
        self.assertEqual(execution['state'], 'queued')
        budget = self.board.db.execute(
            'SELECT attempts FROM execution_outbox WHERE task=?',
            (ident,)).fetchone()[0]
        self.assertEqual(budget, 0)
        kinds = [row['kind'] for row in self.board.events(ident)]
        self.assertIn('lease_expired', kinds)
        # The row is claimable again in the same process.
        self.assertIn(ident, self.board.claim_leases(owner=owner_token()))

    def test_a_live_owner_and_a_foreign_host_are_left_alone(self):
        live = self.make()
        self.assertIn(live, self.board.claim_leases(owner=owner_token(),
                                                    lease_seconds=3600))
        remote = self.make()
        other = self.board.claim_leases(owner='board-engine@other-host#999999',
                                        lease_seconds=3600)
        self.assertEqual(list(other), [remote])
        self.assertEqual(self.board.reclaim_stale_owners(), [])
        for ident in (live, remote):
            self.assertEqual(self.board.execution(ident)['state'], 'running')

    def test_the_owner_token_names_this_process(self):
        token = owner_token()
        # SPRINT 45 P0-03 added the process creation time after the pid, so a
        # reused id is not mistaken for the same owner.
        self.assertTrue(token.startswith(
            'board-engine@%s#%d@' % (socket.gethostname(), os.getpid())), token)

    def test_the_bridge_claims_with_a_host_and_pid_owner(self):
        ident = self.make()
        bridge = Bridge(self.board, self.root / 'state', self.root,
                        {'mode': 'local', 'local_model': 'm'}, interval=.01,
                        retry_seconds=0)
        self.board.claim_leases(owner='board-engine@%s#999999'
                                % socket.gethostname(), lease_seconds=3600)
        bridge.dispatch_once()
        rows = self.board.db.execute(
            'SELECT owner FROM execution_outbox WHERE task=?', (ident,)).fetchall()
        self.assertTrue(rows[0][0] is None or '@' in str(rows[0][0]))


if __name__ == '__main__':
    unittest.main()
