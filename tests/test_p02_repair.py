"""SPRINT 18-C2 P0-2: 오류 분류와 유한한 자동 재작업.

- 고칠 수 있는 내용 결함은 같은 담당자가 최대 3회까지 수리한다.
- 같은 원인이 반복되면 전략 변경으로 세고, 전략 변경 2회를 넘기면 멈춘다.
- 정책·계약·STOP·전송 같은 실패는 재시도하지 않고 사람에게 남긴다.
- 예산은 작업 상태에 저장되어 재개해도 초기화되지 않는다.
"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexus.broker import Broker
from nexus.engine import Engine
from nexus.models import MockModel
from nexus.repair import Repair, classify, normalize
from nexus.state import InfrastructureError, Store


class ClassificationTests(unittest.TestCase):
    def test_content_defects_are_repairable(self):
        for reason in ('Python test must import the program module under test: test_x.py',
                       'Container development check failed: 2 !== 1',
                       'Python 검증 실패: ModuleNotFoundError: No module named self_improvement',
                       'Missing required check files: notes.txt'):
            with self.subTest(reason=reason):
                self.assertEqual(classify(reason), 'content')

    def test_policy_and_contract_failures_are_not_retried(self):
        for reason in ('확인된 프로젝트 단계 밖의 파일이나 명령을 제안했습니다',
                       '승인된 하위 작업 기준이 변경됐습니다',
                       '긴급 중단 상태: 하위 프로세스를 종료했습니다',
                       '확인된 프로젝트 계획 밖의 경로'):
            with self.subTest(reason=reason):
                self.assertEqual(classify(reason), 'policy')

    def test_infrastructure_failures_are_not_retried(self):
        self.assertEqual(classify(InfrastructureError('로컬 모델 연결 실패')), 'infrastructure')
        self.assertEqual(classify('명령 시간 초과'), 'infrastructure')
        self.assertEqual(classify('로컬 AI 시작 실패: 서버 연결 없음'), 'infrastructure')

    def test_normalize_ignores_ids_and_numbers(self):
        self.assertEqual(normalize('line 19 in abcdef1234567890'), normalize('line 21 in 0123456789abcdef'))


class BudgetTests(unittest.TestCase):
    def _task(self, **kwargs):
        return {'id': 't', 'repair': kwargs.get('repair')}

    def test_three_content_repairs_then_stop(self):
        task = self._task()
        budget = Repair(task)
        self.assertEqual(budget.attempts_limit, 4)
        for reason in ('테스트 실패 알파', '테스트 실패 베타', '테스트 실패 감마'):
            self.assertTrue(budget.allow_repair(reason), reason)
        self.assertFalse(budget.allow_repair('새로운 네 번째 실패'))
        self.assertEqual(budget.used, (3, 0))

    def test_repeating_the_same_defect_switches_strategy(self):
        task = self._task()
        budget = Repair(task)
        self.assertTrue(budget.allow_repair('line 19 expected 2 got 1'))
        self.assertTrue(budget.allow_repair('line 19 expected 2 got 1'))
        self.assertEqual(budget.used, (2, 1))
        self.assertTrue(budget.allow_repair('line 19 expected 2 got 1'))
        self.assertEqual(budget.used, (3, 2))

    def test_strategy_limit_stops_a_repeated_defect_early(self):
        task = self._task()
        budget = Repair(task, strategy_limit=1)
        self.assertTrue(budget.allow_repair('same defect'))
        self.assertTrue(budget.allow_repair('same defect'))
        self.assertFalse(budget.allow_repair('same defect'))

    def test_budget_survives_a_restart(self):
        task = self._task()
        Repair(task).allow_repair('first defect')
        resumed = Repair(task)
        self.assertEqual(resumed.used, (1, 0))
        self.assertTrue(resumed.allow_repair('second defect'))
        self.assertEqual(resumed.used, (2, 0))

    def test_disabled_budget_allows_no_repair(self):
        task = self._task()
        budget = Repair(task, enabled=False)
        self.assertEqual(budget.attempts_limit, 1)
        self.assertFalse(budget.allow_repair('Python 검증 실패'))

    def test_repeated_defect_asks_for_a_different_approach(self):
        budget = Repair(self._task())
        budget.allow_repair('same defect')
        budget.allow_repair('same defect')
        self.assertTrue(budget.last_strategy_change)
        self.assertIn('전략을 바꾸세요', budget.feedback('same defect'))

    def test_feedback_names_the_real_workspace_files(self):
        budget = Repair(self._task())
        text = budget.feedback('ModuleNotFoundError: self_improvement', ['app.py', 'notes.txt'])
        self.assertIn('ModuleNotFoundError', text)
        self.assertIn('app.py', text)
        self.assertIn('없는 모듈·패키지를 import하지 말고', text)


class TeamRepairTargetTests(unittest.TestCase):
    """A repair rewrites the failing file, not every approved file."""

    def test_a_named_file_is_the_only_target(self):
        from nexus.team_dev import repair_targets
        self.assertEqual(repair_targets('Missing static reference: app.css',
                                        ['app.mjs', 'app.css']), ['app.css'])

    def test_a_test_path_does_not_name_a_project_file_prefix(self):
        from nexus.team_dev import repair_targets
        self.assertEqual(repair_targets(
            'File "/work/project/tests/test_app.py", line 19',
            ['app.py', 'tests/test_app.py']), ['tests/test_app.py'])

    def test_a_test_failure_targets_only_the_test_files(self):
        from nexus.team_dev import repair_targets
        reason = ('Container development check failed: {"name":"zero_values_0",'
                  '"message":"assert is not defined","line":12}')
        self.assertEqual(repair_targets(reason, ['sum.mjs', 'sum.test.mjs'],
                                        {'sum.test.mjs'}), ['sum.test.mjs'])

    def test_an_unknown_failure_rewrites_the_whole_step(self):
        from nexus.team_dev import repair_targets
        self.assertEqual(repair_targets('알 수 없는 실패', ['a.mjs', 'b.mjs']),
                         ['a.mjs', 'b.mjs'])


class EngineBudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.store = Store(root / 'state')
        self.addCleanup(self.store.close)
        self.broker = Broker(root / 'work', self.store)

    def test_disabled_repair_stops_after_the_first_failure(self):
        model = MockModel()
        bad = {'summary': 'x', 'actions': [
            {'kind': 'write', 'path': 'test_prog.py',
             'text': 'def test_x():\n    assert True\n', 'risk': 'low'}],
            'checks': [{'kind': 'python_test', 'path': 'test_prog.py'}]}
        with patch.object(model, 'worker', return_value=bad):
            task = Engine(self.store, self.broker, model, max_revisions=0).run('goal')
        self.assertEqual(task['status'], 'BLOCKED')
        self.assertEqual(task['attempts'], 1)

    def test_repair_event_records_the_budget(self):
        model = MockModel()
        bad = {'summary': 'x', 'actions': [
            {'kind': 'write', 'path': 'test_prog.py',
             'text': 'def test_x():\n    assert True\n', 'risk': 'low'}],
            'checks': [{'kind': 'python_test', 'path': 'test_prog.py'}]}
        # The repair itself is recorded; the second proposal is a schema defect
        # that is not auto-repairable, so the task honestly stops there.
        unfixable = {'summary': 'x', 'actions': 'invalid', 'checks': []}
        with patch.object(model, 'worker', side_effect=[bad, unfixable]):
            task = Engine(self.store, self.broker, model).run('goal')
        self.assertEqual(task['status'], 'BLOCKED')
        self.assertEqual((task['repair']['content'], task['repair']['strategy']), (1, 0))
        rows = self.store.db.execute(
            "SELECT data FROM events WHERE task=? AND kind='repair_attempt'",
            (task['id'],)).fetchall()
        self.assertTrue(rows)
        self.assertIn('내용 수정', str([row[0] for row in rows]))


if __name__ == '__main__':
    unittest.main()
