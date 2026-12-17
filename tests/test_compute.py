"""SPRINT 36: local-only distributed compute policy tests.

Every test uses ephemeral loopback Ollama stand-ins. No cloud endpoint, no
external network and no task content is sent anywhere.
"""
import copy
import json
import socket
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from nexus import local
from nexus.compute import (DEFAULT_CONFIG, ComputeManager, canonical_status,
                           is_cloud_model)
from nexus.state import Blocked, InfrastructureError, Store


class _Tags(BaseHTTPRequestHandler):
    models = []

    def do_GET(self):
        if self.path != '/api/tags':
            self.send_error(404)
            return
        body = json.dumps({'models': [
            {'name': name, 'details': {'family': 'test'}}
            for name in self.models]}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get('Content-Length') or 0)
        self.rfile.read(length)
        body = json.dumps({'message': {'role': 'assistant', 'content': 'ok'},
                           'eval_count': 1, 'prompt_eval_count': 1}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@contextmanager
def tags_server(models):
    handler = type('Handler', (_Tags,), {'models': list(models)})
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def closed_port():
    probe = socket.socket()
    probe.bind(('127.0.0.1', 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def manager_config(master_port, worker_port, **overrides):
    config = copy.deepcopy(DEFAULT_CONFIG)
    config['nodes']['master']['endpoint'] = f'http://127.0.0.1:{master_port}'
    config['nodes']['worker']['endpoint'] = f'http://127.0.0.1:{worker_port}'
    config['timeouts']['probe_seconds'] = 2.0
    config.update(overrides)
    return config


class ComputePolicyTest(unittest.TestCase):
    def test_non_loopback_node_is_rejected(self):
        config = copy.deepcopy(DEFAULT_CONFIG)
        config['nodes']['worker']['endpoint'] = 'http://192.0.2.7:11436'
        with self.assertRaises(Blocked):
            ComputeManager(config)

    def test_cloud_models_never_enter_the_inventory_or_assignments(self):
        self.assertTrue(is_cloud_model('qwen3.5:cloud'))
        self.assertFalse(is_cloud_model('qwen3:8b'))
        config = copy.deepcopy(DEFAULT_CONFIG)
        config['assignments']['code'] = [
            {'node': 'worker', 'model': 'qwen3.5:cloud'}]
        with self.assertRaises(Blocked):
            ComputeManager(config)

    def test_nested_override_replaces_the_default_lists(self):
        config = manager_config(closed_port(), closed_port(), assignments={
            'classify': [{'node': 'master', 'model': 'qwen3:4b'}]})
        manager = ComputeManager(config)
        self.assertEqual(manager.config['assignments']['classify'],
                         [{'node': 'master', 'model': 'qwen3:4b'}])
        self.assertIn('worker', manager.config['nodes'])

    def test_assignment_prefers_master_for_classification_and_worker_for_code(self):
        with tags_server(['qwen3:4b', 'qwen3:8b']) as master, \
                tags_server(['qwen3:8b', 'qwen2.5-coder:14b']) as worker:
            manager = ComputeManager(manager_config(master, worker))
            classify = manager.assign('classify')
            code = manager.assign('project')
        self.assertEqual((classify['node'], classify['model']),
                         ('master', 'qwen3:4b'))
        self.assertEqual((code['node'], code['model']),
                         ('worker', 'qwen2.5-coder:14b'))

    def test_worker_outage_keeps_master_work_and_waits_on_code(self):
        master = None
        with tags_server(['qwen3:4b', 'qwen3:8b']) as master:
            manager = ComputeManager(manager_config(master, closed_port()))
            self.assertIsNotNone(manager.assign('classify'))
            self.assertIsNone(manager.assign('project'))
            detail = manager.explain('project')
        self.assertFalse(any(row['ok'] for row in detail['checked']))
        self.assertIn('대기', detail['reason'])
        self.assertTrue(all(row['node'] == 'worker'
                            for row in detail['checked']))

    def test_cloud_tag_is_hidden_from_a_reachable_node(self):
        with tags_server(['qwen3:8b', 'qwen3.5:cloud']) as master:
            manager = ComputeManager(manager_config(master, closed_port()))
            manager.refresh(force=True)
            node = next(row for row in manager.status()['nodes']
                        if row['name'] == 'master')
        self.assertIn('qwen3:8b', node['models'], node)
        self.assertNotIn('qwen3.5:cloud', node['models'])

    def test_endpoint_preference_keeps_coder_on_gpu_and_light_work_on_master(self):
        with tags_server(['qwen3:8b']) as master, \
                tags_server(['qwen3:8b', 'qwen2.5-coder:14b']) as worker:
            manager = ComputeManager(manager_config(master, worker))
            light = manager.endpoint_for_model('qwen3:8b')
            coder = manager.endpoint_for_model('qwen2.5-coder:14b')
        self.assertEqual(light, ('127.0.0.1', master, 'master'))
        self.assertEqual(coder, ('127.0.0.1', worker, 'worker'))

    def test_lease_enforces_concurrency_and_releases(self):
        with tags_server(['qwen2.5-coder:14b']) as worker:
            manager = ComputeManager(manager_config(closed_port(), worker))
            manager.refresh(force=True)
            first = manager.lease('worker', 'qwen2.5-coder:14b')
            with self.assertRaises(Blocked):
                manager.lease('worker', 'qwen2.5-coder:14b', timeout=0.1)
            first.release()
            second = manager.lease('worker', 'qwen2.5-coder:14b')
            second.release()

    def test_failure_cooldown_and_recovery_are_measured(self):
        with tags_server(['qwen3:8b']) as worker:
            manager = ComputeManager(manager_config(
                closed_port(), worker, failure_threshold=2, cooldown_seconds=60))
            manager.refresh(force=True)
            manager.note_failure('worker', 'OSError')
            manager.note_failure('worker', 'OSError')
            status = manager.status()
            node = next(row for row in status['nodes'] if row['name'] == 'worker')
            self.assertFalse(node['online'])
            self.assertTrue(node['cooldown_active'])
            manager.note_success('worker', 1.0)
            status = manager.status()
            node = next(row for row in status['nodes'] if row['name'] == 'worker')
            self.assertTrue(node['online'])
            self.assertFalse(node['cooldown_active'])

    def test_installed_but_unassigned_local_model_stays_outside_policy(self):
        config = manager_config(closed_port(), closed_port(), assignments={
            'code': [{'node': 'worker', 'model': 'qwen2.5-coder:14b'}]})
        manager = ComputeManager(config)
        self.assertIn('qwen2.5-coder:14b', manager.allowed_models())
        self.assertNotIn('llama3:latest', manager.allowed_models())

    def test_status_contains_no_task_content(self):
        manager = ComputeManager()
        blob = canonical_status(manager.status())
        self.assertIn('cloud_blocked', blob)
        self.assertNotIn('secret task text', blob)


class LocalRoutingTest(unittest.TestCase):
    def tearDown(self):
        local.set_compute_manager(None)

    def test_route_to_is_thread_local_and_allow_listed(self):
        before = local.allowed_models()
        with local.route_to({'gemma4:12b': ('worker', '127.0.0.1', 11436)}):
            self.assertIn('gemma4:12b', local.allowed_models())
            manager, node, host, port = local._target({'model': 'gemma4:12b'})
            self.assertIsNone(manager)
            self.assertEqual((node, host, port), ('worker', '127.0.0.1', 11436))
        self.assertNotIn('gemma4:12b', local.allowed_models())
        self.assertEqual(before, local.allowed_models())

    def test_route_to_rejects_external_and_cloud_targets(self):
        with self.assertRaises(Blocked):
            with local.route_to({'qwen3:8b': ('worker', '192.0.2.7', 11436)}):
                pass
        with self.assertRaises(Blocked):
            with local.route_to({'qwen3.5:cloud': ('worker', '127.0.0.1', 11436)}):
                pass

    def test_missing_node_is_an_infrastructure_error(self):
        manager = ComputeManager(manager_config(closed_port(), closed_port()))
        local.set_compute_manager(manager)
        with patch.object(manager, 'endpoint_for_model', return_value=None):
            with self.assertRaises(InfrastructureError):
                local._target({'model': 'qwen2.5-coder:14b'})

    def test_request_routes_to_the_measured_node_and_releases_the_lease(self):
        with tempfile.TemporaryDirectory() as temp, \
                tags_server(['qwen3:4b']) as master:
            manager = ComputeManager(manager_config(master, closed_port()))
            local.set_compute_manager(manager)
            store = Store(temp)
            try:
                body = local.request('/api/chat', {
                    'model': 'qwen3:4b', 'messages': []}, store)
            finally:
                store.close()
            self.assertEqual(body['message']['content'], 'ok')
            node = next(row for row in manager.status()['nodes']
                        if row['name'] == 'master')
            self.assertTrue(node['online'])
            self.assertEqual(node['active'], 0)


if __name__ == '__main__':
    unittest.main()
