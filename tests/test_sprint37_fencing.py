"""SPRINT 37 §4/§6 — lease fencing, cancellation and long-run safety.

Everything here runs on the real `Board`, the real `Bridge` and a real engine
state directory. The runner doubles only replace the Coordinator's workflow, so
the lease, fencing and cancellation paths are the production ones. No network,
no cloud model and no Discord call is used.
"""
import json
import threading
import time
import unittest
from http.client import HTTPConnection
from pathlib import Path
import tempfile

from nexus import local
from nexus.board_engine import (HEARTBEAT_SECONDS, Bridge, read_task)
from nexus.compute import ComputeManager
from nexus.state import Store
from nexus.task_board import (LEASE_EXPIRED, Board, LEASE_LOST, make_server)


FIELDS = {'title': '임대 검증', 'detail': '실제 실행 경로', 'team': 'dev',
          'status': '대기', 'priority': '보통'}


class BlockingRunner:
    """A real engine task that stays RUNNING until the test releases it."""

    def __init__(self, state_dir, *, files=True, status='COMPLETED'):
        self.state_dir = Path(state_dir)
        self.files = files
        self.status = status
        self.started = threading.Event()
        self.release = threading.Event()
        self.calls = []

    def _save(self, ident, **fields):
        store = Store(self.state_dir)
        try:
            task = store.task(ident)
            task.update(**fields)
            store.save(task)
        finally:
            store.close()

    def start_route(self, ident, text='', kind='project'):
        self.calls.append(ident)
        self._save(ident, status='RUNNING', next_action='모델 호출 중',
                   step_cursor=1,
                   project_plan={'steps': [{'id': 's1'}, {'id': 's2'}]})
        self.started.set()
        self.release.wait(15)
        extra = {}
        if self.files:
            extra = {'result_files': {'result.md': 'a' * 64},
                     'result_hash': 'b' * 64,
                     'evidence': {'project_checks': [{'passed': True,
                                                      'path': 'result.md'}]}}
        else:
            extra = {'result_hash': 'b' * 64, 'result_files': {},
                     'evidence': {}}
        self._save(ident, status=self.status, next_action='결과 확인', **extra)

    def start(self, ident):
        return self.start_route(ident)


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state = self.root / 'state'
        self.workspace = self.root / 'workspace'
        self.board = Board(self.root / 'board.db')
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.board.close)
        # Cleanups run last-registered-first, so the drain runs before the
        # board is closed and Windows can still delete the temporary files.
        self.addCleanup(self.drain)

    def drain(self, timeout=5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not [thread for thread in threading.enumerate()
                    if thread.name.startswith('nexus-board-')]:
                return
            time.sleep(.02)

    def register(self, **overrides):
        fields = dict(FIELDS)
        fields.update(overrides)
        task, _, _ = self.board.register(fields, None, 'fingerprint')
        return task

    def bridge(self, runner, **kwargs):
        return Bridge(self.board, self.state, self.workspace, {'mode': 'local'},
                      runner=runner, interval=.01, retry_seconds=0, **kwargs)


class FencingTests(Base):
    """A. An expired executor's result must never overwrite a newer owner."""

    def test_a_expired_owner_cannot_report_after_a_new_claim(self):
        task = self.register()
        base = time.time()
        first = self.board.claim_leases(now=base, owner='first',
                                        lease_seconds=30)[task['id']]
        self.assertEqual(self.board.expire_leases(now=base + 31), [task['id']])
        second = self.board.claim_leases(now=base + 32, owner='second',
                                         lease_seconds=30)[task['id']]
        self.assertNotEqual(first, second)

        # Every write by the old owner is refused, not queued and not applied.
        self.assertIsNone(self.board.finish(task['id'], 'done',
                                            engine_status='COMPLETED',
                                            board_status='완료',
                                            lease_id=first))
        self.assertIsNone(self.board.sync(task['id'], engine_status='COMPLETED',
                                          state='done', board_status='완료',
                                          lease_id=first))
        self.assertIsNone(self.board.defer(task['id'], '오래된 실패', 0,
                                           lease_id=first))
        self.assertIsNone(self.board.wait(task['id'], '오래된 대기', 0,
                                          lease_id=first))
        self.assertIsNone(self.board.release(task['id'], lease_id=first))
        self.assertFalse(self.board.renew(task['id'], lease_id=first))

        execution = self.board.execution(task['id'])
        self.assertEqual(execution['outbox']['lease_id'], second)
        self.assertEqual(execution['outbox']['status'], 'claimed')
        self.assertNotEqual(execution['state'], 'done')
        self.assertNotEqual(self.board.get(task['id'])['status'], '완료')

        # The current owner still reports normally.
        self.assertIsNotNone(self.board.finish(
            task['id'], 'done', engine_status='COMPLETED', board_status='완료',
            lease_id=second))
        self.assertEqual(self.board.execution(task['id'])['state'], 'done')

    def test_b_two_executors_never_hold_the_same_task(self):
        task = self.register()
        barrier = threading.Barrier(6)
        holders = []
        lock = threading.Lock()

        def worker(index):
            barrier.wait()
            claimed = self.board.claim_leases(owner=f'engine-{index}')
            with lock:
                holders.extend(claimed.items())

        threads = [threading.Thread(target=worker, args=(index,))
                   for index in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)

        self.assertEqual([ident for ident, _token in holders], [task['id']])
        self.assertEqual(len({token for _ident, token in holders}), 1)
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['outbox']['attempts'], 1)

    def test_c_a_bridge_that_lost_its_lease_stops_writing(self):
        task = self.register()
        runner = BlockingRunner(self.state)
        bridge = self.bridge(runner, heartbeat_seconds=30)
        done = threading.Event()

        def run():
            try:
                bridge.dispatch_once()
            finally:
                done.set()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.assertTrue(runner.started.wait(10), '실행이 시작되지 않았습니다')

        # The owner stops renewing (as a killed process would) and another
        # executor takes the delivery over.
        lost_at = time.time() + 10_000
        self.board.expire_leases(now=lost_at)
        # The retry time of an expired row is the expiry moment, so the
        # takeover is claimed at that measured time, not at the earlier one.
        second = self.board.claim_leases(now=lost_at,
                                         owner='takeover')[task['id']]
        runner.release.set()
        self.assertTrue(done.wait(15), '브리지가 끝나지 않았습니다')
        thread.join(5)

        execution = self.board.execution(task['id'])
        self.assertEqual(execution['outbox']['lease_id'], second)
        self.assertEqual(execution['outbox']['status'], 'claimed')
        self.assertNotEqual(execution['state'], 'done')
        self.assertGreaterEqual(bridge.stats['lease_lost'], 1)
        kinds = [event['kind'] for event in self.board.events(task['id'])]
        self.assertIn('lease_lost', kinds)
        self.assertIn('claimed', kinds)

    def test_d_renew_and_expire_stay_consistent(self):
        for index in range(25):
            # A fresh task each round: repeated expiries on one row are a
            # separate (bounded) recovery path, not this race.
            task = self.register()
            # One virtual clock per round: the previous round's retry time is
            # always in the past, so the next claim is due by construction.
            base = time.time() + index * 1000
            # Claim at a fixed virtual time so both racers share one clock.
            token = self.board.claim_leases(now=base + 100, owner='racer',
                                            lease_seconds=30)[task['id']]
            barrier = threading.Barrier(2)
            outcome = {}

            def renew():
                barrier.wait()
                outcome['renew'] = self.board.renew(
                    task['id'], now=base + 140, lease_seconds=30, lease_id=token)

            def expire():
                barrier.wait()
                outcome['expire'] = self.board.expire_leases(now=base + 145)

            threads = [threading.Thread(target=renew),
                       threading.Thread(target=expire)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)

            row = self.board.execution(task['id'])['outbox']
            if row['status'] == 'claimed':
                # The renewal won the race and the lease is genuinely alive.
                self.assertTrue(outcome['renew'])
                self.assertEqual(row['lease_id'], token)
                self.assertGreater(row['lease_until'], base + 145)
                self.board.release(task['id'], lease_id=token)
            else:
                # The expiry won: the row is queued, with no owner left over.
                self.assertFalse(outcome['renew'])
                self.assertEqual(row['status'], 'pending')
                self.assertIsNone(row['lease_id'])
                self.assertEqual(row['error'], LEASE_EXPIRED)

    def test_repeated_expiries_stop_a_task_instead_of_looping_forever(self):
        task = self.register()
        base = time.time()
        for round_index in range(3):
            moment = base + round_index * 1000
            self.board.claim_leases(now=moment, owner='flapping', lease_seconds=10)
            self.assertEqual(self.board.expire_leases(now=moment + 11),
                             [task['id']])
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'failed')
        self.assertEqual(execution['outbox']['status'], 'failed')
        self.assertIn('임대 만료가', execution['error'])
        self.assertEqual(self.board.get(task['id'])['status'], '차단')
        # No run ever reported a result, so no attempt was charged.
        self.assertEqual(execution['outbox']['attempts'], 0)

    def test_e_a_restart_restores_the_claim_without_charging_a_retry(self):
        task = self.register()
        token = self.board.claim_leases(owner='before-restart')[task['id']]
        bridge = self.bridge(BlockingRunner(self.state))
        bridge.board.reconcile()
        row = self.board.execution(task['id'])['outbox']
        self.assertEqual(row['status'], 'pending')
        self.assertEqual(row['attempts'], 0)
        self.assertIsNone(row['lease_id'])
        # The old token is dead after the restart, so its late result is lost.
        self.assertIsNone(self.board.finish(task['id'], 'done',
                                            engine_status='COMPLETED',
                                            lease_id=token))

    def test_f_the_bridge_refuses_a_second_run_of_a_running_task(self):
        task = self.register()
        runner = BlockingRunner(self.state)
        bridge = self.bridge(runner)
        first = threading.Thread(target=bridge.dispatch_once, daemon=True)
        first.start()
        self.assertTrue(runner.started.wait(10))
        # A second poll while the first run holds the lease must claim nothing.
        self.assertEqual(bridge.dispatch_once(), [])
        self.assertEqual(len(runner.calls), 1)
        runner.release.set()
        first.join(15)
        self.assertEqual(self.board.execution(task['id'])['state'], 'done')
        self.assertEqual(self.board.execution(task['id'])['outbox']['attempts'], 1)


class CancellationTests(Base):
    def test_a_queued_cancel_is_recorded_and_never_runs(self):
        task = self.register()
        result = self.board.cancel(task['id'], '사람이 취소')
        self.assertTrue(result['cancelled'])
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'cancelled')
        self.assertEqual(execution['outbox']['status'], 'cancelled')
        self.assertEqual(self.board.get(task['id'])['status'], '차단')
        runner = BlockingRunner(self.state)
        self.assertEqual(self.bridge(runner).dispatch_once(), [])
        self.assertEqual(runner.calls, [])

    def test_a_running_cancel_stops_the_board_from_reporting_done(self):
        task = self.register()
        runner = BlockingRunner(self.state)
        bridge = self.bridge(runner)
        thread = threading.Thread(target=bridge.dispatch_once, daemon=True)
        thread.start()
        self.assertTrue(runner.started.wait(10))
        requested = self.board.cancel(task['id'], '실행 중 취소')
        self.assertFalse(requested['cancelled'])
        self.assertTrue(requested['requested'])
        runner.release.set()
        thread.join(15)
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'cancelled')
        self.assertEqual(execution['engine_status'], 'CANCELLED')
        self.assertEqual(self.board.get(task['id'])['status'], '차단')
        self.assertGreaterEqual(bridge.stats['cancelled'], 1)
        self.assertIn('cancel_requested',
                      [event['kind'] for event in self.board.events(task['id'])])

    def test_cancel_api_requires_a_reason_and_returns_the_new_state(self):
        server = make_server(self.root / 'api.db', 0,
                             state_dir=self.root / 'state')
        self.addCleanup(server.server_close)
        self.addCleanup(server.board.close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        fields = dict(FIELDS)
        task, _, _ = server.board.register(fields, None, 'fingerprint')

        def post(ident, body):
            connection = HTTPConnection('127.0.0.1', server.server_port, timeout=5)
            try:
                payload = json.dumps(body).encode()
                connection.request('POST', f'/api/tasks/{ident}/cancel', payload,
                                   {'Content-Type': 'application/json',
                                    'Content-Length': str(len(payload))})
                response = connection.getresponse()
                return response.status, json.loads(response.read())
            finally:
                connection.close()

        status, data = post(task['id'], {'reason': '중복 작업'})
        self.assertEqual(status, 200)
        self.assertTrue(data['cancel']['cancelled'])
        self.assertEqual(data['execution']['state'], 'cancelled')
        status, data = post(task['id'], {'reason': ''})
        self.assertEqual(status, 400)
        status, data = post(task['id'], {'other': 'x'})
        self.assertEqual(status, 400)


class LongRunTests(Base):
    def test_a_wedged_run_hits_the_task_deadline_and_releases_the_row(self):
        task = self.register()
        runner = BlockingRunner(self.state)
        bridge = self.bridge(runner, task_seconds=.15)
        bridge.dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'failed')
        self.assertEqual(execution['engine_status'], 'TIMEOUT')
        self.assertIn('제한시간', execution['error'])
        self.assertEqual(execution['outbox']['status'], 'failed')
        self.assertIsNone(execution['outbox']['lease_id'])
        self.assertEqual(self.board.get(task['id'])['status'], '차단')
        self.assertGreaterEqual(bridge.stats['timed_out'], 1)

    def test_a_heartbeat_keeps_a_silent_long_run_alive(self):
        task = self.register()
        runner = BlockingRunner(self.state)
        bridge = self.bridge(runner, lease_seconds=10, heartbeat_seconds=.05)
        thread = threading.Thread(target=bridge.dispatch_once, daemon=True)
        thread.start()
        self.assertTrue(runner.started.wait(10))
        time.sleep(.5)
        row = self.board.execution(task['id'])['outbox']
        self.assertEqual(row['status'], 'claimed')
        self.assertGreater(bridge.stats['renewed'], 0)
        # A lease from another writer would have expired after 10s; this one is
        # being extended, so expiry now returns nothing.
        self.assertEqual(self.board.expire_leases(now=time.time() + 5), [])
        runner.release.set()
        thread.join(15)
        self.assertEqual(self.board.execution(task['id'])['state'], 'done')


class CompletionEvidenceTests(Base):
    def test_text_only_completion_is_not_marked_done(self):
        task = self.register()
        runner = BlockingRunner(self.state, files=False)
        runner.release.set()
        self.bridge(runner).dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'blocked')
        self.assertEqual(execution['engine_status'], 'COMPLETED')
        self.assertEqual(self.board.get(task['id'])['status'], '검토중')
        self.assertIn('완료 조건 미충족', execution['error'])
        self.assertNotEqual(self.board.get(task['id'])['status'], '완료')

    def test_a_result_file_is_accepted_as_completion_evidence(self):
        task = self.register()
        runner = BlockingRunner(self.state, files=True)
        runner.release.set()
        self.bridge(runner).dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'done')
        self.assertEqual(execution['files'], ['result.md'])
        self.assertEqual(self.board.get(task['id'])['status'], '완료')


class ComputeConcurrencyTests(unittest.TestCase):
    """E. Two nodes change state at once; the manager stays consistent."""

    def manager(self):
        config = {
            'nodes': {
                'master': {'endpoint': 'http://127.0.0.1:11435', 'role': 'cpu',
                           'max_concurrency': 2, 'vram_gb': 0},
                'worker': {'endpoint': 'http://127.0.0.1:11436', 'role': 'gpu',
                           'max_concurrency': 1, 'vram_gb': 16},
            },
            'assignments': {'code': [{'node': 'worker',
                                      'model': 'qwen2.5-coder:14b'}],
                            'content': [{'node': 'master', 'model': 'qwen3:8b'}]},
            'workloads': {'project': 'code', 'blog': 'content'},
            'model_vram_gb': {'qwen2.5-coder:14b': 11.0},
            'probe_interval_seconds': 0,
            'timeouts': {'probe_seconds': 1, 'queue_seconds': 1,
                         'request_seconds': 60},
        }
        models = {'master': ['qwen3:8b'], 'worker': ['qwen2.5-coder:14b']}

        def probe(node):
            return {'models': models[node['name']]}

        manager = ComputeManager(config, probe=probe)
        manager.refresh(force=True)
        return manager

    def test_two_nodes_flapping_at_once_keep_separate_state(self):
        manager = self.manager()
        errors = []

        def flap(name, success):
            try:
                for _ in range(50):
                    if success:
                        manager.note_success(name)
                    else:
                        manager.note_failure(name, 'drop')
            except Exception as exc:            # pragma: no cover - assertion
                errors.append(exc)

        threads = [threading.Thread(target=flap, args=('master', True)),
                   threading.Thread(target=flap, args=('worker', False))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(errors, [])
        status = {node['name']: node for node in manager.status()['nodes']}
        self.assertTrue(status['master']['online'])
        self.assertFalse(status['worker']['online'])
        self.assertGreaterEqual(status['worker']['consecutive_failures'], 1)

    def test_gpu_slots_bound_light_models_without_inventing_vram(self):
        manager = self.manager()
        first = manager.lease('worker', 'qwen2.5-coder:14b')
        with self.assertRaises(Exception):
            manager.lease('worker', 'qwen2.5-coder:14b', timeout=.2)
        first.release()
        second = manager.lease('worker', 'qwen2.5-coder:14b')
        second.release()

    def test_an_unsized_model_is_bounded_by_its_own_slot(self):
        config = {
            'nodes': {'worker': {'endpoint': 'http://127.0.0.1:11436',
                                 'role': 'gpu', 'max_concurrency': 4,
                                 'vram_gb': 16}},
            'assignments': {'content': [{'node': 'worker', 'model': 'unknown:7b'}]},
            'model_vram_gb': {},
            'probe_interval_seconds': 0,
            'timeouts': {'probe_seconds': 1, 'queue_seconds': 1,
                         'request_seconds': 60},
        }
        manager = ComputeManager(config, probe=lambda node: {'models': ['unknown:7b']})
        manager.refresh(force=True)
        lease = manager.lease('worker', 'unknown:7b')
        self.assertIsNone(manager.assign('content'))
        lease.release()
        self.assertIsNotNone(manager.assign('content'))

    def test_status_marks_vram_as_configured_not_measured(self):
        manager = self.manager()
        status = manager.status()
        self.assertFalse(status['vram_measured'])
        worker = [node for node in status['nodes'] if node['name'] == 'worker'][0]
        self.assertFalse(worker['vram_measured'])
        self.assertEqual(worker['vram_source'], 'config')
        self.assertIsNotNone(worker['measured_at'])
        self.assertTrue(worker['measured_from'].startswith('loopback 127.0.0.1:'))


class HeartbeatConstantTests(unittest.TestCase):
    def test_the_default_heartbeat_is_inside_the_lease(self):
        from nexus.task_board import LEASE_SECONDS
        self.assertLess(HEARTBEAT_SECONDS, LEASE_SECONDS)
        self.assertGreaterEqual(HEARTBEAT_SECONDS, 10)


if __name__ == '__main__':
    unittest.main()
