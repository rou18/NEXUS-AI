import http.client
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest

from nexus.api import ControlService, make_server, _read
from nexus.state import Store, digest, Blocked
from nexus.broker import Broker
from nexus.engine import Engine
from nexus.models import MockModel
from unittest.mock import patch


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.state, self.work = root / 'state', root / 'work'
        self.service = ControlService(self.state, self.work)
        self.server = make_server(self.service, 0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.server.shutdown()
        self.server.server_close()
        self.service.close()
        self.thread.join()
        self.temp.cleanup()

    def request(self, path, body=None, token='control', headers=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        values = {'Content-Type': 'application/json'}
        if token: values['Authorization'] = 'Bearer ' + self.service.tokens[token]
        values.update(headers or {})
        connection.request('POST' if body is not None else 'GET', path,
                           json.dumps(body).encode() if body is not None else None, values)
        response = connection.getresponse()
        result = response.status, json.loads(response.read())
        connection.close()
        return result

    def test_authorization_host_origin_and_no_token_echo(self):
        for headers in ({'Host': 'evil.test'}, {'Origin': 'https://evil.test'}, {'Sec-Fetch-Site': 'cross-site'}):
            self.assertEqual(self.request('/v1/status', headers=headers)[0], 403)
        self.assertEqual(self.request('/v1/status', token=None)[0], 401)
        self.assertEqual(self.request('/v1/tasks', {'goal': 'x'}, token='view')[0], 401)
        code, data = self.request('/v1/status', token='view')
        self.assertEqual(code, 200)
        for value in self.service.tokens.values(): self.assertNotIn(value, json.dumps(data))

    def test_queue_executes_real_engine_and_cursor_events(self):
        code, queued = self.request('/v1/tasks', {'goal': 'add'})
        self.assertEqual(code, 202)
        self.service.start()
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            code, task = self.request('/v1/tasks/' + queued['task_id'])
            if task['status'] == 'COMPLETED': break
            time.sleep(.05)
        self.assertEqual(task['status'], 'COMPLETED')
        self.assertTrue((self.work / 'add.py').is_file())
        code, page = self.request('/v1/events?after=0&limit=2')
        self.assertEqual(len(page['events']), 2)
        self.assertTrue(page['has_more'])
        code, following = self.request('/v1/events?after=' + str(page['next_cursor']))
        self.assertGreater(following['events'][0]['seq'], page['next_cursor'])

    def test_stop_cancels_queued_work_and_clear_never_autoresumes(self):
        _, job = self.request('/v1/tasks', {'goal': 'x'})
        self.assertEqual(self.request('/v1/stop', {})[0], 200)
        self.assertEqual(self.request('/v1/tasks', {'goal': 'x'})[0], 409)
        self.assertEqual(self.request('/v1/clear-stop', {})[0], 200)
        self.service.start()
        time.sleep(.1)
        _, task = self.request('/v1/tasks/' + job['task_id'])
        self.assertEqual(task['status'], 'BLOCKED')
        self.assertFalse((self.work / 'add.py').exists())

    def test_approval_requires_exact_reviewed_pending_hash(self):
        store = Store(self.state)
        try:
            model = MockModel()
            plan = model.worker('', '')
            plan['actions'][0]['risk'] = 'high'
            with patch.object(model, 'worker', return_value=plan):
                task = Engine(store, Broker(self.work, store), model).run('high-risk write')
            row = store.db.execute('SELECT id,hash FROM approvals').fetchone()
            self.assertEqual(self.request('/v1/approvals/' + row['id'], {'hash': '0'*64})[0], 409)
            self.assertEqual(self.request('/v1/approvals/' + row['id'], {'hash': row['hash']}, token='view')[0], 401)
            self.assertEqual(self.request('/v1/approvals/' + row['id'], {'hash': row['hash']})[0], 200)
            self.assertFalse((self.work / 'add.py').exists())
            self.assertEqual(Engine(store, Broker(self.work, store), model).resume(task['id'])['status'], 'COMPLETED')
        finally: store.close()

    def test_restart_preserves_pending_and_interrupts_running(self):
        store = Store(self.state)
        try:
            queued = self.service.enqueue(store, 'run', goal='first')
            running = self.service.enqueue(store, 'run', goal='second')
            with store.db:
                store.db.execute("UPDATE api_jobs SET status='running' WHERE id=?", (running['job_id'],))
        finally: store.close()
        self.service.close()
        self.service = ControlService(self.state, self.work)
        self.server.service = self.service
        store = Store(self.state)
        try:
            self.assertEqual(store.task(running['task_id'])['status'], 'BLOCKED')
            rows = dict(store.db.execute('SELECT id,status FROM api_jobs'))
            self.assertEqual(rows[queued['job_id']], 'queued')
            self.assertEqual(rows[running['job_id']], 'interrupted')
        finally: store.close()

    def test_no_model_config_or_paths_can_be_supplied_by_clients(self):
        self.assertEqual(self.request('/v1/tasks', {'goal': 'x', 'workspace': 'C:/'})[0], 400)
        self.assertEqual(self.request('/v1/events?limit=9999')[0], 400)
        with self.assertRaises(Blocked):
            ControlService(self.state, self.work, {'mode': 'nvidia'})

    def test_stop_preserves_project_proposal_for_human_approval(self):
        from nexus.coordinator import Coordinator
        from nexus.models import Router
        store = Store(self.state)
        try:
            task = Coordinator(store, Broker(self.work, store), Router(store)).run('파트2 시작해')
            self.service.enqueue(store, 'resume', ident=task['id'])
            self.service.stop(store)
            self.assertEqual(store.task(task['id'])['status'], 'PLAN_REVIEW')
            store.clear_stop()
            code, accepted = self.request('/v1/projects/' + task['id'] + '/accept-plan', {'hash': task['plan_hash']})
            self.assertEqual(code, 200)
            self.assertEqual(accepted['status'], 'READY')
            self.assertEqual(list(self.work.iterdir()), [])
        finally: store.close()

    def test_restart_preserves_proposal_saved_before_job_finished(self):
        from nexus.coordinator import Coordinator
        from nexus.models import Router
        store = Store(self.state)
        try:
            task = Coordinator(store, Broker(self.work, store), Router(store)).run('파트2 시작해')
            queued = self.service.enqueue(store, 'resume', ident=task['id'])
            with store.db:
                store.db.execute("UPDATE api_jobs SET status='running' WHERE id=?", (queued['job_id'],))
        finally: store.close()
        self.service.close()
        self.service = ControlService(self.state, self.work)
        self.server.service = self.service
        code, accepted = self.request('/v1/projects/' + task['id'] + '/accept-plan', {'hash': task['plan_hash']})
        self.assertEqual(code, 200)
        self.assertEqual(accepted['status'], 'READY')
        self.assertEqual(list(self.work.iterdir()), [])

    def test_stop_clear_cannot_resume_active_worker(self):
        entered, release = threading.Event(), threading.Event()
        original = MockModel.worker
        def paused(model, *args):
            entered.set()
            release.wait(5)
            return original(model, *args)
        with patch.object(MockModel, 'worker', paused):
            _, job = self.request('/v1/tasks', {'goal': 'add'})
            self.service.start()
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.request('/v1/stop', {})[0], 200)
                self.assertEqual(self.request('/v1/clear-stop', {})[0], 409)
            finally:
                release.set()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                _, task = self.request('/v1/tasks/' + job['task_id'])
                if task['status'] in ('BLOCKED', 'COMPLETED'): break
                time.sleep(.02)
        self.assertEqual(task['status'], 'BLOCKED')
        self.assertFalse((self.work / 'add.py').exists())
        self.assertEqual(self.request('/v1/clear-stop', {})[0], 200)

    def test_queued_task_cannot_migrate_workspace_after_restart(self):
        _, job = self.request('/v1/tasks', {'goal': 'add'})
        self.service.close()
        other = self.work.parent / 'other'
        self.service = ControlService(self.state, other)
        self.server.service = self.service
        self.service.start()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            _, task = self.request('/v1/tasks/' + job['task_id'])
            if task['status'] in ('BLOCKED', 'COMPLETED'): break
            time.sleep(.02)
        self.assertEqual(task['status'], 'BLOCKED')
        self.assertEqual(task['workspace'], str(self.work.resolve()))
        self.assertFalse((other / 'add.py').exists())

    def test_queue_lock_conflict_does_not_change_other_runner_task(self):
        store = Store(self.state)
        try:
            ident = store.create('owned by another runner')
            task = store.task(ident)
            task.update(status='RUNNING', workspace=str(self.work.resolve()))
            store.save(task)
            with store.lock():
                job = self.service.enqueue(store, 'resume', ident=ident)
                self.service.start()
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    status = store.db.execute('SELECT status FROM api_jobs WHERE id=?', (job['job_id'],)).fetchone()[0]
                    if status == 'interrupted': break
                    time.sleep(.02)
                self.assertEqual(status, 'interrupted')
                self.assertEqual(store.task(ident)['status'], 'RUNNING')
        finally:
            store.close()

    def test_project_requires_separate_plan_and_result_controls(self):
        from tests.test_coordinator import proposal, Model
        with patch('nexus.models.Router.planner',return_value=proposal()), patch('nexus.models.Router.worker',side_effect=Model().worker):
            _, queued=self.request('/v1/tasks',{'goal':'프로젝트: 두 파일을 순서대로 만들어'})
            self.service.start()
            def wait_state(expected):
                deadline=time.monotonic()+8
                while time.monotonic()<deadline:
                    _,task=self.request('/v1/tasks/'+queued['task_id'])
                    if task['status']==expected:return task
                    time.sleep(.02)
                self.fail(str(task))
            plan=wait_state('PLAN_REVIEW')
            route='/v1/projects/'+plan['id']+'/accept-plan'
            self.assertEqual(self.request(route,{'hash':plan['plan_hash']},token='view')[0],401)
            self.assertEqual(self.request(route,{'hash':'0'*64})[0],409)
            self.assertEqual(self.request(route,{'hash':plan['plan_hash']})[0],200)
            self.assertFalse((self.work/'first.txt').exists())
            # Queue bookkeeping can finish just after the public task state was saved.
            deadline=time.monotonic()+5
            while time.monotonic()<deadline:
                code,_=self.request('/v1/tasks/'+plan['id']+'/resume',{})
                if code==202:break
                time.sleep(.02)
            self.assertEqual(code,202)
            result=wait_state('REVIEW_REQUIRED')
            self.assertNotEqual(result['status'],'COMPLETED')
            route='/v1/projects/'+plan['id']+'/accept-result'
            self.assertEqual(self.request(route,{'hash':result['result_hash']})[0],200)
            wait_state('COMPLETED')

    def test_agent_status_follows_active_project_child(self):
        store=Store(self.state)
        try:
            parent=store.create('project'); child=store.create('step')
            task=store.task(parent);task.update(kind='project',children=[child],step_cursor=0,next_action='1/2: step');store.save(task)
            task=store.task(child);task.update(next_action='worker',status='RUNNING');store.save(task)
            with store.db:store.db.execute("INSERT INTO api_jobs(task,operation,status,created,updated) VALUES(?,'run','running',0,0)",(parent,))
            data=_read(store,'/v1/agents',{})
            worker=next(a for a in data['agents'] if a['id']=='worker')
            self.assertEqual(worker['status'],'active')
            self.assertEqual(worker['task_id'],child)
        finally:store.close()

    def test_organization_endpoint(self):
        code, data = self.request('/v1/organization')
        self.assertEqual(code, 200)
        self.assertEqual(data['schema'], 1)
        self.assertEqual(data['summary']['total'], 37)
        self.assertIn('profiles', data)
        self.assertIn('handoffs', data)
        self.assertIn('growth', data)
