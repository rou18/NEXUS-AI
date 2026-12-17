"""Execution leases and STOP child-process cancellation."""
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from nexus import cancel, workforce
from nexus.state import Blocked, Store


class LeaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_live_lease_blocks_duplicate_and_heartbeat_keeps_it(self):
        lease = workforce._claim_run(self.store, 't-live', lease_seconds=20)
        with self.assertRaises(Blocked):
            workforce._claim_run(self.store, 't-live', lease_seconds=20)
        # Renewing the lease must keep the same owner in control.
        workforce._heartbeat(self.store, lease)
        with self.assertRaises(Blocked):
            workforce._claim_run(self.store, 't-live', lease_seconds=20)
        workforce._release_run(self.store, 't-live', 'COMPLETED', lease=lease)
        again = workforce._claim_run(self.store, 't-live', lease_seconds=20)
        self.assertEqual(again['fence'], lease['fence'] + 1)

    def test_expired_lease_is_recovered_but_previous_owner_cannot_release(self):
        old = workforce._claim_run(self.store, 't-dead', owner='old', lease_seconds=10)
        with self.store.db:
            self.store.db.execute(
                "UPDATE workforce_runs SET lease_until=?, heartbeat=? WHERE task=?",
                (time.time() - 5, time.time() - 5, 't-dead'))
        recovered = workforce.recover_runs(self.store)
        self.assertEqual([row['task'] for row in recovered], ['t-dead'])
        new = workforce._claim_run(self.store, 't-dead', owner='new', lease_seconds=20)
        self.assertEqual(new['fence'], old['fence'] + 1)
        self.assertEqual(new['recovered_from'], 'old')
        with self.assertRaises(Blocked) as caught:
            workforce._release_run(self.store, 't-dead', 'FAILED', lease=old)
        self.assertIn('이전 실행 주체', str(caught.exception))
        row = self.store.db.execute(
            'SELECT owner, status FROM workforce_runs WHERE task=?', ('t-dead',)).fetchone()
        self.assertEqual((row['owner'], row['status']), ('new', 'RUNNING'))

    def test_heartbeat_after_takeover_is_rejected(self):
        old = workforce._claim_run(self.store, 't-steal', owner='old', lease_seconds=10)
        with self.store.db:
            self.store.db.execute(
                "UPDATE workforce_runs SET lease_until=? WHERE task=?",
                (time.time() - 1, 't-steal'))
        workforce._claim_run(self.store, 't-steal', owner='new', lease_seconds=20)
        with self.assertRaises(Blocked):
            workforce._heartbeat(self.store, old)

    def test_duplicate_run_does_not_touch_live_task_before_claim(self):
        goal = '블로그팀이 재택근무 생산성 주제로 글 써줘'
        ident = self.store.create(goal)
        task = self.store.task(ident)
        task.update(status='RUNNING', workforce={
            'kind': 'blog', 'topic': '재택근무 생산성', 'status': 'RUNNING',
            'steps': [{'id': 'research', 'status': 'COMPLETED',
                       'artifacts': {'blog/source.md': 'a' * 64}}]})
        self.store.save(task)
        live = workforce._claim_run(self.store, ident, owner='live', lease_seconds=60)
        before = self.store.task(ident)
        plans = self.store.db.execute(
            "SELECT count(*) FROM events WHERE task=? AND kind='workforce_plan'",
            (ident,)).fetchone()[0]
        second = Store(self.temp.name)
        try:
            coordinator = SimpleNamespace(
                store=second, provider='local',
                broker=SimpleNamespace(root=Path(self.temp.name) / 'work2'))
            with self.assertRaises(Blocked):
                workforce.run(coordinator, goal, ident=ident)
            self.assertEqual(second.task(ident), before)
            self.assertEqual(second.db.execute(
                "SELECT count(*) FROM events WHERE task=? AND kind='workforce_plan'",
                (ident,)).fetchone()[0], plans)
            self.assertEqual(second.db.execute(
                'SELECT owner FROM workforce_runs WHERE task=?', (ident,)).fetchone()[0],
                live['owner'])
        finally:
            second.close()

    def test_stale_owner_cannot_save_state_or_artifacts(self):
        ident = self.store.create('블로그팀이 재택근무 생산성 주제로 글 써줘')
        task = self.store.task(ident)
        task.update(status='RUNNING', workforce={
            'kind': 'blog', 'status': 'RUNNING',
            'steps': [{'id': 'write', 'status': 'PENDING'}]})
        self.store.save(task)
        old = workforce._claim_run(self.store, ident, owner='old', lease_seconds=10)
        with self.store.db:
            self.store.db.execute(
                'UPDATE workforce_runs SET lease_until=?, heartbeat=? WHERE task=?',
                (time.time() - 1, time.time() - 1, ident))
        workforce._claim_run(self.store, ident, owner='new', lease_seconds=20)
        before = self.store.task(ident)
        self.store.write_guard = lambda conn=None: workforce._heartbeat(self.store, old, conn=conn)
        try:
            with self.assertRaises(Blocked):
                self.store.save(task)
            with self.assertRaises(Blocked):
                self.store.event(ident, 'stale_write', {})
            with self.assertRaises(Blocked):
                workforce._save_step(self.store, task, 'write', 'COMPLETED')
        finally:
            self.store.write_guard = None
        self.assertEqual(self.store.task(ident), before)

    def test_a_killed_owner_lease_is_reclaimed_but_a_live_one_is_not(self):
        import os
        ident = self.store.create('블로그팀이 재택근무 생산성 주제로 글 써줘')
        task = self.store.task(ident)
        task.update(status='RUNNING')
        self.store.save(task)
        dead = workforce._claim_run(self.store, ident,
                                    owner='pid-2147483646-0123456789ab',
                                    lease_seconds=120)
        self.assertEqual(dead['fence'], 1)
        taken = workforce._claim_run(self.store, ident,
                                      owner='pid-2147483645-0123456789ab',
                                      lease_seconds=120)
        self.assertEqual(taken['recovered_from'], 'pid-2147483646-0123456789ab')
        self.assertGreater(taken['fence'], dead['fence'])

        live_id = self.store.create('블로그팀이 재택근무 생산성 주제로 글 써줘')
        live_task = self.store.task(live_id)
        live_task.update(status='RUNNING')
        self.store.save(live_task)
        live = f'pid-{os.getpid()}-0123456789ab'
        workforce._claim_run(self.store, live_id, owner=live, lease_seconds=120)
        with self.assertRaises(Blocked):
            workforce._claim_run(self.store, live_id, lease_seconds=120)

    def test_save_revalidates_ownership_inside_the_write_transaction(self):
        ident = self.store.create('블로그팀이 재택근무 생산성 주제로 글 써줘')
        task = self.store.task(ident)
        task.update(status='RUNNING')
        workforce._claim_run(self.store, ident, owner='old', lease_seconds=20, note='live')
        seen = {}

        def guard(conn=None):
            seen['conn'] = conn
            conn.execute("UPDATE workforce_runs SET note='stale' WHERE task=?", (ident,))
            raise Blocked('소유권 상실')

        self.store.write_guard = guard
        try:
            with self.assertRaises(Blocked):
                self.store.save(task)
        finally:
            self.store.write_guard = None
        self.assertIs(seen['conn'], self.store.db)
        self.assertFalse(self.store.db.in_transaction)
        self.assertEqual(self.store.db.execute(
            'SELECT note FROM workforce_runs WHERE task=?', (ident,)).fetchone()[0], 'live')
        self.assertNotEqual(self.store.task(ident)['status'], 'RUNNING')

    def test_heartbeat_thread_does_not_share_the_runner_transaction(self):
        ident = self.store.create('블로그팀이 재택근무 생산성 주제로 글 써줘')
        task = self.store.task(ident)
        lease = workforce._claim_run(self.store, ident, lease_seconds=20)
        keeper = workforce._LeaseKeeper(self.store, lease, interval=0.01)
        keeper.__enter__()
        try:
            for index in range(40):
                task['next_action'] = f'save-{index}'
                self.store.save(task)
        finally:
            keeper.__exit__()
        self.assertIsNone(keeper.lost)
        row = self.store.db.execute(
            'SELECT heartbeat FROM workforce_runs WHERE task=?', (ident,)).fetchone()
        self.assertGreater(row[0], lease['started'])

    def test_restart_recovery_marks_interrupted_without_losing_steps(self):
        lease = workforce._claim_run(self.store, 't-restart', lease_seconds=10)
        with self.store.db:
            self.store.db.execute(
                "UPDATE workforce_runs SET lease_until=? WHERE task=?",
                (time.time() - 1, 't-restart'))
        workforce.recover_runs(self.store)
        status = self.store.db.execute(
            'SELECT status FROM workforce_runs WHERE task=?', ('t-restart',)).fetchone()[0]
        self.assertEqual(status, 'INTERRUPTED')
        resumed = workforce._claim_run(self.store, 't-restart', lease_seconds=20)
        self.assertEqual(resumed['recovered_from'], lease['owner'])


class StopChildTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        (self.root / 'STOP').unlink(missing_ok=True)
        self.temp.cleanup()

    def test_stop_terminates_running_child_process(self):
        result = {}

        def worker():
            try:
                cancel.run(self.root, [sys.executable, '-c',
                                       'import time; time.sleep(30)'],
                           timeout=25, label='테스트 자식')
            except BaseException as exc:  # Cancelled is the expected control path.
                result['error'] = exc

        thread = threading.Thread(target=worker)
        thread.start()
        for _ in range(50):
            if cancel.active(self.root):
                break
            time.sleep(.05)
        self.assertTrue(cancel.active(self.root))
        (self.root / 'STOP').touch()
        thread.join(timeout=15)
        self.assertFalse(thread.is_alive())
        self.assertIsInstance(result.get('error'), cancel.Cancelled)
        self.assertEqual(cancel.active(self.root), [])

    def test_store_check_stop_reports_terminated_children(self):
        store = Store(self.root)
        store.check_stop()  # no STOP: passes
        (self.root / 'STOP').touch()
        with self.assertRaises(Blocked) as caught:
            store.check_stop()
        self.assertIn('하위 프로세스', str(caught.exception))
        store.close()


if __name__ == '__main__':
    unittest.main()
