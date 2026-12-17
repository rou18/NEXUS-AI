"""SPRINT 41 / PHASE 5: resident-model reporting tests."""
import copy
import socket
import unittest

from nexus.compute import DEFAULT_CONFIG, ComputeManager


def closed_port():
    probe = socket.socket()
    probe.bind(('127.0.0.1', 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def manager():
    config = copy.deepcopy(DEFAULT_CONFIG)
    port = closed_port()
    for node in config['nodes'].values():
        node['endpoint'] = f'http://127.0.0.1:{port}'
    return ComputeManager(config)


class ResidentModelTest(unittest.TestCase):
    def test_no_loaded_model_is_single_resident(self):
        instance = manager()
        instance.resident_models = instance.resident_models
        with instance._lock:
            for node in instance._nodes.values():
                node['loaded'] = []
        result = instance.resident_models()
        self.assertEqual(result['count'], 0)
        self.assertTrue(result['single_resident'])
        self.assertEqual(result['cpu_loaded'], [])

    def test_two_loaded_models_break_the_single_resident_policy(self):
        instance = manager()
        with instance._lock:
            names = list(instance._nodes)
            instance._nodes[names[0]]['loaded'] = [
                {'name': 'qwen3:8b', 'size_vram': 5_000_000_000,
                 'context_length': 4096}]
            instance._nodes[names[1]]['loaded'] = [
                {'name': 'qwen2.5-coder:14b', 'size_vram': 9_000_000_000,
                 'context_length': 4096}]
        result = instance.resident_models()
        self.assertEqual(result['count'], 2)
        self.assertFalse(result['single_resident'])
        self.assertEqual(result['cpu_loaded'], [])

    def test_cpu_loaded_model_is_reported(self):
        instance = manager()
        with instance._lock:
            names = list(instance._nodes)
            instance._nodes[names[0]]['loaded'] = [
                {'name': 'qwen3:8b', 'size_vram': 0, 'context_length': 4096}]
        result = instance.resident_models()
        self.assertEqual(result['cpu_loaded'], ['qwen3:8b'])
        self.assertTrue(result['single_resident'])


if __name__ == '__main__':
    unittest.main()
