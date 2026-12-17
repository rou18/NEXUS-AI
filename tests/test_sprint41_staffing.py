"""SPRINT 41 / PHASE 2: staffing contract tests."""
import tempfile
import time
import unittest

from nexus import staffing
from nexus.organization import roster
from nexus.state import Blocked, Store


def task_with(steps, *, status='RUNNING', created=None):
    return {'id': 'T' + str(steps[0].get('owner', 'x')), 'status': status,
            'next_action': '검수',
            'created_at': created if created is not None else time.time(),
            'workforce': {'steps': steps}}


class StaffingContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_all_37_profiles_have_a_contract(self):
        rows = staffing.contracts()
        self.assertEqual(len(rows), 37)
        self.assertEqual(len({row['id'] for row in rows}), 37)
        members = [row for row in rows if row['kind'] == 'member']
        self.assertEqual(len(members), 30)
        self.assertTrue(all(row['specialty'] for row in members))

    def test_leads_have_delegate_authority_and_members_do_not(self):
        rows = {row['id']: row for row in staffing.contracts()}
        for team in ('T1', 'T2', 'T3', 'T4', 'T5', 'T6'):
            self.assertEqual(rows[team + '-L']['authority'], 'delegate')
        self.assertEqual(rows['T2-1']['authority'], 'execute')

    def test_plan_picks_a_member_with_the_tool(self):
        choice = staffing.plan(self.store, team_id='T2', need='code',
                               difficulty='high')
        member = next(row for row in roster() if row['id'] == choice['agent_id'])
        self.assertEqual(member['team_id'], 'T2')
        self.assertIn('code', member['allowed_tools'])
        self.assertEqual(member['kind'], 'member')

    def test_plan_refuses_an_unknown_need(self):
        with self.assertRaises(Blocked):
            staffing.plan(self.store, team_id='T2', need='이런도구없음')

    def test_plan_respects_the_workload_cap(self):
        first = staffing.plan(self.store, team_id='T2', need='code')
        second = staffing.plan(self.store, team_id='T2', need='code',
                               exclude=(first['agent_id'],))
        self.assertNotEqual(first['agent_id'], second['agent_id'])
        members = [row['id'] for row in roster()
                   if row['team_id'] == 'T2' and row['kind'] == 'member']
        for member in members:
            for index in range(staffing.CAPACITY_PER_MEMBER):
                task = task_with([{'id': 'build', 'owner': member,
                                   'status': 'RUNNING'}], status='RUNNING')
                task['id'] = f'LOAD-{member}-{index}'
                self.store.save(task)
        with self.assertRaises(Blocked):
            staffing.plan(self.store, team_id='T2', need='code')

    def test_same_task_cannot_own_two_steps(self):
        self.store.create('충돌 검사')
        ident = self.store.tasks()[0]['id']
        task = self.store.task(ident)
        first = staffing.plan(self.store, team_id='T2', need='code',
                              task_id=ident)
        task['workforce'] = {'steps': [
            {'id': 'build', 'owner': first['agent_id'], 'status': 'RUNNING'}]}
        self.store.save(task)
        second = staffing.plan(self.store, team_id='T2', need='code',
                               task_id=ident)
        self.assertNotEqual(first['agent_id'], second['agent_id'])

    def test_conflicts_are_reported(self):
        task = task_with([
            {'id': 'build', 'owner': 'T2-1', 'status': 'RUNNING'},
            {'id': 'test', 'owner': 'T2-1', 'status': 'PENDING'}])
        self.store.save(task)
        found = staffing.conflicts(self.store)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['agent_id'], 'T2-1')

    def test_long_waiting_step_moves_to_a_free_member(self):
        task = task_with([{'id': 'build', 'owner': 'T2-1',
                           'status': 'PENDING'}], created=time.time() - 600)
        self.store.save(task)
        result = staffing.reassign_long_waiting(self.store, threshold=120)
        self.assertEqual(len(result['moved']), 1)
        moved = result['moved'][0]
        self.assertEqual(moved['from'], 'T2-1')
        self.assertNotEqual(moved['to'], 'T2-1')
        stored = self.store.task(task['id'])
        self.assertEqual(stored['workforce']['steps'][0]['owner'], moved['to'])

    def test_long_waiting_step_inside_threshold_does_not_move(self):
        task = task_with([{'id': 'build', 'owner': 'T2-1',
                           'status': 'PENDING'}])
        self.store.save(task)
        self.assertEqual(staffing.reassign_long_waiting(
            self.store, threshold=120)['moved'], [])

    def test_failed_task_handover_stays_in_the_team(self):
        task = task_with([{'id': 'build', 'owner': 'T2-1',
                           'status': 'FAILED'}])
        self.store.save(task)
        record = staffing.handover_failed(
            self.store, task_id=task['id'], reason='테스트 실패')
        self.assertEqual(record['from'], 'T2-1')
        self.assertTrue(record['to'].startswith('T2-'))
        stored = self.store.task(task['id'])
        self.assertEqual(stored['status'], 'RUNNING')

    def test_handover_rejects_another_team(self):
        task = task_with([{'id': 'build', 'owner': 'T2-1',
                           'status': 'FAILED'}])
        self.store.save(task)
        with self.assertRaises(Blocked):
            staffing.handover_failed(self.store, task_id=task['id'],
                                     reason='x', to_agent='T3-1')

    def test_lead_review_reports_missing_outputs(self):
        task = task_with([
            {'id': 'build', 'owner': 'T2-1', 'status': 'COMPLETED'},
            {'id': 'test', 'owner': 'T2-2', 'status': 'RUNNING'}])
        self.store.save(task)
        review = staffing.lead_review(self.store, task_id=task['id'])
        self.assertEqual(review['lead'], 'T2-L')
        self.assertEqual(review['verdict'], 'FAIL')
        self.assertEqual(review['missing'], ['test'])

    def test_lead_review_passes_when_every_step_is_done(self):
        task = task_with([
            {'id': 'build', 'owner': 'T2-1', 'status': 'COMPLETED'},
            {'id': 'test', 'owner': 'T2-2', 'status': 'COMPLETED'}])
        self.store.save(task)
        review = staffing.lead_review(self.store, task_id=task['id'])
        self.assertEqual(review['verdict'], 'PASS')

    def test_performance_counts_only_real_records(self):
        self.store.save(task_with([
            {'id': 'build', 'owner': 'T2-1', 'status': 'COMPLETED'},
            {'id': 'test', 'owner': 'T2-1', 'status': 'FAILED'}]))
        rows = staffing.performance(self.store)
        self.assertEqual(rows['T2-1']['assigned'], 2)
        self.assertEqual(rows['T2-1']['completed'], 1)
        self.assertEqual(rows['T2-1']['failed'], 1)

    def test_plan_can_pick_the_team_lead(self):
        choice = staffing.plan(self.store, team_id='T2', need='review',
                               difficulty='high', want_lead=True)
        self.assertEqual(choice['agent_id'], 'T2-L')

    def test_long_waiting_step_with_a_full_team_is_reported_stuck(self):
        task = task_with([{'id': 'build', 'owner': 'T2-1',
                           'status': 'PENDING'}], created=time.time() - 600)
        self.store.save(task)
        members = [row['id'] for row in roster()
                   if row['team_id'] == 'T2' and row['kind'] == 'member'
                   and row['id'] != 'T2-1']
        for member in members:
            for index in range(staffing.CAPACITY_PER_MEMBER):
                busy = task_with([{'id': 'build', 'owner': member,
                                   'status': 'RUNNING'}], status='RUNNING')
                busy['id'] = f'BUSY-{member}-{index}'
                self.store.save(busy)
        result = staffing.reassign_long_waiting(self.store, threshold=120)
        self.assertEqual(result['moved'], [])
        self.assertEqual(len(result['stuck']), 1)

    def test_snapshot_has_no_over_capacity_or_conflicts(self):
        snapshot = staffing.snapshot(self.store)
        self.assertEqual(snapshot['total'], 37)
        self.assertEqual(snapshot['over_capacity'], [])
        self.assertEqual(snapshot['conflicts'], [])


if __name__ == '__main__':
    unittest.main()
