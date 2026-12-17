import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from nexus.state import Store, Blocked, digest
from nexus.broker import Broker
from nexus.models import MockModel


SPEC = {'project_id': 'nexus-ai', 'chapter': 'CH02', 'title': 'AI Office OS',
        'purpose': '실제 에이전트 상태를 보여주는 픽셀 사무실',
        'requirements': [{'id': 'office', 'text': '실제 상태와 연결한 사무실 화면'}],
        'sources': [{'path': 'CH02_AI_Office_OS.md', 'sha256': 'a'*64, 'excerpt': '사무실'}],
        'source_fingerprint': 'a'*64}


def proposal():
    return {'summary': '두 파일을 순서대로 작성', 'requirements': [{'id': 'r1', 'text': '첫 파일은 준비'},
            {'id': 'r2', 'text': '둘째 파일은 완료'}], 'steps': [
        {'id': 's1', 'title': '첫 파일', 'goal': 'first.txt에 준비', 'paths': ['first.txt'],
         'checks': [{'kind': 'text_equals', 'path': 'first.txt', 'expected': '준비'}], 'requirement_ids': ['r1']},
        {'id': 's2', 'title': '둘째 파일', 'goal': 'second.txt에 완료', 'paths': ['second.txt'],
         'checks': [{'kind': 'text_equals', 'path': 'second.txt', 'expected': '완료'}], 'requirement_ids': ['r2']}]}


class Model(MockModel):
    config = {'mode': 'local'}
    def planner(self, goal, project, history, task): return proposal()
    def worker(self, goal, task):
        name, text = ('first.txt', '준비') if 'first.txt' in goal else ('second.txt', '완료')
        return {'summary': goal, 'actions': [{'kind': 'write', 'path': name, 'text': text}],
                'checks': [{'kind': 'text_equals', 'path': name, 'expected': text}]}


class CoordinatorTests(unittest.TestCase):
    def test_explicit_retry_keeps_completed_steps_and_approval_and_failure_history(self):
        parent=self.coord.run('프로젝트: two files')
        self.coord.accept_plan(parent['id'],parent['plan_hash'])
        actual=self.model.worker
        def fail_second(goal,ident):
            if 'second.txt' in goal:raise Blocked('Tests must execute at least one real non-skipped test and have zero failures')
            return actual(goal,ident)
        with patch.object(self.model,'worker',side_effect=fail_second):
            failed=self.coord.resume(parent['id'])
        old=failed['children'][1];old_data=self.store.task(old)
        replacement=self.coord.retry_failed_step(parent['id'])
        self.assertEqual(replacement['step_cursor'],1)
        self.assertEqual(replacement['accepted_plan'],parent['plan_hash'])
        self.assertEqual(replacement['children'][0],failed['children'][0])
        self.assertNotEqual(replacement['children'][1],old)
        self.assertEqual(self.store.task(old),old_data)
        self.assertEqual(self.store.task(replacement['children'][1])['contract'],old_data['contract'])
        self.assertEqual(self.store.task(replacement['children'][1])['attempts'],0)
        self.assertEqual(replacement['status'],'READY')
        with self.assertRaises(Blocked):self.coord.retry_failed_step(parent['id'])
        self.assertEqual(self.coord.resume(parent['id'])['status'],'REVIEW_REQUIRED')

    def test_retry_cannot_bypass_stop_or_missing_plan_approval(self):
        parent=self.coord.run('프로젝트: two files')
        with self.assertRaises(Blocked):self.coord.retry_failed_step(parent['id'])
        self.store.stop()
        with self.assertRaises(Blocked):self.coord.retry_failed_step(parent['id'])
    def setUp(self):
        from nexus.coordinator import Coordinator
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.store = Store(root/'state'); self.addCleanup(self.store.close)
        self.broker = Broker(root/'work', self.store)
        self.model = Model()
        self.coord = Coordinator(self.store, self.broker, self.model)
        self.spec = patch('nexus.coordinator.load_project', return_value=copy.deepcopy(SPEC))
        self.spec.start(); self.addCleanup(self.spec.stop)

    def test_a_team_workflow_result_is_accepted_only_with_its_pinned_hash(self):
        import hashlib
        root = Path(self.broker.root)
        root.mkdir(parents=True, exist_ok=True)
        files = {}
        for name, text in (('draft.md', '원고'), ('draft.json', '{}')):
            path = root / name
            path.write_text(text, encoding='utf-8')
            files[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        ident = self.store.create('블로그 초안')
        task = self.store.task(ident)
        task.update(kind='workforce', workspace=str(root), provider='local',
                    status='REVIEW_REQUIRED', result_files=dict(files),
                    result_hash=digest(files),
                    blog={'topic': '주제', 'review': 'qa-1'},
                    workforce={'kind': 'blog', 'status': 'COMPLETED', 'steps': [
                        {'id': 'research', 'status': 'COMPLETED'},
                        {'id': 'write', 'status': 'COMPLETED'},
                        {'id': 'qa', 'status': 'COMPLETED'}]})
        self.store.save(task)
        with self.assertRaises(Blocked):
            self.coord.accept_result(ident, '0' * 64)
        (root / 'draft.md').write_text('다른 원고', encoding='utf-8')
        with self.assertRaises(Blocked):
            self.coord.accept_result(ident, digest(files))
        self.assertEqual(self.store.task(ident)['status'], 'REVIEW_REQUIRED')
        (root / 'draft.md').write_text('원고', encoding='utf-8')
        accepted = self.coord.accept_result(ident, digest(files))
        self.assertEqual(accepted['status'], 'COMPLETED')
        self.assertTrue(accepted['human_accepted'])

    def test_chapter_request_is_proposal_not_file_execution(self):
        from nexus.project_spec import load_project
        spec=load_project('CH02')
        with patch('nexus.coordinator.load_project',return_value=spec), patch.object(self.model, 'planner') as planner:
            result = self.coord.run('파트2 시작해')
        self.assertEqual(result['status'], 'PLAN_REVIEW')
        planner.assert_not_called()
        self.assertEqual(result['project_spec']['title'], 'AI Office OS')
        self.assertEqual(result['plan_origin'],'registered_chapter_workflow')
        self.assertEqual(result['project_plan']['requirements'],spec['requirements'])
        self.assertEqual(list(self.broker.root.iterdir()), [])
        self.assertNotEqual(result['status'], 'COMPLETED')

    def test_plan_cannot_replace_chapter_requirements(self):
        from nexus.coordinator import validate_project
        with self.assertRaises(Blocked):validate_project(proposal(),self.broker,SPEC['requirements'])
        self.assertEqual(list(self.broker.root.iterdir()), [])

    def test_code_request_rejects_conceptual_paths_and_accepts_real_files(self):
        from nexus.coordinator import planner_constraints, validate_project
        self.assertTrue(planner_constraints('파일을 정리하는 프로그램을 만들어 줘')['require_code'])
        conceptual={'summary':'s','requirements':[{'id':'r1','text':'t'}],
                    'steps':[{'id':'s1','title':'t','goal':'g','paths':['input_folder'],
                              'checks':[{'kind':'text_nonempty','path':'input_folder'}],
                              'requirement_ids':['r1']}]}
        with self.assertRaisesRegex(Blocked,'확장자'):
            validate_project(conceptual,self.broker,require_code=True)
        real={'summary':'s','requirements':[{'id':'r1','text':'t'}],
              'steps':[{'id':'s1','title':'t','goal':'g','paths':['app.py'],
                        'checks':[{'kind':'python_syntax','path':'app.py'}],
                        'requirement_ids':['r1']}]}
        validate_project(real,self.broker,require_code=True)
        self.assertEqual(real['steps'][0]['paths'],['app.py'])
        duplicate={'summary':'s','requirements':[{'id':'r1','text':'t'}],
                   'steps':[{'id':'s1','title':'t','goal':'g','paths':['app.py'],
                             'checks':[{'kind':'python_syntax','path':'app.py'}],'requirement_ids':['r1']},
                            {'id':'s2','title':'t','goal':'g','paths':['app.py'],
                             'checks':[{'kind':'python_syntax','path':'app.py'}],'requirement_ids':['r1']}]}
        with self.assertRaisesRegex(Blocked,'한 단계'):
            validate_project(duplicate,self.broker,require_code=True)

    def test_ambiguous_continue_without_task_needs_input(self):
        result = self.coord.message('계속')
        self.assertEqual(result['status'], 'NEEDS_INPUT')
        self.assertEqual(list(self.broker.root.iterdir()), [])

    def test_project_requires_approval_and_final_acceptance(self):
        task = self.coord.run('프로젝트: 두 파일을 순서대로 만들어')
        self.assertEqual(task['status'], 'PLAN_REVIEW')
        self.assertEqual(self.coord.resume(task['id'])['status'], 'PLAN_REVIEW')
        self.coord.accept_plan(task['id'], task['plan_hash'])
        done = self.coord.resume(task['id'])
        self.assertEqual(done['status'], 'REVIEW_REQUIRED')
        # SPRINT 18-C2: the project writes inside its own folder.
        work = Path(done['workspace'])
        self.assertEqual((work/'first.txt').read_text(encoding='utf-8'), '준비')
        self.assertEqual((work/'second.txt').read_text(encoding='utf-8'), '완료')
        self.assertEqual(self.coord.accept_result(task['id'], done['result_hash'])['status'], 'COMPLETED')

    def test_unrelated_sample_is_rejected_by_approved_paths(self):
        task = self.coord.run('프로젝트: 두 파일을 순서대로 만들어')
        self.coord.accept_plan(task['id'], task['plan_hash'])
        with patch.object(self.model, 'worker', return_value=MockModel().worker('', '')):
            result = self.coord.resume(task['id'])
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertFalse((Path(task['workspace'])/'add.py').exists())

    def test_self_selected_expected_cannot_weaken_contract(self):
        task = self.coord.run('프로젝트: 두 파일을 순서대로 만들어')
        self.coord.accept_plan(task['id'], task['plan_hash'])
        wrong = {'summary':'wrong', 'actions':[{'kind':'write','path':'first.txt','text':'틀림'}],
                 'checks':[{'kind':'text_equals','path':'first.txt','expected':'틀림'}]}
        with patch.object(self.model, 'worker', return_value=wrong): result=self.coord.resume(task['id'])
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertFalse((Path(task['workspace'])/'first.txt').exists())

    def test_session_and_active_plan_survive_restart(self):
        from nexus.coordinator import Coordinator
        response=self.coord.message('프로젝트: 두 파일을 순서대로 만들어')
        restarted=Coordinator(self.store,self.broker,self.model)
        status=restarted.message('상태')
        self.assertEqual(status['session_id'],response['session_id'])
        self.assertEqual(status['task_id'],response['task_id'])
        self.assertEqual(status['status'],'PLAN_REVIEW')

    def test_plan_mutation_and_source_change_block_resume(self):
        task=self.coord.run('프로젝트: 두 파일을 순서대로 만들어')
        self.coord.accept_plan(task['id'],task['plan_hash'])
        task=self.store.task(task['id']);task['project_plan']['steps'][0]['goal']='changed';self.store.save(task)
        with self.assertRaises(Blocked):self.coord.resume(task['id'])

    def test_stop_prevents_project_execution(self):
        task=self.coord.run('프로젝트: 두 파일을 순서대로 만들어')
        self.coord.accept_plan(task['id'],task['plan_hash'])
        self.store.stop()
        with self.assertRaises(Blocked): self.coord.resume(task['id'])
        self.assertEqual(list(self.broker.root.iterdir()),[])

    def test_emergency_stop_does_not_wait_for_conversation(self):
        with self.store.lock('conversation.lock'):
            response=self.coord.message('중단')
        self.assertEqual(response['status'],'STOPPED')
        self.assertTrue((self.store.root/'STOP').exists())

    def test_result_edit_invalidates_final_acceptance(self):
        task=self.coord.run('프로젝트: 두 파일을 순서대로 만들어')
        self.coord.accept_plan(task['id'],task['plan_hash'])
        done=self.coord.resume(task['id'])
        (Path(task['workspace'])/'first.txt').write_text('human changed',encoding='utf-8')
        with self.assertRaises(Blocked):self.coord.accept_result(task['id'],done['result_hash'])

    def test_restart_after_completed_child_does_not_duplicate_it(self):
        from nexus.coordinator import Coordinator
        task=self.coord.run('프로젝트: 두 파일을 순서대로 만들어')
        self.coord.accept_plan(task['id'],task['plan_hash'])
        original=self.model.worker
        def interrupt(goal, ident):
            if 'second.txt' in goal: raise KeyboardInterrupt
            return original(goal,ident)
        with patch.object(self.model,'worker',side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):self.coord.resume(task['id'])
        parent=self.store.task(task['id']); first=parent['children'][0]
        self.assertEqual(parent['step_cursor'],1)
        resumed=Coordinator(self.store,self.broker,self.model).resume(task['id'])
        self.assertEqual(resumed['status'],'REVIEW_REQUIRED')
        self.assertEqual(resumed['children'][0],first)
        self.assertEqual(self.store.task(first)['attempts'],1)

    def test_conversation_history_is_sent_to_planner(self):
        self.coord.message('안녕하세요')
        with patch.object(self.model,'planner',return_value=proposal()) as planner:
            self.coord.message('프로젝트: 두 파일을 순서대로 만들어')
        self.assertTrue(planner.call_args.args[2]['conversation'])

    def test_new_source_fingerprint_blocks_accepted_plan(self):
        task=self.coord.run('프로젝트: 두 파일을 순서대로 만들어')
        self.coord.accept_plan(task['id'],task['plan_hash'])
        changed=dict(SPEC,source_fingerprint='b'*64)
        with patch('nexus.coordinator.load_project',return_value=changed):
            with self.assertRaises(Blocked):self.coord.resume(task['id'])

    def test_user_cannot_confirm_result_while_only_plan_is_ready(self):
        task=self.coord.run('프로젝트: 두 파일을 순서대로 만들어')
        with self.assertRaises(Blocked):self.coord.accept_result(task['id'],task['plan_hash'])

    def test_invalid_plan_gets_one_bounded_repair(self):
        with patch.object(self.model,'planner',side_effect=[{'summary':'bad','requirements':[],'steps':[]},proposal()]) as call:
            result=self.coord.run('프로젝트: 두 파일을 만들어')
        self.assertEqual(result['status'],'PLAN_REVIEW')
        self.assertEqual(call.call_count,2)
        self.assertIn('plan_feedback',call.call_args.args[2])

    def test_chapter_cannot_use_requirement_copy_as_implementation(self):
        from nexus.coordinator import validate_project
        required=[{'id':'CH02-01','text':'실제 사무실 화면'}]
        plan=proposal();plan['requirements']=required
        for step in plan['steps']:step['requirement_ids']=['CH02-01']
        with self.assertRaises(Blocked):validate_project(plan,self.broker,required)

    def test_conflicting_literal_expectations_cannot_form_project(self):
        from nexus.coordinator import validate_project
        plan=proposal();plan['steps'][1]['paths']=['first.txt'];plan['steps'][1]['checks'][0]['path']='first.txt'
        with self.assertRaises(Blocked):validate_project(plan,self.broker)

    def test_all_accepted_checks_run_again_before_result_review(self):
        task=self.coord.run('프로젝트: 두 파일을 만들어')
        self.coord.accept_plan(task['id'],task['plan_hash'])
        def mutate(message):
            if message.startswith('2/'):(Path(task['workspace'])/'first.txt').write_text('changed',encoding='utf-8')
        result=self.coord.resume(task['id'],progress=mutate)
        self.assertEqual(result['status'],'BLOCKED')

    def test_parent_rollback_cannot_claim_to_restore_child_files(self):
        task=self.coord.run('프로젝트: 두 파일을 만들어')
        self.coord.accept_plan(task['id'],task['plan_hash'])
        done=self.coord.resume(task['id'])
        with self.assertRaises(Blocked):self.broker.rollback(task['id'])
        self.assertEqual(self.store.task(task['id'])['status'],done['status'])
        self.assertTrue((Path(task['workspace'])/'first.txt').exists())

    def test_stop_cannot_be_cleared_between_project_steps(self):
        self.store.stop()
        with self.store.lock('project-runner.lock'):
            with self.assertRaises(Blocked):self.store.clear_stop()
        self.assertTrue((self.store.root/'STOP').exists())

    def test_child_must_be_resumed_through_parent(self):
        task=self.coord.run('프로젝트: 두 파일을 만들어')
        self.coord.accept_plan(task['id'],task['plan_hash'])
        with patch.object(self.model,'worker',side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):self.coord.resume(task['id'])
        child=self.store.task(task['id'])['children'][0]
        with self.assertRaises(Blocked):self.coord.resume(child)

    def test_known_chapter_gaps_prevent_full_acceptance(self):
        task=self.coord.run('프로젝트: 두 파일을 만들어')
        self.coord.accept_plan(task['id'],task['plan_hash'])
        done=self.coord.resume(task['id'])
        # Even valid files and human confirmation cannot hide missing CH02 capabilities.
        done['chapter']='CH02';self.store.save(done)
        with self.assertRaises(Blocked):self.coord.accept_result(task['id'],done['result_hash'])

    def test_explicit_resume_retries_unavailable_planner_without_execution(self):
        with patch.object(self.model,'planner',side_effect=Blocked('offline')):
            task=self.coord.run('프로젝트: 두 파일을 만들어')
        self.assertEqual(task['status'],'BLOCKED')
        recovered=self.coord.resume(task['id'])
        self.assertEqual(recovered['status'],'PLAN_REVIEW')
        self.assertEqual(recovered['id'],task['id'])
        self.assertEqual(list(self.broker.root.iterdir()),[])

    def test_first_planning_interruption_keeps_conversation_task(self):
        from nexus.coordinator import Coordinator
        with patch.object(self.model,'planner',side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):self.coord.message('프로젝트: 두 파일을 만들어')
        restarted=Coordinator(self.store,self.broker,self.model)
        result=restarted.message('계속')
        self.assertEqual(result['status'],'PLAN_REVIEW')
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM tasks').fetchone()[0],1)
        self.assertEqual(list(self.broker.root.iterdir()),[])

    def test_missing_required_file_gets_bounded_repair_before_writes(self):
        task=self.coord.run('프로젝트: 두 파일을 만들어')
        self.coord.accept_plan(task['id'],task['plan_hash'])
        original=self.model.worker
        calls=[]
        def omit_once(goal,ident):
            calls.append(goal)
            if len(calls)==1:
                return {'summary':'missing','actions':[{'kind':'read','path':'first.txt'}],
                        'checks':[{'kind':'text_equals','path':'first.txt','expected':'준비'}]}
            return original(goal,ident)
        with patch.object(self.model,'worker',side_effect=omit_once):result=self.coord.resume(task['id'])
        self.assertEqual(result['status'],'REVIEW_REQUIRED')
        self.assertEqual(self.store.task(result['children'][0])['attempts'],2)
        self.assertIn('first.txt',calls[1])

    def test_malformed_development_check_can_be_repaired_once(self):
        task=self.coord.run('프로젝트: 두 파일을 만들어')
        self.coord.accept_plan(task['id'],task['plan_hash'])
        original=self.model.worker; calls=[]
        def invalid_once(goal,ident):
            calls.append(goal);plan=original(goal,ident)
            if len(calls)==1:
                plan['checks']=[{'kind':'node_syntax','path':'first.txt','expected':'invalid field'}]
            return plan
        with patch.object(self.model,'worker',side_effect=invalid_once):result=self.coord.resume(task['id'])
        self.assertEqual(result['status'],'REVIEW_REQUIRED')
        self.assertEqual(self.store.task(result['children'][0])['attempts'],2)
