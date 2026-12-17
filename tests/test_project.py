import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexus.state import Store, Blocked
from nexus.broker import Broker
from nexus.models import MockModel, Router
from nexus.engine import Engine


class ProjectTests(unittest.TestCase):
    def test_restored_candidate_can_be_revised_after_new_preflight_failure(self):
        from nexus.project import check_plan
        model=MockModel();plan=model.worker('','');count=[0]
        with patch.object(model,'worker',return_value=plan) as worker, patch.object(model,'critic',side_effect=[Blocked('critic unavailable'),{'status':'PASS','reason':'fixture'}]):
            def check(*args,**kwargs):
                count[0]+=1
                if count[0]==2:raise Blocked('Container development check failed: regression')
                if count[0]==3 and worker.call_count<2:raise Blocked('repeated rejected candidate')
                return check_plan(*args,**kwargs)
            with patch('nexus.engine.check_plan',side_effect=check):
                task=Engine(self.store,self.broker,model).run('add')
                result=Engine(self.store,self.broker,model).resume(task['id'])
        self.assertEqual(result['status'],'COMPLETED')
        self.assertEqual(worker.call_count,2)

    def test_critic_outage_resumes_review_without_regenerating_candidate(self):
        model=MockModel();plan=model.worker('','')
        with patch.object(model,'worker',return_value=plan) as worker, patch.object(model,'critic',side_effect=[Blocked('critic unavailable'),{'status':'PASS','reason':'fixture'}]):
            task=Engine(self.store,self.broker,model).run('add')
            self.assertEqual(task['status'],'BLOCKED')
            self.assertFalse((self.broker.root/'add.py').exists())
            result=Engine(self.store,self.broker,model).resume(task['id'])
        self.assertEqual(worker.call_count,1)
        self.assertEqual(result['status'],'COMPLETED')

    def test_revision_preserves_unwritten_draft_files(self):
        model = MockModel()
        first = {'summary': 'draft', 'actions': [
            {'kind': 'write', 'path': 'a.txt', 'text': 'old'}, {'kind': 'write', 'path': 'b.txt', 'text': 'keep'}],
            'checks': [{'kind': 'text_equals', 'path': 'a.txt', 'expected': 'old'},
                       {'kind': 'text_equals', 'path': 'b.txt', 'expected': 'keep'}]}
        second = {'summary': 'repair', 'actions': [{'kind': 'write', 'path': 'a.txt', 'text': 'new'}],
                  'checks': [{'kind': 'text_equals', 'path': 'a.txt', 'expected': 'new'}]}
        from nexus.project import check_plan
        attempts = [0]
        def check(*args, **kw):
            attempts[0] += 1
            if attempts[0] == 1: raise Blocked('Container development check failed: simulated failing test')
            return check_plan(*args, **kw)
        with patch.object(model, 'worker', side_effect=[first, second]), patch('nexus.engine.check_plan', side_effect=check):
            task = Engine(self.store, self.broker, model).run('repair two files')
        self.assertEqual(task['status'], 'COMPLETED')
        self.assertEqual((self.broker.root / 'b.txt').read_text(), 'keep')
        self.assertEqual((self.broker.root / 'a.txt').read_text(), 'new')

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / 'state')
        self.addCleanup(self.store.close)
        self.broker = Broker(Path(self.temp.name) / 'work', self.store)

    def test_worker_reads_existing_file_and_private_files_are_excluded(self):
        from nexus.project import context
        (self.broker.root / 'app.mjs').write_text('export const value=3;')
        (self.broker.root / '.env').write_text('SECRET')
        data = context(self.broker, 'app.mjs 수정')
        self.assertEqual(data['files']['app.mjs'], 'export const value=3;')
        self.assertNotIn('SECRET', str(data))

    def test_large_stray_file_is_listed_not_loaded(self):
        # User UAT: a shared sandbox with a large leftover artifact stopped
        # development, investment and work-report tasks with 읽기 크기 제한 초과.
        from nexus.project import LARGE_TEXT_BYTES, context, snapshot
        (self.broker.root / 'app.py').write_text('print(1)\n')
        (self.broker.root / 'leftover.txt').write_text('x' * (LARGE_TEXT_BYTES + 1))
        files = snapshot(self.broker)
        self.assertIn('app.py', files)
        self.assertNotIn('leftover.txt', files)
        self.assertIn('leftover.txt', files.skipped)
        view = context(self.broker, 'app.py 수정')
        self.assertIn('app.py', view['files'])
        self.assertIn('leftover.txt', view['skipped_large'])

    def test_development_checks_receive_staged_and_existing_files(self):
        from nexus.project import check_plan
        (self.broker.root / 'a.mjs').write_text('export const a=1;')
        plan = {'actions': [{'kind': 'write', 'path': 't.mjs', 'text': 'test'}],
                'checks': [{'kind': 'node_test', 'path': 't.mjs'}]}
        with patch('nexus.devtools.run_check', return_value={'passed': True}) as run:
            check_plan(self.broker, plan, 't', preflight=True)
        self.assertEqual(run.call_args.args[1], {'a.mjs': 'export const a=1;', 't.mjs': 'test'})
        self.assertFalse((self.broker.root / 't.mjs').exists())

    def test_office_api_uses_trusted_acceptance_outside_model_authored_tests(self):
        from nexus.project import check_plan
        ident=self.store.create('office api');task=self.store.task(ident);task['step_id']='office_api'
        task['contract']={'requirements':[{'id':'CH02-05'}]};self.store.save(task)
        plan={'actions':[{'kind':'write','path':'office/api.mjs','text':'export {};'}],
              'checks':[{'kind':'node_syntax','path':'office/api.mjs'}]}
        with patch('nexus.devtools.run_check',return_value={'passed':True}) as run:
            check_plan(self.broker,plan,ident,preflight=True)
        self.assertEqual(run.call_count,2)
        self.assertEqual(run.call_args.args[0]['path'],'nexus_api_acceptance.test.mjs')
        self.assertIn('gap inside page',run.call_args.args[1]['nexus_api_acceptance.test.mjs'])
        self.assertFalse((self.broker.root/'nexus_api_acceptance.test.mjs').exists())
        task['contract']={'requirements':[{'id':'ordinary-project'}]};self.store.save(task)
        with patch('nexus.devtools.run_check',return_value={'passed':True}) as run:
            check_plan(self.broker,plan,ident,preflight=True)
        self.assertEqual(run.call_count,1)

    def test_git_checkpoint_is_saved_without_touching_workspace_git(self):
        from nexus.project import checkpoint
        (self.broker.root / 'hello.txt').write_text('before')
        commit = checkpoint(self.broker, 'test', 'before')
        self.assertRegex(commit, r'^[0-9a-f]{40}$')
        self.assertFalse((self.broker.root / '.git').exists())

    def test_scene_checks_include_trusted_behavior_fixture(self):
        from nexus.project import check_plan
        ident=self.store.create('office scene');task=self.store.task(ident)
        task.update(step_id='office_scene',contract={'requirements':[{'id':'CH02-03'}]});self.store.save(task)
        with patch('nexus.devtools.run_check',return_value={'passed':True}) as run:
            check_plan(self.broker,{'checks':[]},ident)
        self.assertEqual(run.call_args_list[0].args[0]['path'],'nexus_scene_acceptance.test.mjs')
        self.assertIn('controlRequest',run.call_args_list[0].args[1]['nexus_scene_acceptance.test.mjs'])
        self.assertEqual(run.call_args.kwargs['browser_acceptance'],'office_scene')
        self.assertFalse((self.broker.root/'nexus_scene_acceptance.test.mjs').exists())

    def test_metrics_must_preserve_scene_interactions_before_applying_changes(self):
        from nexus.project import check_plan
        ident=self.store.create('metrics');task=self.store.task(ident)
        task.update(step_id='office_verification',contract={'requirements':[{'id':'CH02-08'}]});self.store.save(task)
        with patch('nexus.devtools.run_check',return_value={'passed':True}) as run:
            check_plan(self.broker,{'checks':[]},ident)
        self.assertTrue(any(c.kwargs.get('browser_acceptance')=='office_metrics' for c in run.call_args_list))
        self.assertEqual(run.call_args.args[0]['path'],'nexus_metrics_acceptance.test.mjs')

    def test_real_router_receives_project_context(self):
        (self.broker.root / 'a.txt').write_text('before')
        router = Router(self.store, {'mode': 'local'})
        Engine(self.store, self.broker, router)
        with patch.object(router, 'call', return_value=MockModel().worker('', '')) as call:
            router.worker('a.txt 수정', 't')
        self.assertEqual(call.call_args.args[1]['project']['files']['a.txt'], 'before')

    def test_approved_large_target_is_not_silently_omitted_from_repair_context(self):
        from nexus.state import digest
        content='<h1>NEXUS AI</h1>'+('<!-- preserve -->'*250)
        (self.broker.root/'index.html').write_text(content)
        ident=self.store.create('index.html 수정');task=self.store.task(ident)
        task['contract']={'paths':['index.html'],'checks':[{'kind':'web_build','path':'index.html'}],'requirements':[]}
        task['contract_hash']=digest(task['contract']);self.store.save(task)
        router=Router(self.store,{'mode':'local'});Engine(self.store,self.broker,router)
        with patch.object(router,'call',return_value={}) as call:router.worker(task['goal'],ident)
        self.assertEqual(call.call_args.args[1]['project']['files']['index.html'],content)

    def test_context_change_after_approval_blocks_execution(self):
        from nexus.project import snapshot_hash
        model = MockModel()
        plan = model.worker('', '')
        plan['actions'][0]['risk'] = 'high'
        with patch.object(model, 'worker', return_value=plan):
            task = Engine(self.store, self.broker, model).run('add')
        approval = self.store.db.execute('SELECT id FROM approvals').fetchone()[0]
        self.store.approve(approval)
        (self.broker.root / 'dependency.txt').write_text('changed')
        result = Engine(self.store, self.broker, model).resume(task['id'])
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertFalse((self.broker.root / 'add.py').exists())
