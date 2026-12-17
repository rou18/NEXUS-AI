"""SPRINT 36 §11 — end-to-end scenarios A–L on the real board/bridge code.

Every node is a real HTTP server bound to 127.0.0.1 on an ephemeral port, the
bridge is the production `Bridge`, and model calls go through `nexus.local`
exactly as the engine's do. There is no cloud endpoint, no external network and
no real Discord call, so these results are **isolated/mock verification** of the
distributed path; the handoff records the real MASTER/WORKER hardware run
separately.

Scenario M (full regression) is the whole `tests/` suite, not a single test.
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
from nexus.board_engine import MAX_BACKOFF_SECONDS, Bridge, read_task
from nexus.compute import DEFAULT_CONFIG, ComputeManager, is_cloud_model
from nexus.state import Blocked, InfrastructureError, Store
from nexus.task_board import LEASE_EXPIRED, Board, make_server


FIELDS = {'title': '분산 업무', 'detail': '실제 실행 경로', 'team': 'dev',
          'status': '대기', 'priority': '보통'}


def _free_port():
    import socket
    probe = socket.socket()
    probe.bind(('127.0.0.1', 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


class _Stub(BaseHTTPRequestHandler):
    """Ollama-shaped loopback stand-in; `state` is shared with its node."""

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
        body = json.dumps({'models': [
            {'name': name, 'details': {'family': 'test'}}
            for name in self.state['models']]}).encode()
        self._send(body)

    def do_POST(self):
        length = int(self.headers.get('Content-Length') or 0)
        self.rfile.read(length)
        time.sleep(float(self.state.get('delay') or 0))
        if self.state.get('fail'):
            # Drop the connection the way a powered-off GPU node does.
            self.close_connection = True
            try:
                self.connection.close()
            except OSError:
                pass
            return
        body = json.dumps({'message': {'role': 'assistant', 'content': 'ok'},
                           'eval_count': 1, 'prompt_eval_count': 1}).encode()
        self._send(body)


class StubNode:
    def __init__(self, models, *, delay=0.0):
        self.state = {'models': list(models), 'delay': delay, 'fail': False}
        self.port = _free_port()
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


def cluster_config(master, worker, **overrides):
    config = copy.deepcopy(DEFAULT_CONFIG)
    config['nodes']['master']['endpoint'] = f'http://127.0.0.1:{master.port}'
    config['nodes']['worker']['endpoint'] = f'http://127.0.0.1:{worker.port}'
    config['timeouts'] = {'probe_seconds': 2, 'queue_seconds': 5,
                          'request_seconds': 60}
    # Re-probe on the next call so the tests do not sleep through the
    # production 30s interval.
    config['probe_interval_seconds'] = 0
    config['failure_threshold'] = 2
    config['wait_retry_seconds'] = 1
    config.update(overrides)
    return config


class ModelRunner:
    """Calls the routed local model exactly as the engine does, then records it.

    It is a test double for the Coordinator's workflow, not for the transport:
    `nexus.local.request` really connects to the stand-in node, so a node that
    is down, slow or dropping the socket produces the real error.
    """

    def __init__(self, state_dir, review_kind=None):
        self.state_dir = Path(state_dir)
        self.review_kind = review_kind
        self.calls = []
        self.config = {}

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
        self._save(ident, status='RUNNING', next_action='로컬 모델 호출')
        if kind == self.review_kind:
            self._save(ident, status='REVIEW_REQUIRED',
                       next_action='결과를 확인하세요', result_hash='b' * 64)
            return
        store = Store(self.state_dir)
        try:
            local.request('/api/chat', {
                'model': self.config.get('local_worker_model'),
                'messages': [{'role': 'user', 'content': '연결 확인'}],
            }, store)
        finally:
            store.close()
        self._save(ident, status='COMPLETED', next_action='결과 확인',
                   result_hash='b' * 64,
                   result_files={'result.md': 'a' * 64},
                   evidence={'project_checks': [{'passed': True,
                                                 'path': 'result.md'}]})

    def start(self, ident):
        self.start_route(ident, '', 'project')


class ScenarioBase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state = self.root / 'state'
        self.workspace = self.root / 'workspace'
        self.board = Board(self.root / 'board.db')
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.board.close)
        self.addCleanup(lambda: local.set_compute_manager(None))

    def node(self, models, *, delay=0.0):
        node = StubNode(models, delay=delay)
        self.addCleanup(node.stop)
        return node

    def register(self, team='dev', **overrides):
        fields = dict(FIELDS, team=team)
        fields.update(overrides)
        task, _, _ = self.board.register(fields, None, 'fingerprint')
        return task

    def bridge(self, manager, runner, **kwargs):
        config = {'mode': 'local', 'local_model': 'qwen3:8b',
                  'local_worker_model': 'qwen3:8b',
                  'local_critic_model': 'qwen3:8b'}
        return Bridge(self.board, self.state, self.workspace, config,
                      runner=runner, interval=.01, retry_seconds=0,
                      compute=manager, **kwargs)

    def engine_tasks(self, ident):
        store = Store(self.state)
        try:
            return [task for task in store.tasks()
                    if task.get('board_task') == ident]
        finally:
            store.close()


class ScenarioTests(ScenarioBase):
    def test_scenario_a_master_alone_finishes_content_work(self):
        master = self.node(['qwen3:4b', 'qwen3:8b']).start()
        worker = self.node(['qwen3:8b'])          # never started: offline
        manager = ComputeManager(cluster_config(master, worker))
        manager.refresh(force=True)
        task = self.register(team='blog')
        runner = ModelRunner(self.state)
        used = self.bridge(manager, runner).dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(used, [task['id']])
        self.assertEqual(execution['state'], 'done')
        self.assertEqual(execution['models']['node'], 'master')
        self.assertEqual(execution['models']['role'], 'cpu')
        self.assertEqual(execution['models']['worker'], 'qwen3:8b')
        self.assertEqual(self.board.get(task['id'])['status'], '완료')
        self.assertEqual(len(runner.calls), 1)

    def test_scenario_b_master_and_worker_take_their_own_work(self):
        master = self.node(['qwen3:8b']).start()
        worker = self.node(['qwen2.5-coder:14b']).start()
        manager = ComputeManager(cluster_config(master, worker))
        manager.refresh(force=True)
        content = self.register(team='blog', title='콘텐츠 업무',
                                priority='보통')
        code = self.register(team='dev', title='개발 업무', priority='보통')
        runner = ModelRunner(self.state)
        used = self.bridge(manager, runner).dispatch_once()
        self.assertEqual(sorted(used), sorted([content['id'], code['id']]))
        self.assertEqual(self.board.execution(content['id'])['models']['node'],
                         'master')
        self.assertEqual(self.board.execution(code['id'])['models']['node'],
                         'worker')
        self.assertEqual(self.board.execution(code['id'])['models']['role'],
                         'gpu')
        self.assertEqual(self.board.execution(code['id'])['models']['worker'],
                         'qwen2.5-coder:14b')
        self.assertEqual(self.board.execution(code['id'])['state'], 'done')

    def test_scenario_c_offline_worker_waits_without_spending_attempts(self):
        master = self.node(['qwen3:8b']).start()
        worker = self.node(['qwen2.5-coder:14b'])     # offline
        manager = ComputeManager(cluster_config(master, worker))
        manager.refresh(force=True)
        task = self.register(team='dev')
        bridge = self.bridge(manager, ModelRunner(self.state))
        bridge.dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['outbox']['status'], 'pending')
        self.assertEqual(execution['outbox']['attempts'], 0)
        self.assertEqual(execution['outbox']['waits'], 1)
        self.assertEqual(execution['outbox']['lease_id'], None)
        self.assertEqual(self.board.get(task['id'])['status'], '대기')
        self.assertIn('연산 자원 대기', execution['error'])

    def test_scenario_d_worker_dies_mid_call_and_the_run_is_kept(self):
        master = self.node(['qwen3:8b']).start()
        worker = self.node(['qwen2.5-coder:14b'], delay=0.5).start()
        manager = ComputeManager(cluster_config(master, worker))
        manager.refresh(force=True)
        task = self.register(team='dev')
        bridge = self.bridge(manager, ModelRunner(self.state))

        def run():
            bridge.deliver(task['id'])

        thread = threading.Thread(target=run)
        thread.start()
        time.sleep(0.15)
        worker.state['fail'] = True
        thread.join(timeout=15)
        self.assertFalse(thread.is_alive())

        execution = self.board.execution(task['id'])
        self.assertNotEqual(execution['state'], 'done')
        self.assertNotEqual(self.board.get(task['id'])['status'], '완료')
        self.assertEqual(execution['outbox']['status'], 'pending')
        self.assertIn('로컬 AI 통신 오류', execution['error'])
        # The failed run released its lease, so it can be reclaimed.
        self.assertIsNone(execution['outbox']['lease_id'])
        self.assertEqual(execution['outbox']['lease_until'], 0)

    def test_scenario_e_reconnected_worker_finishes_the_same_task_once(self):
        master = self.node(['qwen3:8b']).start()
        worker = self.node(['qwen2.5-coder:14b'])     # offline for now
        manager = ComputeManager(cluster_config(master, worker))
        task = self.register(team='dev')
        runner = ModelRunner(self.state)
        bridge = self.bridge(manager, runner)
        bridge.dispatch_once()
        self.assertEqual(self.board.execution(task['id'])['outbox']['waits'], 1)

        worker.start()
        time.sleep(1.05)          # past wait_retry_seconds
        bridge.dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'done')
        self.assertEqual(execution['models']['node'], 'worker')
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(len(self.engine_tasks(task['id'])), 1)

    def test_scenario_f_a_dead_owner_lease_is_reclaimed_after_restart(self):
        master = self.node(['qwen3:8b']).start()
        worker = self.node(['qwen2.5-coder:14b']).start()
        manager = ComputeManager(cluster_config(master, worker))
        manager.refresh(force=True)
        task = self.register(team='dev')
        # A bridge claimed the row and died: its lease stopped being renewed
        # and is now a minute in the past, while the process is long gone.
        self.assertEqual(self.board.claim(lease_seconds=10), [task['id']])
        self.assertEqual(self.board.execution(task['id'])['outbox']['status'],
                         'claimed')
        with self.board.lock, self.board.db:
            self.board.db.execute(
                'UPDATE execution_outbox SET lease_until=? WHERE task=?',
                (time.time() - 60, task['id']))
        runner = ModelRunner(self.state)
        self.assertEqual(self.bridge(manager, runner).dispatch_once(),
                         [task['id']])
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'done')
        self.assertEqual(execution['outbox']['leases_expired'], 1)
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(len(self.engine_tasks(task['id'])), 1)

    def test_scenario_g_a_review_wait_never_blocks_independent_work(self):
        master = self.node(['qwen3:8b']).start()
        worker = self.node(['qwen2.5-coder:14b']).start()
        manager = ComputeManager(cluster_config(master, worker))
        manager.refresh(force=True)
        waiting = self.register(team='dev', title='승인 대기 업무')
        independent = self.register(team='blog', title='독립 업무')
        runner = ModelRunner(self.state, review_kind='project')
        bridge = self.bridge(manager, runner)
        bridge.dispatch_once()
        self.assertEqual(self.board.get(waiting['id'])['status'], '검토중')
        self.assertEqual(self.board.execution(waiting['id'])['state'],
                         'blocked')
        self.assertEqual(self.board.get(independent['id'])['status'], '완료')
        self.assertEqual(self.board.execution(independent['id'])['state'],
                         'done')
        # The parked task is not re-run while a human still owns it.
        self.assertEqual(bridge.dispatch_once(), [])

    def test_scenario_h_one_board_task_never_runs_twice(self):
        master = self.node(['qwen3:8b']).start()
        worker = self.node(['qwen2.5-coder:14b']).start()
        manager = ComputeManager(cluster_config(master, worker))
        manager.refresh(force=True)
        fields = dict(FIELDS)
        first, replayed, _ = self.board.register(fields, 'k' * 16, 'fp')
        second, replayed_again, _ = self.board.register(fields, 'k' * 16, 'fp')
        self.assertFalse(replayed)
        self.assertTrue(replayed_again)
        self.assertEqual(first['id'], second['id'])
        runner = ModelRunner(self.state)
        bridge = self.bridge(manager, runner)
        bridge.dispatch_once()
        bridge.dispatch_once()
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(len(self.engine_tasks(first['id'])), 1)

    def test_scenario_i_a_slow_model_hits_the_request_timeout(self):
        master = self.node(['qwen3:8b'], delay=2.0).start()
        worker = self.node([])
        config = cluster_config(master, worker)
        config['timeouts']['request_seconds'] = 1
        manager = ComputeManager(config)
        local.set_compute_manager(manager)
        manager.refresh(force=True)
        store = Store(self.state)
        try:
            with self.assertRaises(InfrastructureError) as caught:
                with local.route_to({'qwen3:8b': ('master', '127.0.0.1',
                                                  master.port)}):
                    local.request('/api/chat', {'model': 'qwen3:8b',
                                                'messages': []}, store)
        finally:
            store.close()
        self.assertIn('응답 제한', str(caught.exception))
        node = next(row for row in manager.status()['nodes']
                    if row['name'] == 'master')
        self.assertEqual(node['active'], 0)
        self.assertEqual(node['model_active'].get('qwen3:8b', 0), 0)

    def test_scenario_j_a_node_without_the_model_is_not_used(self):
        master = self.node(['qwen3:4b']).start()
        worker = self.node(['qwen3:4b']).start()   # no coder, no gemma
        manager = ComputeManager(cluster_config(master, worker))
        manager.refresh(force=True)
        self.assertIsNone(manager.assign('project'))
        reasons = {row['reason'] for row in manager.explain('project')['checked']}
        self.assertEqual(reasons, {'모델 없음'})
        task = self.register(team='dev')
        bridge = self.bridge(manager, ModelRunner(self.state))
        bridge.dispatch_once()
        self.assertEqual(self.board.execution(task['id'])['outbox']['attempts'],
                         0)

    def test_scenario_k_cloud_models_are_refused_everywhere(self):
        config = copy.deepcopy(DEFAULT_CONFIG)
        config['assignments']['code'] = [{'node': 'worker',
                                          'model': 'qwen3.5:cloud'}]
        with self.assertRaises(Blocked):
            ComputeManager(config)
        manager = ComputeManager()
        self.assertTrue(manager.status()['cloud_blocked'])
        self.assertTrue(is_cloud_model('qwen3.5:cloud'))
        self.assertNotIn('qwen3.5:cloud', manager.allowed_models())
        store = Store(self.state)
        try:
            with self.assertRaises(Blocked):
                local.call(store, {'local_model': 'qwen3.5:cloud'},
                           'planner', '안녕', 'task-1')
        finally:
            store.close()

    def test_scenario_l_board_and_compute_apis_publish_the_same_state(self):
        master = self.node(['qwen3:8b']).start()
        worker = self.node(['qwen2.5-coder:14b']).start()
        manager = ComputeManager(cluster_config(master, worker))
        manager.refresh(force=True)
        task = self.register(team='dev')
        bridge = self.bridge(manager, ModelRunner(self.state))
        bridge.dispatch_once()

        server = make_server(db_path=self.board.path, port=0,
                             state_dir=self.state)
        server.bridge = bridge
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def get(path):
                conn = HTTPConnection('127.0.0.1', server.server_port,
                                      timeout=5)
                try:
                    conn.request('GET', path)
                    return json.loads(conn.getresponse().read())
                finally:
                    conn.close()

            snapshot = get('/api/tasks')
            compute = get('/api/compute')
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
            server.board.close()

        row = next(item for item in snapshot['tasks'] if item['id'] == task['id'])
        self.assertEqual(row['status'], '완료')
        self.assertEqual(row['execution']['models']['node'], 'worker')
        self.assertEqual(row['execution']['models']['role'], 'gpu')
        self.assertEqual(snapshot['summary']['done'], 1)
        node = next(item for item in compute['nodes'] if item['name'] == 'worker')
        self.assertTrue(node['online'])
        self.assertIn('qwen2.5-coder:14b', node['models'])
        self.assertEqual(node['model_active'].get('qwen2.5-coder:14b', 0), 0)
        self.assertTrue(compute['cloud_blocked'])


class LeaseTests(ScenarioBase):
    def test_a_live_lease_is_renewed_and_an_expired_one_returns_to_the_queue(self):
        task = self.register()
        base = time.time()
        self.assertEqual(self.board.claim(now=base, owner='t',
                                          lease_seconds=30), [task['id']])
        # A live owner renews at +20s, so the lease now ends at +50s.
        self.assertTrue(self.board.renew(task['id'], now=base + 20,
                                         lease_seconds=30))
        self.assertEqual(self.board.expire_leases(now=base + 45), [])
        self.assertEqual(self.board.expire_leases(now=base + 51), [task['id']])
        outbox = self.board.execution(task['id'])['outbox']
        self.assertEqual(outbox['status'], 'pending')
        self.assertEqual(outbox['error'], LEASE_EXPIRED)
        self.assertEqual(outbox['owner'], None)
        self.assertEqual(outbox['lease_until'], 0)
        self.assertEqual(outbox['leases_expired'], 1)

    def test_retry_backoff_doubles_and_stops_at_the_cap(self):
        task = self.register()
        runner = ModelRunner(self.state)
        bridge = Bridge(self.board, self.state, self.workspace,
                        {'mode': 'local'}, runner=runner, interval=.01,
                        retry_seconds=5)
        self.board.claim(now=time.time())
        bridge._retry(task['id'], None, '실패 1')
        outbox = self.board.execution(task['id'])['outbox']
        self.assertAlmostEqual(outbox['next_try'] - time.time(), 5, delta=1.5)
        self.board.claim(now=time.time() + 10)
        bridge._retry(task['id'], None, '실패 2')
        outbox = self.board.execution(task['id'])['outbox']
        self.assertAlmostEqual(outbox['next_try'] - time.time(), 10, delta=2)
        self.board.claim(now=time.time() + 30)
        bridge._retry(task['id'], None, '실패 3')
        outbox = self.board.execution(task['id'])['outbox']
        self.assertEqual(outbox['status'], 'failed')
        self.assertLessEqual(MAX_BACKOFF_SECONDS, 300)


if __name__ == '__main__':
    unittest.main()
