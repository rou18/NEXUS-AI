"""SPRINT 39 / P0-01: F-10 QA rejection -> automatic rework pipeline.

The defect: a reviewed result was recorded as rejected and then nothing ran,
because `Coordinator.resume()` stops at REVIEW_REQUIRED (that result waits for
a human, not for a worker) and the board never re-queued the delivery.

These tests drive the real `Board` and `Bridge` against a temporary SQLite
board and a temporary state directory. Only the model runner is a test double;
every state transition, lease, event and engine task below is real.
"""
import json
import tempfile
import threading
import types
import unittest
from pathlib import Path

from nexus.board_engine import Bridge, read_task
from nexus.coordinator import Coordinator
from nexus.state import Blocked, Store
from nexus.task_board import Board, Conflict


FIELDS = {'title': '주간 보고서 작성', 'detail': '출처를 포함한다', 'team': 'blog',
          'status': '대기', 'priority': '보통'}


class FakeRunner:
    """Test double for the Coordinator; every engine write is real."""

    def __init__(self, state_dir, mode='review'):
        self.state_dir = Path(state_dir)
        self.mode = mode
        self.calls = []

    def _record(self, ident, status):
        store = Store(self.state_dir)
        try:
            task = store.task(ident)
            if status == 'REVIEW_REQUIRED':
                child = store.create('결과 파일 작성')
                data = store.task(child)
                data.update(parent_id=ident, step_id='s1', status='COMPLETED',
                            evidence={'critic': {'status': 'PASS',
                                                 'reason': '검사 통과'}})
                store.save(data)
                task.update(status=status, next_action='결과를 확인하세요',
                            children=[child], step_cursor=1,
                            result_files={'report.md': 'a' * 64},
                            result_hash='b' * 64,
                            evidence={'project_checks': [{'passed': True,
                                                          'path': 'report.md'}]})
            else:
                task.update(status=status, next_action='완료')
            store.save(task)
        finally:
            store.close()

    def start(self, ident):
        self.calls.append(ident)
        self._record(ident, 'COMPLETED' if self.mode == 'complete'
                     else 'REVIEW_REQUIRED')

    def accept(self, ident, expected_hash):
        store = Store(self.state_dir)
        try:
            task = store.task(ident)
            task.update(status='COMPLETED')
            store.save(task)
        finally:
            store.close()


class ReworkTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state = self.root / 'state'
        self.workspace = self.root / 'workspace'
        self.board = Board(self.root / 'board.db')
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.board.close)

    def register(self, **overrides):
        fields = dict(FIELDS)
        fields.update(overrides)
        task = self.board.create(fields)
        self.board.queue(task['id'])
        return task

    def bridge(self, runner):
        config = {'mode': 'local', 'local_model': 'planner-model',
                  'local_worker_model': 'worker-model',
                  'local_critic_model': 'critic-model'}
        return Bridge(self.board, self.state, self.workspace, config,
                      runner=runner, interval=.01, retry_seconds=0)

    def engine_tasks(self, ident):
        store = Store(self.state)
        try:
            return [task for task in store.tasks()
                    if task.get('board_task') == ident]
        finally:
            store.close()

    def reviewed(self):
        task = self.register()
        bridge = self.bridge(FakeRunner(self.state, 'review'))
        bridge.dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['engine_status'], 'REVIEW_REQUIRED')
        self.assertEqual(self.board.get(task['id'])['status'], '검토중')
        return task, bridge, execution['nexus_id']

    def test_a_rejection_runs_a_new_revision_and_preserves_the_old_one(self):
        task, bridge, old_id = self.reviewed()
        reason = '자막 시간이 원본 음성과 1.8초 어긋납니다'
        queued = self.board.request_rework(task['id'], reason)
        self.assertEqual(queued['outbox']['operation'], 'rework')
        self.assertEqual(queued['outbox']['status'], 'pending')
        self.assertEqual(queued['outbox']['error'], reason)
        self.assertEqual(queued['rework'], 1)
        self.assertEqual(queued['board_status'], '수정중')
        self.assertEqual(self.board.get(task['id'])['status'], '수정중')

        bridge.dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertNotEqual(execution['nexus_id'], old_id)
        self.assertEqual(execution['rework'], 1)
        self.assertEqual(execution['engine_status'], 'REVIEW_REQUIRED')
        self.assertEqual(execution['result_hash'], 'b' * 64)
        self.assertEqual(self.board.get(task['id'])['status'], '검토중')
        # The finished operation does not stay queued, or the next claim would
        # create yet another revision from the same rejection.
        self.assertEqual(execution['outbox']['operation'], 'run')

        new = read_task(self.state, execution['nexus_id'])
        self.assertEqual(new['rework_of'], str(old_id))
        self.assertEqual(new['revision'], 1)
        self.assertIn(reason, new['goal'])
        old = read_task(self.state, old_id)
        self.assertEqual(old['superseded_by'], execution['nexus_id'])
        self.assertEqual(old['result_files'], {'report.md': 'a' * 64})
        self.assertEqual(old['result_hash'], 'b' * 64)
        self.assertEqual(len(self.engine_tasks(task['id'])), 2)
        kinds = {event['kind'] for event in self.board.events(task['id'])}
        self.assertIn('rework_requested', kinds)
        self.assertIn('rework_created', kinds)

    def test_a_duplicate_rejection_click_queues_one_revision(self):
        task, bridge, old_id = self.reviewed()
        first = self.board.request_rework(task['id'], '출처가 없습니다')
        second = self.board.request_rework(task['id'], '출처가 없습니다')
        self.assertEqual(first['rework'], 1)
        self.assertEqual(second['rework'], 1)
        self.assertEqual(second['outbox']['operation'], 'rework')
        bridge.dispatch_once()
        bridge.dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['rework'], 1)
        self.assertEqual(len(self.engine_tasks(task['id'])), 2)
        self.assertEqual(read_task(self.state, execution['nexus_id'])['rework_of'],
                         str(old_id))

    def test_two_simultaneous_rejections_create_one_revision(self):
        task, bridge, _ = self.reviewed()
        other = Board(self.root / 'board.db')
        self.addCleanup(other.close)
        errors, results = [], []

        def submit(board):
            try:
                results.append(board.request_rework(task['id'], '수치 근거 누락'))
            except Conflict as exc:
                errors.append(str(exc))

        threads = [threading.Thread(target=submit, args=(self.board,)),
                   threading.Thread(target=submit, args=(other,))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(results) + len(errors), 2)
        self.assertEqual(results[0]['rework'], 1)
        bridge.dispatch_once()
        self.assertEqual(len(self.engine_tasks(task['id'])), 2)
        self.assertEqual(self.board.execution(task['id'])['rework'], 1)

    def test_a_cancelled_task_cannot_be_reworked(self):
        task, bridge, _ = self.reviewed()
        self.board.cancel(task['id'], '사용자 취소')
        with self.assertRaises(Conflict):
            self.board.request_rework(task['id'], '다시 해주세요')
        bridge.dispatch_once()
        self.assertEqual(self.board.execution(task['id'])['outbox']['status'],
                         'cancelled')
        self.assertEqual(len(self.engine_tasks(task['id'])), 1)

    def test_repeated_rejection_stops_at_the_limit_and_blocks(self):
        task, bridge, _ = self.reviewed()
        for round_number in (1, 2):
            self.board.request_rework(task['id'], f'{round_number}차 반려')
            bridge.dispatch_once()
            self.assertEqual(self.board.execution(task['id'])['rework'],
                             round_number)
            self.assertEqual(self.board.get(task['id'])['status'], '검토중')
        last = self.board.request_rework(task['id'], '3차 반려')
        self.assertEqual(last['state'], 'failed')
        self.assertEqual(last['board_status'], '차단')
        self.assertIn('재작업 상한', last['error'])
        self.assertEqual(self.board.get(task['id'])['status'], '차단')
        bridge.dispatch_once()
        self.assertEqual(len(self.engine_tasks(task['id'])), 3)
        self.assertIn('rework_limit',
                      {event['kind'] for event in self.board.events(task['id'])})

    def test_a_crash_after_creating_the_revision_does_not_duplicate_it(self):
        task, bridge, old_id = self.reviewed()
        self.board.request_rework(task['id'], '구조가 요구사항과 다릅니다')
        execution = self.board.execution(task['id'])
        token = f'{self.board.source}:{task["id"]}:1'
        # Simulate the crash window: the revision exists, but the board link
        # was never written.
        created = bridge._create(task, revision_of=old_id, revision=1,
                                 reason='구조가 요구사항과 다릅니다', token=token)
        bridge.dispatch_once()
        linked = self.board.execution(task['id'])['nexus_id']
        self.assertEqual(linked, created)
        self.assertEqual(len(self.engine_tasks(task['id'])), 2)

    def test_the_superseded_revision_can_no_longer_be_accepted(self):
        task, bridge, old_id = self.reviewed()
        self.board.request_rework(task['id'], '검수 지적 사항 수정')
        bridge.dispatch_once()
        store = Store(self.state)
        self.addCleanup(store.close)
        from nexus.broker import Broker
        broker = Broker(self.workspace, store)
        coordinator = Coordinator(store, broker,
                                  types.SimpleNamespace(config={'mode': 'local'}),
                                  auto_plan=True)
        with self.assertRaises(Blocked) as caught:
            coordinator.accept_result(old_id, 'b' * 64)
        self.assertIn('대체된 실행', str(caught.exception))
        with self.assertRaises(Blocked) as caught:
            coordinator.resume(old_id)
        self.assertIn('대체된 실행', str(caught.exception))


class ReworkApiTests(unittest.TestCase):
    """The rework operation is reachable over the existing board API only."""

    def setUp(self):
        import http.client
        from nexus.task_board import make_server
        self.http = http.client
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = self.root / 'board.db'
        self.server = make_server(self.db, 0,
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
        connection = self.http.HTTPConnection('127.0.0.1',
                                              self.server.server_port,
                                              timeout=10)
        try:
            data = None if body is None else json.dumps(
                body, ensure_ascii=False).encode('utf-8')
            headers = {} if data is None else {
                'Content-Type': 'application/json'}
            connection.request(method, path, data, headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read() or b'{}')
        finally:
            connection.close()

    def reviewed(self):
        task = self.board.create(dict(FIELDS))
        self.board.queue(task['id'])
        now = __import__('time').time()
        with self.board.db:
            self.board.db.execute(
                "UPDATE execution SET state='blocked',engine_status=?,"
                "board_status=?,result_hash=? WHERE task=?",
                ('REVIEW_REQUIRED', '검토중', 'b' * 64, task['id']))
            self.board.db.execute('UPDATE tasks SET status=? WHERE id=?',
                                  ('검토중', task['id']))
        return task

    def test_rework_is_queued_over_the_api_and_is_idempotent(self):
        task = self.reviewed()
        status, body = self.call('POST', f"/api/tasks/{task['id']}/rework",
                                 {'reason': '출처 누락'})
        self.assertEqual(status, 200)
        self.assertEqual(body['execution']['outbox']['operation'], 'rework')
        self.assertEqual(body['execution']['rework'], 1)
        self.assertEqual(body['task']['status'], '수정중')
        status, again = self.call('POST', f"/api/tasks/{task['id']}/rework",
                                  {'reason': '출처 누락'})
        self.assertEqual(status, 200)
        self.assertEqual(again['execution']['rework'], 1)
        status, _ = self.call('POST', f"/api/tasks/{task['id']}/rework",
                              {'reason': '출처 누락', 'force': True})
        self.assertEqual(status, 400)
        status, _ = self.call('POST', '/api/tasks/999/rework',
                              {'reason': '없는 업무'})
        self.assertEqual(status, 404)


if __name__ == '__main__':
    unittest.main()
