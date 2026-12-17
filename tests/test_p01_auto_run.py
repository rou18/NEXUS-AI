"""SPRINT 18-B2: 총괄·팀장의 일반 업무 자동 계획 결정과 자동 실행.

자동 시작 경계:
- 새 파일만 만드는 독립 작업은 총괄이 계획을 확인하고 같은 요청에서 실행한다.
- 기존 사용자 파일 수정, 작업 폴더 밖 경로, 게시·업로드·결제·권한 같은
  고위험 요청은 사람 계획 승인을 그대로 요구한다.
- '계획만 보여줘'는 자동 실행이 아니라 사람 검토 요청이다.
"""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexus.broker import Broker
from nexus.coordinator import (Coordinator, PLAN_ONLY, auto_run_reason,
                               request_title)
from nexus.models import MockModel
from nexus.state import Blocked, Store
from nexus.workspaces import project_key


SPEC = {'project_id': 'nexus-ai', 'chapter': None, 'title': 'TEST',
        'purpose': '테스트', 'requirements': [],
        'sources': [{'path': 'dummy.md', 'sha256': 'a' * 64, 'excerpt': 'x'}],
        'source_fingerprint': 'a' * 64}


def proposal(*paths):
    paths = paths or ('first.txt', 'second.txt')
    requirements, steps = [], []
    for index, path in enumerate(paths, 1):
        requirements.append({'id': f'r{index}', 'text': f'{path} 작성'})
        steps.append({'id': f's{index}', 'title': path, 'goal': f'{path}에 내용 작성',
                      'paths': [path],
                      'checks': [{'kind': 'text_nonempty', 'path': path}],
                      'requirement_ids': [f'r{index}']})
    return {'summary': '독립 신규 파일 작성', 'requirements': requirements, 'steps': steps}


class Model(MockModel):
    config = {'mode': 'local'}

    def __init__(self, plan):
        self.plan = plan

    def planner(self, goal, project, history, task):
        return copy.deepcopy(self.plan)

    def worker(self, goal, task):
        path = next((p for step in self.plan['steps'] for p in step['paths']
                     if p in goal), self.plan['steps'][0]['paths'][0])
        return {'summary': goal,
                'actions': [{'kind': 'write', 'path': path, 'text': '내용\n'}],
                'checks': [{'kind': 'text_nonempty', 'path': path}]}


class AutoRunBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.store = Store(root / 'state')
        self.addCleanup(self.store.close)
        self.broker = Broker(root / 'work', self.store)

    def test_new_files_only_can_start_by_internal_decision(self):
        reason = auto_run_reason(proposal(), self.broker)
        self.assertIn('새 파일 2개', reason)

    def test_existing_file_keeps_human_approval(self):
        (self.broker.root / 'first.txt').write_text('사용자 파일', encoding='utf-8')
        self.assertEqual(auto_run_reason(proposal(), self.broker), '')

    def test_high_risk_request_keeps_human_approval(self):
        for goal in ('만든 사이트를 외부에 게시해', '결제 기능을 붙여',
                     '관리자 권한을 올려', '결과를 서버에 업로드해'):
            with self.subTest(goal=goal):
                self.assertEqual(auto_run_reason(proposal(), self.broker, goal), '')

    def test_high_risk_step_goal_keeps_human_approval(self):
        plan = proposal()
        plan['steps'][0]['goal'] = '만든 화면을 운영본에 배포'
        self.assertEqual(auto_run_reason(plan, self.broker), '')

    def test_invalid_plan_is_never_auto_runned(self):
        for plan in (None, {}, {'steps': []}, {'steps': 'x'}, {'steps': [{}]},
                     {'steps': [{'paths': []}]}):
            with self.subTest(plan=plan):
                self.assertEqual(auto_run_reason(plan, self.broker), '')

    def test_one_path_in_two_steps_counts_once(self):
        plan = proposal('first.txt', 'first.txt')
        self.assertIn('새 파일 1개', auto_run_reason(plan, self.broker))

    def test_plan_only_phrases_request_human_review(self):
        for text in ('계획만 보여줘', '계획 검토 후 실행해', '승인 후 실행해'):
            with self.subTest(text=text):
                self.assertRegex(text, PLAN_ONLY)
        for text in ('두 파일을 만들어줘', '이 계획을 승인할게', '계획 승인'):
            with self.subTest(text=text):
                self.assertIsNone(PLAN_ONLY.search(text))


class PlanRetryFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.store = Store(root / 'state')
        self.addCleanup(self.store.close)
        self.broker = Broker(root / 'work', self.store)
        for target, value in (('nexus.coordinator.load_project', dict(SPEC)),
                              ('nexus.coordinator.detect_stage', None)):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_retry_names_the_missing_criteria_and_repairs_instead_of_dropping_them(self):
        bad = proposal()
        # Three criteria, two steps: the third is left uncovered and cannot be
        # 'repaired' by deleting it, so the retry must name it.
        bad['requirements'].append({'id': 'r3', 'text': 'third.txt 작성'})
        coord = Coordinator(self.store, self.broker, Model(bad), auto_plan=True)
        with patch.object(coord.router, 'planner',
                          side_effect=[bad, proposal()]) as planner:
            task = coord.run('프로젝트: 두 파일을 만들어줘')
        self.assertEqual(planner.call_count, 2)
        feedback = planner.call_args.args[2]['plan_feedback']
        self.assertIn('r3', feedback)
        self.assertIn('기준 자체를 삭제하지 마세요', feedback)
        self.assertEqual(task['status'], 'BLOCKED',
                         msg=str(task.get('next_action')))

    def test_invented_auth_step_is_repaired_instead_of_blocking_an_ordinary_request(self):
        coord = Coordinator(self.store, self.broker, Model(proposal()), auto_plan=True)
        clean = proposal()
        invented = proposal()
        invented['steps'].append({'id': 's3', 'title': '인증', 'goal': '사용자 인증과 권한 관리를 구현',
                                  'paths': ['auth.txt'],
                                  'checks': [{'kind': 'text_nonempty', 'path': 'auth.txt'}],
                                  'requirement_ids': ['r1']})
        with patch.object(coord.router, 'planner', side_effect=[invented, clean]) as planner:
            task = coord.run('프로젝트: 업무를 관리하는 웹사이트를 만들어줘')
        self.assertEqual(planner.call_count, 2)
        self.assertIn('요청하지 않은 인증', planner.call_args.args[2]['plan_feedback'])
        # The ordinary request still starts; no auth feature is added and no
        # human permission approval is invented.
        self.assertEqual(task['status'], 'REVIEW_REQUIRED', msg=str(task.get('next_action')))
        self.assertNotIn('auth.txt', str(task.get('project_plan')))

    def test_request_title_strips_the_project_prefix(self):
        self.assertEqual(request_title('프로젝트: 알파'), '알파')

    def test_checkpoint_falls_back_to_task_scope_in_a_full_shared_workspace(self):
        from nexus.project import checkpoint, snapshot
        for index in range(101):
            (self.broker.root / f'old_{index}.txt').write_text('이전 작업\n', encoding='utf-8')
        with self.assertRaises(Blocked):
            snapshot(self.broker)  # the project limit itself is unchanged
        ident = self.store.create('프로젝트: first.txt를 만들어')
        task = self.store.task(ident)
        contract = {'paths': ['first.txt'], 'checks': [{'kind': 'text_nonempty',
                                                       'path': 'first.txt'}],
                     'requirements': [{'id': 'r1', 'text': 'first.txt 작성'}]}
        task.update(kind='project', contract=contract, status='RUNNING')
        self.store.save(task)
        commit = checkpoint(self.broker, ident, 'before')
        self.assertTrue(commit)
        row = self.store.db.execute(
            "SELECT data FROM events WHERE task=? AND kind='git_checkpoint' ORDER BY seq DESC",
            (ident,)).fetchone()
        self.assertEqual(json.loads(row[0])['scope'], 'task')


class AutoRunCoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.store = Store(root / 'state')
        self.addCleanup(self.store.close)
        self.broker = Broker(root / 'work', self.store)
        for target, value in (('nexus.coordinator.load_project', dict(SPEC)),
                              ('nexus.coordinator.detect_stage', None)):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _coord(self, model, *, auto_plan=True):
        return Coordinator(self.store, self.broker, model, auto_plan=auto_plan)

    def test_ordinary_project_runs_in_one_request_and_keeps_final_acceptance(self):
        coord = self._coord(Model(proposal()))
        task = coord.run('프로젝트: 두 파일을 만들어줘')
        self.assertEqual(task['status'], 'REVIEW_REQUIRED',
                         msg=str(task.get('next_action')))
        self.assertEqual(task['accepted_plan'], task['plan_hash'])
        # The project wrote inside its own folder, not the shared sandbox root.
        work = Path(task['workspace'])
        self.assertEqual(work.parent, self.broker.root / 'projects')
        self.assertEqual((work / 'first.txt').read_text(encoding='utf-8'), '내용\n')
        self.assertEqual((work / 'second.txt').read_text(encoding='utf-8'), '내용\n')
        self.assertTrue(all(row['passed'] for row in task['evidence']['project_checks']))
        # No human plan approval or per-action approval was consumed.
        self.assertEqual(self.store.db.execute(
            'SELECT count(*) FROM approvals').fetchone()[0], 0)
        self.assertEqual(self.store.db.execute(
            "SELECT count(*) FROM events WHERE task=? AND kind='human_approved'",
            (task['id'],)).fetchone()[0], 0)

    def test_auto_decision_is_recorded_with_source_and_reason(self):
        coord = self._coord(Model(proposal()))
        task = coord.run('프로젝트: 두 파일을 만들어줘')
        rows = self.store.db.execute(
            "SELECT data FROM events WHERE task=? AND kind='project_plan_auto_accepted'",
            (task['id'],)).fetchall()
        self.assertEqual(len(rows), 1)
        data = json.loads(rows[0][0])
        self.assertEqual(data['source'], 'coordinator')
        self.assertEqual(data['hash'], task['plan_hash'])
        self.assertIn('새 파일 2개', data['reason'])

    def test_plan_only_request_keeps_the_human_plan_review(self):
        coord = self._coord(Model(proposal()))
        task = coord.run('프로젝트: 두 파일을 만들어줘, 계획만 보여줘')
        self.assertEqual(task['status'], 'PLAN_REVIEW')
        self.assertEqual(list(self.broker.root.iterdir()), [])
        accepted = coord.accept_plan(task['id'], task['plan_hash'])
        self.assertEqual(accepted['status'], 'READY')
        done = coord.resume(task['id'])
        self.assertEqual(done['status'], 'REVIEW_REQUIRED')
        self.assertTrue((Path(done['workspace']) / 'first.txt').exists())

    def test_existing_user_file_keeps_the_human_approval(self):
        # A file already in the project's own folder is the user's; it must not be
        # overwritten by an automatic start.
        target = self.broker.root / 'projects' / project_key('프로젝트: 두 파일을 만들어줘') / 'first.txt'
        target.parent.mkdir(parents=True)
        target.write_text('사용자 파일', encoding='utf-8')
        coord = self._coord(Model(proposal()))
        task = coord.run('프로젝트: 두 파일을 만들어줘')
        self.assertEqual(task['status'], 'PLAN_REVIEW')
        self.assertEqual(target.read_text(encoding='utf-8'), '사용자 파일')
        self.assertFalse((target.parent / 'second.txt').exists())

    def test_publication_request_keeps_the_human_approval(self):
        coord = self._coord(Model(proposal()))
        task = coord.run('프로젝트: 만든 파일을 외부에 업로드해')
        self.assertEqual(task['status'], 'PLAN_REVIEW')
        self.assertEqual(list(self.broker.root.iterdir()), [])

    def test_library_default_keeps_the_human_plan_approval(self):
        coord = self._coord(Model(proposal()), auto_plan=False)
        task = coord.run('프로젝트: 두 파일을 만들어줘')
        self.assertEqual(task['status'], 'PLAN_REVIEW')
        self.assertEqual(list(self.broker.root.iterdir()), [])

    def test_failed_step_stops_auto_run_and_retry_keeps_completed_step(self):
        class OnceFailing(Model):
            def __init__(self, plan):
                super().__init__(plan)
                self.failed = False

            def worker(self, goal, task):
                if 'second.txt' in goal and not self.failed:
                    self.failed = True
                    return {'summary': goal,
                            'actions': [{'kind': 'write', 'path': 'second.txt',
                                         'text': ' '}],
                            'checks': [{'kind': 'text_nonempty',
                                        'path': 'second.txt'}]}
                return super().worker(goal, task)

        coord = self._coord(OnceFailing(proposal()))
        task = coord.run('프로젝트: 두 파일을 만들어줘')
        self.assertEqual(task['status'], 'BLOCKED')
        self.assertEqual(task['step_cursor'], 1)
        self.assertEqual(task['accepted_plan'], task['plan_hash'])
        first_child = task['children'][0]
        first = self.store.task(first_child)
        self.assertEqual(first['status'], 'COMPLETED')
        retried = coord.retry_failed_step(task['id'])
        self.assertEqual(retried['status'], 'READY')
        done = coord.resume(task['id'])
        self.assertEqual(done['status'], 'REVIEW_REQUIRED')
        self.assertEqual(done['children'][0], first_child)
        self.assertEqual((Path(done['workspace']) / 'second.txt').read_text(encoding='utf-8'),
                         '내용\n')


if __name__ == '__main__':
    unittest.main()
