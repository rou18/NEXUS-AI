import unittest
import tempfile
import time
from nexus import office_data, organization
from nexus.state import Store


class OfficeLinkTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(temp)
        self.addCleanup(self.store.close)

    def test_approval_owner_and_granted_request(self):
        ident = self.store.create('검수 업무')
        task = self.store.task(ident)
        task['workforce'] = {'steps': [
            {'id': 'a', 'owner': 'T2-1', 'status': 'RUNNING'},
            {'id': 'b', 'owner': 'T2-2', 'status': 'RUNNING'}]}
        self.store.save(task)
        rid = self.store.request_approval(ident, {'kind': 'test'})
        def approval():
            return office_data.snapshot(self.store)['approvals']['rows'][0]
        self.assertIsNone(approval()['owner'])
        task['workforce']['steps'][1]['status'] = 'COMPLETED'
        self.store.save(task)
        self.assertEqual(approval()['owner'], 'T2-1')
        self.assertTrue(approval()['awaiting_human'])
        self.store.approve(rid)
        self.assertFalse(approval()['awaiting_human'])

    def test_latest_qa_revision_and_team_only_verified_lesson_count(self):
        ident = self.store.create('재작업')
        task = self.store.task(ident)
        task.update(revision=2, rework_of='original')
        self.store.save(task)
        for result in [False, True]:
            self.store.event(ident, 'production_qa', {'passed':result})
        for i, (verified, conditions) in enumerate([(True,['조건']), (False,['조건']), (True,[]) ]):
            organization.share_memory(self.store, scope='team:T3', name=f'exp-{i}',
                value={'verified':verified,'applies_when':conditions,'fix':'비공개 본문'},source='test',ttl=600)
        view = office_data.snapshot(self.store)
        self.assertEqual(view['tasks'][0]['qa'], 'PASS')
        self.assertEqual(view['tasks'][0]['revision'], 2)
        self.assertEqual(view['teams']['T3']['verified_lessons'], 1)
        self.assertNotIn('비공개 본문', str(view))
        self.assertEqual(office_data.snapshot(self.store,now=time.time()+1200)['teams']['T3']['verified_lessons'],0)
