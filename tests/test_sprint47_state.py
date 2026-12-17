"""SPRINT 47 P0-04: the office must show the real worker and real state.

The employee panel used to trust the last event alone. A finished task or a
reassigned step kept an employee shown as working. These cases pin the state
contract to the stored task record.
"""
import time
import unittest

from nexus.office_data import agent_status


NOW = 1_800_000_000.0


def task(status='RUNNING', workforce_status='RUNNING', steps=None):
    return {'id': 'a' * 32, 'status': status,
            'workforce': {'status': workforce_status, 'steps': steps or []}}


class AgentStateContract(unittest.TestCase):
    def test_current_owner_is_working(self):
        data = task(steps=[{'id': 'build', 'status': 'RUNNING', 'owner': 'T2-2'}])
        state = agent_status({'at': NOW - 5, 'status': 'working', 'step': 'build',
                              'role': 'T2-2'}, data, None, NOW)
        self.assertEqual(state, 'working')

    def test_finished_task_is_not_working(self):
        data = task(status='REVIEW_REQUIRED', workforce_status='REVIEW_REQUIRED',
                    steps=[{'id': 'build', 'status': 'COMPLETED', 'owner': 'T2-2'}])
        state = agent_status({'at': NOW - 5, 'status': 'working', 'step': 'build',
                              'role': 'T2-2'}, data, None, NOW)
        self.assertEqual(state, 'idle')

    def test_completed_step_is_not_working(self):
        data = task(steps=[{'id': 'build', 'status': 'COMPLETED', 'owner': 'T2-2'},
                           {'id': 'qa', 'status': 'PENDING', 'owner': 'T4-1'}])
        state = agent_status({'at': NOW - 5, 'status': 'working', 'step': 'build',
                              'role': 'T2-2'}, data, None, NOW)
        self.assertEqual(state, 'idle')

    def test_previous_owner_after_reassignment_is_idle(self):
        data = task(steps=[{'id': 'build', 'status': 'RUNNING', 'owner': 'T2-3'}])
        state = agent_status({'at': NOW - 5, 'status': 'working', 'step': 'build',
                              'role': 'T2-2'}, data, None, NOW)
        self.assertEqual(state, 'idle')

    def test_blocked_task_marks_its_owner_blocked(self):
        data = task(status='BLOCKED', workforce_status='FAILED',
                    steps=[{'id': 'build', 'status': 'BLOCKED', 'owner': 'T2-2'}])
        state = agent_status({'at': NOW - 5, 'status': 'failed', 'step': 'build',
                              'role': 'T2-2'}, data, None, NOW)
        self.assertEqual(state, 'idle')  # no work is running; the task is blocked
        state = agent_status({'at': NOW - 5, 'status': 'assigned', 'step': 'build',
                              'role': 'T2-2'}, data,
                             {'task_status': 'BLOCKED'}, NOW)
        self.assertEqual(state, 'blocked')

    def test_stale_open_event_is_unconfirmed(self):
        state = agent_status({'at': NOW - 500, 'status': 'working', 'step': 'build',
                              'role': 'T2-2'}, None, None, NOW)
        self.assertEqual(state, 'unconfirmed')

    def test_no_activity_is_idle(self):
        self.assertEqual(agent_status({}, None, None, NOW), 'idle')


if __name__ == '__main__':
    unittest.main()
