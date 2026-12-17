from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from nexus.models import Router
from nexus.state import Blocked, Store, digest
from nexus.team_dev import assignment_schema, compatible, develop, roster


class TeamDevelopmentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / 'state')
        self.addCleanup(self.store.close)
        self.router = Router(self.store, {'mode':'local', 'team_development':True,
                                          'local_worker_model':'qwen2.5-coder:14b'})
        self.paths = ['office/roster.mjs', 'office/roster.test.mjs']
        criteria = [{'id':'R','text':'Roster coverage'}]
        checks = [{'kind':'node_syntax','path':self.paths[0]}, {'kind':'node_test','path':self.paths[1]}]
        self.contract = {'paths':self.paths, 'requirements':criteria, 'checks':checks}
        plan = {'requirements':criteria, 'steps':[{'id':'roster', 'requirement_ids':['R'],
                                                      'paths':self.paths, 'checks':checks}]}
        self.parent = self.store.create('Roster project')
        child = self.store.create('Roster step')
        task = self.store.task(self.parent)
        task.update(project_plan=plan, plan_hash=digest(plan), accepted_plan=digest(plan),
                    children=[child], step_cursor=0)
        self.store.save(task)
        self.child = self.store.task(child)
        self.child.update(contract=self.contract, contract_hash=digest(self.contract), step_id='roster',
                          parent_id=self.parent)
        self.store.save(self.child)
        self.content = {'accepted_contract':self.contract, 'goal':'Roster module and test', 'project':{'files':{}}}
        self.assignment = {'assignments':[
            {'role':'developer','assignment':'Implement active()', 'paths':[self.paths[0]]},
            {'role':'tester','assignment':'Test active()', 'paths':[self.paths[1]]},
        ], 'interface':'export function active()'}

    def test_test_and_implementation_share_interface_but_receive_separate_file_scopes(self):
        issued = []
        gate = threading.Barrier(2, timeout=5)
        def respond(router, role, content, task):
            if role == 'team_assign':
                return self.assignment
            self.assertEqual(role,'worker')
            self.assertEqual(content['accepted_contract']['paths'], [content['file_focus']])
            self.assertEqual(content['shared_interface'], self.assignment['interface'])
            self.assertIsNot(router.store, self.store)
            self.assertFalse(router.allow_cloud)
            issued.append(content['file_focus'])
            gate.wait()
            src = ('import {active} from "./roster.mjs";' if content['file_focus'].endswith('.test.mjs')
                   else 'export function active() {}')
            return {'actions':[{'kind':'write','path':content['file_focus'],'text':src}]}
        with patch.object(Router, 'call', respond):
            result = develop(self.router, self.child, self.content)
        self.assertCountEqual(issued, self.paths)
        self.assertCountEqual([action['path'] for action in result['actions']], self.paths)
        self.assertEqual(result['checks'], self.contract['checks'])

    def test_stale_child_and_rehashed_foreign_contract_stop_before_model(self):
        wrong = dict(self.contract, paths=['unapproved.mjs', self.paths[1]])
        with patch.object(Router, 'call') as invoke:
            with self.assertRaises(Blocked):
                develop(self.router, dict(self.child, id='foreign'), self.content)
            with self.assertRaises(Blocked):
                develop(self.router, dict(self.child, contract_hash=digest(wrong)),
                        dict(self.content, accepted_contract=wrong))
            invoke.assert_not_called()

    def test_off_scope_worker_submission_never_becomes_a_merged_candidate(self):
        def respond(router, role, packet, task):
            if role == 'team_assign':
                return self.assignment
            return {'actions':[{'kind':'write', 'path':'foreign.mjs', 'text':'oops'}]}
        with patch.object(Router, 'call', respond):
            with self.assertRaises(Blocked):
                develop(self.router, self.child, self.content)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM events WHERE kind='team_candidate'").fetchone()[0],0)

    def test_dynamic_partition_supports_grouped_paths_and_repeated_roles(self):
        one = {'role':'developer','paths':['one.mjs'], 'assignment':'Implement one'}
        def assess(members, paths, tests=()):
            return roster({'interface':'export values','assignments':members},paths,set(tests))
        self.assertEqual(assess([one],['one.mjs']),[one])
        two = dict(one, paths=['two.mjs','three.mjs'])
        qa = {'role':'tester','paths':['t.mjs'],'assignment':'Test all modules'}
        scope = ['one.mjs','two.mjs','three.mjs','t.mjs']
        self.assertEqual(assess([one,two,qa],scope,['t.mjs']),[one,two,qa])
        for invalid_members in ([one,two], [one,two,dict(qa,role='developer')],
                                [one,one,qa], [one,two,dict(qa,paths=['other.mjs'])]):
            with self.subTest(members=invalid_members), self.assertRaises(Blocked):
                assess(invalid_members,scope,['t.mjs'])
        self.assertFalse(compatible({'paths':['a.exe'],'checks':[]}))

    def test_lead_json_constraints_reflect_the_current_approved_outputs(self):
        for paths,tests,expected_roles in [
            (['a.mjs'], set(), False), (['a.test.mjs'], {'a.test.mjs'}, True),
            (['a.mjs','b.mjs','a.test.mjs'], {'a.test.mjs'}, True)
        ]:
            checks=[{'kind':'node_test','path':p} for p in tests]
            staff=assignment_schema({'paths':paths,'checks':checks})['properties']['assignments']
            fields=staff['items']['properties']
            self.assertEqual(staff['maxItems'],len(paths))
            self.assertEqual(fields['paths']['items']['enum'],paths)
            self.assertEqual(fields['paths']['maxItems'],len(paths))
            self.assertEqual('tester' in fields['role']['enum'],expected_roles)
            if set(paths)==tests:
                self.assertEqual(fields['role']['enum'],['tester'])

    def test_queue_three_independent_specialists_in_two_slots(self):
        extra='office/view.mjs'
        project=self.store.task(self.parent)
        step=project['project_plan']['steps'][0]
        step['paths'].insert(1,extra)
        step['checks'].append({'kind':'node_syntax','path':extra})
        project['accepted_plan']=project['plan_hash']=digest(project['project_plan'])
        self.store.save(project)
        self.contract.update(paths=step['paths'],checks=step['checks'])
        self.child['contract_hash']=digest(self.contract)
        self.store.save(self.child)
        members = self.assignment['assignments']
        members.insert(1,dict(members[0],paths=[extra]))
        started, finished = [], []
        first_two = threading.Barrier(2, timeout=4)
        lock=threading.Lock()
        def respond(router, role, packet, task):
            if role=='team_assign':
                return self.assignment
            p=packet['file_focus']
            with lock:
                started.append(p)
                index=len(started)
                if index==3:
                    self.assertTrue(finished)
                self.assertLessEqual(len(started)-len(finished),2)
            if index<=2:
                first_two.wait()
            with lock:
                finished.append(p)
            return {'actions':[{'kind':'write','path':p,'text':'export const value = 1;'}]}
        with patch.object(Router,'call',respond):
            develop(self.router,self.child,self.content)
        import json
        activities=[json.loads(r[0]) for r in self.store.db.execute(
            "SELECT data FROM events WHERE kind='team_activity' ORDER BY seq")]
        queued=[event['agent_id'] for event in activities if event['status']=='queued']
        self.assertEqual(len(set(queued)),3)
        for agent in queued:
            self.assertEqual([e['status'] for e in activities if e['agent_id']==agent],
                             ['queued','running','completed'])
