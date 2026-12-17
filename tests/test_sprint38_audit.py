"""SPRINT 38 independent audit — reproduced defects, then their regression tests.

Each test here was written against the SPRINT 37 code and failed there; the
module docstring of every class names the defect it pins. Everything runs in a
temporary tree: no real NEXUS state, no operating server, no network, no cloud
model and no Discord call is touched.
"""
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from nexus import schema
from nexus.backup import Backup
from nexus.compute import ComputeManager
from nexus.deploy import Deploy, sha256_file
from nexus.service import Service
from nexus.state import Blocked
from nexus.task_board import Board


def free_port():
    import socket
    sock = socket.socket()
    try:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


class TempTree(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def write(self, relative, text='x'):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path


# ---------------------------------------------------------------------------
# P0-01 — a model slot limit must not turn a timeout into a TypeError
# ---------------------------------------------------------------------------
class ComputeLeaseTests(TempTree):
    def manager(self, node=None, **compute):
        config = {'nodes': {'master': {'endpoint': 'http://127.0.0.1:11435',
                                       'role': 'cpu', 'max_concurrency': 4,
                                       'vram_gb': 0}},
                  'assignments': {'classify': [{'node': 'master',
                                                'model': 'qwen3:8b'}]},
                  'probe_interval_seconds': 0, 'cooldown_seconds': 60}
        config['nodes']['master'].update(node or {})
        config.update(compute)
        return ComputeManager(config, probe=lambda node: {'models': ['qwen3:8b']})

    def test_lease_timeout_is_reported_as_blocked_for_an_unsized_model(self):
        """`lease()` reused `limit` for the per-model slot count, so a model
        without a `model_concurrency` entry made the timeout path call
        int(None) and raise TypeError instead of Blocked."""
        manager = self.manager(node={'max_concurrency': 1},
                               model_concurrency={'gemma4:12b': 1})
        manager.refresh(force=True)
        lease = manager.lease('master', 'qwen3:8b')
        try:
            with self.assertRaises(Blocked) as caught:
                manager.lease('master', 'qwen3:8b', timeout=0.05)
            self.assertIn('연산 자원', str(caught.exception))
        finally:
            lease.release()

    def test_one_model_slot_is_never_handed_to_two_threads(self):
        """The per-model slot check and the slot increment must be one critical
        section: otherwise both threads see the free slot and both start."""
        manager = self.manager(node={'max_concurrency': 4},
                               model_concurrency={'qwen3:8b': 1})
        manager.refresh(force=True)
        held, refused, start = [], [], threading.Barrier(2)

        def take():
            start.wait()
            try:
                held.append(manager.lease('master', 'qwen3:8b', timeout=0.3))
            except Blocked:
                refused.append(True)

        threads = [threading.Thread(target=take) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        self.assertEqual(len(held), 1)
        self.assertEqual(len(refused), 1)
        self.assertEqual(manager.status()['nodes'][0]['active'], 1)
        for lease in held:
            lease.release()
        self.assertEqual(manager.status()['nodes'][0]['active'], 0)


# ---------------------------------------------------------------------------
# P0-01 — duplicate claim / late result / late cancellation
# ---------------------------------------------------------------------------
FIELDS = {'title': '교차 검수', 'detail': '동시성', 'team': 'dev',
          'status': '대기', 'priority': '보통'}


class LeaseConcurrencyTests(TempTree):
    def board(self):
        board = Board(self.root / 'board.db')
        self.addCleanup(board.close)
        return board

    def register(self, board, **overrides):
        fields = dict(FIELDS)
        fields.update(overrides)
        task, _, _ = board.register(fields, None, 'fingerprint')
        return task

    def test_two_engine_instances_cannot_claim_the_same_row(self):
        """Two Board objects on one file (two engine processes) must not both
        claim a row: the UPDATE ... WHERE status='pending' is the atomic step."""
        first, second = self.board(), self.board()
        tasks = [self.register(first, title=f'동시 {index}') for index in range(6)]
        claimed = {}
        errors = []
        barrier = threading.Barrier(2)

        def take(board, owner):
            barrier.wait()
            try:
                for ident, token in board.claim_leases(owner=owner).items():
                    if ident in claimed:
                        errors.append(f'{ident} 중복 임대')
                    claimed[ident] = token
            except Exception as exc:                     # noqa: BLE001 - reported
                errors.append(type(exc).__name__)

        threads = [threading.Thread(target=take, args=(first, 'engine-a')),
                   threading.Thread(target=take, args=(second, 'engine-b'))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(errors, [])
        self.assertEqual(sorted(claimed), sorted(task['id'] for task in tasks))
        rows = {ident: first.execution(ident)['outbox'] for ident in claimed}
        self.assertTrue(all(row['status'] == 'claimed' for row in rows.values()))
        self.assertTrue(all(row['lease_id'] == claimed[ident]
                            for ident, row in rows.items()))

    def test_an_expired_executor_cannot_finish_after_a_new_claim(self):
        board = self.board()
        task = self.register(board)
        base = time.time()
        old = board.claim_leases(now=base, owner='old', lease_seconds=10)[task['id']]
        board.expire_leases(now=base + 11)
        new = board.claim_leases(now=base + 12, owner='new', lease_seconds=60)[task['id']]
        self.assertIsNone(board.finish(task['id'], 'done', board_status='완료',
                                       lease_id=old))
        self.assertEqual(board.execution(task['id'])['outbox']['status'], 'claimed')
        board.finish(task['id'], 'done', board_status='완료', lease_id=new)
        self.assertEqual(board.execution(task['id'])['outbox']['status'], 'done')

    def test_a_cancelled_row_cannot_be_marked_done_by_a_late_writer(self):
        """Cancellation is durable in the row, so the last write must honour it.
        Checking only in the bridge left the HTTP writer able to finish it."""
        board = self.board()
        task = self.register(board)
        token = board.claim_leases(owner='engine')[task['id']]
        board.cancel(task['id'])
        self.assertIsNotNone(board.cancel_requested(task['id']))
        result = board.finish(task['id'], 'done', board_status='완료',
                              lease_id=token)
        self.assertIsNotNone(result)
        self.assertEqual(result['state'], 'cancelled')
        self.assertEqual(result['outbox']['status'], 'cancelled')

    def test_a_result_waiting_for_review_can_still_be_cancelled(self):
        """`cancel()` only handled pending and claimed rows, so a task parked in
        검토중 answered `requested: False` and could never be cancelled."""
        board = self.board()
        task = self.register(board)
        token = board.claim_leases(owner='engine')[task['id']]
        board.finish(task['id'], 'blocked', engine_status='REVIEW_REQUIRED',
                     board_status='검토중', lease_id=token)
        result = board.cancel(task['id'])
        self.assertTrue(result['cancelled'])
        self.assertEqual(board.get(task['id'])['status'], '차단')
        self.assertEqual(board.execution(task['id'])['state'], 'cancelled')

    def test_an_approval_click_cannot_revive_a_cancelled_task(self):
        """The approve path queued a new acceptance without looking at the
        durable cancellation, so a late 완료 click restarted a cancelled task."""
        board = self.board()
        task = self.register(board)
        token = board.claim_leases(owner='engine')[task['id']]
        board.finish(task['id'], 'blocked', engine_status='REVIEW_REQUIRED',
                     board_status='검토중', lease_id=token)
        board.cancel(task['id'])
        self.assertIsNone(board.request_accept(task['id']))
        outbox = board.execution(task['id'])['outbox']
        self.assertEqual(outbox['status'], 'cancelled')
        self.assertNotEqual(outbox['operation'], 'accept')

    def test_a_second_approval_click_does_not_reset_the_retry_budget(self):
        board = self.board()
        task = self.register(board)
        token = board.claim_leases(owner='engine')[task['id']]
        board.finish(task['id'], 'blocked', engine_status='REVIEW_REQUIRED',
                     board_status='검토중', lease_id=token)
        first = board.request_accept(task['id'])
        board.renew(task['id'], lease_id=None)
        second = board.request_accept(task['id'])
        self.assertEqual(first['outbox']['attempts'],
                         second['outbox']['attempts'])
        self.assertEqual(second['outbox']['operation'], 'accept')

    def test_priority_order_keeps_high_before_low(self):
        board = self.board()
        low = self.register(board, title='낮음', priority='낮음')
        high = self.register(board, title='높음', priority='높음')
        claimed = list(board.claim_leases(owner='engine'))
        self.assertEqual(claimed, [high['id'], low['id']])


# ---------------------------------------------------------------------------
# P0-02 — graceful stop and stale service records
# ---------------------------------------------------------------------------
class ServiceShutdownTests(TempTree):
    def service(self, **kwargs):
        options = {'root': self.root, 'state': self.root / 'state',
                   'board_db': self.root / 'board.db',
                   'port': free_port(), 'run_engine': False}
        options.update(kwargs)
        return Service(**options)

    def test_stop_after_a_failed_start_does_not_hang(self):
        """`shutdown()` waits for a serve_forever loop that never started, so a
        failure between make_server() and the HTTP thread blocked stop() forever."""
        service = self.service(run_engine=True)
        with mock.patch('nexus.board_engine.Bridge',
                        side_effect=Blocked('설정 오류')):
            with self.assertRaises(Blocked):
                service.start()
        done = threading.Event()
        thread = threading.Thread(target=lambda: (service.stop(), done.set()),
                                  daemon=True)
        thread.start()
        self.assertTrue(done.wait(5), 'stop()가 5초 안에 끝나지 않았습니다')
        self.assertFalse(service.status()['running'])

    def test_a_record_left_by_a_dead_process_is_reported_stale(self):
        """An old service.json must not be shown as a live service."""
        service = self.service()
        state = self.root / 'state'
        state.mkdir(parents=True, exist_ok=True)
        (state / 'service.json').write_text(json.dumps({
            'schema': 1, 'pid': 999999, 'port': service.port,
            'started_at': 1}), encoding='utf-8')
        status = service.status()
        self.assertFalse(status['running'])
        self.assertTrue(status['recorded_stale'])
        self.assertFalse(status['recorded_alive'])

    def test_restart_after_stop_reuses_the_same_state_root(self):
        service = self.service()
        service.start()
        self.assertTrue(service.status()['running'])
        service.stop()
        service.stop()
        again = self.service(port=service.port)
        again.start()
        self.assertTrue(again.status()['running'])
        again.stop()


# ---------------------------------------------------------------------------
# P0-03 — deployment path traversal, symlinks and an impossible rollback
# ---------------------------------------------------------------------------
class DeployAuditTests(TempTree):
    def setUp(self):
        super().setUp()
        self.write('nexus/__main__.py', 'print("v1")\n')
        self.write('nexus/mod.py', 'VALUE = 1\n')
        self.write('config/desktop.example.json', json.dumps({'mode': 'local'}))
        self.deploy = Deploy(self.root, state=self.root / 'deploy')

    def test_a_manifest_path_outside_the_tree_is_never_read(self):
        """`verify()` joined an untrusted manifest path onto the base, so a
        tampered manifest could hash (and a stage could overwrite) any file."""
        outside = self.root / 'sprint38-outside.txt'
        outside.write_text('secret', encoding='utf-8')
        manifest = {'files': [{'path': '../sprint38-outside.txt',
                               'size': outside.stat().st_size,
                               'sha256': sha256_file(outside)}]}
        result = self.deploy.verify(manifest, self.root / 'nexus')
        self.assertFalse(result['ok'])
        self.assertIn('unsafe-path',
                      [row['problem'] for row in result['problems']])

    def test_apply_refuses_a_manifest_with_a_parent_path(self):
        manifest = self.deploy.manifest()
        manifest['files'].append({'path': '../escape.py', 'size': 1,
                                  'sha256': '0' * 64})
        with self.assertRaises(Blocked):
            self.deploy.apply(manifest, confirm=manifest['version'])

    def test_a_symlinked_source_file_is_not_packaged(self):
        link = self.root / 'nexus' / 'linked.py'
        try:
            os.symlink(self.root / 'config' / 'desktop.example.json', link)
        except (OSError, NotImplementedError):
            self.skipTest('이 환경은 심볼릭 링크 생성을 허용하지 않습니다')
        manifest = self.deploy.manifest()
        paths = [row['path'] for row in manifest['files']]
        self.assertNotIn('nexus/linked.py', paths)
        self.assertIn('nexus/linked.py',
                      [row['path'] for row in manifest['excluded']])

    def test_rollback_is_refused_when_the_live_db_is_newer_than_the_target(self):
        """A pointer rollback to a build that cannot read the migrated database
        is not a successful rollback."""
        first = self.deploy.manifest()
        self.deploy.apply(first, confirm=first['version'])
        self.write('nexus/mod.py', 'VALUE = 2\n')
        second = self.deploy.manifest()
        self.deploy.apply(second, confirm=second['version'])
        db = self.root / '.nexus' / 'state.db'
        db.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(db)
        connection.execute('PRAGMA user_version=99')
        connection.commit()
        connection.close()
        before = json.loads((self.root / 'deploy' / 'current.json')
                            .read_text(encoding='utf-8'))
        with self.assertRaises(Blocked) as caught:
            self.deploy.rollback(confirm=first['version'])
        self.assertIn('스키마', str(caught.exception))
        after = json.loads((self.root / 'deploy' / 'current.json')
                           .read_text(encoding='utf-8'))
        self.assertEqual(before['version'], after['version'])

    def test_preflight_refuses_a_live_db_newer_than_the_manifest(self):
        db = self.root / '.nexus' / 'state.db'
        db.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(db)
        connection.execute('PRAGMA user_version=99')
        connection.commit()
        connection.close()
        manifest = self.deploy.manifest()
        result = self.deploy.preflight(manifest)
        self.assertFalse(result['ok'])
        self.assertTrue(any('스키마' in problem for problem in result['problems']))


# ---------------------------------------------------------------------------
# P0-04 — backup completeness, size limits, protection and traversal
# ---------------------------------------------------------------------------
class BackupAuditTests(TempTree):
    def backup(self, **kwargs):
        options = {'state': self.root / '.nexus' / 'backups',
                   'workspace': self.root / 'sandbox',
                   'results_limit': 15}
        options.update(kwargs)
        return Backup(self.root, **options)

    def test_results_over_the_limit_are_copied_up_to_the_budget(self):
        """The whole results tree was dropped as soon as the total passed the
        limit, and the record still said verified: a partial backup was
        indistinguishable from a complete one."""
        for index in range(3):
            self.write(f'sandbox/결과-{index}.md', 'x' * 10)
        record = self.backup().create('budget')
        copied = [row['path'] for row in record['files']
                  if row['path'].startswith('results/')]
        self.assertEqual(copied, ['results/결과-0.md'])
        self.assertFalse(record['complete'])
        self.assertTrue(record['skipped'])
        self.assertEqual(record['results_bytes'], 10)

    def test_a_backup_with_every_result_is_marked_complete(self):
        self.write('sandbox/작은.md', 'x' * 4)
        record = self.backup().create('whole')
        self.assertTrue(record['complete'])
        self.assertEqual(record['skipped'], [])

    def test_manifest_path_traversal_is_refused_at_verify(self):
        tool = self.backup()
        tool.root_dir.mkdir(parents=True, exist_ok=True)
        folder = tool.root_dir / 'tampered'
        folder.mkdir()
        escape = tool.root_dir / 'escape.txt'
        escape.write_text('outside the backup', encoding='utf-8')
        (folder / 'manifest.json').write_text(json.dumps({
            'schema': 1, 'name': 'tampered', 'files': [
                {'path': '../escape.txt', 'size': escape.stat().st_size,
                 'sha256': sha256_file(escape)}], 'databases': {},
            'total_bytes': 1}), encoding='utf-8')
        result = tool.verify('tampered')
        self.assertFalse(result['ok'])
        self.assertIn('unsafe-path',
                      [row['problem'] for row in result['problems']])

    def test_a_protected_backup_survives_pruning(self):
        tool = self.backup()
        old = tool.create('protected', now=1000, protected=True)
        tool.create('newest', now=2000)
        plan = tool.prune({'daily': 1, 'weekly': 1, 'monthly': 1},
                          apply=True, confirm=True, environment='test')
        self.assertIn(old['name'], plan['keep'])
        self.assertIn(old['name'], plan['protected'])
        self.assertTrue((tool.root_dir / old['name']).is_dir())
        self.assertIn(old['name'], [row['name'] for row in tool.list()])

    def test_restore_reports_that_an_incomplete_backup_is_incomplete(self):
        for index in range(3):
            self.write(f'sandbox/큰-{index}.md', 'y' * 10)
        tool = self.backup()
        record = tool.create('partial')
        target = self.root / 'restore-target'
        result = tool.restore(record['name'], target)
        self.assertFalse(result['complete'])
        self.assertTrue((target / 'manifest.json').is_file())


if __name__ == '__main__':
    unittest.main()
