import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from nexus.backlog import Backlog
from nexus.backlog_handlers import (
    analyze_requirements, build_repair, default_handlers, document, generate_tests,
    package, qa_record, scaffold, testgen,
)
from nexus.backlog_worker import BacklogWorker
from nexus.state import Blocked, Store

# Imported for direct calls; pytest must not treat the handler as a test case.
testgen.__test__ = False

PROJECT = Path(__file__).resolve().parents[1]
FAST = 'tests.test_backlog.BacklogTests.test_backoff_is_bounded_and_monotonic'
REQUEST = ('업무 등록과 수정 기능이 필요합니다. 목록 조회 화면에서 상태를 관리합니다. '
           '저장은 데이터베이스에 영속화합니다. 응답 시간은 2초 이내여야 합니다. '
           '보안을 위해 비밀번호를 암호화합니다. 등록 완료 후 알림을 전송합니다.')


class HandlerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root)
        self.addCleanup(self.store.close)
        self.queue = Backlog(self.store)

    def task(self, title='t', owner='worker'):
        return {'id': 'task-1', 'title': title, 'owner': owner}

    # ------------------------------------------------------------------
    # A-01 requirements.
    # ------------------------------------------------------------------
    def test_requirements_analysis_is_structured_and_checkable(self):
        spec = analyze_requirements(REQUEST)
        self.assertTrue(spec['requirement_id'].startswith('REQ-'))
        self.assertGreaterEqual(len(spec['functional']), 2)
        self.assertGreaterEqual(len(spec['non_functional']), 1)
        self.assertEqual(len(spec['acceptance']), len(spec['functional']))
        for row in spec['acceptance']:
            self.assertIn(row['requirement'], {item['id'] for item in spec['functional']})
            self.assertTrue(row['test_method'])
        with self.assertRaises(Blocked):
            analyze_requirements('짧음')
        with self.assertRaises(Blocked):
            analyze_requirements('그냥 좋게 만들어 주세요')

    def test_requirements_handler_produces_an_artifact_qa_can_verify(self):
        ident = self.queue.add('요구사항 분석', checks=[
            {'kind': 'artifact', 'path': 'artifacts/requirements.json',
             'handler': 'requirements', 'input': {'request': REQUEST}},
            {'kind': 'test', 'target': FAST}])
        result = BacklogWorker(self.store, handlers=default_handlers()).run(1)
        self.assertEqual([row['id'] for row in result['done']], [ident])
        artifact = json.loads((self.root / 'artifacts/requirements.json')
                              .read_text(encoding='utf-8'))
        self.assertEqual(artifact['functional'][0]['id'], 'FR-1')
        self.assertEqual(artifact['artifact_format'], 'json')
        self.assertEqual(result['done'][0]['handlers'], ['requirements'])

    def test_a_check_naming_an_unregistered_handler_is_deferred(self):
        ident = self.queue.add('needs handler', checks=[
            {'kind': 'artifact', 'path': 'out.json', 'handler': 'missing'}])
        result = BacklogWorker(self.store, handlers=default_handlers()).run(1)
        self.assertEqual([row['id'] for row in result['deferred']], [ident])
        self.assertEqual(self.queue.task(ident)['attempts'], 0)

    # ------------------------------------------------------------------
    # A-03 generated tests.
    # ------------------------------------------------------------------
    def test_generated_tests_really_run_and_refuse_meaningless_cases(self):
        cases = [{'call': 'backoff', 'args': [1], 'expect': 30},
                 {'call': 'backoff', 'args': [3], 'expect': 120}]
        body = generate_tests('nexus.backlog', cases)
        self.assertIn('self.assertEqual(target.backoff(*[1]), 30)', body)
        self.assertNotIn('assert True', body)
        with self.assertRaises(Blocked):
            generate_tests('nexus.backlog', [])
        with self.assertRaises(Blocked):
            generate_tests('nexus.backlog', [{'call': 'backoff', 'args': [1]}])
        with self.assertRaises(Blocked):
            generate_tests('../evil', cases)
        produced = testgen(self.store, self.task(), {
            'path': 'artifacts/generated-tests/test_generated.py',
            'input': {'module': 'nexus.backlog', 'cases': cases}})
        self.assertGreater(produced['bytes'], 0)
        self.assertIn('3건', produced['detail'])

    # ------------------------------------------------------------------
    # A-04 scaffold, A-05 repair, A-06 packaging.
    # ------------------------------------------------------------------
    def test_scaffold_builds_a_runnable_project_without_overwriting(self):
        check = {'path': 'projects/demo-app/README.md',
                 'input': {'project': 'demo-app'}}
        produced = scaffold(self.store, self.task(), check)
        self.assertGreater(produced['bytes'], 0)
        base = self.root / 'projects/demo-app'
        for relative in ('README.md', 'src/demo_app/__init__.py',
                         'src/demo_app/main.py', 'tests/test_smoke.py'):
            self.assertTrue((base / relative).is_file(), relative)
        with self.assertRaises(Blocked):
            scaffold(self.store, self.task(), check)

    def test_build_repair_reproduces_the_failure_and_records_the_fix(self):
        check = {'path': 'artifacts/build-repair/sample/repair.json',
                 'input': {'project': 'sample', 'max_attempts': 2}}
        produced = build_repair(self.store, self.task(), check)
        record = json.loads((self.root / check['path']).read_text(encoding='utf-8'))
        self.assertNotEqual(record['reproduced']['exit_code'], 0)
        self.assertIn('TypeError', record['reproduced']['cause'])
        self.assertEqual(record['attempts'][-1]['exit_code'], 0)
        self.assertLessEqual(len(record['attempts']), 2)
        self.assertGreater(produced['bytes'], 0)

    def test_package_reopens_the_archive_and_verifies_hashes(self):
        (self.root / 'docs').mkdir()
        (self.root / 'docs/one.txt').write_text('first artifact', encoding='utf-8')
        (self.root / 'docs/two.txt').write_text('second artifact', encoding='utf-8')
        produced = package(self.store, self.task(), {
            'path': 'artifacts/release.zip',
            'input': {'files': ['docs/one.txt', 'docs/two.txt']}})
        self.assertGreater(produced['bytes'], 0)
        with zipfile.ZipFile(self.root / 'artifacts/release.zip') as bundle:
            self.assertIn('manifest.json', bundle.namelist())
            self.assertIn('payload/docs/one.txt', bundle.namelist())
        with self.assertRaises(Blocked):
            package(self.store, self.task(), {
                'path': 'artifacts/bad.zip', 'input': {'files': ['docs/missing.txt']}})
        with self.assertRaises(Blocked):
            package(self.store, self.task(), {'path': 'x.zip', 'input': {'files': []}})

    # ------------------------------------------------------------------
    # A-07 independent QA record.
    # ------------------------------------------------------------------
    def test_qa_record_keeps_worker_and_reviewer_apart(self):
        (self.root / 'artifacts').mkdir()
        (self.root / 'artifacts/report.json').write_text('{"ok":true}', encoding='utf-8')
        produced = qa_record(self.store, self.task(), {
            'path': 'artifacts/qa-report.json',
            'input': {'artifact': 'artifacts/report.json', 'reviewer': 'qa'}})
        record = json.loads((self.root / 'artifacts/qa-report.json')
                            .read_text(encoding='utf-8'))
        self.assertEqual(record['worker']['agent'], 'worker')
        self.assertEqual(record['reviewer']['agent'], 'qa')
        self.assertTrue(record['reviewer']['independent'])
        actual = hashlib.sha256((self.root / 'artifacts/report.json')
                                .read_bytes()).hexdigest()
        self.assertEqual(record['worker']['sha256'], actual)
        self.assertGreater(produced['bytes'], 0)
        with self.assertRaises(Blocked):
            qa_record(self.store, self.task(owner='qa'), {
                'path': 'artifacts/qa2.json',
                'input': {'artifact': 'artifacts/report.json', 'reviewer': 'qa'}})

    # ------------------------------------------------------------------
    # Model-backed document handler.
    # ------------------------------------------------------------------
    def test_document_writes_a_structured_file_from_the_model(self):
        def fake(store, **kwargs):
            return {'title': '자동화 도구 설계', 'sections': [
                {'heading': heading,
                 'body': ('%s 절은 실제 모델 응답을 대신한 검증용 본문입니다. ' % heading) * 8}
                for heading in ('배경', '설계', '검증')], 'citations': []}
        handler = default_handlers(model_fn=fake)['document']
        produced = handler(self.store, self.task('자동화 도구'), {
            'path': 'artifacts/document.md', 'input': {'topic': '자동화 도구 설계'}})
        text = (self.root / 'artifacts/document.md').read_text(encoding='utf-8')
        self.assertEqual(text.count('\n## '), 3)
        self.assertIn('# 자동화 도구 설계', text)
        self.assertGreater(produced['bytes'], 0)

        def thin(store, **kwargs):
            return {'title': 'x', 'sections': [
                {'heading': 'a', 'body': '짧음'}, {'heading': 'b', 'body': '짧음'},
                {'heading': 'c', 'body': '짧음'}]}
        with self.assertRaises(Blocked):
            default_handlers(model_fn=thin)['document'](
                self.store, self.task(), {'path': 'artifacts/thin.md',
                                          'input': {'topic': '주제 문서 작성'}})

    def test_default_handlers_include_every_planned_capability(self):
        names = set(default_handlers())
        self.assertEqual(names, {'requirements', 'testgen', 'scaffold',
                                 'build_repair', 'package', 'qa_record', 'document'})

    # ------------------------------------------------------------------
    # CLI wiring: the registered handlers are used by `backlog-work`.
    # ------------------------------------------------------------------
    def test_cli_runs_a_handler_declared_check_end_to_end(self):
        workspace = self.root / 'cli'
        workspace.mkdir()
        plan = {'tasks': [{
            'id': 'A-01', 'title': '요구사항 분석', 'priority': 2,
            'checks': [
                {'kind': 'artifact', 'path': 'artifacts/requirements.json',
                 'handler': 'requirements', 'input': {'request': REQUEST}},
                {'kind': 'test', 'target': FAST}]}]}
        plan_path = workspace / 'plan.json'
        plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding='utf-8')
        env = dict(os.environ, PYTHONPATH=str(PROJECT))
        base = [sys.executable, '-m', 'nexus', '--state', str(workspace / 'state')]
        def run(argv, timeout=300):
            return subprocess.run(base + argv, cwd=str(PROJECT), capture_output=True,
                                  text=True, encoding='utf-8', errors='replace',
                                  env=env, timeout=timeout)
        first = run(['backlog-plan', str(plan_path)])
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        second = run(['backlog-work', '--limit', '1'])
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        payload = json.loads(second.stdout)
        self.assertEqual(len(payload['done']), 1)
        self.assertEqual(payload['progress']['counts']['DONE'], 1)
        third = run(['backlog-status'], timeout=120)
        self.assertEqual(json.loads(third.stdout)['counts']['DONE'], 1)
        listing = run(['backlog-handlers'], timeout=120)
        self.assertIn('requirements', json.loads(listing.stdout)['handlers'])


if __name__ == '__main__':
    unittest.main()
