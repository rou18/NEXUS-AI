"""P0-1: 자연어 기반 계획 — 검사 계약 자동 보완 기능 테스트.

검증 항목:
- auto_complete_checks가 경로에 대응하는 checks를 올바르게 삽입한다.
- 이미 covers된 경로는 중복 삽입하지 않는다.
- text_equals / browser_text 계약은 자동 삽입 대상이 아니다.
- Python 일반 파일은 python_syntax, unittest 파일(test_*.py/*_test.py)은 python_test,
  TXT/Markdown은 text_nonempty로 보완한다.
- 형식이 잘못된 계획은 임의 수정 없이 그대로 반환한다.
- 계획 검증 흐름(validate_project 전)에 auto_complete가 실제로 작동한다.
- 원본 plan dict를 변경하지 않는다 (deep copy).
"""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexus.coordinator import auto_complete_checks, validate_project, Coordinator
from nexus.state import Store, Blocked, digest
from nexus.broker import Broker, run_checks, validate_plan
from nexus.models import MockModel


# ---------------------------------------------------------------------------
# 단위 테스트 — auto_complete_checks
# ---------------------------------------------------------------------------
class AutoCompleteChecksTests(unittest.TestCase):

    def _make_plan(self, paths, checks=None):
        """단일 단계 계획을 만드는 헬퍼."""
        checks = checks or []
        return {
            'summary': '테스트 계획',
            'requirements': [{'id': 'r1', 'text': '요구사항'}],
            'steps': [
                {
                    'id': 's1', 'title': '단계 1',
                    'goal': '파일 작성',
                    'paths': paths,
                    'checks': checks,
                    'requirement_ids': ['r1'],
                }
            ],
        }

    # ----- 기본 삽입 -----

    def test_mjs_gets_node_syntax(self):
        plan = self._make_plan(['app.mjs'])
        result = auto_complete_checks(plan)
        checks = result['steps'][0]['checks']
        self.assertEqual(len(checks), 1)
        self.assertEqual(checks[0], {'kind': 'node_syntax', 'path': 'app.mjs'})

    def test_test_mjs_gets_node_test(self):
        plan = self._make_plan(['app.test.mjs'])
        result = auto_complete_checks(plan)
        checks = result['steps'][0]['checks']
        self.assertEqual(checks[0]['kind'], 'node_test')

    def test_spec_mjs_gets_node_test(self):
        plan = self._make_plan(['util.spec.mjs'])
        result = auto_complete_checks(plan)
        self.assertEqual(result['steps'][0]['checks'][0]['kind'], 'node_test')

    def test_js_gets_node_syntax(self):
        plan = self._make_plan(['bundle.js'])
        result = auto_complete_checks(plan)
        self.assertEqual(result['steps'][0]['checks'][0]['kind'], 'node_syntax')

    def test_cjs_gets_node_syntax(self):
        plan = self._make_plan(['legacy.cjs'])
        result = auto_complete_checks(plan)
        self.assertEqual(result['steps'][0]['checks'][0]['kind'], 'node_syntax')

    def test_html_gets_web_build(self):
        plan = self._make_plan(['index.html'])
        result = auto_complete_checks(plan)
        self.assertEqual(result['steps'][0]['checks'][0]['kind'], 'web_build')

    # ----- 중복 방지 -----

    def test_already_covered_path_not_duplicated(self):
        existing = [{'kind': 'node_syntax', 'path': 'app.mjs'}]
        plan = self._make_plan(['app.mjs'], checks=existing)
        result = auto_complete_checks(plan)
        self.assertEqual(result['steps'][0]['checks'], existing)

    def test_partial_coverage_only_fills_missing(self):
        existing = [{'kind': 'node_syntax', 'path': 'app.mjs'}]
        plan = self._make_plan(['app.mjs', 'app.test.mjs'], checks=existing)
        result = auto_complete_checks(plan)
        checks = result['steps'][0]['checks']
        self.assertEqual(len(checks), 2)
        kinds = {c['path']: c['kind'] for c in checks}
        self.assertEqual(kinds['app.mjs'], 'node_syntax')
        self.assertEqual(kinds['app.test.mjs'], 'node_test')

    # ----- 검사-경로 결합 완성 (검사가 가리키는 파일을 단계 산출물로 선언) -----

    def test_check_target_not_in_paths_is_declared(self):
        existing = [
            {'kind': 'python_syntax', 'path': 'main.py'},
            {'kind': 'python_test', 'path': 'test_main.py'},
        ]
        plan = self._make_plan(['main.py'], checks=existing)
        result = auto_complete_checks(plan)
        self.assertEqual(result['steps'][0]['paths'], ['main.py', 'test_main.py'])
        self.assertEqual(result['steps'][0]['checks'], existing)

    def test_declaring_check_target_never_drops_checks(self):
        existing = [{'kind': 'node_syntax', 'path': 'app.mjs'},
                    {'kind': 'text_nonempty', 'path': 'notes.txt'}]
        plan = self._make_plan(['app.mjs'], checks=existing)
        result = auto_complete_checks(plan)
        self.assertEqual(result['steps'][0]['checks'], existing)
        self.assertEqual(result['steps'][0]['paths'], ['app.mjs', 'notes.txt'])

    def test_check_target_casefold_duplicate_not_declared_again(self):
        existing = [{'kind': 'node_syntax', 'path': 'APP.MJS'}]
        plan = self._make_plan(['app.mjs'], checks=existing)
        result = auto_complete_checks(plan)
        self.assertEqual(result['steps'][0]['paths'], ['app.mjs'])
        self.assertEqual(len(result['steps'][0]['checks']), 2)

    # ----- Python / TXT / Markdown 보완 -----

    def test_py_file_gets_python_syntax(self):
        plan = self._make_plan(['main.py'])
        result = auto_complete_checks(plan)
        self.assertEqual(result['steps'][0]['checks'],
                         [{'kind': 'python_syntax', 'path': 'main.py'}])

    def test_txt_file_gets_text_nonempty(self):
        plan = self._make_plan(['readme.txt'])
        result = auto_complete_checks(plan)
        self.assertEqual(result['steps'][0]['checks'],
                         [{'kind': 'text_nonempty', 'path': 'readme.txt'}])

    def test_md_file_gets_text_nonempty(self):
        plan = self._make_plan(['notes.md'])
        result = auto_complete_checks(plan)
        self.assertEqual(result['steps'][0]['checks'],
                         [{'kind': 'text_nonempty', 'path': 'notes.md'}])

    def test_markdown_file_gets_text_nonempty(self):
        plan = self._make_plan(['guide.markdown'])
        result = auto_complete_checks(plan)
        self.assertEqual(result['steps'][0]['checks'][0]['kind'], 'text_nonempty')

    def test_python_test_file_uses_python_test(self):
        for path in ('test_main.py', 'pkg/worker_test.py'):
            with self.subTest(path=path):
                result = auto_complete_checks(self._make_plan([path]))
                self.assertEqual(result['steps'][0]['checks'][0]['kind'], 'python_test')

    def test_css_json_svg_get_text_nonempty(self):
        plan = self._make_plan(['style.css', 'data.json', 'icon.svg'])
        result = auto_complete_checks(plan)
        kinds = {c['path']: c['kind'] for c in result['steps'][0]['checks']}
        self.assertEqual(kinds, {'style.css': 'text_nonempty', 'data.json': 'text_nonempty',
                                 'icon.svg': 'text_nonempty'})

    def test_unsupported_extension_not_inserted(self):
        plan = self._make_plan(['archive.bin'])
        result = auto_complete_checks(plan)
        self.assertEqual(result['steps'][0]['checks'], [])

    def test_text_equals_check_preserved_and_no_duplicate(self):
        """text_equals check가 있는 경로는 자동 삽입이 없어야 한다."""
        existing = [{'kind': 'text_equals', 'path': 'out.txt', 'expected': '완료'}]
        plan = self._make_plan(['out.txt'], checks=existing)
        result = auto_complete_checks(plan)
        # text_equals는 covered paths에 포함 → 추가 삽입 없음
        self.assertEqual(result['steps'][0]['checks'], existing)

    # ----- 불변성 -----

    def test_does_not_mutate_original(self):
        plan = self._make_plan(['app.mjs'])
        original = copy.deepcopy(plan)
        auto_complete_checks(plan)
        self.assertEqual(plan, original)

    # ----- 다단계 계획 -----

    def test_multiple_steps_each_patched_independently(self):
        plan = {
            'summary': '이단계',
            'requirements': [{'id': 'r1', 'text': 'req'}, {'id': 'r2', 'text': 'req2'}],
            'steps': [
                {'id': 's1', 'title': '1단계', 'goal': 'g', 'paths': ['a.mjs'],
                 'checks': [], 'requirement_ids': ['r1']},
                {'id': 's2', 'title': '2단계', 'goal': 'g', 'paths': ['b.test.mjs'],
                 'checks': [], 'requirement_ids': ['r2']},
            ]
        }
        result = auto_complete_checks(plan)
        self.assertEqual(result['steps'][0]['checks'][0]['kind'], 'node_syntax')
        self.assertEqual(result['steps'][1]['checks'][0]['kind'], 'node_test')

    # ----- 빈 계획 / 엣지 케이스 -----

    def test_empty_steps_returns_unchanged(self):
        plan = {'summary': '빈', 'requirements': [], 'steps': []}
        result = auto_complete_checks(plan)
        self.assertEqual(result['steps'], [])

    def test_plan_without_steps_key(self):
        plan = {'summary': '없음'}
        result = auto_complete_checks(plan)
        self.assertNotIn('steps', result)

    # ----- 형식 오류 계획 방어 -----

    def test_non_dict_plan_returned_as_is(self):
        self.assertEqual(auto_complete_checks(None), None)
        self.assertEqual(auto_complete_checks(['not', 'a', 'plan']), ['not', 'a', 'plan'])

    def test_steps_not_list_returned_unchanged(self):
        plan = {'summary': 's', 'requirements': [], 'steps': 'invalid'}
        self.assertEqual(auto_complete_checks(plan), plan)

    def test_non_dict_step_skipped(self):
        plan = {'summary': 's', 'requirements': [], 'steps': ['invalid']}
        self.assertEqual(auto_complete_checks(plan), plan)

    def test_paths_not_list_skipped(self):
        plan = {'summary': 's', 'requirements': [], 'steps': [
            {'id': 's1', 'title': 't', 'goal': 'g', 'paths': 'app.mjs',
             'checks': [], 'requirement_ids': ['r1']}]}
        self.assertEqual(auto_complete_checks(plan), plan)

    def test_checks_not_list_skipped(self):
        plan = {'summary': 's', 'requirements': [], 'steps': [
            {'id': 's1', 'title': 't', 'goal': 'g', 'paths': ['app.mjs'],
             'checks': 'invalid', 'requirement_ids': ['r1']}]}
        self.assertEqual(auto_complete_checks(plan), plan)

    def test_non_string_path_skipped(self):
        plan = {'summary': 's', 'requirements': [], 'steps': [
            {'id': 's1', 'title': 't', 'goal': 'g', 'paths': ['app.mjs', 7],
             'checks': [], 'requirement_ids': ['r1']}]}
        result = auto_complete_checks(plan)
        self.assertEqual(result['steps'][0]['checks'],
                         [{'kind': 'node_syntax', 'path': 'app.mjs'}])

    def test_non_dict_check_does_not_crash(self):
        plan = {'summary': 's', 'requirements': [], 'steps': [
            {'id': 's1', 'title': 't', 'goal': 'g', 'paths': ['app.mjs'],
             'checks': ['invalid'], 'requirement_ids': ['r1']}]}
        result = auto_complete_checks(plan)
        self.assertEqual(result['steps'][0]['checks'],
                         ['invalid', {'kind': 'node_syntax', 'path': 'app.mjs'}])


# ---------------------------------------------------------------------------
# text_nonempty 검사 계약 — Broker 검증/실행
# ---------------------------------------------------------------------------
class TextNonEmptyCheckTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.store = Store(root / 'state')
        self.addCleanup(self.store.close)
        self.broker = Broker(root / 'work', self.store)

    def test_validate_plan_accepts_text_nonempty(self):
        plan = {'summary': 's',
                'actions': [{'kind': 'write', 'path': 'notes.md', 'text': '# 제목'}],
                'checks': [{'kind': 'text_nonempty', 'path': 'notes.md'}]}
        validate_plan(plan, self.broker)
        self.assertEqual(plan['checks'][0]['kind'], 'text_nonempty')

    def test_run_checks_accepts_non_empty_text(self):
        (self.broker.root / 'notes.md').write_text('# 제목\n내용', encoding='utf-8')
        results = run_checks([{'kind': 'text_nonempty', 'path': 'notes.md'}],
                             self.broker.read)
        self.assertTrue(results[0]['passed'])

    def test_run_checks_rejects_empty_or_whitespace(self):
        for text in ('', '   \n\t'):
            with self.subTest(text=text):
                (self.broker.root / 'empty.txt').write_text(text, encoding='utf-8')
                with self.assertRaises(Blocked):
                    run_checks([{'kind': 'text_nonempty', 'path': 'empty.txt'}],
                               self.broker.read)

    def test_run_checks_syntax_error_names_type_and_line(self):
        with self.assertRaises(Blocked) as caught:
            run_checks([{'kind': 'python_syntax', 'path': 'app.py'}],
                       lambda path: 'def broken(:\n')
        message = str(caught.exception)
        self.assertIn('Python 검증 실패', message)
        self.assertIn('SyntaxError', message)
        self.assertIn('line 1', message)

    def test_validate_plan_rejects_extra_fields(self):
        plan = {'summary': 's',
                'actions': [{'kind': 'write', 'path': 'notes.md', 'text': 'x'}],
                'checks': [{'kind': 'text_nonempty', 'path': 'notes.md', 'expected': 'x'}]}
        with self.assertRaises(Blocked):
            validate_plan(plan, self.broker)


# ---------------------------------------------------------------------------
# 통합 테스트 — Coordinator.run() 에서 auto_complete_checks 작동
# ---------------------------------------------------------------------------
def _proposal_missing_check():
    """checks가 비어 있는 단계를 가진 계획 (모델이 checks를 빠뜨린 상황 시뮬레이션)."""
    return {
        'summary': '자동 보완 테스트',
        'requirements': [{'id': 'r1', 'text': '앱 파일 생성'}],
        'steps': [
            {
                'id': 's1', 'title': '앱 작성',
                'goal': 'app.mjs에 로직 작성',
                'paths': ['app.mjs'],
                'checks': [],          # ← 의도적으로 비어있음
                'requirement_ids': ['r1'],
            }
        ],
    }


SPEC = {
    'project_id': 'nexus-ai', 'chapter': None, 'title': 'TEST',
    'purpose': '테스트', 'requirements': [],
    'sources': [{'path': 'dummy.md', 'sha256': 'a' * 64, 'excerpt': 'x'}],
    'source_fingerprint': 'a' * 64,
}


class AutoCompleteIntegrationTests(unittest.TestCase):

    def setUp(self):
        from nexus.coordinator import Coordinator

        class FixedModel(MockModel):
            config = {'mode': 'local'}
            def planner(self, goal, project, history, task):
                return _proposal_missing_check()

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.store = Store(root / 'state')
        self.addCleanup(self.store.close)
        self.broker = Broker(root / 'work', self.store)
        self.model = FixedModel()
        self.coord = Coordinator(self.store, self.broker, self.model)
        # 프로젝트 명세 모킹 (stage=None → 자유 계획)
        self._spec_patch = patch('nexus.coordinator.load_project', return_value=dict(SPEC))
        self._spec_patch.start()
        self.addCleanup(self._spec_patch.stop)
        self._stage_patch = patch('nexus.coordinator.detect_stage', return_value=None)
        self._stage_patch.start()
        self.addCleanup(self._stage_patch.stop)

    def test_missing_check_auto_completed_and_plan_accepted(self):
        """모델이 checks를 비워도 auto_complete 후 PLAN_REVIEW로 진행한다."""
        result = self.coord.run('앱 파일을 만들어')
        # auto_complete_checks 덕분에 BLOCKED가 아닌 PLAN_REVIEW여야 한다.
        self.assertEqual(result['status'], 'PLAN_REVIEW',
                         msg=f"예상 PLAN_REVIEW, 실제: {result['status']} / {result.get('next_action')}")
        plan = result['project_plan']
        step_checks = plan['steps'][0]['checks']
        # app.mjs → node_syntax 가 자동 삽입돼야 한다.
        self.assertTrue(any(c['path'] == 'app.mjs' and c['kind'] == 'node_syntax'
                            for c in step_checks),
                        msg=f"node_syntax check 미삽입: {step_checks}")

    def test_contract_auto_completed_event_recorded(self):
        """auto_complete가 작동하면 contract_auto_completed 이벤트가 기록된다."""
        result = self.coord.run('앱 파일을 만들어')
        self.assertEqual(result['status'], 'PLAN_REVIEW')
        task_id = result['id']
        events = self.store.db.execute(
            "SELECT data FROM events WHERE task=? AND kind='contract_auto_completed'",
            (task_id,)
        ).fetchall()
        self.assertTrue(len(events) >= 1, msg='contract_auto_completed 이벤트가 기록되지 않았습니다')

    def test_python_txt_md_plan_auto_completed(self):
        """Python/TXT/Markdown 경로만 있는 계획도 자동 보완 후 PLAN_REVIEW로 진행한다."""

        class MultiFormatModel(MockModel):
            config = {'mode': 'local'}
            def planner(self, goal, project, history, task):
                return {
                    'summary': '여러 형식 파일 생성',
                    'requirements': [{'id': 'r1', 'text': '세 파일을 만든다'}],
                    'steps': [{
                        'id': 's1', 'title': '파일 작성', 'goal': '세 파일 작성',
                        'paths': ['script.py', 'notes.txt', 'guide.md'],
                        'checks': [], 'requirement_ids': ['r1'],
                    }],
                }

        from nexus.coordinator import Coordinator
        coord = Coordinator(self.store, self.broker, MultiFormatModel())
        result = coord.run('작업 기록과 안내 문서, 스크립트 프로그램을 제작해')
        self.assertEqual(result['status'], 'PLAN_REVIEW',
                         msg=f"예상 PLAN_REVIEW, 실제: {result['status']} / {result.get('next_action')}")
        checks = result['project_plan']['steps'][0]['checks']
        kinds = {c['path']: c['kind'] for c in checks}
        self.assertEqual(kinds, {'script.py': 'python_syntax',
                                 'notes.txt': 'text_nonempty',
                                 'guide.md': 'text_nonempty'})

    def test_python_txt_md_project_end_to_end_and_independent_checks(self):
        """자연어 계획 → 승인 → 실제 쓰기 → 독립 검사 → 결과 검토까지 완료한다."""

        class MultiFormatModel(MockModel):
            config = {'mode': 'local'}
            def planner(self, goal, project, history, task):
                return {
                    'summary': '여러 형식 파일 생성',
                    'requirements': [{'id': 'r1', 'text': '세 파일을 만든다'}],
                    'steps': [{
                        'id': 's1', 'title': '파일 작성', 'goal': '세 파일 작성',
                        'paths': ['script.py', 'notes.txt', 'guide.md'],
                        'checks': [], 'requirement_ids': ['r1'],
                    }],
                }
            def worker(self, goal, task):
                texts = {'script.py': 'def answer():\n    return 42\n',
                         'notes.txt': '작업 기록\n',
                         'guide.md': '# 안내\n내용\n'}
                return {
                    'summary': '세 파일 작성',
                    'actions': [{'kind': 'write', 'path': p, 'text': t} for p, t in texts.items()],
                    'checks': [{'kind': 'python_syntax', 'path': 'script.py'},
                               {'kind': 'text_nonempty', 'path': 'notes.txt'},
                               {'kind': 'text_nonempty', 'path': 'guide.md'}],
                }

        from nexus.coordinator import Coordinator
        coord = Coordinator(self.store, self.broker, MultiFormatModel())
        task = coord.run('작업 기록과 안내 문서, 스크립트 프로그램을 제작해')
        self.assertEqual(task['status'], 'PLAN_REVIEW')
        coord.accept_plan(task['id'], task['plan_hash'])
        done = coord.resume(task['id'])
        self.assertEqual(done['status'], 'REVIEW_REQUIRED',
                         msg=f"{done['status']} / {done.get('next_action')}")
        work = Path(task['workspace'])
        self.assertEqual((work / 'script.py').read_text(encoding='utf-8'),
                         'def answer():\n    return 42\n')
        self.assertEqual((work / 'notes.txt').read_text(encoding='utf-8'),
                         '작업 기록\n')
        self.assertEqual((work / 'guide.md').read_text(encoding='utf-8'),
                         '# 안내\n내용\n')
        check_kinds = {row['kind'] for row in done['evidence']['project_checks']}
        self.assertEqual(check_kinds, {'python_syntax', 'text_nonempty'})
        self.assertEqual(coord.accept_result(task['id'], done['result_hash'])['status'], 'COMPLETED')

    def test_plan_already_complete_no_event(self):
        """checks가 이미 채워진 계획에는 auto_complete 이벤트가 없어야 한다."""

        class CompleteModel(MockModel):
            config = {'mode': 'local'}
            def planner(self, goal, project, history, task):
                p = _proposal_missing_check()
                p['steps'][0]['checks'] = [{'kind': 'node_syntax', 'path': 'app.mjs'}]
                return p

        from nexus.coordinator import Coordinator
        coord2 = Coordinator(self.store, self.broker, CompleteModel())
        result = coord2.run('앱 파일을 만들어')
        self.assertEqual(result['status'], 'PLAN_REVIEW')
        task_id = result['id']
        events = self.store.db.execute(
            "SELECT data FROM events WHERE task=? AND kind='contract_auto_completed'",
            (task_id,)
        ).fetchall()
        self.assertEqual(len(events), 0, msg='이미 완전한 계획에 불필요한 이벤트가 기록됐습니다')


if __name__ == '__main__':
    unittest.main()
