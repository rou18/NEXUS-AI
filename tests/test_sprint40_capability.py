"""SPRINT 40 / PHASE 3: the 37-profile capability audit."""
import unittest

from nexus.capability import STATUSES, audit


class CapabilityTests(unittest.TestCase):
    def test_the_audit_covers_all_37_profiles(self):
        result = audit(assignments={}, blocked={}, installed_models=[])
        self.assertEqual(result['total'], 37)
        self.assertEqual(len(result['agents']), 37)
        self.assertEqual(set(result['statuses']), set(STATUSES))

    def test_a_verified_real_artifact_makes_an_agent_active(self):
        executed = {'T3-3': [{'task': 't1', 'artifact': 't3/post.md',
                              'verified': True}]}
        result = audit(executed=executed, assignments={}, blocked={})
        agent = next(row for row in result['agents'] if row['id'] == 'T3-3')
        self.assertEqual(agent['status'], 'ACTIVE')
        self.assertTrue(agent['artifact_verified'])
        self.assertIn('t3/post.md', agent['basis'])

    def test_a_default_step_owner_is_partial_and_an_extra_member_is_display_only(self):
        assignments = {'local_app': {'build': 'T2-2'}}
        result = audit(assignments=assignments, blocked={}, executed={})
        rows = {row['id']: row for row in result['agents']}
        self.assertEqual(rows['T2-2']['status'], 'PARTIAL')
        self.assertEqual(rows['T2-1']['status'], 'DISPLAY_ONLY')
        self.assertIn('local_app:build', rows['T2-2']['default_steps'])

    def test_a_missing_resource_blocks_the_team(self):
        result = audit(assignments={}, executed={},
                       blocked={'T5': 'Docker 데몬 미실행'})
        rows = {row['id']: row for row in result['agents']}
        self.assertEqual(rows['T5-1']['status'], 'BLOCKED')
        self.assertIn('Docker', rows['T5-1']['basis'])

    def test_the_real_planner_assignment_runs_without_error(self):
        result = audit(executed={}, blocked={})
        self.assertEqual(result['total'], 37)
        self.assertTrue(any(row['default_steps'] for row in result['agents']))
        owners = {row['id'] for row in result['agents'] if row['default_steps']}
        self.assertIn('HQ-0', owners)


if __name__ == '__main__':
    unittest.main()
