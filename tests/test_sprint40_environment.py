"""SPRINT 40 / PHASE 7: environment profiles and node accounting."""
import unittest

from nexus.environment import compute_config, detect, profile, report, resolve
from nexus.state import Blocked


class EnvironmentTests(unittest.TestCase):
    def test_desktop_profile_is_one_physical_gpu_node(self):
        value = resolve(name='desktop')
        self.assertEqual(value['selected_by'], 'explicit')
        self.assertEqual(len(value['nodes']), 1)
        node = next(iter(value['nodes'].values()))
        self.assertEqual(node['role'], 'gpu')
        self.assertTrue(node['endpoint'].endswith(':11435'))
        view = report(name='desktop')
        self.assertEqual(view['node_count'], 1)
        self.assertEqual(view['distinct_physical_hosts'], 1)

    def test_master_profile_has_two_distinct_physical_hosts(self):
        view = report(name='master')
        self.assertEqual(view['node_count'], 2)
        self.assertEqual(view['distinct_physical_hosts'], 2)
        roles = {row['role'] for row in view['nodes']}
        self.assertEqual(roles, {'cpu', 'gpu'})

    def test_one_machine_cannot_be_counted_as_two_nodes(self):
        broken = profile('master')
        broken['nodes']['worker']['physical_host'] = 'nexus-master'
        with self.assertRaises(Blocked):
            from nexus.environment import validate
            validate(broken)

    def test_unknown_profile_is_refused(self):
        with self.assertRaises(Blocked):
            profile('production-cluster')

    def test_os_detection_never_claims_the_other_machine(self):
        self.assertEqual(detect(platform_name='Windows'), 'desktop')
        self.assertEqual(detect(platform_name='Linux'), 'master')
        with self.assertRaises(Blocked):
            detect(platform_name='Darwin')

    def test_compute_config_keeps_only_local_loopback_nodes(self):
        config = compute_config(profile('master'))
        self.assertEqual(set(config['nodes']), {'master', 'worker'})
        for node in config['nodes'].values():
            self.assertTrue(node['endpoint'].startswith('http://127.0.0.1:'))
        self.assertIn('code', config['assignments'])


if __name__ == '__main__':
    unittest.main()
