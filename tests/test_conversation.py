import copy
import unittest
from unittest.mock import patch
try:  # discover puts tests/ on sys.path; a single module target does not
    import test_coordinator as fixtures
except ImportError:  # pragma: no cover
    from tests import test_coordinator as fixtures


class ConversationTests(unittest.TestCase):
    setUp=fixtures.CoordinatorTests.setUp

    def test_natural_language_blog_request_runs_blog_team_without_cli_options(self):
        fake = {'dossier': {'id': 'd1'},
                'manuscript': {'id': 'm1', 'title': '재택근무 생산성: 실무 가이드'},
                'artifact': {'path': 'blog/post-aaaaaaaaaaaa.md', 'sha256': 'a' * 64},
                'publish_draft': {'json_path': 'publish/post-aaaaaaaaaaaa.json',
                                  'json_sha256': 'b' * 64,
                                  'preview_path': 'publish/post-aaaaaaaaaaaa.html',
                                  'preview_sha256': 'c' * 64, 'status': 'DRAFT_NOT_PUBLISHED'},
                'qa_review': {'id': 'q1', 'words': 520, 'source_count': 5,
                              'verified_quotes': [{'citation': 1}]},
                'status': 'DRAFT_READY_FOR_HUMAN_APPROVAL'}
        with patch('nexus.blog_live.run_blog_topic_workflow', return_value=fake) as run:
            answer = self.coord.message('블로그팀이 재택근무 생산성 주제로 글 써줘')
        self.assertEqual(answer['status'], 'REVIEW_REQUIRED')
        self.assertEqual(run.call_args.kwargs['topic'], '재택근무 생산성')
        self.assertEqual(run.call_args.kwargs['workspace_root'], self.coord.broker.root)
        self.assertIn('실제 게시는 사람 승인 전', answer['message'])
        self.assertIn('blog/post-', answer['message'])
        task = self.store.task(answer['task_id'])
        self.assertEqual(task['blog']['status'], 'DRAFT_READY_FOR_HUMAN_APPROVAL')
        self.assertEqual(len(task['result_files']), 3)

    def test_chat_fills_real_editor_and_reports_approval_requirement(self):
        ident = self.store.create('블로그 원고: 테스트')
        task = self.store.task(ident)
        task.update(status='REVIEW_REQUIRED', next_action='검토 대기',
                    blog={'topic': '테스트', 'draft': 'publish/post-aaaaaaaaaaaa.json'})
        self.store.save(task)
        evidence = {'status': 'EDITOR_FILLED_NOT_PUBLISHED',
                    'editor_url': 'https://playground.wordpress.net/',
                    'draft_path': 'publish/post-aaaaaaaaaaaa.json',
                    'approval_id': 'a' * 32, 'publish_clicked': False,
                    'screenshots': [{'sha256': 'b' * 64}]}
        with patch('nexus.blog_editor.fill_editor', return_value=evidence) as fill:
            answer = self.coord.message('블로그 편집기에 초안 넣어줘')
        self.assertEqual(answer['status'], 'REVIEW_REQUIRED')
        self.assertEqual(fill.call_args.kwargs['project_id'], ident)
        self.assertEqual(fill.call_args.kwargs['draft_path'], 'publish/post-aaaaaaaaaaaa.json')
        self.assertIn('승인 ID: ' + 'a' * 32, answer['message'])
        self.assertIn('approve', answer['message'])
        self.assertIn('blog-editor-publish', answer['message'])
        self.assertEqual(self.store.task(ident)['editor']['status'],
                         'EDITOR_FILLED_NOT_PUBLISHED')

    def test_editor_request_without_a_blog_draft_does_not_open_browser(self):
        with patch('nexus.blog_editor.fill_editor') as fill:
            answer = self.coord.message('블로그 편집기에 초안 넣어줘')
        self.assertEqual(answer['status'], 'NEEDS_INPUT')
        self.assertIn('게시 초안', answer['message'])
        fill.assert_not_called()

    def test_blog_request_without_topic_asks_and_does_not_start_work(self):
        with patch('nexus.blog_live.run_blog_topic_workflow') as run:
            answer = self.coord.message('블로그 글 좀 써줘')
        self.assertEqual(answer['status'], 'NEEDS_INPUT')
        self.assertIn('주제', answer['message'])
        run.assert_not_called()

    def test_explicit_one_step_request_rejects_multistep_and_retries_with_feedback(self):
        first = fixtures.proposal()
        combined = copy.deepcopy(first)
        a, b = combined['steps']
        a['paths'] += b['paths']
        a['checks'] += b['checks']
        a['requirement_ids'] += b['requirement_ids']
        combined['steps'] = [a]
        with patch.object(self.model, 'planner', side_effect=[first, combined]) as planner:
            task = self.coord.run('프로젝트: 두 파일을 한 단계로 만들어줘')
        self.assertEqual(task['status'], 'PLAN_REVIEW')
        self.assertEqual(task['project_plan'], combined)
        self.assertIn('한 단계', planner.call_args.args[2]['plan_feedback'])

    def test_planner_cannot_offer_prompt_placeholder_as_acceptance(self):
        sample = fixtures.proposal()
        sample['requirements'][0]['text'] = 'specific user acceptance criterion'
        with patch.object(self.model, 'planner', return_value=sample) as planner:
            task = self.coord.run('프로젝트: 두 파일을 만들어줘')
        self.assertEqual(task['status'], 'BLOCKED')
        self.assertIsNone(task['project_plan'])
        self.assertEqual(planner.call_count, 2)

    def test_constraint_hints_exclude_reference_files_and_do_not_force_multistep_requests(self):
        from nexus.coordinator import planner_constraints
        req = '한 단계로 old.mjs를 참고해 office/a.mjs와 office/a.spec.mjs만 만든다. node:test를 써.'
        self.assertEqual(planner_constraints(req)['requested_js_checks'], {'office/a.mjs':'node_syntax','office/a.spec.mjs':'node_test'})
        for req in ('11단계로 나눠', '1단계에서 개발하고 2단계에서 검토해', '한 단계로 만들지 말고 역할별로 나눠'):
            self.assertEqual(planner_constraints(req), {})

    def test_product_question_is_answered_offline_and_preserves_review_offer(self):
        from nexus.state import Blocked
        first = self.coord.message('프로젝트: 두 파일을 만들어')
        self.coord.message('계획 승인')
        self.coord.message('계속')
        task = self.store.task(first['task_id'])
        offer = self.coord._session(None)['offered_result_hash']
        with patch.object(self.model, 'conversation', side_effect=Blocked('offline'), create=True):
            answer = self.coord.message('사무실이 완성된거야? 에이전트 아래 여러 AI들을 동시에 사용하며 협업하는 시스템이 완성된거야?')
        self.assertEqual(answer['status'], 'CHAT')
        self.assertIn('미완성', answer['message'])
        self.assertIn('2/2', answer['message'])
        self.assertIn('first.txt', answer['message'])
        self.assertIn('팀 실행은 0건', answer['message'])
        self.assertIn('검토', answer['message'])
        self.assertNotIn('완료 확인이라고 입력', answer['message'])
        self.assertEqual(self.store.task(first['task_id']), task)
        self.assertEqual(self.coord._session(None)['offered_result_hash'], offer)

    def test_staffing_answer_uses_latest_run_for_current_task_and_distinct_people(self):
        start = self.coord.message('프로젝트: 두 파일을 만들어')
        ident = start['task_id']
        for task, run, people in ((ident, 'before',['lead','qa']),('unrelated', 'other',['lead']),
                                  (ident, 'latest',['lead','data','ui','qa','lead','qa'])):
            for member in people:
                self.store.event(task, 'team_activity', {'run_id':run,'agent_id':member})
        with patch.dict(self.model.config, team_development=True):
            answer = self.coord.message('팀장이 파트별 인원을 어떻게 정해?')
        self.assertIn('필요한 역할과 인원', answer['message'])
        self.assertIn('팀 실행은 2건', answer['message'])
        self.assertIn('포함해 4명', answer['message'])

    def test_inferred_capability_uses_product_facts_without_running_any_action(self):
        with patch.object(self.model, 'conversation', return_value={'intent':'capability', 'reply':'모두 완료됐습니다.'}, create=True):
            answer = self.coord.message('어떤 식으로 서로 일을 나누는지 설명해 줄래?')
        self.assertEqual(answer['status'], 'CHAT')
        self.assertIn('미완성', answer['message'])
        self.assertNotIn('모두 완료', answer['message'])
        self.assertNotIn('task_id', answer)

    def test_capability_question_matcher_leaves_work_requests_to_router(self):
        from nexus.conversation import command_for
        for request in ('사무실이 완성됐어?', '여러 AI가 함께 일할 수 있나요?', 'NEXUS 에이전트는 동시에 작동해?'):
            self.assertEqual(command_for(request), '시스템 기능')
        for request in ('사무실 만들어 줄래?', '여러 AI가 협업해서 구현해', '사무실이 완성됐어? 아직이면 만들어줘', 'note.txt에 사무실이 완성됐어? 라고 적어줘'):
            self.assertIsNone(command_for(request))
        # "지금 무엇을 할 수 있어?" used to reach the local model and answer
        # from the previous blocked task instead of the feature registry.
        self.assertEqual(command_for('지금 무엇을 할 수 있어?'), '시스템 기능')
        self.assertEqual(command_for('어떤 기능이 있어?'), '시스템 기능')

    def test_full_work_report_is_read_only_and_does_not_create_a_project(self):
        from nexus.conversation import command_for
        self.assertEqual(
            command_for('지금까지 내가 각 팀에 지시한 모든 업무를 확인해줘. '
                        '완료된 업무와 실패한 업무를 구분해줘.'), '전체 업무 보고')
        self.assertIsNone(command_for('note.txt에 전체 업무 보고라고 적어줘'))
        answer = self.coord.message(
            '지금까지 내가 각 팀에 지시한 모든 업무를 확인해줘. '
            '완료된 업무와 실패한 업무를 구분하고 실패 원인을 알려줘.')
        self.assertEqual(answer['status'], 'CHAT')
        self.assertNotIn('task_id', answer)
        self.assertIn('작업 0건', answer['message'])

    def test_investment_report_question_reads_the_stored_report(self):
        request = ('투자팀의 비트코인 90일 가격 데이터 분석 보고서를 확인하고, '
                   '데이터 출처와 QA팀 검수 결과를 확인합니다.')
        from nexus.conversation import command_for
        self.assertEqual(command_for(request), '투자 보고 확인')
        answer = self.coord.message(request)
        self.assertEqual(answer['status'], 'NEEDS_INPUT')
        self.assertNotIn('task_id', answer)
        self.assertIn('투자 분석 보고서가 없습니다', answer['message'])

    def test_organization_question_describes_the_real_37_profiles(self):
        from nexus.conversation import command_for
        request = '지금 현재 조직 구성과 각 팀이 할 수 있는 업무를 설명해줘'
        self.assertEqual(command_for(request), '조직 구성')
        answer = self.coord.message(request)
        self.assertEqual(answer['status'], 'CHAT')
        self.assertNotIn('task_id', answer)
        self.assertIn('총 37명', answer['message'])
        self.assertIn('T6 투자', answer['message'])
        self.assertIn('T2 개발', answer['message'])

    def test_explicit_and_semantic_team_reviews_preserve_active_plan(self):
        first = self.coord.message('프로젝트: 두 파일을 만들어')
        ident = first['task_id']
        self.coord.message('계획 승인')
        initial = self.store.task(ident)
        sample = {'run_id':'review-sample','synthesis':'두 관점의 검토 의견','status':'REVIEWED'}
        with patch('nexus.team_entry.run_review', return_value=sample) as review:
            answer = self.coord.message('팀으로 검토해줘')
            self.assertIn('두 관점의 검토 의견', answer['message'])
            with patch.object(self.model, 'conversation', return_value={'intent':'team_review', 'reply':'검토할게요'}, create=True):
                answer = self.coord.message('이 설계를 여러 관점에서 나누어 검토해 줄래?')
            self.assertEqual(review.call_count, 2)
            self.assertEqual(review.call_args.args[1]['id'], ident)
            self.assertEqual(answer['task_id'], ident)
            self.assertEqual(answer['status'], 'CHAT')
        self.assertEqual(self.store.task(ident), initial)
        self.assertEqual(self.store.task(ident)['accepted_plan'], initial['plan_hash'])

    def test_review_and_finish_keeps_prior_task_and_does_not_claim_completion(self):
        first = self.coord.message('프로젝트: 두 파일을 만들어')
        self.coord.message('계획 승인')
        self.coord.message('계속')
        initial = self.store.task(first['task_id'])
        sample = {'run_id':'review-sample','synthesis':'검토 결과','status':'REVIEWED'}
        with patch('nexus.team_entry.run_review', return_value=sample) as review:
            answer = self.coord.message('너가 검토해 그리고 완성해')
        self.assertIn('구현과 완료 처리는 별도', answer['message'])
        self.assertEqual(review.call_args.args[1]['id'], first['task_id'])
        self.assertEqual(self.store.task(first['task_id']), initial)
        self.assertEqual(answer['task_id'], first['task_id'])

    def test_blocked_and_stopped_team_review_never_print_success(self):
        from nexus.conversation import review_reply
        for status in ('BLOCKED', 'STOPPED'):
            receipt = {'run_id':'run-x','status':status,'synthesis':None,'dispatch':None,
                       'agents':[{'error':'검증 중단'}], 'lead':None}
            seen, reply = review_reply(receipt)
            self.assertEqual(seen, status)
            self.assertIn('검증 중단', reply)
            self.assertNotIn('팀 검토 의견', reply)
    def test_natural_status_and_resume_keep_the_existing_project(self):
        response=self.coord.message('프로젝트: 두 파일을 만들어')
        ident=response['task_id'];before=self.store.db.execute('select count(*) from tasks').fetchone()[0]
        result=self.coord.message('지금 어디까지 했어?')
        self.assertEqual(result['task_id'],ident);self.assertEqual(result['status'],'PLAN_REVIEW')
        self.assertEqual(self.store.db.execute('select count(*) from tasks').fetchone()[0],before)
        self.coord.message('이 계획을 승인할게')
        result=self.coord.message('하던 것 마저 해줘')
        self.assertEqual(result['task_id'],ident);self.assertEqual(result['status'],'REVIEW_REQUIRED')

    def test_question_uses_local_dialogue_without_creating_a_task_or_changing_approval(self):
        result=self.coord.message('프로젝트: 두 파일을 만들어');ident=result['task_id']
        before=copy.deepcopy(self.store.task(ident))
        with patch.object(self.model,'conversation',return_value={'intent':'chat','reply':'아직 계획 확인을 기다리고 있습니다.'},create=True) as dialogue:
            answer=self.coord.message('왜 아직 파일이 안 만들어졌는지 설명해줘')
        self.assertEqual(answer['status'],'CHAT');self.assertEqual(answer['task_id'],ident)
        self.assertEqual(self.store.task(ident),before)
        self.assertEqual(dialogue.call_args.args[2]['status'],'PLAN_REVIEW')

    def test_model_cannot_turn_ambiguous_agreement_into_approval(self):
        result=self.coord.message('프로젝트: 두 파일을 만들어');ident=result['task_id']
        with patch.object(self.model,'conversation',return_value={'intent':'approve','reply':'done'},create=True):
            answer=self.coord.message('응 좋아')
        self.assertEqual(answer['status'],'BLOCKED')
        self.assertEqual(self.store.task(ident)['status'],'PLAN_REVIEW')

    def test_dialogue_failure_preserves_active_task(self):
        from nexus.state import Blocked
        result=self.coord.message('프로젝트: 두 파일을 만들어')
        count=self.store.db.execute('select count(*) from tasks').fetchone()[0]
        with patch.object(self.model,'conversation',side_effect=Blocked('local unavailable'),create=True):
            answer=self.coord.message('지금 가능한 일들을 설명해줘')
        self.assertEqual(answer['status'],'BLOCKED');self.assertEqual(answer['task_id'],result['task_id'])
        self.assertEqual(self.store.db.execute('select count(*) from tasks').fetchone()[0],count)

    def test_stop_is_immediate_and_quoted_or_negated_stop_is_not_a_command(self):
        from nexus.conversation import command_for
        for text in ('그만해','지금 당장 멈춰!','중단해줘'):
            self.assertEqual(command_for(text),'중단')
        for text in ('중단하지 마','ready.txt에 중단이라고 써','중단이라는 말이 무슨 뜻이야?','"계획 승인"'):
            self.assertIsNone(command_for(text))
        with self.store.lock('conversation.lock'):
            answer=self.coord.message('지금 당장 멈춰!')
        self.assertEqual(answer['status'],'STOPPED')

    def test_repeated_chapter_start_reuses_existing_plan(self):
        from nexus.project_spec import load_project
        spec=load_project('CH02')
        with patch('nexus.coordinator.load_project',return_value=spec):
            first=self.coord.message('파트2 시작해')
            second=self.coord.message('2파트 시작해')
        self.assertEqual(first['task_id'],second['task_id'])
        self.assertEqual(second['status'],'PLAN_REVIEW')

    def test_new_natural_task_keeps_project_intent_after_planner_outage(self):
        from nexus.state import Blocked
        with patch.object(self.model,'conversation',return_value={'intent':'task','reply':'계획을 세우겠습니다.'},create=True),patch.object(self.model,'planner',side_effect=[Blocked('offline'),fixtures.proposal()]) as planner:
            first=self.coord.message('계산기를 만들어줘')
            self.assertEqual(first['status'],'BLOCKED')
            second=self.coord.message('계속해줘')
        self.assertEqual(second['task_id'],first['task_id'])
        self.assertEqual(second['status'],'PLAN_REVIEW')
        self.assertEqual(planner.call_count,2)
        self.assertEqual(planner.call_args.args[0],'계산기를 만들어줘')

    def test_inferred_resume_cannot_approve_an_unapproved_plan(self):
        first=self.coord.message('프로젝트: 두 파일을 만들어')
        with patch.object(self.model,'conversation',return_value={'intent':'resume','reply':'이어서 진행 요청입니다.'},create=True):
            result=self.coord.message('아까 하던 작업을 그대로 이어서 진행해 줄래?')
        self.assertEqual(result['task_id'],first['task_id']);self.assertEqual(result['status'],'PLAN_REVIEW')
        self.assertFalse(self.store.task(first['task_id']).get('accepted_plan'))
        self.assertEqual(list(self.broker.root.iterdir()),[])
