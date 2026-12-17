"""SPRINT 33: work-stage truth, queue rank and the mock Discord bridge."""
import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path

from nexus import discord_ops, office_data
from nexus.discord_ops import DiscordOps, MockTransport, WebhookTransport
from nexus.organization import ensure_schema
from nexus.state import Blocked, Store
from nexus.task_board import Board


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / 'state')
        self.addCleanup(self.store.close)
        ensure_schema(self.store)

    def _task(self, **workforce):
        task = self.store.create('운영 업무')
        data = self.store.task(task)
        data.update(kind='workforce', status=workforce.pop('status', 'RUNNING'),
                    workforce=dict(workforce))
        self.store.save(data)
        return task, data

    def test_stage_owner_and_queue_rank_come_from_stored_steps(self):
        task, _data = self._task(
            status='RUNNING', priority='user',
            steps=[
                {'id': 'research', 'owner': 'T3-2', 'purpose': '자료 조사',
                 'status': 'COMPLETED', 'depends_on': []},
                {'id': 'write', 'owner': 'T3-3', 'purpose': '원고 작성',
                 'status': 'PENDING', 'depends_on': ['research', 'outline']},
            ])
        view = office_data.snapshot(self.store)
        self.assertEqual(view['stages'], {'진행': 1})
        row = view['tasks'][0]
        self.assertEqual(row['id'], task)
        self.assertEqual(row['stage'], '진행')
        self.assertEqual(row['owner'], 'T3-3')
        self.assertEqual(row['step'], 'write')
        self.assertEqual(row['queue_position'], 1)
        item = view['queue'][0]
        self.assertEqual(item['position'], 1)
        self.assertEqual(item['blocked_by'], ['outline'])
        self.assertIn('선행 단계 대기', item['start_hint'])
        self.assertEqual(item['priority'], 'user')

    def test_blocked_task_shows_reason_and_next_action(self):
        task, _data = self._task(
            status='BLOCKED', priority='user',
            steps=[{'id': 'write', 'owner': 'T3-3', 'purpose': '원고 작성',
                    'status': 'PENDING', 'depends_on': []}])
        self.store.event(task, 't4_blog_factcheck_rejected',
                         {'reasons': ['본문에 출처 인용이 없습니다']})
        view = office_data.snapshot(self.store)
        row = next(item for item in view['tasks'] if item['id'] == task)
        self.assertEqual(row['stage'], '차단')
        self.assertEqual(row['blocked_reason'], '본문에 출처 인용이 없습니다')
        self.assertIn('사람', row['next_action'])
        self.assertEqual(view['queue'][0]['start_hint'], '사람 재개 필요')

    def test_review_and_done_stages_are_distinct(self):
        review, data = self._task(status='RUNNING', steps=[])
        data['workforce'] = {'status': 'REVIEW_REQUIRED', 'steps': []}
        self.store.save(data)
        done, data = self._task(status='COMPLETED', steps=[])
        view = office_data.snapshot(self.store)
        stages = {row['id']: row['stage'] for row in view['tasks']}
        self.assertEqual(stages[review], '검수')
        self.assertEqual(stages[done], '완료')
        self.assertEqual(view['stages'], {'검수': 1, '완료': 1})

    def test_pending_approval_is_attached_to_the_exact_task(self):
        task, data = self._task(
            status='RUNNING', steps=[{'id': 'publish', 'owner': 'T3-3',
                                      'purpose': '게시 승인', 'status': 'RUNNING',
                                      'depends_on': []}])
        approval = self.store.request_approval(task, {'kind': 'blog_publish'})
        with self.store.db:
            self.store.db.execute('UPDATE approvals SET expires=? WHERE id=?',
                                  (time.time() + 600, approval))
        view = office_data.snapshot(self.store)
        row = next(item for item in view['tasks'] if item['id'] == task)
        self.assertEqual(row['approvals'][0]['id'], approval)
        self.assertEqual(row['approvals'][0]['kind'], 'blog_publish')
        self.assertGreater(row['approvals'][0]['remaining'], 500)
        self.assertEqual(view['tasks'][0]['stage'], '진행')


class DiscordTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.board = Board(self.root / 'board.db')
        self.addCleanup(self.board.close)
        self.store = Store(self.root / 'state')
        self.addCleanup(self.store.close)
        ensure_schema(self.store)
        self.transport = MockTransport()
        self.ops = DiscordOps(self.board, self.store, self.transport,
                              self.root / 'work')

    def _accept(self, message_id='m1'):
        return self.ops.handle('업무접수 개발 | 지출 앱 점검 | 실제 실행 후 해시 보고 | 높음',
                               message_id=message_id, channel='#ops')

    def _file(self, relative, data=b'x'):
        target = self.root / 'work' / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    def _reviewed(self, ident, relative, digest):
        with self.board.db:
            self.board.db.execute(
                'UPDATE execution SET files=?, hashes=?, engine_status=? WHERE task=?',
                (json.dumps([relative]), json.dumps({relative: digest}),
                 'REVIEW_REQUIRED', ident))

    def test_accept_registers_one_task_and_retry_reuses_it(self):
        first = self._accept()
        self.assertTrue(first['ok'])
        self.assertIn('접수 #1', first['text'])
        task = self.board.get(1)
        self.assertEqual(task['team'], 'dev')
        self.assertEqual(task['status'], '대기')
        self.assertEqual(task['priority'], '높음')
        self.assertIsNotNone(self.board.execution(1))
        second = self._accept()
        self.assertTrue(second['data']['replayed'])
        self.assertEqual(len(self.board.tasks()), 1)
        self.assertEqual(len(self.transport.messages), 2)

    def test_query_reports_the_same_status_and_stage_as_the_office(self):
        self._accept()
        answer = self.ops.handle('업무조회 1')
        self.assertTrue(answer['ok'])
        self.assertEqual(answer['data']['status'], '대기')
        self.assertEqual(answer['data']['stage'],
                         discord_ops.stage_of(self.board.get(1),
                                              self.board.execution(1)))
        overview = self.ops.handle('업무조회')
        self.assertIn('전체 1', overview['text'])

    def test_approval_request_is_created_but_never_granted(self):
        self._accept()
        answer = self.ops.handle('승인요청 1 local_app_delivery')
        self.assertTrue(answer['ok'])
        approval = answer['data']['approval']
        row = self.store.db.execute('SELECT used, expires FROM approvals WHERE id=?',
                                    (approval,)).fetchone()
        self.assertEqual(row['used'], 0)
        self.assertEqual(row['expires'], 0)
        listing = self.ops.handle('승인목록')
        self.assertIn('승인 대기 1건', listing['text'])
        self.assertIn('직접 승인', answer['text'])

    def test_result_report_writes_path_and_sha256(self):
        self._accept()
        digest = self._file('app/app.py', b'print(1)\n')
        self._reviewed(1, 'app/app.py', digest)
        answer = self.ops.handle('결과보고 1')
        self.assertTrue(answer['ok'], answer['text'])
        report = self.root / 'work' / 'reports' / 'discord' / '1' / 'report.json'
        self.assertTrue(report.is_file())
        self.assertEqual(answer['data']['json_sha256'],
                         hashlib.sha256(report.read_bytes()).hexdigest())
        self.assertEqual(answer['data']['files'][0]['sha256'], digest)
        self.assertIn(str(report.resolve()), answer['text'])

    def test_changed_file_is_reported_as_a_mismatch(self):
        self._accept()
        digest = self._file('app/app.py', b'one\n')
        self._reviewed(1, 'app/app.py', digest)
        self._file('app/app.py', b'two\n')
        answer = self.ops.handle('결과보고 1')
        self.assertFalse(answer['ok'])
        self.assertFalse(answer['data']['passed'])
        self.assertFalse(answer['data']['files'][0]['match'])

    def test_report_blocks_without_files_or_execution(self):
        self._accept()
        answer = self.ops.handle('결과보고 1')
        self.assertFalse(answer['ok'])
        self.assertIn('결과물 경로가 없습니다', answer['text'])
        missing = self.ops.handle('결과보고 9')
        self.assertFalse(missing['ok'])

    def test_unknown_command_and_bad_team_are_refused(self):
        unknown = self.ops.handle('배포해줘')
        self.assertFalse(unknown['ok'])
        self.assertIn('도움말', unknown['text'])
        bad = self.ops.handle('업무접수 마케팅 | 제목 | 설명')
        self.assertFalse(bad['ok'])
        self.assertIn('팀을 알 수 없습니다', bad['text'])
        self.assertEqual(len(self.board.tasks()), 0)

    def test_real_webhook_is_disabled_by_default(self):
        ops = DiscordOps(self.board, self.store,
                         WebhookTransport(url='https://example.invalid/hook',
                                          allow=False), self.root)
        answer = ops.handle('도움말')
        self.assertFalse(answer['ok'])
        self.assertIn('보류', answer['text'])
        self.assertEqual(len(self.board.tasks()), 0)

    def test_engine_events_are_relayed_with_real_fields(self):
        self._accept()
        message = self.ops.relay({'task': '1', 'kind': 'org_handoff_created',
                                  'data': {'from_team': 'T3', 'to_team': 'T4'}})
        self.assertIn('T3 → T4', message)
        rejected = self.ops.relay({'task': '1', 'kind': 't4_youtube_review_rejected',
                                   'data': {'reasons': ['장면 길이 미달']}})
        self.assertIn('장면 길이 미달', rejected)
        self.assertIsNone(self.ops.relay({'task': '1', 'kind': 'unrelated'}))

    def test_team_alias_and_priority_are_validated_against_the_board(self):
        answer = self.ops.handle('업무접수 블로그 | 초안 | 설명 | 최우선')
        self.assertTrue(answer['ok'])
        self.assertEqual(self.board.get(1)['team'], 'blog')
        self.assertEqual(self.board.get(1)['priority'], '보통')


if __name__ == '__main__':
    unittest.main()
