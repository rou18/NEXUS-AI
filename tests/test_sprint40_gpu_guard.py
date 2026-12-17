"""SPRINT 40: GPU concurrency and GPU-idle wait policy.

The manager is fed a fake loopback probe; no model is loaded and no external
host is contacted. These tests cover the policy added for the desktop GPU:
one inference at a time, and a wait when a GPU-tagged node is running its
model on CPU.
"""
import copy
import unittest
from unittest.mock import patch

from nexus.compute import ComputeManager
from nexus.state import Blocked

CONFIG = {
    'nodes': {
        'gpu': {'endpoint': 'http://127.0.0.1:11435', 'role': 'gpu',
                'max_concurrency': 1, 'ram_gb': 32, 'vram_gb': 16},
    },
    'assignments': {
        'content': [{'node': 'gpu', 'model': 'qwen3:8b'}],
        'code': [{'node': 'gpu', 'model': 'qwen2.5-coder:14b'}],
    },
    'timeouts': {'probe_seconds': 1, 'queue_seconds': 1, 'request_seconds': 30},
    'probe_interval_seconds': 0,
    'wait_retry_seconds': 1,
}


def probe(loaded, models=('qwen3:8b', 'qwen2.5-coder:14b')):
    def inner(_node):
        return {'models': list(models), 'details': {}, 'loaded': loaded}
    return inner


class GpuGuardTests(unittest.TestCase):
    def manager(self, loaded):
        return ComputeManager(copy.deepcopy(CONFIG), probe=probe(loaded),
                               exact_nodes=True)

    def node(self, manager):
        manager.refresh(force=True)
        return next(row for row in manager.status()['nodes']
                    if row['name'] == 'gpu')

    def test_busy_node_is_still_routable_so_the_caller_waits(self):
        manager = self.manager([{'name': 'qwen3:8b', 'size': 1,
                                 'size_vram': 1, 'context_length': 4096}])
        manager.refresh(force=True)
        lease = manager.lease('gpu', 'qwen3:8b')
        self.assertEqual(manager.endpoint_for_model('qwen3:8b'),
                         ('127.0.0.1', 11435, 'gpu'))
        lease.release()

    def test_one_inference_at_a_time(self):
        manager = self.manager([{'name': 'qwen3:8b', 'size': 5_600_000_000,
                                 'size_vram': 5_600_000_000,
                                 'context_length': 4096}])
        self.assertEqual(self.node(manager)['gpu_state'], 'gpu')
        first = manager.lease('gpu', 'qwen3:8b')
        with self.assertRaises(Blocked) as caught:
            manager.lease('gpu', 'qwen3:8b', timeout=0.1)
        self.assertIn('동시 실행', str(caught.exception))
        first.release()
        manager.lease('gpu', 'qwen3:8b').release()

    def test_cpu_loaded_model_makes_the_gpu_wait(self):
        manager = self.manager([{'name': 'qwen3:8b', 'size': 5_600_000_000,
                                 'size_vram': 0, 'context_length': 4096}])
        self.assertEqual(self.node(manager)['gpu_state'], 'cpu_only')
        self.assertFalse(self.node(manager)['gpu_in_use'])
        with self.assertRaises(Blocked) as caught:
            manager.lease('gpu', 'qwen3:8b', timeout=0.1)
        self.assertIn('GPU 미사용', str(caught.exception))
        self.assertIsNone(manager.assign('content'))

    def test_idle_gpu_allows_the_first_load(self):
        manager = self.manager([])
        node = self.node(manager)
        self.assertEqual(node['gpu_state'], 'idle')
        self.assertEqual(node['loaded_models'], [])
        manager.lease('gpu', 'qwen3:8b').release()

    def test_unknown_residency_does_not_block(self):
        manager = ComputeManager(copy.deepcopy(CONFIG),
                                 probe=lambda _n: {'models': ['qwen3:8b']})
        node = self.node(manager)
        self.assertEqual(node['gpu_state'], 'unknown')
        manager.lease('gpu', 'qwen3:8b').release()

    def test_model_slot_limit_is_separate_from_node_limit(self):
        config = copy.deepcopy(CONFIG)
        config['nodes']['gpu']['max_concurrency'] = 2
        config['nodes']['gpu']['vram_gb'] = 0
        config['model_concurrency'] = {'qwen3:8b': 1}
        manager = ComputeManager(config, probe=probe([
            {'name': 'qwen3:8b', 'size': 5_600_000_000,
             'size_vram': 5_600_000_000, 'context_length': 4096}]))
        manager.refresh(force=True)
        manager.lease('gpu', 'qwen3:8b')
        with self.assertRaises(Blocked) as caught:
            manager.lease('gpu', 'qwen3:8b', timeout=0.1)
        self.assertIn('동시 실행', str(caught.exception))
        manager.lease('gpu', 'qwen2.5-coder:14b').release()

    def test_exact_nodes_do_not_keep_default_master_and_worker(self):
        manager = ComputeManager(copy.deepcopy(CONFIG), probe=probe([]),
                                 exact_nodes=True)
        self.assertEqual(list(manager.config['nodes']), ['gpu'])
        self.assertEqual([row['name'] for row in manager.status()['nodes']],
                         ['gpu'])

    def test_probe_parses_residency_without_trusting_cloud(self):
        class Response:
            status = 200

            def read(self, _n):
                return (b'{"models":[{"name":"qwen3:8b","size":10,'
                        b'"size_vram":10,"context_length":4096},'
                        b'{"name":"qwen3.5:cloud","size":0,"size_vram":0}]}')

        class Conn:
            def __init__(self, *_a, **_k):
                pass

            def request(self, method, path):
                self.path = path

            def getresponse(self):
                if self.path == '/api/tags':
                    return type('R', (), {
                        'status': 200,
                        'read': lambda _self, _n: b'{"models":[]}'})()
                return Response()

            def close(self):
                pass

        manager = ComputeManager(copy.deepcopy(CONFIG))
        with patch('nexus.compute.http.client.HTTPConnection', Conn):
            manager.refresh(force=True)
        node = next(row for row in manager.status()['nodes']
                    if row['name'] == 'gpu')
        self.assertEqual(node['gpu_state'], 'gpu')
        self.assertEqual(node['loaded_models'], ['qwen3:8b'])
        self.assertEqual(node['loaded_vram_bytes'], 10)


if __name__ == '__main__':
    unittest.main()
