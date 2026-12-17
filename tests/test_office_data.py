"""AI 사무실 데이터: 실제 실행 기록만으로 37명·승인·성장·사용량을 표시한다."""
import json
import tempfile
import time
import unittest
from pathlib import Path

from nexus import office_data
from nexus.organization import ensure_schema, propose_growth, review_growth
from nexus.state import Store


class OfficeSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / 'state')
        self.addCleanup(self.store.close)
        ensure_schema(self.store)

    def test_snapshot_reports_only_recorded_activity(self):
        task = self.store.create('블로그 원고 작성')
        self.store.event(task, 'team_activity', {
            'run_id': task, 'agent_id': task + ':T3-3', 'role': 'T3-3',
            'role_label': '콘텐츠 작성', 'model': 'local_general',
            'status': 'running', 'assignment': 'write: 콘텐츠 작성',
            'detail': '원고 작성 중'})
        self.store.event(task, 'local_result', {'role': 'blog_writer', 'model': 'qwen3:8b',
                                                'prompt_tokens': 120, 'output_tokens': 300,
                                                'elapsed_ms': 900})
        self.store.event(task, 'local_result', {'role': 'blog_factcheck',
                                                'model': 'qwen3:8b'})
        self.store.event(task, 't4_blog_factcheck_rejected',
                         {'reasons': ['본문에 출처 인용이 없습니다']})
        view = office_data.snapshot(self.store)
        self.assertEqual(view['summary']['agents'], 37)
        self.assertEqual(view['summary']['head'], 1)
        self.assertEqual(view['summary']['leads'], 6)
        self.assertEqual(view['summary']['members'], 30)
        self.assertEqual(view['usage']['local']['calls'], 2)
        self.assertEqual(view['usage']['local']['prompt_tokens'], 120)
        self.assertEqual(view['usage']['local']['output_tokens'], 300)
        self.assertEqual(view['usage']['local']['measured_calls'], 2)
        self.assertEqual(view['errors'][0]['kind'], 't4_blog_factcheck_rejected')
        self.assertFalse(view['stopped'])
        writer = next(row for row in view['agents'] if row['id'] == 'T3-3')
        self.assertEqual(writer['state'], 'running')
        self.assertEqual(writer['last_activity']['detail'], '원고 작성 중')
        # Nothing invented for agents with no record.
        idle = next(row for row in view['agents'] if row['id'] == 'T6-1')
        self.assertEqual(idle['state'], 'idle')
        self.assertIsNone(idle['current'])

    def test_workforce_run_is_visible_as_running(self):
        # A real workforce run leaves task['status'] at PLANNED and records
        # RUNNING only in task['workforce']; the office must still show it.
        task = self.store.create('유튜브 대본')
        data = self.store.task(task)
        data.update(workspace=str(self.store.root.parent / 'work'), provider='local',
                    kind='workforce',
                    workforce={'kind': 'youtube', 'status': 'RUNNING', 'steps': [
                        {'id': 'research', 'owner': 'T1-2', 'purpose': '조사',
                         'depends_on': [], 'status': 'PENDING'}]})
        self.store.save(data)
        self.store.event(task, 'team_activity', {
            'run_id': task, 'agent_id': task + ':T1-2', 'role': 'T1-2',
            'role_label': '유튜브 리서처', 'model': 'local_general',
            'status': 'assigned', 'assignment': 'research: 시장·트렌드 조사',
            'detail': '배정'})
        view = office_data.snapshot(self.store)
        self.assertEqual(view['summary']['running_tasks'], 1)
        agent = next(row for row in view['agents'] if row['id'] == 'T1-2')
        self.assertEqual(agent['state'], 'queued')
        data['workforce']['status'] = 'COMPLETED'
        self.store.save(data)
        self.assertEqual(office_data.snapshot(self.store)['summary']['running_tasks'], 0)

    def test_stop_approvals_growth_and_deliverables_are_reflected(self):
        candidate = propose_growth(self.store, team_id='T3', agent_id='T3-3',
                                   kind='skill', name='테스트 규범',
                                   content='출처를 모두 인용한다', source='unit')
        review_growth(self.store, candidate['id'], approved=True,
                      qa_evidence='독립 QA 통과')
        approval = self.store.request_approval('task1', {'kind': 'blog_editor_fill'})
        self.store.approve(approval, ttl=600)
        task = self.store.create('산출물 작업')
        data = self.store.task(task)
        data['result_files'] = {'blog/post-aaaaaaaaaaaa.md': 'a' * 64}
        self.store.save(data)
        self.store.stop()
        view = office_data.snapshot(self.store)
        self.assertTrue(view['stopped'])
        self.assertEqual(view['approvals']['pending'], 1)
        self.assertEqual(view['approvals']['actionable'], 1)
        self.assertEqual(view['summary']['growth_candidates'], 0)
        self.assertEqual(view['teams']['T3']['approved'], 1)
        self.assertEqual(view['deliverables'], {'blog/post-aaaaaaaaaaaa.md': 'a' * 64})
        line = office_data.ops_line(self.store.root)
        self.assertIn('STOP 중단됨', line)
        self.assertIn('승인 대기 1', line)
        self.assertIn('성장 후보 0', line)
        self.assertIn('차단 0', line)

    def test_approval_rows_use_real_owner_and_never_manual_review(self):
        task = self.store.create('실제 승인 카드')
        data = self.store.task(task)
        data['status'] = 'RUNNING'
        data['workforce'] = {'status': 'RUNNING', 'steps': [
            {'id': 'approve', 'owner': 'T3-3', 'purpose': '게시 승인',
             'status': 'RUNNING', 'depends_on': []}]}
        self.store.save(data)
        approval = self.store.request_approval(task, {'kind': 'blog_editor_fill'})
        with self.store.db:
            self.store.db.execute('UPDATE approvals SET expires=? WHERE id=?',
                                  (time.time() + 600, approval))
        view = office_data.snapshot(self.store)
        row = view['approvals']['rows'][0]
        self.assertEqual(row['id'], approval)
        self.assertEqual(row['owner'], 'T3-3')
        self.assertEqual(row['kind'], 'blog_editor_fill')
        self.assertEqual(row['status'], '승인 대기')
        self.assertEqual(view['approvals']['pending'], 1)
        self.assertEqual(view['approvals']['actionable'], 1)
        with self.store.db:
            self.store.db.execute('UPDATE approvals SET used=1 WHERE id=?', (approval,))
        done = office_data.snapshot(self.store)['approvals']['rows'][0]
        self.assertEqual(done['status'], '승인 완료')

    def test_stale_running_activity_is_not_shown_as_live_work(self):
        task = self.store.create('오래된 실행')
        self.store.event(task, 'team_activity', {
            'run_id': task, 'agent_id': task + ':T1-3', 'role': 'T1-3',
            'role_label': '영상 제작', 'model': 'local_general',
            'status': 'running', 'assignment': 'media: 영상 제작', 'detail': '렌더링'})
        with self.store.db:
            self.store.db.execute('UPDATE events SET at=? WHERE kind=?',
                                  (time.time() - 3600, 'team_activity'))
        view = office_data.snapshot(self.store)
        row = next(item for item in view['agents'] if item['id'] == 'T1-3')
        self.assertEqual(row['state'], 'unconfirmed')

    def test_queue_lease_and_actual_model_stay_distinct_from_policy(self):
        from nexus import workforce
        task = self.store.create('실시간 운영')
        data = self.store.task(task)
        data['status'] = 'RUNNING'
        data['workforce'] = {'status': 'RUNNING', 'priority': 'user', 'attempts': 2,
                             'steps': [{'id': 'write', 'owner': 'T3-3',
                                        'purpose': '원고 작성', 'status': 'PENDING',
                                        'depends_on': []}]}
        self.store.save(data)
        self.store.event(task, 'team_activity', {
            'run_id': task, 'agent_id': task + ':T3-3', 'role': 'T3-3',
            'model': 'local_general', 'model_actual': 'qwen3:8b',
            'status': 'assigned', 'step': 'write'})
        self.store.event(task, 'local_result', {'role': 'blog_writer',
                                                'model': 'qwen3:8b'})
        workforce._claim_run(self.store, task, note='office test')
        view = office_data.snapshot(self.store)
        writer = next(row for row in view['agents'] if row['id'] == 'T3-3')
        self.assertEqual(writer['state'], 'queued')
        self.assertEqual(writer['model_policy'], 'local_general')
        self.assertEqual(writer['model_actual'], 'qwen3:8b')
        self.assertNotEqual(writer['model_policy'], writer['model_actual'])
        self.assertEqual(view['queue'][0]['priority'], 'user')
        self.assertEqual(view['queue'][0]['owner'], 'T3-3')
        self.assertEqual(view['runs'][0]['status'], 'RUNNING')
        self.assertGreaterEqual(view['runs'][0]['fence'], 1)

    def test_blocked_task_is_not_shown_as_queued_work(self):
        # A real sprint-9 workforce run blocked on T4 and the office still showed
        # T3-1 as '실행 대기' with five queued steps, implying work in flight.
        task = self.store.create('블로그 원고 작성')
        data = self.store.task(task)
        data['status'] = 'BLOCKED'
        data['workforce'] = {'status': 'BLOCKED', 'priority': 'user',
                             'steps': [{'id': 'write', 'owner': 'T3-3',
                                        'purpose': '원고 작성', 'status': 'PENDING',
                                        'depends_on': []}]}
        self.store.save(data)
        self.store.event(task, 'team_activity', {
            'run_id': task, 'agent_id': task + ':T3-3', 'role': 'T3-3',
            'model': 'local_general', 'model_actual': 'qwen3:8b',
            'status': 'assigned', 'step': 'write'})
        view = office_data.snapshot(self.store)
        writer = next(row for row in view['agents'] if row['id'] == 'T3-3')
        self.assertEqual(writer['state'], 'blocked')
        self.assertEqual(writer['current']['task_status'], 'BLOCKED')
        self.assertEqual(view['summary']['queued_steps'], 0)
        self.assertEqual(view['summary']['blocked_steps'], 1)
        self.assertEqual(view['queue'][0]['task_status'], 'BLOCKED')
        self.assertFalse(any(row['state'] == 'running' for row in view['agents']))
        line = office_data.ops_line(self.store.root)
        self.assertIn('대기 0', line)
        self.assertIn('차단 1', line)

    def test_unknown_publish_intent_is_surfaced(self):
        task = self.store.create('게시 안전성')
        action = {'kind': 'blog_publish', 'draft': 'publish/a.json', 'draft_sha256': 'a' * 64}
        intent = self.store.reserve_editor_intent(task, action)
        self.store.start_publish_intent(intent['id'])
        self.store.fail_publish_intent(intent['id'], status='UNKNOWN', error='응답 유실')
        view = office_data.snapshot(self.store)
        self.assertEqual(view['intents']['counts']['UNKNOWN'], 1)
        self.assertEqual(view['intents']['open'][0]['id'], intent['id'])
        self.assertIn('게시 UNKNOWN 1', office_data.ops_line(self.store))


if __name__ == '__main__':
    unittest.main()
