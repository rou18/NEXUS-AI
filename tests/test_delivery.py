import hashlib
import json
import os
from contextlib import closing
import tempfile
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

from nexus import delivery
from nexus.state import Blocked, Store

REQUEST = ('폴더를 분석해 확장자별 통계를 내는 읽기 전용 명령줄 도구가 필요합니다. '
           'JSON과 CSV 보고서와 잘못된 경로 처리, 기능별 테스트가 필요합니다.')

ANALYZER = '''import argparse
import json
import os
import sys
import time
from pathlib import Path


def scan(root):
    rows = []
    for directory, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = [name for name in dirs
                   if not os.path.islink(os.path.join(directory, name))]
        for name in names:
            path = Path(directory) / name
            if not path.is_file() or path.is_symlink():
                continue
            rows.append((path, path.suffix.lower(), path.stat().st_size))
    return rows


def report(rows):
    by = {}
    largest = None
    for path, suffix, size in rows:
        row = by.setdefault(suffix, {'count': 0, 'bytes': 0})
        row['count'] += 1
        row['bytes'] += size
        if largest is None or size > largest['bytes']:
            largest = {'path': str(path), 'bytes': size}
    return {'total_files': len(rows),
            'total_bytes': sum(row['bytes'] for row in by.values()),
            'by_extension': by, 'largest': largest}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('path')
    parser.add_argument('--format', choices=('json', 'csv'), default='json')
    parser.add_argument('--log')
    args = parser.parse_args(argv)
    root = Path(args.path)
    if not root.is_dir():
        print('error: not a directory: ' + args.path, file=sys.stderr)
        return 2
    rows = scan(root)
    data = report(rows)
    data['root'] = str(root)
    if args.log:
        with open(args.log, 'a', encoding='utf-8') as log:
            log.write('%s %s %d\\n' % (time.time(), root, len(rows)))
    if args.format == 'json':
        print(json.dumps(data, ensure_ascii=False))
    else:
        print('extension,count,bytes')
        for key in sorted(data['by_extension']):
            row = data['by_extension'][key]
            print('%s,%d,%d' % (key, row['count'], row['bytes']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
'''

TESTS = '''import tempfile
import unittest
from pathlib import Path

import analyzer


class AnalyzerTests(unittest.TestCase):
    def test_counts_extensions(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'a.py').write_text('x', encoding='utf-8')
            (root / 'b.txt').write_text('yy', encoding='utf-8')
            data = analyzer.report(analyzer.scan(root))
            self.assertEqual(data['total_files'], 2)
            self.assertEqual(data['by_extension']['.py']['count'], 1)
            self.assertEqual(data['total_bytes'], 3)
            self.assertTrue(data['largest']['path'].endswith('b.txt'))

    def test_missing_path_exits_two(self):
        self.assertEqual(analyzer.main(['/definitely/missing/nexus']), 2)
'''

BROKEN = 'x = 1\n' * 200 + 'def broken(:\n'

README = ('# file analyzer\n\n'
          'Analyze a folder and print a JSON or CSV report.\n\n'
          'python analyzer.py PATH --format json\n\n'
          'Tests: python -m unittest discover -s tests\n')


def responses(*variants):
    result = []
    for variant in variants:
        if isinstance(variant, str):
            variant = {'analyzer.py': variant, 'tests/test_analyzer.py': TESTS,
                       'README.md': README}
        result.append(dict(variant))
    return result


ANALYSIS = {
    'summary': '읽기 전용 폴더 분석 도구의 요구사항을 기능과 비기능으로 구조화했습니다.',
    'functional': [
        {'id': 'FR-1', 'statement': '지정 폴더를 재귀 분석해 통계를 낸다',
         'evidence': '임시 폴더에서 CLI를 실행해 검증한다'},
        {'id': 'FR-2', 'statement': '확장자별 파일 수와 용량을 집계한다',
         'evidence': '집계 값을 직접 계산한 값과 비교한다'},
        {'id': 'FR-3', 'statement': 'JSON과 CSV 보고서를 출력한다',
         'evidence': '출력 형식을 파싱해 검증한다'},
        {'id': 'FR-4', 'statement': '잘못된 경로를 오류로 처리한다',
         'evidence': '없는 경로 실행의 종료 코드를 확인한다'},
        {'id': 'FR-5', 'statement': '읽기 전용으로 원본을 변경하지 않는다',
         'evidence': '실행 전후 파일 목록과 수정 시각을 비교한다'},
        {'id': 'FR-6', 'statement': '기능별 테스트와 사용 설명서를 제공한다',
         'evidence': 'unittest와 README 파일을 실제로 실행/확인한다'},
    ],
    'non_functional': [{'id': 'NFR-1', 'statement': '원본 파일을 수정하지 않는다'}],
    'dependencies': [], 'risks': [],
}


MARK = '이번 호출에서는 정확히 이 파일 하나만 작성하세요: '


class FakeModel:
    def __init__(self, engineer, reviewer=None):
        self.engineer = list(engineer)
        self.reviewer = list(reviewer or [])
        self.stage = 0
        self.last_path = None
        self.calls = []

    def __call__(self, store, **kwargs):
        self.calls.append(kwargs)
        role = kwargs.get('role')
        if role == 'analyst':
            return ANALYSIS
        if role == 'engineer':
            user = kwargs.get('user') or ''
            if MARK not in user:
                raise AssertionError('requested file missing from prompt')
            path = user.split(MARK, 1)[1].split('\n', 1)[0].strip()
            if path == 'analyzer.py' and self.last_path is not None:
                self.stage = min(self.stage + 1, len(self.engineer) - 1)
            self.last_path = path
            if not self.engineer:
                raise AssertionError('no engineer response left')
            variant = self.engineer[self.stage]
            if isinstance(variant, str):
                variant = {'analyzer.py': variant, 'tests/test_analyzer.py': TESTS,
                           'README.md': README}
            return {'content': variant.get(path, '')}
        if role == 'reviewer':
            if not self.reviewer:
                return {'approved': True, 'findings': [], 'rejection_reasons': []}
            return self.reviewer.pop(0)
        raise AssertionError('unexpected role: ' + str(role))


class ExecutionSafetyTests(unittest.TestCase):
    def test_new_delivery_is_blocked_for_every_contract_without_creating_project(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with closing(Store(root / 'state')) as store:
                workspace = root / 'workspace'
                workspace.mkdir()
                model = Mock(side_effect=AssertionError('model must not be called'))
                # An unverified backend is the fail-closed branch: no host
                # execution and no project may be created for any contract.
                with patch('subprocess.run', side_effect=AssertionError('host execution')), \
                        patch('subprocess.Popen', side_effect=AssertionError('host execution')), \
                        patch('nexus.isolation.available', lambda kind: False):
                    for kind in delivery.CONTRACTS:
                        with self.subTest(kind=kind), self.assertRaisesRegex(Blocked, 'BLOCKED'):
                            delivery.develop(store, slug='new-project', kind=kind,
                                             request=REQUEST, workspace=str(workspace),
                                             model_fn=model, review_fn=model)
                model.assert_not_called()
                self.assertEqual(list(workspace.iterdir()), [])

    def test_blocked_reporting_refuses_a_redirected_artifact_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with closing(Store(root / 'state')) as store:
                outside = root / 'outside'
                outside.mkdir()
                sentinel = outside / 'original.json'
                sentinel.write_bytes(b'original')
                artifacts = store.root / 'artifacts'
                if os.name == 'nt':
                    import _winapi
                    _winapi.CreateJunction(str(outside), str(artifacts))
                else:
                    artifacts.symlink_to(outside, target_is_directory=True)
                try:
                    # Fail-closed branch: the refusal report must still reject
                    # a redirected artifact directory, so no model may run.
                    with patch('nexus.isolation.available', lambda kind: False), \
                            self.assertRaisesRegex(Blocked, 'reparse'):
                        delivery.develop(store, slug='cli-demo', kind='cli-app',
                                         request=REQUEST, workspace=str(outside))
                    self.assertEqual(list(outside.iterdir()), [sentinel])
                    self.assertEqual(sentinel.read_bytes(), b'original')
                finally:
                    if os.name == 'nt':
                        os.rmdir(artifacts)
                    else:
                        artifacts.unlink()

    def test_delivery_refuses_before_models_or_host_execution_and_preserves_resume(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with closing(Store(root / 'state')) as store:
                workspace = root / 'workspace'
                project = workspace / 'projects/cli-demo'
                project.mkdir(parents=True)
                artifacts = store.root / 'artifacts'
                artifacts.mkdir(exist_ok=True)
                originals = {project / 'analyzer.py': b'original source',
                             artifacts / 'cli-demo-report.json': b'original report',
                             artifacts / 'cli-demo.zip': b'original archive'}
                for path, data in originals.items():
                    path.write_bytes(data)
                model = Mock(side_effect=AssertionError('model must not be called'))
                with patch('subprocess.run', side_effect=AssertionError('host execution')), \
                        patch('nexus.isolation.available', lambda kind: False):
                    for resume in (False, True):
                        with self.assertRaisesRegex(Blocked, 'BLOCKED.*isolation'):
                            delivery.develop(store, slug='cli-demo', kind='cli-app',
                                             request=REQUEST, workspace=str(workspace),
                                             resume=resume, model_fn=model, review_fn=model)
                model.assert_not_called()
                for path, data in originals.items():
                    self.assertEqual(path.read_bytes(), data)
                reports = list(artifacts.glob('cli-demo-blocked-*.json'))
                self.assertEqual(len(reports), 2)
                for path in reports:
                    report = json.loads(path.read_text(encoding='utf-8'))
                    self.assertEqual(report['status'], 'BLOCKED')
                    self.assertEqual(report['attempts'], [])
                    self.assertEqual(report['model_stats']['calls'], 0)

    def test_execution_helpers_never_run_generated_code_directly(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp)
            (target / 'tests').mkdir()
            (target / 'tests/test_app.py').write_text('x = 1\n', encoding='utf-8')
            with patch('subprocess.run', side_effect=AssertionError('host execution')), \
                    patch('nexus.isolation.available', lambda kind: False):
                for kind, contract in delivery.CONTRACTS.items():
                    with self.subTest(kind=kind):
                        with self.assertRaisesRegex(Blocked, 'isolation'):
                            delivery._build(target, kind)
                        with self.assertRaisesRegex(Blocked, 'isolation'):
                            delivery._acceptance(target, contract)


class DeliveryTests(unittest.TestCase):
    """Orchestration fixtures only; these do not certify container acceptance."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state')
        self.addCleanup(self.store.close)
        self.workspace = self.root / 'workspace'
        self.workspace.mkdir()
        # Only repository-authored fixtures reach this mocked execution
        # boundary. Production has no flag or callable allowing host fallback.
        for name, replacement in (
                ('_require_isolation', lambda kind=None: None),
                ('_build', self.fixture_build),
                ('_acceptance', self.fixture_acceptance)):
            mocked = patch.object(delivery, name, replacement)
            mocked.start()
            self.addCleanup(mocked.stop)

    @staticmethod
    def fixture_build(target, kind, **kwargs):
        syntax = delivery.ai_dev.compile_python(target)
        return {'passed': syntax['passed'],
                'step': 'unittest' if syntax['passed'] else 'py_compile',
                'output': syntax['output'], 'tests': 2}

    @staticmethod
    def fixture_acceptance(target, contract, **kwargs):
        passed = delivery.ai_dev.compile_python(target)['passed']
        return {'passed': passed, 'checks': [{'name': 'mock acceptance', 'ok': passed}],
                'reason': '' if passed else 'fixture syntax rejected'}

    def develop(self, model, **kwargs):
        return delivery.develop(
            self.store, slug='cli-demo', kind='cli-app', request=REQUEST,
            workspace=str(self.workspace), worker='T2-1', reviewer='T4-1',
            model_fn=model, review_fn=model, **kwargs)

    def test_mocked_acceptance_packages_fixture_and_records_hashes(self):
        model = FakeModel(responses(ANALYZER))
        report = self.develop(model, max_attempts=2)
        self.assertEqual(report['status'], 'DELIVERED')
        self.assertEqual(report['accepted_attempt'], 1)
        self.assertTrue((self.root / 'workspace/projects/cli-demo/analyzer.py').is_file())
        archived = Path(report['artifact']['path'])
        self.assertTrue(archived.is_file())
        self.assertEqual(archived.read_bytes()[:2], b'PK')
        saved = json.loads(Path(report['report']).read_text(encoding='utf-8'))
        self.assertEqual(saved['status'], 'DELIVERED')
        self.assertIn('analyzer.py', saved['files'])
        self.assertTrue(all(row['sha256'] for row in saved['files'].values()))
        self.assertEqual(len([row['ok'] for row in
                              report['qa_acceptance']['checks'] if row['ok']]),
                         len(report['qa_acceptance']['checks']))
        events = [row[0] for row in self.store.db.execute(
            "SELECT kind FROM events WHERE task='deliver:cli-demo'")]
        self.assertIn('delivery_delivered', events)
        self.assertIn('delivery_stage', events)

    def test_syntax_failure_is_repaired_by_the_mock_model_loop(self):
        model = FakeModel(responses(BROKEN, ANALYZER))
        report = self.develop(model, max_attempts=2)
        self.assertEqual(report['status'], 'DELIVERED')
        self.assertEqual(len(report['attempts']), 2)
        self.assertFalse(report['attempts'][0]['build']['passed'])
        self.assertEqual(report['attempts'][0]['build']['step'], 'py_compile')
        self.assertEqual(report['attempts'][1]['build']['step'], 'unittest')
        engineer = [call for call in model.calls if call.get('role') == 'engineer']
        self.assertEqual(len(engineer), 4)
        self.assertIn('실제 실행 실패 출력', engineer[3]['user'])
        self.assertIn('def broken(:', engineer[3]['user'])

    def test_qa_rejection_sends_the_work_back_and_rechecks(self):
        repaired = ANALYZER + '\n# QA 반려 후 경로 검증을 보강한 수정본\n'
        model = FakeModel(responses(ANALYZER, repaired), reviewer=[
            {'approved': False, 'findings': ['검증 부족'],
             'rejection_reasons': ['잘못된 경로 처리가 테스트로 확인되지 않음']},
        ])
        report = self.develop(model, max_attempts=2)
        self.assertEqual(report['status'], 'DELIVERED')
        self.assertEqual(len(report['attempts']), 2)
        self.assertEqual(report['attempts'][0]['qa']['approved'], False)
        engineer = [call for call in model.calls if call.get('role') == 'engineer']
        self.assertEqual(len(engineer), 6)
        self.assertIn('QA 반려', engineer[3]['user'])

    def test_an_unresolved_failure_is_written_as_a_real_failure(self):
        model = FakeModel(responses(BROKEN))
        with self.assertRaises(Blocked):
            self.develop(model, max_attempts=1)
        report_path = self.root / 'state/artifacts/cli-demo-report.json'
        saved = json.loads(report_path.read_text(encoding='utf-8'))
        self.assertEqual(saved['status'], 'FAILED')
        self.assertTrue(saved['reason'])
        self.assertEqual(len(saved['attempts']), 1)
        self.assertFalse(saved['attempts'][0]['acceptance']['passed'])

    def test_existing_project_folder_is_never_overwritten(self):
        target = self.workspace / 'projects/cli-demo'
        target.mkdir(parents=True)
        (target / 'analyzer.py').write_text('old', encoding='utf-8')
        model = FakeModel(responses(ANALYZER))
        with self.assertRaises(Blocked):
            self.develop(model)
        self.assertEqual((target / 'analyzer.py').read_text(encoding='utf-8'), 'old')

    def test_same_worker_and_reviewer_is_refused(self):
        model = FakeModel(responses(ANALYZER))
        with self.assertRaises(Blocked):
            delivery.develop(self.store, slug='cli-demo', kind='cli-app',
                             request=REQUEST, workspace=str(self.workspace),
                             worker='T2-1', reviewer='T2-1', model_fn=model,
                             review_fn=model)


class ContractTextTests(unittest.TestCase):
    """The contract is model input: a stray fragment teaches the wrong shape."""

    def test_web_app_prompt_has_no_stray_fragment(self):
        text = delivery.CONTRACTS['web-app']['files']['app.py']
        # The real failure: the last path bullet ended with `four.", ` and the
        # error-mapping bullet was glued into it, so the model was told the
        # shape of the file in one corrupted sentence.
        self.assertNotIn('four.", ', text)
        self.assertNotIn('four.",\n', text)
        self.assertIn('splits into four.\n', text)

    def test_web_app_prompt_names_the_status_and_type_rules(self):
        text = delivery.CONTRACTS['web-app']['files']['app.py']
        # A generated app passed e.args[0] as the status and dropped every
        # connection; the prompt must name that exact mistake.
        self.assertIn('e.args[0]', text)
        self.assertIn('type(value) is bool', text)
        self.assertIn('type(value) is int', text)
        # The real run sent data.get("done") for an absent field, so a
        # done-only PUT answered 500 'Done must be a boolean'.
        self.assertIn('Branch per supplied field in PUT', text)


class IsolationBackendTests(unittest.TestCase):
    """Guards around the container result. A real container pass is delivery-run evidence."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state')
        self.addCleanup(self.store.close)
        self.files = {'app.py': 'print("ok")\n', 'README.md': '# x\n'}
        hashes = {name: hashlib.sha256(data.encode()).hexdigest()
                  for name, data in sorted(self.files.items())}
        self.sha256 = delivery.digest(hashes)

    @staticmethod
    def result(payload, code=0):
        return {'exit_code': code,
                'stdout': 'NEXUS_ISOLATION ' + json.dumps(payload),
                'stderr': ''}

    def payload(self, **changes):
        row = {'kind': 'web-app', 'checker': 'check_task_board.py',
               'source_sha256': self.sha256, 'unchanged': True,
               'acceptance': {'passed': True, 'reason': '',
                              'checks': [{'name': 'home_page', 'ok': True, 'detail': ''}]},
               'exit_code': 0, 'stdout_tail': '', 'stderr_tail': ''}
        row.update(changes)
        return row

    def run_isolation(self, result, browser=None):
        with patch.object(delivery.devtools, '_container', return_value=result), \
                patch.object(delivery.devtools, 'run_browser_app',
                             return_value=browser or {'passed': True, 'reason': ''}):
            return delivery.devtools.run_delivery(self.files, 'web-app', self.store,
                                                  'deliver:iso')

    def test_failed_browser_interaction_never_passes_delivery(self):
        evidence = self.run_isolation(
            self.result(self.payload()),
            browser={'passed': False, 'reason': 'delete through the page: no-button'})
        self.assertFalse(evidence['passed'])
        self.assertIn('no-button', evidence['output'])
        self.assertIn('browser_interaction',
                      [row['name'] for row in evidence['checks']])

    def events(self):
        return [row[0] for row in self.store.db.execute(
            "SELECT kind FROM events WHERE task='deliver:iso'")]

    def test_result_bound_to_the_generated_source_hash_passes(self):
        evidence = self.run_isolation(self.result(self.payload()))
        self.assertTrue(evidence['passed'])
        self.assertEqual(evidence['snapshot_sha256'], self.sha256)
        self.assertEqual([row['name'] for row in evidence['checks']],
                         ['home_page', 'browser_interaction'])
        self.assertIn('delivery_isolation', self.events())

    def test_forged_result_hash_is_refused(self):
        with self.assertRaisesRegex(Blocked, 'not bound'):
            self.run_isolation(self.result(self.payload(source_sha256='0' * 64)))
        self.assertNotIn('delivery_isolation', self.events())

    def test_modified_originals_are_refused(self):
        with self.assertRaisesRegex(Blocked, 'read-only'):
            self.run_isolation(self.result(self.payload(unchanged=False)))

    def test_missing_result_is_refused(self):
        with self.assertRaisesRegex(Blocked, 'no signed result'):
            self.run_isolation({'exit_code': 0, 'stdout': '', 'stderr': 'boom'})

    def test_timeout_and_stop_abort_without_a_pass(self):
        for message in ('Container check exceeded 60 seconds', 'Task stopped'):
            with self.subTest(message=message):
                with patch.object(delivery.devtools, '_container',
                                  side_effect=Blocked(message)):
                    with self.assertRaisesRegex(Blocked, message):
                        delivery.devtools.run_delivery(self.files, 'web-app',
                                                       self.store, 'deliver:iso')
                self.assertNotIn('delivery_isolation', self.events())

    def test_failed_acceptance_is_feedback_not_a_pass(self):
        evidence = self.run_isolation(self.result(self.payload(
            acceptance={'passed': False, 'reason': 'home_page: status=500',
                        'checks': [{'name': 'home_page', 'ok': False,
                                    'detail': 'status=500'}]})))
        self.assertFalse(evidence['passed'])
        self.assertIn('status=500', evidence['output'])

    def test_container_command_keeps_the_isolation_boundaries(self):
        command = delivery.devtools._python_command(
            Path('docker'), Path('staging'), 'nexus-check-x', ['/tools/isolated.py'],
            Path('config'), ('--env=NEXUS_KIND=web-app',))
        text = ' '.join(command)
        for required in ('--network=none', '--read-only', '--user=1000:1000',
                         '--cap-drop=ALL', '--security-opt=no-new-privileges',
                         '--pull=never', '--pids-limit=256', '--memory=512m',
                         '--env=NEXUS_KIND=web-app', 'readonly'):
            self.assertIn(required, text)
        # `--host` is the Docker client connection option and is legitimately a
        # unix socket path on Linux. Only the `docker run` arguments describe
        # what reaches the container, so inspect that half for socket mounts.
        #         # self.assertIn('--host', command)
        runtime = text.split(' run ', 1)[1]
        for forbidden in ('--privileged', 'docker.sock', '--network=host'):
            self.assertNotIn(forbidden, runtime)

    def test_kind_without_a_pinned_toolchain_stays_blocked(self):
        with patch('nexus.isolation.available', lambda kind: True):
            with self.assertRaisesRegex(Blocked, 'BLOCKED.*isolation'):
                delivery._require_isolation('paper-plugin')
        with patch('nexus.isolation.available', lambda kind: False):
            with self.assertRaisesRegex(Blocked, 'BLOCKED.*isolation'):
                delivery._require_isolation('web-app')

    def test_project_files_exclude_binary_artifacts(self):
        target = self.root / 'project'
        (target / 'tests').mkdir(parents=True)
        (target / 'app.py').write_text('print("ok")\n', encoding='utf-8')
        (target / 'tests/test_app.py').write_text('x = 1\n', encoding='utf-8')
        (target / 'tasks.db').write_bytes(b'\x00\x01binary')
        (target / '__pycache__').mkdir()
        (target / '__pycache__/app.cpython-312.pyc').write_bytes(b'\x00')
        self.assertEqual(sorted(delivery._project_files(target)),
                         ['app.py', 'tests/test_app.py'])


if __name__ == '__main__':
    unittest.main()
