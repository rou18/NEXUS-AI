"""SPRINT 29 regressions: request trace, content fidelity and function repair."""
import unittest

from nexus import ai_dev, coordinator, engine, qa
from nexus.blog_live import _manuscript_failures
from nexus.state import Blocked


class RequestTraceTests(unittest.TestCase):
    def test_request_contract_pins_the_original_request_and_criteria(self):
        plan = {'requirements': [{'id': 'D1', 'text': '지출을 등록한다'},
                                 {'id': 'D2', 'text': '월별 합계를 본다'}]}
        contract = coordinator.request_contract('지출 관리 앱을 만들어줘', plan)
        self.assertEqual(contract['request'], '지출 관리 앱을 만들어줘')
        self.assertEqual([row['id'] for row in contract['requirements']], ['D1', 'D2'])

    def test_step_context_carries_the_request_and_only_this_steps_criteria(self):
        task = {'request_contract': {'request': '원본 요청',
                                     'requirements': [{'id': 'D1', 'text': 'a'}]}}
        context = coordinator.step_request_context(task, [{'id': 'D2', 'text': 'b'}])
        self.assertEqual(context['request'], '원본 요청')
        self.assertEqual(context['requirements'], ['b'])

    def test_requirements_trace_links_requirement_to_step_and_file(self):
        task = {'request_contract': {'request': '요청'},
                'project_plan': {'requirements': [{'id': 'D1', 'text': 't'}],
                                 'steps': [{'id': 's1', 'requirement_ids': ['D1'],
                                            'paths': ['app.py']}]},
                'result_files': {'app.py': 'sha'}}
        trace = coordinator.requirements_trace(task)
        self.assertEqual(trace['request'], '요청')
        self.assertEqual(trace['requirements'][0]['steps'], ['s1'])
        self.assertEqual(trace['requirements'][0]['paths'], ['app.py'])
        self.assertEqual(trace['result_files'], ['app.py'])

    def test_worker_goal_keeps_the_original_request_and_criteria(self):
        task = {'goal': '단계 목표',
                'request_context': {'request': '원본 요청',
                                    'requirements': ['완료 기준 하나']}}
        goal = engine.worker_goal(task)
        self.assertIn('단계 목표', goal)
        self.assertIn('원본 요청', goal)
        self.assertIn('완료 기준 하나', goal)

    def test_worker_goal_without_context_is_unchanged(self):
        self.assertEqual(engine.worker_goal({'goal': '그대로'}), '그대로')


class FidelityTests(unittest.TestCase):
    def test_stack_terms_are_derived_from_the_request(self):
        self.assertEqual(qa.stack_terms('Python 표준 라이브러리로 만든다')['required'],
                         ('Python',))
        self.assertIn('npm', qa.stack_terms('Python으로 만든다')['forbidden'])
        self.assertEqual(qa.stack_terms('일반적인 글')['required'], ())

    def test_fidelity_items_fail_a_missing_requirement_and_a_wrong_stack(self):
        items = qa.fidelity_items('이 글은 npm으로 만들었다', required=['Python'],
                                  forbidden=['npm'])
        scores = {row['key']: row['score'] for row in items}
        self.assertEqual(scores['required:Python'], 0)
        self.assertEqual(scores['forbidden:npm'], 0)
        result = qa.score(items)
        self.assertFalse(result['passed'])
        self.assertTrue(result['fix_requests'])

    def test_fidelity_items_pass_when_the_stack_matches(self):
        items = qa.fidelity_items('Python 표준 라이브러리로 만들었다',
                                  required=['Python'], forbidden=['npm'])
        self.assertTrue(qa.score(items)['passed'])

    def test_blog_manuscript_rejects_a_contradicting_stack(self):
        sources = [{'citation': 1, 'content': 'x'}, {'citation': 2, 'content': 'y'}]
        body = 'python 지출 관리 앱 ' + '단어 ' * 400 + ' [1] [2] npm'
        failures = _manuscript_failures('t' * 20, 'm' * 40, body, sources,
                                        'Python 지출 관리 앱', 100)
        self.assertTrue(any('npm' in row for row in failures))
        self.assertFalse(any('기술 스택이 본문에 없습니다' in row for row in failures))

    def test_blog_manuscript_rejects_a_missing_required_stack(self):
        sources = [{'citation': 1, 'content': 'x'}, {'citation': 2, 'content': 'y'}]
        body = '지출 관리 앱 ' + '단어 ' * 400 + ' [1] [2]'
        failures = _manuscript_failures('t' * 20, 'm' * 40, body, sources,
                                        'Python 지출 관리 앱', 100)
        self.assertTrue(any('Python' in row for row in failures))


class RepairFocusTests(unittest.TestCase):
    SOURCE = ('import os\n\n\nclass Store:\n'
              '    def add(self, value):\n        return value\n\n'
              '    def monthly_total(self, month):\n        return 0\n\n'
              '    def _validate_amount(self, value):\n        return value\n\n'
              '    def other(self):\n        return 2\n')

    def test_function_index_reports_exact_spans(self):
        rows = {row['name']: row for row in ai_dev.function_index(self.SOURCE)}
        self.assertEqual(rows['add']['start'], 5)
        self.assertEqual(rows['add']['end'], 6)
        self.assertEqual(rows['add']['indent'], 4)

    def test_focus_selects_the_functions_the_failure_names(self):
        feedback = ('- monthly_total: total 0\n- monthly_by_category: total 0\n'
                    '- reject_bool_amount: status=201 amount true\n'
                    '- reject_update_bool: amount true\n')
        focus = ai_dev.repair_focus(self.SOURCE, feedback)
        self.assertIn('def monthly_total', focus)
        self.assertIn('def _validate_amount', focus)
        self.assertNotIn('def other', focus)
        self.assertIn('import os', focus)

    def test_focus_falls_back_to_the_whole_file_when_nothing_matches(self):
        self.assertEqual(ai_dev.repair_focus(self.SOURCE, 'no matching name'),
                         self.SOURCE)

    def test_failure_feedback_does_not_target_the_test_file_when_the_app_fails(self):
        from nexus import delivery
        contract = delivery.CONTRACTS['expense-app']
        acceptance = {'checks': [
            {'name': 'home_renders_expense', 'ok': False, 'detail': 'x'},
            {'name': 'unittest_suite', 'ok': False, 'detail': 'y'}]}
        text = delivery.failure_feedback(contract, acceptance)
        self.assertIn('수정 대상 파일: app.py', text)
        self.assertNotIn('수정 대상 파일: tests/test_app.py', text)

    def test_repair_targets_honours_explicit_file_lines(self):
        feedback = ('수정 대상 파일: app.py  (요구사항 R1)\n'
                    '  - unittest_suite: tests/test_app.py failed\n')
        self.assertEqual(
            ai_dev.repair_targets(feedback, ['app.py', 'tests/test_app.py']),
            {'app.py'})

    def test_focus_keeps_an_anchor_unique_in_the_full_file(self):
        feedback = '- monthly_total: total 0'
        focus = ai_dev.repair_focus(self.SOURCE, feedback)
        anchor = '        return 0\n'
        self.assertEqual(focus.count(anchor), 1)
        self.assertEqual(self.SOURCE.count(anchor), 1)


if __name__ == '__main__':
    unittest.main()
