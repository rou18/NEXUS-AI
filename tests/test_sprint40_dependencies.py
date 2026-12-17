"""SPRINT 40 / PHASE 2: dependency, timing and missing-input contracts.

The board owns prerequisites; the existing claim path enforces them, so no new
scheduler exists. These tests use a real Board and Bridge with a test runner.
"""
import tempfile
import time
import unittest
from pathlib import Path

from nexus.board_engine import Bridge
from nexus.state import Store
from nexus.task_board import Board, Conflict, Invalid


class FakeRunner:
    def __init__(self, state_dir, mode='review'):
        self.state_dir = Path(state_dir)
        self.mode = mode
        self.calls = []

    def start(self, ident):
        self.calls.append(ident)
        store = Store(self.state_dir)
        try:
            task = store.task(ident)
            child = store.create('결과 작성')
            data = store.task(child)
            data.update(parent_id=ident, step_id='s1', status='COMPLETED',
                        evidence={'critic': {'status': 'PASS', 'reason': 'ok'}})
            store.save(data)
            status = 'COMPLETED' if self.mode == 'complete' else 'REVIEW_REQUIRED'
            task.update(status=status, next_action='확인', children=[child],
                        step_cursor=1,
                        result_files={'out.md': 'a' * 64},
                        result_hash='b' * 64,
                        evidence={'project_checks': [{'passed': True,
                                                     'path': 'out.md'}]})
            store.save(task)
        finally:
            store.close()

    def accept(self, ident, expected_hash):
        store = Store(self.state_dir)
        try:
            task = store.task(ident)
            task.update(status='COMPLETED')
            store.save(task)
        finally:
            store.close()


def fields(**overrides):
    value = {'title': '업무', 'detail': '', 'team': 'dev',
             'status': '대기', 'priority': '보통'}
    value.update(overrides)
    return value


class DependencyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state = self.root / 'state'
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        self.board = Board(self.root / 'board.db')
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.board.close)

    def make(self, mode='review', **overrides):
        task = self.board.create(fields(**overrides))
        self.board.queue(task['id'])
        return task

    def bridge(self, mode='review'):
        return Bridge(self.board, self.state, self.workspace,
                      {'mode': 'local', 'local_model': 'm',
                       'local_worker_model': 'm', 'local_critic_model': 'm'},
                      runner=FakeRunner(self.state, mode),
                      interval=.01, retry_seconds=0)

    def test_a_cycle_self_reference_and_missing_task_are_rejected(self):
        a = self.board.create(fields(title='A'))
        b = self.board.create(fields(title='B', depends_on=[a['id']]))
        with self.assertRaises(Invalid):
            self.board.patch(a['id'], {'depends_on': [b['id']]})
        with self.assertRaises(Invalid):
            self.board.patch(a['id'], {'depends_on': [a['id']]})
        with self.assertRaises(Invalid):
            self.board.create(fields(title='C', depends_on=[9999]))
        self.assertEqual(self.board.get(a['id'])['depends_on'], [])

    def test_sequential_a_b_c_never_runs_out_of_order(self):
        a = self.make('complete', title='A')
        b = self.make('complete', title='B', depends_on=[a['id']])
        c = self.make('complete', title='C', depends_on=[b['id']])
        bridge = self.bridge('complete')
        self.assertEqual(bridge.dispatch_once(), [a['id']])
        self.assertEqual(self.board.get(b['id'])['status'], '대기')
        self.assertEqual(bridge.dispatch_once(), [b['id']])
        self.assertEqual(bridge.dispatch_once(), [c['id']])
        for task in (a, b, c):
            self.assertEqual(self.board.get(task['id'])['status'], '완료')

    def test_independent_tasks_run_in_parallel_before_the_join(self):
        a = self.make('complete', title='A')
        b = self.make('complete', title='B')
        c = self.make('complete', title='C', depends_on=[a['id'], b['id']])
        bridge = self.bridge('complete')
        self.assertEqual(sorted(bridge.dispatch_once()), sorted([a['id'], b['id']]))
        self.assertEqual(self.board.get(c['id'])['status'], '대기')
        self.assertEqual(bridge.dispatch_once(), [c['id']])
        self.assertEqual(self.board.get(c['id'])['status'], '완료')

    def test_a_failed_prerequisite_parks_the_dependent_for_a_human(self):
        a = self.make('review', title='A')
        b = self.make('complete', title='B', depends_on=[a['id']])
        bridge = self.bridge('review')
        bridge.dispatch_once()
        store = Store(self.state)
        try:
            engine = store.task(self.board.execution(a['id'])['nexus_id'])
            engine.update(status='FAILED', next_action='실패')
            store.save(engine)
        finally:
            store.close()
        self.board.reconcile()
        bridge.dispatch_once()
        self.assertEqual(self.board.get(a['id'])['status'], '차단')
        self.assertEqual(self.board.get(b['id'])['status'], '차단')
        kinds = {row['kind'] for row in self.board.events(b['id'])}
        self.assertIn('dependency_failed', kinds)
        self.assertIn('선행 업무 실패',
                      self.board.execution(b['id'])['error'])

    def test_rework_of_a_middle_task_keeps_the_join_waiting_then_resumes(self):
        a = self.make('complete', title='A')
        b = self.make('review', title='B', depends_on=[a['id']])
        c = self.make('complete', title='C', depends_on=[b['id']])
        bridge = self.bridge('review')
        bridge.dispatch_once()
        # The real API sets 완료 first, then queues the engine acceptance.
        self.board.patch(a['id'], {'status': '완료'})
        self.board.request_accept(a['id'])
        bridge.dispatch_once()
        self.assertEqual(self.board.get(a['id'])['status'], '완료')
        bridge.dispatch_once()
        self.assertEqual(self.board.get(b['id'])['status'], '검토중')
        self.assertEqual(self.board.get(c['id'])['status'], '대기')
        self.board.request_rework(b['id'], '산출물 누락')
        bridge.dispatch_once()
        self.assertEqual(self.board.execution(b['id'])['rework'], 1)
        self.assertEqual(self.board.get(c['id'])['status'], '대기')
        self.board.patch(b['id'], {'status': '완료'})
        self.board.request_accept(b['id'])
        bridge.dispatch_once()
        self.assertEqual(self.board.get(b['id'])['status'], '완료')
        bridge.dispatch_once()
        self.assertIn(self.board.get(c['id'])['status'], ('검토중', '완료'))

    def test_estimate_elapsed_overdue_and_long_wait_are_measured(self):
        task = self.make('review', estimate_minutes=5)
        bridge = self.bridge('review')
        bridge.dispatch_once()
        view = {row['id']: row for row in self.board.snapshot()['tasks']}
        self.assertIsNotNone(view[task['id']]['elapsed_minutes'])
        self.assertFalse(view[task['id']]['overdue'])
        with self.board.lock, self.board.db:
            self.board.db.execute(
                'UPDATE execution SET requested_at=?,started_at=?,updated_at=? '
                'WHERE task=?',
                (time.time() - 3600, time.time() - 3600, time.time() - 3 * 3600,
                 task['id']))
            self.board.db.execute('UPDATE tasks SET status=? WHERE id=?',
                                  ('작업중', task['id']))
        view = {row['id']: row for row in self.board.snapshot()['tasks']}
        self.assertTrue(view[task['id']]['overdue'])
        self.assertTrue(view[task['id']]['long_waiting'])
        self.assertEqual(self.board.snapshot()['summary']['long_waiting'], 1)

    def test_a_missing_input_holds_the_task_before_any_model_run(self):
        task = self.make('complete', inputs=['source.csv'])
        bridge = self.bridge('complete')
        bridge.dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'blocked')
        self.assertEqual(self.board.get(task['id'])['status'], '차단')
        self.assertIn('입력 자료 누락', execution['error'])
        self.assertIsNone(execution['nexus_id'])
        (self.workspace / 'source.csv').write_text('a,b\n1,2\n', encoding='utf-8')
        self.board.retry_blocked(task['id'])
        bridge.dispatch_once()
        self.assertEqual(self.board.get(task['id'])['status'], '완료')
        self.assertIsNotNone(self.board.execution(task['id'])['nexus_id'])

    def test_retry_rejects_a_task_that_is_not_blocked(self):
        task = self.make('review')
        with self.assertRaises(Conflict):
            self.board.retry_blocked(task['id'])

    def test_a_deleted_prerequisite_parks_the_dependent(self):
        a = self.make('complete', title='A')
        b = self.make('complete', title='B', depends_on=[a['id']])
        self.board.delete(a['id'])
        bridge = self.bridge('complete')
        bridge.dispatch_once()
        self.assertEqual(self.board.get(b['id'])['status'], '차단')
        self.assertIn('선행 업무 실패', self.board.execution(b['id'])['error'])

    def test_project_aggregation_reports_child_tasks(self):
        a = self.make('complete', title='A', project='PROJECT-A')
        b = self.make('review', title='B', project='PROJECT-A',
                      depends_on=[a['id']])
        snapshot = self.board.snapshot()
        project = next(row for row in snapshot['projects']
                       if row['project'] == 'PROJECT-A')
        self.assertEqual(project['total'], 2)
        self.assertEqual(sorted(project['tasks']), sorted([a['id'], b['id']]))


class RetryApiTests(unittest.TestCase):
    def setUp(self):
        import http.client
        import threading
        from nexus.task_board import make_server
        self.http = http.client
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.server = make_server(self.root / 'board.db', 0,
                                  state_dir=self.root / 'state')
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.board = self.server.board
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self._stop)

    def _stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.board.close()

    def call(self, method, path, body=None):
        import json
        connection = self.http.HTTPConnection('127.0.0.1',
                                              self.server.server_port,
                                              timeout=10)
        try:
            data = None if body is None else json.dumps(
                body, ensure_ascii=False).encode('utf-8')
            headers = {} if data is None else {'Content-Type': 'application/json'}
            connection.request(method, path, data, headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read() or b'{}')
        finally:
            connection.close()

    def test_retry_route_resumes_a_held_task_and_rejects_others(self):
        task = self.board.create(fields(inputs=['missing.txt']))
        self.board.queue(task['id'])
        self.board.hold(task['id'], '입력 자료 누락: missing.txt')
        status, body = self.call('POST', f"/api/tasks/{task['id']}/retry")
        self.assertEqual(status, 200)
        self.assertEqual(body['task']['status'], '대기')
        status, _ = self.call('POST', f"/api/tasks/{task['id']}/retry")
        self.assertEqual(status, 409)
        status, _ = self.call('POST', '/api/tasks/9999/retry')
        self.assertEqual(status, 404)


if __name__ == '__main__':
    unittest.main()
