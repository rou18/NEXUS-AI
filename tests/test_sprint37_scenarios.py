"""SPRINT 37 §12/§13 — user scenarios and repeated-workload stability.

Each scenario is independent: a temporary board, a temporary engine state root
and loopback stand-in Ollama nodes. Model calls go through the real
`nexus.local` transport, so a node that is down, slow or dropping the socket
produces the real error. These are isolated verifications against stand-in
nodes, not a measurement of the real MASTER/WORKER hardware.
"""
import copy
import json
import threading
import time
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile

from nexus import local
from nexus.board_engine import (MAX_ATTEMPTS, TERMINAL, Bridge, read_task)
from nexus.compute import DEFAULT_CONFIG, ComputeManager
from nexus.state import Store
from nexus.task_board import Board, CANCELLED, make_server

from tests.test_sprint37_fencing import BlockingRunner


FIELDS = {'title': '시나리오 업무', 'detail': '실제 실행 경로', 'team': 'dev',
          'status': '대기', 'priority': '보통'}


def free_port():
    import socket
    probe = socket.socket()
    probe.bind(('127.0.0.1', 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


class _Stub(BaseHTTPRequestHandler):
    state = {}

    def log_message(self, *args):
        pass

    def _send(self, body):
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != '/api/tags':
            self.send_error(404)
            return
        body = json.dumps({'models': [{'name': name}
                                      for name in self.state['models']]}).encode()
        self._send(body)

    def do_POST(self):
        self.rfile.read(int(self.headers.get('Content-Length') or 0))
        time.sleep(float(self.state.get('delay') or 0))
        if self.state.get('fail'):
            self.close_connection = True
            try:
                self.connection.close()
            except OSError:
                pass
            return
        self._send(json.dumps({'message': {'role': 'assistant',
                                           'content': '결과'},
                               'eval_count': 1}).encode())


class StubNode:
    def __init__(self, models, *, delay=0.0):
        self.state = {'models': list(models), 'delay': delay, 'fail': False}
        self.port = free_port()
        self.server = None
        self.thread = None

    def start(self):
        handler = type('Handler', (_Stub,), {'state': self.state})
        self.server = ThreadingHTTPServer(('127.0.0.1', self.port), handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()
        return self

    def stop(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=2)
            self.server = None


def cluster(master, worker, **overrides):
    config = copy.deepcopy(DEFAULT_CONFIG)
    config['nodes']['master']['endpoint'] = f'http://127.0.0.1:{master.port}'
    config['nodes']['worker']['endpoint'] = f'http://127.0.0.1:{worker.port}'
    # A closed loopback port takes the full probe timeout on this host, so the
    # stand-in cluster probes with a short one; the real value stays in config.
    config['timeouts'] = {'probe_seconds': .3, 'queue_seconds': 5,
                          'request_seconds': 60}
    config['probe_interval_seconds'] = 0
    config['wait_retry_seconds'] = 2
    config.update(overrides)
    return config


class LocalRunner:
    """Runs the real local transport, then records the real result."""

    def __init__(self, state_dir, *, files=('result.md',), status='COMPLETED'):
        self.state_dir = Path(state_dir)
        self.files = list(files)
        self.status = status
        self.config = {}
        self.calls = []
        self.kinds = []

    def configure(self, config):
        self.config = config

    def _save(self, ident, **fields):
        store = Store(self.state_dir)
        try:
            task = store.task(ident)
            task.update(**fields)
            store.save(task)
        finally:
            store.close()

    def start_route(self, ident, text, kind):
        self.calls.append(ident)
        self.kinds.append(kind)
        self._save(ident, status='RUNNING', next_action='로컬 모델 호출')
        store = Store(self.state_dir)
        try:
            local.request('/api/chat', {
                'model': self.config.get('local_worker_model'),
                'messages': [{'role': 'user', 'content': '업무 수행'}],
            }, store)
        finally:
            store.close()
        self.finish(ident)

    def finish(self, ident, **extra):
        fields = {'status': self.status, 'next_action': '결과 확인',
                  'result_hash': 'b' * 64,
                  'result_files': {name: 'a' * 64 for name in self.files},
                  'evidence': {'project_checks': [{'passed': True,
                                                   'path': self.files[0]}]}}
        fields.update(extra)
        self._save(ident, **fields)

    def start(self, ident):
        self.start_route(ident, '', 'project')


class Harness(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state = self.root / 'state'
        self.workspace = self.root / 'workspace'
        self.board = Board(self.root / 'board.db')
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.board.close)
        # Runs before the board closes; a live board thread would otherwise
        # keep the SQLite file open and Windows cannot delete the temp root.
        self.addCleanup(self.drain)
        self.addCleanup(lambda: local.set_compute_manager(None))

    def drain(self, timeout=8.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not [thread for thread in threading.enumerate()
                    if thread.name.startswith('nexus-board-')]:
                return
            time.sleep(.02)

    def node(self, models, *, delay=0.0):
        node = StubNode(models, delay=delay).start()
        self.addCleanup(node.stop)
        return node

    def offline(self, models):
        return StubNode(models)

    def manager(self, master, worker, **overrides):
        manager = ComputeManager(cluster(master, worker, **overrides))
        manager.refresh(force=True)
        return manager

    def register(self, team='dev', **overrides):
        fields = dict(FIELDS, team=team)
        fields.update(overrides)
        task, _, _ = self.board.register(fields, None, 'fingerprint')
        return task

    def bridge(self, runner, compute=None, **kwargs):
        config = {'mode': 'local', 'local_model': 'qwen3:8b',
                  'local_worker_model': 'qwen3:8b',
                  'local_critic_model': 'qwen3:8b'}
        return Bridge(self.board, self.state, self.workspace, config,
                      runner=runner, interval=.01, retry_seconds=0,
                      compute=compute, **kwargs)

    def engine_tasks(self, ident):
        store = Store(self.state)
        try:
            return [task for task in store.tasks()
                    if task.get('board_task') == ident]
        finally:
            store.close()


class ScenarioTests(Harness):
    def test_01_blog_draft_is_delivered_with_its_file(self):
        master = self.node(['qwen3:8b'])
        worker = self.offline(['qwen3:8b'])
        task = self.register(team='blog', title='블로그 초안')
        runner = LocalRunner(self.state, files=('draft.md',))
        used = self.bridge(runner, self.manager(master, worker)).dispatch_once()
        self.assertEqual(used, [task['id']])
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'done')
        self.assertEqual(execution['files'], ['draft.md'])
        self.assertEqual(execution['models']['node'], 'master')
        self.assertEqual(runner.kinds, ['blog'])

    def test_02_web_app_work_is_packaged_as_files(self):
        master = self.node(['qwen3:8b'])
        worker = self.node(['qwen2.5-coder:14b'])
        task = self.register(team='dev', title='간단한 웹 앱 개발')
        runner = LocalRunner(self.state,
                             files=('app/index.html', 'app/app.mjs',
                                    'app/package.zip'))
        self.bridge(runner, self.manager(master, worker)).dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'done')
        self.assertEqual(len(execution['files']), 3)
        self.assertEqual(execution['models']['role'], 'gpu')
        self.assertEqual(execution['models']['worker'], 'qwen2.5-coder:14b')
        self.assertEqual(execution['qa']['passed'], 1)

    def test_03_youtube_script_and_subtitles_are_recorded(self):
        master = self.node(['qwen3:8b'])
        worker = self.offline(['qwen3:8b'])
        task = self.register(team='youtube', title='유튜브 대본과 자막')
        runner = LocalRunner(self.state, files=('script.md', 'subtitles.srt'))
        self.bridge(runner, self.manager(master, worker)).dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'done')
        self.assertEqual(execution['files'], ['script.md', 'subtitles.srt'])
        self.assertEqual(runner.kinds, ['youtube'])

    def test_04_an_approval_waiting_task_does_not_block_another(self):
        master = self.node(['qwen3:8b'])
        worker = self.offline(['qwen3:8b'])
        blocked = self.register(team='blog', title='승인 대기 업무',
                                priority='높음')
        other = self.register(team='blog', title='다른 업무', priority='낮음')
        runner = LocalRunner(self.state)
        real_finish = runner.finish

        def finish(ident, **extra):
            if ident == self.board.execution(blocked['id'])['nexus_id']:
                return runner._save(ident, status='PLAN_APPROVAL_REQUIRED',
                                    next_action='계획 승인 필요')
            return real_finish(ident, **extra)

        runner.finish = finish
        used = self.bridge(runner, self.manager(master, worker)).dispatch_once()
        self.assertEqual(sorted(used), sorted([blocked['id'], other['id']]))
        self.assertEqual(self.board.execution(blocked['id'])['state'], 'blocked')
        self.assertEqual(self.board.get(blocked['id'])['status'], '계획중')
        self.assertEqual(self.board.execution(other['id'])['state'], 'done')
        self.assertEqual(self.board.get(other['id'])['status'], '완료')

    def test_05_no_handoff_is_claimed_when_the_engine_recorded_none(self):
        master = self.node(['qwen3:8b'])
        worker = self.offline(['qwen3:8b'])
        task = self.register(team='blog', title='인계 없음')
        runner = LocalRunner(self.state)
        original = runner.start_route

        def start_route(ident, text, kind):
            original(ident, text, kind)
            store = Store(self.state)
            try:
                engine = store.task(ident)
                engine['workforce'] = {'steps': [
                    {'id': 'research', 'status': 'COMPLETED'},
                    {'id': 'qa', 'status': 'COMPLETED'}],
                    'assignment': [{'agent_id': 'T3-1', 'team_id': 'T3'}]}
                store.save(engine)
            finally:
                store.close()

        runner.start_route = start_route
        self.bridge(runner, self.manager(master, worker)).dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['team'], 'T3')
        self.assertEqual(execution['staff'], 'T3-1')
        # No handoff was recorded by the engine, so none is claimed and no
        # handoff event exists for this task.
        kinds = [event['kind'] for event in self.board.events(task['id'])]
        self.assertNotIn('handoff', kinds)

    def test_06_a_transport_failure_is_retried_then_reported(self):
        master = self.node(['qwen3:8b'])
        master.state['fail'] = True
        worker = self.offline(['qwen3:8b'])
        task = self.register(team='blog', title='연결 실패 후 재시도')
        runner = LocalRunner(self.state)
        bridge = self.bridge(runner, self.manager(master, worker))
        for _ in range(MAX_ATTEMPTS):
            bridge.dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['outbox']['attempts'], MAX_ATTEMPTS)
        self.assertEqual(execution['state'], 'failed')
        self.assertEqual(self.board.get(task['id'])['status'], '차단')
        self.assertIn('실행 엔진 오류', execution['error'])
        self.assertEqual(len(self.engine_tasks(task['id'])), 1)
        kinds = [event['kind'] for event in self.board.events(task['id'])]
        self.assertGreaterEqual(kinds.count('finish:failed'), 1)

    def test_07_a_missing_model_waits_instead_of_failing(self):
        master = self.offline(['qwen3:8b'])
        worker = self.offline(['qwen2.5-coder:14b'])
        task = self.register(team='dev', title='모델 없음')
        runner = LocalRunner(self.state)
        self.bridge(runner, self.manager(master, worker)).dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'queued')
        self.assertEqual(execution['outbox']['status'], 'pending')
        self.assertEqual(execution['outbox']['attempts'], 0)
        self.assertEqual(execution['outbox']['waits'], 1)
        self.assertIn('연산 자원 대기', execution['error'])
        self.assertEqual(runner.calls, [])

    def test_08_light_work_continues_with_the_worker_down(self):
        master = self.node(['qwen3:8b'])
        worker = self.offline(['qwen3:8b'])
        task = self.register(team='blog', title='경량 업무')
        self.bridge(LocalRunner(self.state),
                    self.manager(master, worker)).dispatch_once()
        self.assertEqual(self.board.execution(task['id'])['state'], 'done')
        self.assertEqual(self.board.execution(task['id'])['models']['role'], 'cpu')

    def test_09_heavy_work_is_assigned_to_the_worker_after_recovery(self):
        master = self.node(['qwen3:8b'])
        worker = self.offline(['qwen2.5-coder:14b'])
        task = self.register(team='dev', title='고성능 업무')
        manager = self.manager(master, worker, wait_retry_seconds=1)
        bridge = self.bridge(LocalRunner(self.state), manager)
        bridge.dispatch_once()
        self.assertEqual(self.board.execution(task['id'])['outbox']['waits'], 1)
        # The WORKER tunnel comes back: the same task now runs on the GPU.
        worker.start()
        self.addCleanup(worker.stop)
        manager.refresh(force=True)
        time.sleep(1.05)   # the wait retry interval is real time, not virtual
        bridge.dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'done')
        self.assertEqual(execution['models']['node'], 'worker')
        self.assertEqual(execution['models']['role'], 'gpu')

    def test_10_a_killed_bridge_is_recovered_without_a_duplicate_run(self):
        master = self.node(['qwen3:8b'])
        worker = self.offline(['qwen3:8b'])
        task = self.register(team='blog', title='브리지 종료 복구')
        manager = self.manager(master, worker)
        first = BlockingRunner(self.state)
        bridge = self.bridge(first, manager)
        thread = threading.Thread(target=bridge.dispatch_once, daemon=True)
        thread.start()
        self.assertTrue(first.started.wait(10))
        # The bridge process dies: its lease expires and the row is queued.
        lost_at = time.time() + 10_000
        self.assertEqual(self.board.expire_leases(now=lost_at), [task['id']])
        first.release.set()
        thread.join(15)
        self.assertEqual(self.board.execution(task['id'])['state'], 'queued')
        # The operator restarts the bridge: the recovery path clears the stale
        # claim and re-queues the row for the next run.
        self.board.reconcile()

        second = LocalRunner(self.state)
        later = self.bridge(second, manager)
        later.dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'done')
        self.assertEqual(execution['outbox']['attempts'], 1)
        self.assertEqual(len(self.engine_tasks(task['id'])), 1)
        self.assertEqual(self.board.execution(task['id'])['outbox']['leases_expired'], 1)

    def test_11_a_cancel_during_execution_is_not_reported_as_done(self):
        master = self.node(['qwen3:8b'])
        worker = self.offline(['qwen3:8b'])
        task = self.register(team='blog', title='실행 중 취소')
        runner = BlockingRunner(self.state)
        bridge = self.bridge(runner, self.manager(master, worker))
        thread = threading.Thread(target=bridge.dispatch_once, daemon=True)
        thread.start()
        self.assertTrue(runner.started.wait(10))
        self.board.cancel(task['id'], '사용자 취소')
        runner.release.set()
        thread.join(15)
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'cancelled')
        self.assertIn(CANCELLED, execution['error'])
        self.assertEqual(self.board.get(task['id'])['status'], '차단')

    def test_12_a_restart_restores_the_queue_and_finishes_the_work(self):
        master = self.node(['qwen3:8b'])
        worker = self.offline(['qwen3:8b'])
        task = self.register(team='blog', title='재시작 복구')
        manager = self.manager(master, worker)
        self.board.claim_leases(owner='old-bridge')
        bridge = self.bridge(LocalRunner(self.state), manager)
        bridge.board.reconcile()
        self.assertEqual(self.board.execution(task['id'])['outbox']['attempts'], 0)
        bridge.dispatch_once()
        self.assertEqual(self.board.execution(task['id'])['state'], 'done')

    def test_13_two_bridges_cannot_run_the_same_task_twice(self):
        master = self.node(['qwen3:8b'])
        worker = self.offline(['qwen3:8b'])
        task = self.register(team='blog', title='중복 실행 차단')
        manager = self.manager(master, worker)
        first_runner, second_runner = LocalRunner(self.state), LocalRunner(self.state)
        first = self.bridge(first_runner, manager)
        second = self.bridge(second_runner, manager)
        results = []
        threads = [threading.Thread(target=lambda b=b: results.append(b.dispatch_once()))
                   for b in (first, second)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(15)
        self.assertEqual(len(first_runner.calls) + len(second_runner.calls), 1)
        self.assertEqual(self.board.execution(task['id'])['outbox']['attempts'], 1)
        self.assertEqual(len(self.engine_tasks(task['id'])), 1)

    def test_14_no_publishing_without_an_approval(self):
        server = make_server(self.root / 'api.db', 0,
                             state_dir=self.root / 'state')
        self.addCleanup(server.server_close)
        self.addCleanup(server.board.close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        task, _, _ = server.board.register(dict(FIELDS), None, 'fp')
        server.board.claim_leases(owner='engine')
        server.board.finish(task['id'], 'blocked',
                            engine_status='AWAITING_APPROVAL',
                            board_status='계획중', error='게시 승인 필요',
                            lease_id=None)

        connection = HTTPConnection('127.0.0.1', server.server_port, timeout=5)
        try:
            payload = json.dumps({'status': '완료'}).encode()
            connection.request('PATCH', f"/api/tasks/{task['id']}", payload,
                               {'Content-Type': 'application/json',
                                'Content-Length': str(len(payload))})
            response = connection.getresponse()
            data = json.loads(response.read())
        finally:
            connection.close()
        self.assertEqual(response.status, 200)
        self.assertFalse(data['accept_queued'])
        self.assertEqual(server.board.execution(task['id'])['state'], 'blocked')
        self.assertEqual(server.board.execution(task['id'])['engine_status'],
                         'AWAITING_APPROVAL')

    def test_15_a_model_timeout_is_reported_and_retries_stop(self):
        master = self.node(['qwen3:8b'], delay=2.0)
        worker = self.offline(['qwen3:8b'])
        task = self.register(team='blog', title='모델 응답 제한')
        manager = self.manager(master, worker,
                               timeouts={'probe_seconds': .3, 'queue_seconds': 5,
                                         'request_seconds': 1})
        runner = LocalRunner(self.state)
        bridge = self.bridge(runner, manager)
        for _ in range(MAX_ATTEMPTS + 1):
            bridge.dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['outbox']['attempts'], MAX_ATTEMPTS)
        self.assertEqual(execution['state'], 'failed')
        self.assertIn('응답 제한', execution['error'])
        self.assertEqual(self.board.get(task['id'])['status'], '차단')


class SoakTests(Harness):
    """§13 — repeated work on one board, with failures and a cancel mixed in."""

    def test_twelve_tasks_are_each_processed_exactly_once(self):
        master = self.node(['qwen3:8b'])
        worker = self.node(['qwen2.5-coder:14b'])
        manager = self.manager(master, worker)
        runner = LocalRunner(self.state)
        tasks = []
        for index in range(12):
            team = 'dev' if index % 2 else 'blog'
            tasks.append(self.register(team=team, title=f'연속 업무 {index:02d}',
                                       priority=('높음' if index % 4 == 0 else '보통')))
        cancelled = tasks[-1]
        self.board.cancel(cancelled['id'], '연속 처리 중 취소')
        bridge = self.bridge(runner, manager)
        for _ in range(6):
            bridge.dispatch_once()

        settled, duplicates = [], []
        for task in tasks[:-1]:
            execution = self.board.execution(task['id'])
            settled.append(execution['state'])
            finishes = [event for event in self.board.events(task['id'])
                        if event['kind'].startswith('finish:')]
            duplicates.append((task['id'], len(finishes)))
            self.assertLessEqual(execution['outbox']['attempts'], MAX_ATTEMPTS)
            self.assertLessEqual(len(self.engine_tasks(task['id'])), 1)
        self.assertEqual(settled.count('done'), 11)
        self.assertTrue(all(count == 1 for _ident, count in duplicates))
        self.assertEqual(self.board.execution(cancelled['id'])['state'],
                         'cancelled')
        self.assertEqual(len(runner.calls), 11)
        # No board row was lost or duplicated by the repeated passes.
        self.assertEqual(len(self.board.tasks()), 12)

    def test_failed_tasks_do_not_grow_the_ledger_without_bound(self):
        master = self.node(['qwen3:8b'])
        worker = self.offline(['qwen3:8b'])
        task = self.register(team='blog', title='반복 실패 상한')
        master.state['fail'] = True
        bridge = self.bridge(LocalRunner(self.state), self.manager(master, worker))
        for _ in range(10):
            bridge.dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['outbox']['attempts'], MAX_ATTEMPTS)
        self.assertEqual(execution['state'], 'failed')
        # One claim, three attempts, one terminal event: a stopped task is not
        # re-entered by later passes.
        kinds = [event['kind'] for event in self.board.events(task['id'])]
        self.assertEqual(kinds.count('claimed'), MAX_ATTEMPTS)
        self.assertEqual(kinds.count('finish:failed'), 1)
        self.assertLess(len(kinds), 20)

    def test_no_board_threads_are_left_behind(self):
        master = self.node(['qwen3:8b'])
        worker = self.offline(['qwen3:8b'])
        baseline = threading.active_count()
        for index in range(3):
            self.register(team='blog', title=f'스레드 정리 {index}')
        bridge = self.bridge(LocalRunner(self.state), self.manager(master, worker))
        bridge.dispatch_once()
        deadline = time.time() + 5
        while time.time() < deadline:
            leftover = [thread for thread in threading.enumerate()
                        if thread.name.startswith('nexus-board-')]
            if not leftover:
                break
            time.sleep(.05)
        self.assertEqual(leftover, [])
        self.assertLessEqual(threading.active_count(), baseline + 2)


if __name__ == '__main__':
    unittest.main()
