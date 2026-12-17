import tempfile
import unittest
import os
from unittest.mock import patch
from pathlib import Path

from nexus import ai_dev
from nexus.state import Blocked, Store

CONTRACT = {
    'features': ['업무를 등록한다', '업무 목록을 조회한다', '통계 보고서를 낸다'],
    'files': {
        'app.py': 'runnable module',
        'tests/test_app.py': 'real unittest tests',
        'README.md': 'usage',
    },
    'required': ('app.py', 'tests/test_app.py', 'README.md'),
    'min_bytes': {'app.py': 10, 'tests/test_app.py': 20, 'README.md': 10},
}

FILES = {
    'app.py': 'def add(a, b):\n    return a + b\n',
    'tests/test_app.py': (
        'import unittest\n\n\nclass T(unittest.TestCase):\n'
        '    def test_ok(self):\n        self.assertTrue(True)\n\n'
        '    def test_add(self):\n        import app\n'
        '        self.assertEqual(app.add(1, 2), 3)\n'),
    'README.md': '# demo\n\npython app.py\n',
}
MARK = '이번 호출에서는 정확히 이 파일 하나만 작성하세요: '


def contents(**overrides):
    rows = dict(FILES)
    rows.update(overrides)
    return rows


def file_fake(variant, calls=None):
    def call(store, **kwargs):
        if calls is not None:
            calls.append(kwargs)
        user = kwargs.get('user') or ''
        path = (user.split(MARK, 1)[1].split('\n', 1)[0].strip()
                if MARK in user else '')
        return {'content': variant.get(path, '')}
    return call


def answer(summary='요청을 분석해 기능, 비기능, 의존성, 위험으로 나눈 실제 요구사항 정리입니다.',
           functional=3):
    return {
        'summary': summary,
        'functional': [
            {'id': 'FR-%d' % (index + 1),
             'statement': '기능 요구사항 %d를 실제 실행으로 확인한다' % (index + 1),
             'evidence': 'unittest 대상 실행으로 확인한다'}
            for index in range(functional)],
        'non_functional': [{'id': 'NFR-1', 'statement': '외부 결제와 유료 API를 쓰지 않는다'}],
        'dependencies': [], 'risks': [],
    }


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name))
        self.addCleanup(self.store.close)
        self.calls = []

    def test_raw_code_transport_has_one_unambiguous_output_contract(self):
        calls = []

        def text_model(store, **kwargs):
            calls.append(kwargs)
            path = kwargs['user'].split(MARK, 1)[1].split('\n', 1)[0]
            return FILES[path]

        result = ai_dev.generate_code(
            self.store, task_id='format-contract',
            request='업무 등록과 조회, 통계 보고서가 필요합니다.',
            contract=CONTRACT, analysis=answer(), text_fn=text_model)
        self.assertEqual(result, FILES)
        for call in calls:
            self.assertIn('raw file content only', call['system'])
            self.assertNotIn('Return only the requested JSON', call['system'])
            self.assertNotIn('JSON content field', call['system'])

    def fake(self, result):
        def call(store, **kwargs):
            self.calls.append(kwargs)
            return result
        return call

    def test_analysis_is_structured_and_uses_the_model(self):
        result = ai_dev.analyze_requirements(
            self.store, task_id='t', request='업무 등록과 조회, 통계 보고서가 필요합니다.',
            contract=CONTRACT, model_fn=self.fake(answer()))
        self.assertEqual(len(result['functional']), 3)
        self.assertEqual(result['functional'][0]['id'], 'FR-1')
        self.assertTrue(result['functional'][0]['evidence'])
        self.assertEqual(len(result['non_functional']), 1)
        self.assertEqual(self.calls[0]['role'], 'analyst')
        self.assertTrue(self.calls[0]['cache'])

    def test_thin_or_uncovered_analysis_is_refused(self):
        with self.assertRaises(Blocked):
            ai_dev.analyze_requirements(
                self.store, task_id='t', request='업무 등록과 조회, 통계 보고서가 필요합니다.',
                contract=CONTRACT, model_fn=self.fake(answer(summary='짧음')))
        with self.assertRaises(Blocked):
            ai_dev.analyze_requirements(
                self.store, task_id='t', request='업무 등록과 조회, 통계 보고서가 필요합니다.',
                contract=CONTRACT, model_fn=self.fake(answer(functional=2)))
        with self.assertRaises(Blocked):
            ai_dev.analyze_requirements(
                self.store, task_id='t', request='짧음', contract=CONTRACT,
                model_fn=self.fake(answer()))


class CodeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'state')
        self.addCleanup(self.store.close)
        self.analysis = answer()

    def generate(self, variant, **kwargs):
        return ai_dev.generate_code(
            self.store, task_id='t', request='업무 등록과 조회, 통계 보고서가 필요합니다.',
            contract=CONTRACT, analysis=self.analysis,
            model_fn=file_fake(variant), **kwargs)

    def test_generation_returns_every_contract_file(self):
        produced = self.generate(FILES)
        self.assertEqual(set(produced), {'app.py', 'tests/test_app.py', 'README.md'})
        self.assertEqual(produced['app.py'], FILES['app.py'])

    def test_generation_refuses_placeholders_missing_files_and_unsafe_paths(self):
        with self.assertRaises(Blocked):
            self.generate(contents(**{'app.py': '# TODO: write it\n'}))

    def test_a_project_name_containing_todo_is_not_an_unfinished_marker(self):
        self.generate(contents(**{'README.md': '# todo-memo\n\n실행: python app.py\n'}))

    def test_a_standalone_todo_comment_is_still_refused(self):
        with self.assertRaises(Blocked):
            self.generate(contents(**{'README.md': '# 안내\n\nTODO: 문서를 채웁니다\n'}))
        with self.assertRaises(Blocked):
            self.generate(contents(**{'README.md': ''}))
        with self.assertRaises(Blocked):
            ai_dev._clean_file(CONTRACT, '../evil.py', 'x = 1\n', None)
        with self.assertRaises(Blocked):
            self.generate(contents(**{'tests/test_app.py': 'import unittest\n'}))
        extra = contents(**{'tests/README.md': '# test notes\n'})
        self.assertNotIn('tests/README.md', self.generate(extra))

    def test_repair_must_change_something(self):
        with self.assertRaises(Blocked):
            self.generate(FILES, prior=dict(FILES), feedback='TypeError')

    def test_repeated_failing_file_does_not_abort_the_whole_repair(self):
        # Real run: app.py was named in the failure, the model returned it
        # unchanged twice, and the delivery stopped after attempt 1 of 3.
        # Another file did change, so the repair must continue and let the
        # trusted checks decide.
        variant = contents(**{'README.md': '# demo\n\npython app.py\n\n테스트: python -m unittest\n'})
        produced = self.generate(variant, prior=dict(FILES),
                                 feedback='app.py: update_done status=500; '
                                          'README.md: framework mismatch')
        self.assertEqual(produced['app.py'], FILES['app.py'])
        self.assertNotEqual(produced['README.md'], FILES['README.md'])
        events = self.store.db.execute(
            "SELECT count(*) FROM events WHERE kind='engineer_unchanged'").fetchone()[0]
        self.assertGreaterEqual(events, 2)

    def test_a_repair_that_changes_nothing_still_raises(self):
        with self.assertRaisesRegex(Blocked, '수정안이 원본과 같습니다'):
            self.generate(FILES, prior=dict(FILES),
                          feedback='app.py: update_done status=500')

    def test_markdown_fences_are_removed_from_source(self):
        fenced = contents(**{'app.py': '```python\ndef add(a, b):\n    return a + b\n```\n'})
        produced = self.generate(fenced)
        self.assertEqual(produced['app.py'], 'def add(a, b):\n    return a + b\n')

    def test_web_form_placeholder_attribute_is_not_an_unfinished_marker(self):
        page = ('import os\n'
                'PAGE = \'<form action="/api/tasks" method="post">\'\n'
                'PAGE += \'<input type="text" name="title" '
                'placeholder="업무 제목"><button>추가</button></form>\'\n')
        self.assertIn('placeholder="업무 제목"',
                      ai_dev._clean_file(CONTRACT, 'app.py', page, None))
        with self.assertRaises(Blocked):
            ai_dev._clean_file(CONTRACT, 'app.py',
                               'import os\n# placeholder\ndef run():\n    pass\n',
                               None)

    def test_write_files_refuses_traversal_and_overwrite(self):
        target = self.root / 'project'
        target.mkdir()
        ai_dev.write_files(target, {'app.py': 'print(1)\n'})
        self.assertTrue((target / 'app.py').is_file())
        with self.assertRaises(Blocked):
            ai_dev.write_files(target, {'app.py': 'print(2)\n'})
        ai_dev.write_files(target, {'app.py': 'print(2)\n'}, overwrite=True)
        self.assertEqual((target / 'app.py').read_text(encoding='utf-8'), 'print(2)\n')
        with self.assertRaises(Blocked):
            ai_dev.write_files(target, {'../evil.py': 'print(3)\n'})

    def test_compile_python_reports_real_syntax_errors(self):
        target = self.root / 'compile'
        target.mkdir()
        (target / 'ok.py').write_text('x = 1\n', encoding='utf-8')
        self.assertTrue(ai_dev.compile_python(target)['passed'])
        (target / 'bad.py').write_text('def broken(:\n', encoding='utf-8')
        self.assertFalse(ai_dev.compile_python(target)['passed'])

    def test_syntax_check_does_not_import_shadow_modules_or_start_a_process(self):
        target = self.root / 'shadows'
        target.mkdir()
        # These are data only. The subprocess boundary is blocked even before
        # the regression is fixed; the test never executes an attack payload.
        for name in ('py_compile.py', 'sitecustomize.py', 'app.py'):
            (target / name).write_text(
                "raise RuntimeError('source must never execute')\n", encoding='utf-8')
        before = {p.name: p.read_bytes() for p in target.iterdir()}
        with patch('subprocess.run', side_effect=AssertionError('host execution')):
            self.assertTrue(ai_dev.compile_python(target)['passed'])
        self.assertEqual({p.name: p.read_bytes() for p in target.iterdir()}, before)

    def test_write_files_refuses_windows_aliases_and_preserves_existing_temp_file(self):
        target = self.root / 'paths'
        target.mkdir()
        for name in ('C:drive.py', 'app.py:stream.py', 'NUL.py', 'sub/../app.py',
                     'sub\\app.py', 'sub./app.py'):
            with self.subTest(name=name), self.assertRaises(Blocked):
                ai_dev.write_files(target, {name: 'x = 1\n'})
        temporary = target / 'app.py.nexus-tmp'
        temporary.write_bytes(b'original temporary artifact')
        ai_dev.write_files(target, {'app.py': 'x = 1\n'})
        self.assertEqual(temporary.read_bytes(), b'original temporary artifact')

    def test_syntax_and_writes_refuse_linked_roots_and_nested_directories(self):
        outside = self.root / 'outside'
        outside.mkdir()
        original = outside / 'app.py'
        original.write_bytes(b'x = 1\n')
        target = self.root / 'project'
        target.mkdir()
        link = target / 'linked'
        if os.name == 'nt':
            import _winapi
            _winapi.CreateJunction(str(outside), str(link))
            self.addCleanup(os.rmdir, link)
        else:
            link.symlink_to(outside, target_is_directory=True)
            self.addCleanup(link.unlink)
        with patch('subprocess.run', side_effect=AssertionError('host execution')):
            for root in (target, link):
                with self.subTest(root=root), self.assertRaisesRegex(Blocked, 'reparse'):
                    ai_dev.compile_python(root)
            for root, name in ((link, 'app.py'), (target, 'linked/app.py')):
                with self.subTest(root=root), self.assertRaisesRegex(Blocked, 'reparse'):
                    ai_dev.write_files(root, {name: 'x = 2\n'}, overwrite=True)
        self.assertEqual(original.read_bytes(), b'x = 1\n')


class RepairTargetTests(unittest.TestCase):
    def test_a_test_path_does_not_name_the_project_app(self):
        reason = ('File "/work/project/tests/test_app.py", line 19, in '
                  'test_list_tasks')
        self.assertEqual(ai_dev.repair_targets(
            reason, ['app.py', 'tests/test_app.py', 'README.md']),
            {'tests/test_app.py'})

    def test_a_named_project_file_is_the_only_target(self):
        reason = ('Traceback (most recent call last):\n  File "'
                  '/work/project/app.py", line 163, in do_GET')
        self.assertEqual(ai_dev.repair_targets(
            reason, ['app.py', 'tests/test_app.py', 'README.md']),
            {'app.py'})

    def test_an_unknown_failure_rewrites_every_file(self):
        self.assertEqual(ai_dev.repair_targets('알 수 없는 실패',
                                              ['app.py', 'README.md']),
                         {'app.py', 'README.md'})


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name))
        self.addCleanup(self.store.close)
        self.calls = []

    def fake(self, result):
        def call(store, **kwargs):
            self.calls.append(kwargs)
            return result
        return call

    def test_review_verdict_must_be_consistent(self):
        good = ai_dev.review_code(
            self.store, task_id='t', request='업무 등록과 조회, 통계 보고서가 필요합니다.',
            contract=CONTRACT, files={'app.py': 'x = 1\n'}, evidence={'ok': True},
            model_fn=self.fake({'approved': True, 'findings': ['ok'],
                                'rejection_reasons': []}))
        self.assertTrue(good['approved'])
        self.assertEqual(self.calls[0]['role'], 'reviewer')
        with self.assertRaises(Blocked):
            ai_dev.review_code(
                self.store, task_id='t', request='업무 등록과 조회, 통계 보고서가 필요합니다.',
                contract=CONTRACT, files={'app.py': 'x = 1\n'}, evidence={},
                model_fn=self.fake({'approved': True, 'findings': [],
                                    'rejection_reasons': ['버그']}))
        with self.assertRaises(Blocked):
            ai_dev.review_code(
                self.store, task_id='t', request='업무 등록과 조회, 통계 보고서가 필요합니다.',
                contract=CONTRACT, files={'app.py': 'x = 1\n'}, evidence={},
                model_fn=self.fake({'approved': False, 'findings': [],
                                    'rejection_reasons': []}))

    def test_rejection_requires_a_reason(self):
        result = ai_dev.review_code(
            self.store, task_id='t', request='업무 등록과 조회, 통계 보고서가 필요합니다.',
            contract=CONTRACT, files={'app.py': 'x = 1\n'}, evidence={},
            model_fn=self.fake({'approved': False, 'findings': [],
                                'rejection_reasons': ['경로 검증이 없습니다']}))
        self.assertFalse(result['approved'])
        self.assertEqual(result['rejection_reasons'], ['경로 검증이 없습니다'])


if __name__ == '__main__':
    unittest.main()
