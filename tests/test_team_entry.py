import hashlib
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from nexus.broker import Broker
from nexus.coordinator import Coordinator
from nexus.models import Router
from nexus.project_spec import load_project
from nexus.state import Blocked, Store, digest
from nexus.team_entry import run_review


class TeamEntryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / 'state')
        self.addCleanup(self.store.close)
        self.broker = Broker(Path(temp.name) / 'work', self.store)
        self.coord = Coordinator(self.store, self.broker, Router(self.store, {
            'mode': 'local', 'local_worker_model': 'qwen2.5-coder:14b'}))
        self.ident = self.store.create('an actual project')
        plan = {'summary': 'review', 'requirements': [{'id': 'r', 'text': 'source'}],
                'steps': [{'title': 'write', 'paths': ['office.mjs'], 'checks': []}]}
        task = self.store.task(self.ident)
        task.update(kind='project', project_plan=plan, plan_hash=digest(plan), accepted_plan=digest(plan),
                    status='REVIEW_REQUIRED', workspace=str(self.broker.root), provider='local',
                    project_spec=load_project(None), result_files={'office.mjs': hashlib.sha256(b'old source').hexdigest()},
                    evidence={'project_checks': [{'kind': 'node_syntax', 'path': 'office.mjs', 'passed': True}]})
        self.store.save(task)
        self.task = task
        self.broker.path('office.mjs').write_text('new source')
        self.broker.path('unrelated.txt').write_text('secret unrelated file')

    def test_reads_only_approved_paths_reports_drift_and_keeps_records(self):
        inputs, stores = {}, []
        barrier = threading.Barrier(2, timeout=5)
        def respond(router, role, packet, run_id):
            stores.append(router.store)
            self.assertIsNot(router.store, self.store)
            self.assertFalse(router.allow_cloud)
            router.store.db.execute('SELECT 1')
            inputs[role] = packet
            if role == 'team_dispatch':
                return {'assignments':[{'role':'team_scope','evidence':'office.mjs','question':'Compare display behavior to the approved coverage.'},
                                       {'role':'team_code','evidence':'office.mjs','question':'Check for a content hash mismatch before reporting results.'}]}
            if role in ('team_scope', 'team_code'):
                barrier.wait()
            return {'text': 'reviewed'}
        with patch.object(Router, 'call', respond):
            receipt = run_review(self.coord, self.task, '팀 검토')
        self.assertEqual(receipt['status'], 'REVIEWED')
        self.assertEqual(len(set(map(id, stores))), 4)
        evidence = inputs['team_code']['evidence']
        self.assertEqual(evidence['files'][0]['result_match'], False)
        self.assertIn('new source', str(evidence))
        self.assertNotIn('unrelated', str(evidence))
        self.assertEqual(self.store.task(self.ident), self.task)
        rows = self.store.db.execute('SELECT kind FROM events WHERE task=?', (self.ident,)).fetchall()
        self.assertEqual(sum(r[0] == 'team_review_result' for r in rows), 1)

    def test_reloads_approval_before_read_or_inference(self):
        changed = dict(self.task, accepted_plan=None)
        self.store.save(changed)
        with patch.object(Router, 'call') as call, patch.object(self.broker, 'read') as read:
            with self.assertRaises(Blocked):
                run_review(self.coord, self.task, 'read it')
            call.assert_not_called()
            read.assert_not_called()

    def test_refuses_cloud_before_read(self):
        self.coord.router.config = {'mode': 'nvidia'}
        with patch.object(self.broker, 'read') as read:
            with self.assertRaises(Blocked):
                run_review(self.coord, self.task, 'read it')
            read.assert_not_called()
