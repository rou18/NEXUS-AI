import sqlite3
import tempfile
import unittest
from pathlib import Path

from nexus.state import Store
from nexus.team_office import read_teams


class TeamOfficeTests(unittest.TestCase):
    def test_all_supported_specialties_have_labels_and_stale_work_is_not_active(self):
        from nexus.team import SPECIALTIES
        from nexus.team_dev import ROLES
        from nexus.team_office import role_title, roster_states
        for role in (*ROLES, *SPECIALTIES):
            self.assertNotEqual(role, role_title({'role': role}))
        def event(role, status, at=500):
            return [{'role': role, 'status': status, 'at': at}]
        team = {'lead':event('lead','running'), 'one':event('developer','completed'),
                'two':event('tester','running'), 'three':event('tester','queued'),
                'old':event('tester','running',100)}
        self.assertEqual(roster_states(team, 501),
                         {'lead':'running','one':'completed','two':'running','three':'queued','old':'unconfirmed'})
        team['lead'] = event('lead','blocked')
        self.assertEqual(roster_states(team, 501)['two'], 'unconfirmed')

    def test_nine_desks_wrap_without_collisions_and_custom_roles_survive(self):
        from nexus.team_office import desk_positions, role_title
        single = desk_positions(600, 1)
        self.assertEqual(single, [(300, 0)])
        desks = desk_positions(510, 9)
        self.assertEqual(len(set(desks)), 9)
        self.assertGreater(desks[-1][1], desks[0][1])
        self.assertTrue(all(45 <= x < 510 - 45 for x, y in desks))
        self.assertEqual(role_title({'role': 'integration', 'role_label': '모델 연동'}), '모델 연동')
        self.assertEqual(role_title({'role': 'QA 담당자'}), 'QA 담당자')

    def test_view_uses_latest_real_events_with_independent_runs_and_history(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(folder)
            try:
                store.event('parent', 'state', {'status': 'RUNNING'})
                self.assertEqual(read_teams(folder), {})

                def report(run, agent, role, status):
                    store.event('parent', 'team_activity', {
                        'run_id': run, 'agent_id': agent, 'role': role, 'status': status,
                        'assignment': 'read sources', 'model': 'local', 'detail': 'result'})

                report('one', 'a1', 'developer', 'running')
                report('two', 'a1', 'tester', 'running')
                report('one', 'b', 'lead', 'merging')
                report('one', 'a1', 'developer', 'completed')
                runs = read_teams(folder)
                self.assertEqual(list(runs), ['one', 'two'])
                self.assertEqual(set(runs['one']), {'a1', 'b'})
                self.assertEqual([e['status'] for e in runs['one']['a1']], ['running', 'completed'])
                self.assertEqual(runs['two']['a1'][-1]['role'], 'tester')
                self.assertEqual(runs['one']['b'][-1]['task'], 'parent')
            finally:
                store.close()

    def test_missing_db_does_not_create_a_store(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(sqlite3.Error):
                read_teams(folder)
            self.assertFalse((Path(folder) / 'state.db').exists())
