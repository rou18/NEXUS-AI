"""The browser QA trial's decisions, tested without launching Chrome."""
import unittest

from nexus.browser_qa import (console_errors, evaluate, http_errors, page_id,
                              screenshot_name)


def evidence(**overrides):
    base = {
        'navigation': 'Successfully navigated to http://127.0.0.1:8899/',
        'dom': {'title': '지출 관리', 'hasExpenseForm': True,
                'fields': ['date', 'category', 'amount', 'memo'],
                'hasFilterForm': True, 'monthInput': 1, 'rows': 0},
        'console': '', 'network': '',
        'screenshot_png': True, 'screenshot_bytes': 1024,
        'interaction': None,
    }
    base.update(overrides)
    return base


class PageSelectionTests(unittest.TestCase):
    def test_latest_page_for_the_target_wins(self):
        listing = ('1: about:blank\n'
                   '2: http://127.0.0.1:8791/ [selected]\n'
                   '3: http://127.0.0.1:9222/json\n'
                   '7: http://127.0.0.1:8791/tasks')
        self.assertEqual(page_id(listing, 'http://127.0.0.1:8791'), 7)

    def test_blank_only_falls_back_without_crashing(self):
        self.assertEqual(page_id('1: about:blank', 'http://127.0.0.1:8899'), 1)
        self.assertEqual(page_id('', 'http://127.0.0.1:8899'), 1)

    def test_screenshot_name_is_windows_safe(self):
        name = screenshot_name('http://127.0.0.1:8899', '지출 관리: 앱')
        self.assertNotIn(':', name)
        self.assertTrue(name.startswith('mcp-127.0.0.1-8899-'))
        self.assertTrue(name.endswith('.png'))


class LogParsingTests(unittest.TestCase):
    def test_only_console_errors_are_kept(self):
        raw = ('msgid=1 [log] started\n'
               'msgid=2 [error] undefinedFunctionForQa is not defined\n'
               'msgid=3 [assert] boom')
        rows = console_errors(raw)
        self.assertEqual([row['id'] for row in rows], [2, 3])

    def test_http_errors_are_4xx_and_5xx_only(self):
        raw = ('reqid=1 GET http://x/ [200]\n'
               'reqid=2 GET http://x/api [500]\n'
               'reqid=3 GET http://x/missing [404]')
        self.assertEqual([row['status'] for row in http_errors(raw)], [500, 404])


class EvaluationTests(unittest.TestCase):
    def test_healthy_page_with_favicon_404_passes(self):
        result = evaluate(evidence(
            network='reqid=1 GET http://127.0.0.1:8899/favicon.ico [404]'))
        self.assertTrue(result['passed'], result['checks'])
        self.assertTrue(result['favicon_404_ignored'])

    def test_missing_form_and_console_error_fail(self):
        result = evaluate(evidence(
            dom={'title': '지출', 'hasExpenseForm': False, 'fields': [],
                 'hasFilterForm': True, 'monthInput': 1},
            console='msgid=1 [error] undefinedFunctionForQa is not defined'))
        self.assertFalse(result['passed'])
        failed = {row['name'] for row in result['checks'] if not row['ok']}
        self.assertEqual(failed, {'dom_expense_form', 'no_page_console_errors'})

    def test_interaction_is_checked_when_it_ran(self):
        passed = evaluate(evidence(interaction={'ok': True, 'rows': 1}))
        self.assertIn('ui_registers_expense',
                      [row['name'] for row in passed['checks']])
        self.assertTrue(passed['passed'])
        failed = evaluate(evidence(interaction={'ok': False, 'rows': 0}))
        self.assertFalse(failed['passed'])

    def test_missing_screenshot_fails(self):
        result = evaluate(evidence(screenshot_png=False, screenshot_bytes=0))
        self.assertFalse(result['passed'])
        self.assertIn('screenshot_saved',
                      {row['name'] for row in result['checks'] if not row['ok']})


if __name__ == '__main__':
    unittest.main()
