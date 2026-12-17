"""SPRINT 30 tests: verified result adoption and the human approval chain.

These tests exercise the real gate functions. A tampered report, a failed
check, a changed file and a wrong stack must all be refused; a plan approval
must be single-use; and a waiting approval must not stop another delivery.
"""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from nexus import content_qa, delivery
from nexus.broker import Broker
from nexus.coordinator import Coordinator
from nexus.models import MockModel
from nexus.results import adopt_delivery, attach_revision
from nexus.state import Blocked, Store, digest
from nexus.task_board import Board


def proposal():
    return {'summary': '두 파일을 순서대로 작성',
            'requirements': [{'id': 'r1', 'text': '첫 파일은 준비'},
                             {'id': 'r2', 'text': '둘째 파일은 완료'}],
            'steps': [
                {'id': 's1', 'title': '첫 파일', 'goal': 'first.txt에 준비',
                 'paths': ['first.txt'],
                 'checks': [{'kind': 'text_equals', 'path': 'first.txt',
                             'expected': '준비'}], 'requirement_ids': ['r1']},
                {'id': 's2', 'title': '둘째 파일', 'goal': 'second.txt에 완료',
                 'paths': ['second.txt'],
                 'checks': [{'kind': 'text_equals', 'path': 'second.txt',
                             'expected': '완료'}], 'requirement_ids': ['r2']}]}


class Model(MockModel):
    config = {'mode': 'local'}

    def planner(self, goal, project, history, task):
        return proposal()

    def worker(self, goal, task):
        name, text = (('first.txt', '준비') if 'first.txt' in goal
                      else ('second.txt', '완료'))
        return {'summary': goal,
                'actions': [{'kind': 'write', 'path': name, 'text': text}],
                'checks': [{'kind': 'text_equals', 'path': name,
                            'expected': text}]}


class AdoptionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state')
        self.addCleanup(self.store.close)
        self.workspace = self.root / 'work' / 'projects' / 'expense-test'
        for name, text in (('app.py', 'print("ok")\n'),
                           ('tests/test_app.py', 'import unittest\n'),
                           ('README.md', '# 실행\n')):
            path = self.workspace / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8')
        self.ident = self._task()
        self.report_path, self.archive = self._artifact()

    def _task(self, status='BLOCKED'):
        ident = self.store.create('개인 지출 웹 앱')
        task = self.store.task(ident)
        plan_hash = 'a' * 64
        task.update(board_task=15, board_source='test-board',
                    delivery_kind='expense-app', workspace=str(self.workspace),
                    status=status, plan_hash=plan_hash, accepted_plan=plan_hash,
                    project_plan={'steps': [{'id': 'implement'}]},
                    delivery={'status': 'FAILED'}, workforce={'status': 'BLOCKED',
                                                              'steps': [{'status': 'PENDING'}]})
        self.store.save(task)
        return ident

    def _artifact(self):
        contract = delivery.CONTRACTS['expense-app']
        files = sorted(str(path.relative_to(self.workspace)).replace('\\', '/')
                       for path in self.workspace.rglob('*') if path.is_file())
        hashes = delivery._hashes(self.workspace, files)
        acceptance = {'passed': True, 'checks': [
            {'name': 'home_page', 'ok': True, 'detail': 'status=200'},
            {'name': 'unittest_suite', 'ok': True, 'detail': 'OK'}]}
        acceptance['sha256'] = digest({name: row['sha256']
                                       for name, row in hashes.items()})
        bundle = {
            'requirements.json': json.dumps(
                {'schema': 1, 'kind': 'expense-app', 'all_ok': True,
                 'requirements': [{'id': 'R1', 'ok': True}]}, ensure_ascii=False),
            'checks.json': json.dumps({'schema': 1, 'acceptance_passed': True,
                                       'checks': acceptance['checks']}),
            'test-results.txt': '# 결과: PASS\n\nOK\n'}
        archive = self.root / 'expense-test.zip'
        artifact = delivery._package(self.workspace, archive, files, bundle)
        report = {'schema': 1, 'slug': 'expense-test', 'kind': 'expense-app',
                  'status': 'DELIVERED', 'files': hashes, 'artifact': artifact,
                  'target': str(self.workspace), 'qa': {'approved': True},
                  'qa_acceptance': acceptance,
                  'report_files': {name: hashlib.sha256(text.encode('utf-8')).hexdigest()
                                   for name, text in bundle.items()}}
        path = self.root / 'expense-test-report.json'
        path.write_text(json.dumps(report, ensure_ascii=False), encoding='utf-8')
        return path, archive

    def _rewrite(self, **changes):
        report = json.loads(self.report_path.read_text(encoding='utf-8'))
        report.update(changes)
        self.report_path.write_text(json.dumps(report, ensure_ascii=False),
                                    encoding='utf-8')

    def test_verified_delivery_is_recorded_for_review_not_completion(self):
        result = adopt_delivery(self.store, self.ident,
                                report_path=self.report_path,
                                archive_path=self.archive,
                                expected_sha256=hashlib.sha256(
                                    self.archive.read_bytes()).hexdigest())
        task = self.store.task(self.ident)
        self.assertEqual(task['status'], 'REVIEW_REQUIRED')
        self.assertFalse(task.get('human_accepted'))
        self.assertEqual(task['result_hash'], result['result_hash'])
        self.assertIn('delivery.zip', task['result_files'])
        self.assertEqual(task['result_files']['delivery.zip'],
                         hashlib.sha256(self.archive.read_bytes()).hexdigest())
        self.assertTrue(all(row['passed'] for row in task['evidence']['project_checks']))
        self.assertEqual(len(task['evidence']['project_checks']), 3)
        self.assertTrue((self.workspace / 'delivery.zip').is_file())
        again = adopt_delivery(self.store, self.ident,
                               report_path=self.report_path,
                               archive_path=self.archive)
        self.assertEqual(again['status'], 'unchanged')

    def test_failed_check_is_refused(self):
        report = json.loads(self.report_path.read_text(encoding='utf-8'))
        report['qa_acceptance']['checks'][0]['ok'] = False
        self.report_path.write_text(json.dumps(report, ensure_ascii=False),
                                    encoding='utf-8')
        with self.assertRaises(Blocked):
            adopt_delivery(self.store, self.ident, report_path=self.report_path,
                           archive_path=self.archive)
        self.assertEqual(self.store.task(self.ident)['status'], 'BLOCKED')

    def test_unapproved_qa_is_refused(self):
        self._rewrite(qa={'approved': False})
        with self.assertRaises(Blocked):
            adopt_delivery(self.store, self.ident, report_path=self.report_path,
                           archive_path=self.archive)

    def test_changed_source_file_is_refused(self):
        (self.workspace / 'app.py').write_text('print("changed")\n', encoding='utf-8')
        with self.assertRaises(Blocked):
            adopt_delivery(self.store, self.ident, report_path=self.report_path,
                           archive_path=self.archive)
        self.assertIsNone(self.store.task(self.ident).get('result_hash'))

    def test_wrong_zip_and_wrong_baseline_are_refused(self):
        with self.assertRaises(Blocked):
            adopt_delivery(self.store, self.ident, report_path=self.report_path,
                           archive_path=self.archive, expected_sha256='0' * 64)

    def test_completed_task_is_never_reopened(self):
        task = self.store.task(self.ident)
        task['status'] = 'COMPLETED'
        self.store.save(task)
        with self.assertRaises(Blocked):
            adopt_delivery(self.store, self.ident, report_path=self.report_path,
                           archive_path=self.archive)


class RevisionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state')
        self.addCleanup(self.store.close)
        self.workspace = self.root / 'work'
        self.workspace.mkdir()
        (self.workspace / 'draft.md').write_text('초안 본문', encoding='utf-8')
        (self.workspace / 'draft_v2.md').write_text(
            '# 지출 관리 앱을 로컬 AI로 만든 기록\n\n## 계획\n\n'
            '지출 관리 앱을 로컬 AI로 만든 기록. Python과 SQLite만 사용했다. ' * 20
            + '\n\n## 실행\n\n' + '지출 관리 앱 로컬 AI 기록. ' * 40
            + '\n\n## 검사\n\n' + '지출 관리 앱 로컬 AI 기록. ' * 40,
            encoding='utf-8')
        ident = self.store.create('블로그 초안')
        task = self.store.task(ident)
        sha = hashlib.sha256((self.workspace / 'draft.md').read_bytes()).hexdigest()
        task.update(board_task=16, board_source='test-board', kind='project',
                    workspace=str(self.workspace), status='REVIEW_REQUIRED',
                    plan_hash='b' * 64, accepted_plan='b' * 64,
                    project_plan={'steps': [{'id': 's1', 'paths': ['draft.md']}]},
                    result_files={'draft.md': sha}, result_hash=digest({'draft.md': sha}))
        self.store.save(task)
        self.ident = ident
        facts = {'numbers': [], 'required_terms': ['Python', 'SQLite'],
                 'forbidden_terms': ['npm', 'JavaScript', 'Node.js']}
        self.qa = content_qa.review(
            (self.workspace / 'draft_v2.md').read_text(encoding='utf-8'),
            kind='blog', request='지출 관리 앱 로컬 AI 기록',
            topic='지출 관리 앱 로컬 AI 기록', facts=facts, today='2026-12-10')
        self.assertTrue(self.qa['passed'], self.qa['checks'])

    def test_revision_preserves_the_earlier_version(self):
        before = self.store.task(self.ident)
        result = attach_revision(self.store, self.ident,
                                 files={'draft_v2.md': 'draft_v2.md'},
                                 qa=self.qa, label='v2')
        task = self.store.task(self.ident)
        self.assertEqual(result['version'], 2)
        self.assertEqual(task['status'], 'REVIEW_REQUIRED')
        self.assertEqual(task['result_history'][0]['files'], before['result_files'])
        self.assertEqual(task['result_history'][0]['result_hash'], before['result_hash'])
        self.assertNotEqual(task['result_hash'], before['result_hash'])
        self.assertIn('draft.md', task['result_files'])
        self.assertIn('draft_v2.md', task['result_files'])
        self.assertEqual(task['content_qa']['score'], 100.0)
        broker = Broker(self.workspace, self.store)
        self.assertEqual(Coordinator._result_files(None, task, broker),
                         task['result_files'])

    def test_revision_without_a_passing_check_is_refused(self):
        bad = dict(self.qa, passed=False, score=40.0)
        with self.assertRaises(Blocked):
            attach_revision(self.store, self.ident,
                            files={'draft_v2.md': 'draft_v2.md'}, qa=bad)
        self.assertNotIn('draft_v2.md', self.store.task(self.ident)['result_files'])


class ContentGateTests(unittest.TestCase):
    def test_another_stack_and_topic_is_rejected(self):
        text = ('# 반도체 설비 유지보수 전환\n\n## 준비\n\n'
                'npm과 JavaScript로 만든 앱을 소개한다. ' * 120)
        result = content_qa.review(text, kind='blog',
                                   request='지출 관리 앱 로컬 AI 기록 Python SQLite',
                                   topic='지출 관리 앱 로컬 AI 기록')
        self.assertFalse(result['passed'])
        failed = {row['name'] for row in result['checks'] if not row['ok']}
        self.assertIn('forbidden:npm', failed)
        self.assertIn('topic', failed)

    def test_unverified_link_and_date_are_rejected(self):
        text = ('# 지출 관리 앱\n\n## 기록\n\n'
                '지출 관리 앱을 로컬 AI 기록으로 만들었다. 자세한 내용은 '
                'https://not-real.example/fake 에 있다. 2026-12-09에 확인했다. [1] ' * 30)
        sources = [{'url': 'https://real.example/a', 'date': '2026-12-01'}]
        result = content_qa.review(text, kind='blog',
                                   request='지출 관리 앱 로컬 AI 기록',
                                   topic='지출 관리 앱 로컬 AI 기록',
                                   sources=sources, today='2026-12-10')
        self.assertFalse(result['passed'])
        failed = {row['name'] for row in result['checks'] if not row['ok']}
        self.assertIn('links_verified', failed)
        self.assertIn('dates_sourced', failed)

    def test_future_date_is_rejected(self):
        text = ('# 지출 관리 앱\n\n## 기록\n\n'
                '지출 관리 앱을 로컬 AI 기록으로 만들었다. 2027-01-05 공개 예정이다. ' * 30)
        result = content_qa.review(text, kind='blog',
                                   request='지출 관리 앱 로컬 AI 기록',
                                   topic='지출 관리 앱 로컬 AI 기록',
                                   today='2026-12-10')
        self.assertFalse(result['passed'])
        self.assertIn('no_future_dates',
                      {row['name'] for row in result['checks'] if not row['ok']})


class ApprovalChainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.root = root
        self.store = Store(root / 'state')
        self.addCleanup(self.store.close)
        self.broker = Broker(root / 'work', self.store)
        self.coord = Coordinator(self.store, self.broker, Model())

    def test_plan_waits_and_approval_is_single_use(self):
        task = self.coord.run('프로젝트: two files')
        self.assertEqual(task['status'], 'PLAN_REVIEW')
        self.assertEqual(list(self.broker.root.iterdir()), [])
        self.assertEqual(self.coord.resume(task['id'])['status'], 'PLAN_REVIEW')
        with self.assertRaises(Blocked):
            self.coord.accept_plan(task['id'], '0' * 64)
        self.assertEqual(self.store.task(task['id'])['status'], 'PLAN_REVIEW')
        accepted = self.coord.accept_plan(task['id'], task['plan_hash'])
        self.assertEqual(accepted['status'], 'READY')
        with self.assertRaises(Blocked):
            self.coord.accept_plan(task['id'], task['plan_hash'])
        done = self.coord.resume(task['id'])
        self.assertEqual(done['status'], 'REVIEW_REQUIRED')
        children = list(done['children'])
        # The run itself never completes: the reviewed result hash must be
        # accepted before the task may be called complete.
        with self.assertRaises(Blocked):
            self.coord.accept_result(task['id'], '0' * 64)
        completed = self.coord.accept_result(task['id'], done['result_hash'])
        self.assertEqual(completed['status'], 'COMPLETED')
        again = self.coord.resume(task['id'])
        self.assertEqual(again['children'], children)
        self.assertEqual(again['status'], 'COMPLETED')

    def test_a_waiting_approval_does_not_block_other_deliveries(self):
        db = self.root / 'board.db'
        board = Board(db)
        try:
            fields = {'title': '승인 대기', 'detail': '사람 승인 필요',
                      'team': 'dev', 'status': '대기', 'priority': '보통'}
            first, _, _ = board.register(dict(fields), 's30-approval-wait')
            second, _, _ = board.register(
                dict(fields, title='안전한 업무'), 's30-safe-task')
            board.finish(first['id'], 'blocked', engine_status='PLAN_REVIEW',
                         board_status='계획중')
            self.assertEqual(board.claim(), [second['id']])
            replayed, duplicate, _ = board.register(dict(fields), 's30-approval-wait')
            self.assertTrue(duplicate)
            self.assertEqual(replayed['id'], first['id'])
        finally:
            board.close()


if __name__ == '__main__':
    unittest.main()
