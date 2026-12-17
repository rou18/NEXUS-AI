"""SPRINT 47: a real user can approve a plan and download the result.

These tests cover the two routes the board was missing. They do not replace a
real model run; they prove the backend contract the board uses to start a
reviewed project and to hand the pinned result files to the user.
"""
import hashlib
import http.client
import json
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path

from nexus.board_engine import Bridge
from nexus.task_board import Board, make_server


class BoardRoutes(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        self.db = self.root / 'board.db'
        self.server = make_server(self.db, 0, state_dir=self.root / 'state',
                                  workspace=self.workspace)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.server.shutdown()
        self.server.server_close()
        self.server.board.close()
        self.temp.cleanup()

    def call(self, method, path, body=None):
        connection = http.client.HTTPConnection('127.0.0.1',
                                                self.server.server_port,
                                                timeout=10)
        data = None if body is None else json.dumps(
            body, ensure_ascii=False).encode('utf-8')
        headers = {} if data is None else {'Content-Type': 'application/json'}
        connection.request(method, path, data, headers)
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        try:
            value = json.loads(raw.decode('utf-8'))
        except ValueError:
            value = raw
        return response.status, value

    def planned(self, plan_hash='a' * 64):
        task, _, _ = self.server.board.register(
            {'title': '계획 승인 시험', 'detail': '', 'team': 'dev',
             'status': '대기', 'priority': '보통', 'depends_on': [],
             'inputs': [], 'estimate_minutes': None, 'project': None})
        plan = {'hash': plan_hash, 'accepted': False,
                'summary': '지출 관리 앱 구현',
                'requirements': [{'id': 'D1', 'text': '등록'}],
                'steps': [{'id': 'implement', 'title': '구현',
                           'paths': ['app.py']}]}
        with self.server.board.lock, self.server.board.db:
            self.server.board.db.execute(
                'UPDATE execution SET state=?,engine_status=?,plan=?,nexus_id=? '
                'WHERE task=?',
                ('blocked', 'PLAN_REVIEW', json.dumps(plan), 'a' * 32,
                 task['id']))
            self.server.board.db.execute(
                "UPDATE execution_outbox SET status='blocked' WHERE task=?",
                (task['id'],))
        return task['id']

    def test_plan_approval_requires_the_exact_hash(self):
        ident = self.planned()
        status, value = self.call('POST', f'/api/tasks/{ident}/approve-plan',
                                  {'hash': 'b' * 64})
        self.assertEqual(status, 409, value)
        self.assertIn('해시', value['error'])

        status, value = self.call('POST', f'/api/tasks/{ident}/approve-plan',
                                  {'hash': 'a' * 64})
        self.assertEqual(status, 200, value)
        outbox = value['execution']['outbox']
        self.assertEqual(outbox['operation'], 'plan')
        self.assertEqual(outbox['plan_hash'], 'a' * 64)
        self.assertEqual(value['task']['status'], '계획중')

        # A second click must not reset the retry budget or queue twice.
        status, value = self.call('POST', f'/api/tasks/{ident}/approve-plan',
                                  {'hash': 'a' * 64})
        self.assertEqual(status, 200, value)
        self.assertEqual(value['execution']['outbox']['attempts'], 0)

    def test_plan_approval_rejects_a_task_that_is_not_waiting(self):
        ident = self.planned()
        with self.server.board.lock, self.server.board.db:
            self.server.board.db.execute(
                "UPDATE execution SET engine_status='RUNNING' WHERE task=?",
                (ident,))
        status, value = self.call('POST', f'/api/tasks/{ident}/approve-plan',
                                  {'hash': 'a' * 64})
        self.assertEqual(status, 409, value)

    def test_retry_of_a_reviewed_result_only_repeats_acceptance(self):
        ident = self.planned()
        with self.server.board.lock, self.server.board.db:
            self.server.board.db.execute(
                "UPDATE execution SET state='failed',engine_status='REVIEW_REQUIRED',"
                "result_hash=? WHERE task=?", ('e' * 64, ident))
            self.server.board.db.execute(
                "UPDATE execution_outbox SET status='failed' WHERE task=?",
                (ident,))
        result = self.server.board.retry_blocked(ident)
        self.assertEqual(result['outbox']['operation'], 'accept')
        self.assertEqual(result['board_status'], '검토중')

    def test_retry_of_a_failed_run_queues_a_new_run(self):
        ident = self.planned()
        with self.server.board.lock, self.server.board.db:
            self.server.board.db.execute(
                "UPDATE execution SET state='failed',engine_status='FAILED',"
                "result_hash=NULL WHERE task=?", (ident,))
            self.server.board.db.execute(
                "UPDATE execution_outbox SET status='failed' WHERE task=?",
                (ident,))
        result = self.server.board.retry_blocked(ident)
        self.assertEqual(result['outbox']['operation'], 'run')
        self.assertEqual(result['board_status'], '대기')

    def test_retry_recovers_a_pending_row_marked_done(self):
        ident = self.planned()
        with self.server.board.lock, self.server.board.db:
            self.server.board.db.execute(
                "UPDATE execution SET state='queued',engine_status='REVIEW_REQUIRED',"
                "result_hash=? WHERE task=?", ('e' * 64, ident))
            self.server.board.db.execute(
                "UPDATE execution_outbox SET status='pending',operation='run' "
                'WHERE task=?', (ident,))
            self.server.board.db.execute(
                'UPDATE tasks SET status=? WHERE id=?', ('완료', ident))
        result = self.server.board.retry_blocked(ident)
        self.assertEqual(result['outbox']['operation'], 'accept')
        self.assertEqual(result['board_status'], '검토중')

    def test_result_files_list_and_download(self):
        ident = self.planned()
        target = self.workspace / 'reports' / 'result.md'
        target.parent.mkdir(parents=True)
        target.write_text('# 결과\n검수 통과\n', encoding='utf-8')
        sha = hashlib.sha256(target.read_bytes()).hexdigest()
        with self.server.board.lock, self.server.board.db:
            self.server.board.db.execute(
                'UPDATE execution SET files=?,hashes=? WHERE task=?',
                (json.dumps(['reports/result.md']),
                 json.dumps({'reports/result.md': sha}), ident))

        status, value = self.call('GET', f'/api/tasks/{ident}/files')
        self.assertEqual(status, 200, value)
        self.assertEqual(value['files'][0]['path'], 'reports/result.md')
        self.assertTrue(value['files'][0]['available'])
        self.assertEqual(value['files'][0]['bytes'], len(target.read_bytes()))

        status, body = self.call('GET', f'/api/tasks/{ident}/files/reports/result.md')
        self.assertEqual(status, 200)
        self.assertEqual(body, target.read_bytes())

        status, value = self.call('GET', f'/api/tasks/{ident}/files/README.md')
        self.assertEqual(status, 404, value)
        status, value = self.call('GET', f'/api/tasks/{ident}/files/../board.db')
        self.assertEqual(status, 400, value)


class WorkforceAcceptance(unittest.TestCase):
    """A finished T4 review must be acceptable by its user."""

    def coordinator(self):
        from nexus.coordinator import Coordinator
        return Coordinator.__new__(Coordinator)

    def test_review_record_is_acceptance_evidence(self):
        task = {'workforce': {'steps': [{'id': 'qa', 'status': 'COMPLETED'}]},
                'independent_review': {
                    'kind': 'independent_review',
                    'report': {'path': 'qa/abc/independent-review.json',
                               'passed': True}}}
        test_evidence, qa_evidence = self.coordinator()._workforce_evidence(
            task, ['qa/abc/independent-review.json'])
        self.assertIn('independent-review.json', qa_evidence)
        self.assertIn('T5', test_evidence)

    def test_crlf_result_is_not_reported_as_changed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / 'report.md'
            target.write_bytes(b'# result\r\nline two\r\n')
            sha = hashlib.sha256(target.read_bytes()).hexdigest()

            class Broker:
                def path(self, name):
                    return root / name

            task = {'workforce': {'steps': [{'id': 'qa', 'status': 'COMPLETED'}]},
                    'result_files': {'report.md': sha}}
            from nexus.coordinator import Coordinator
            Coordinator.__new__(Coordinator)._workforce_checks(task, Broker())

    def test_missing_review_still_blocks_acceptance(self):
        from nexus.state import Blocked
        task = {'workforce': {'steps': [{'id': 'qa', 'status': 'COMPLETED'}]}}
        with self.assertRaises(Blocked):
            self.coordinator()._workforce_evidence(task, ['x'])


class PlanDelivery(unittest.TestCase):
    """The bridge must call the engine approval before it resumes the run."""

    def test_bridge_accepts_the_plan_then_continues(self):
        class Runner:
            def __init__(self):
                self.accepted = []
                self.started = []

            def accept_plan(self, ident, expected):
                self.accepted.append((ident, expected))

            def start_route(self, ident, text, kind):
                self.started.append(ident)

            def accept(self, ident, expected):
                raise AssertionError('result acceptance was not requested')

        temp = tempfile.mkdtemp(prefix='sprint47-plan-')
        board = Board(Path(temp) / 'board.db')
        self.addCleanup(shutil.rmtree, temp, True)
        try:
            task, _, _ = board.register(
                {'title': '지출 관리 앱', 'detail': '업무 종류: 로컬 앱',
                 'team': 'dev', 'status': '대기', 'priority': '보통',
                 'depends_on': [], 'inputs': [], 'estimate_minutes': None,
                 'project': None})
            plan_hash = 'c' * 64
            with board.lock, board.db:
                board.db.execute(
                    'UPDATE execution SET state=?,engine_status=?,nexus_id=? '
                    'WHERE task=?',
                    ('blocked', 'PLAN_REVIEW', 'd' * 32, task['id']))
                board.db.execute(
                    "UPDATE execution_outbox SET status='pending',"
                    "operation='plan',plan_hash=? WHERE task=?",
                    (plan_hash, task['id']))
            runner = Runner()
            bridge = Bridge(board, Path(temp) / 'state',
                            Path(temp) / 'workspace',
                            {'mode': 'local'}, runner=runner,
                            interval=0.01, heartbeat_seconds=300,
                            lease_seconds=900)
            deadline = time.time() + 5
            while time.time() < deadline and not runner.accepted:
                bridge.dispatch_once()
                time.sleep(0.02)
            self.assertEqual(runner.accepted, [('d' * 32, plan_hash)])
            self.assertEqual(bridge.board.execution(task['id'])['outbox']['operation'], 'run')
        finally:
            board.close()


if __name__ == '__main__':
    unittest.main()
