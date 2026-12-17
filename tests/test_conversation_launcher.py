import contextlib
import io
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

from nexus import launcher
from nexus.state import Blocked


class ConversationLauncherTests(unittest.TestCase):
    def run_conversation(self, inputs, responses):
        output = io.StringIO()
        coordinator = Mock()
        replies = iter(responses)

        def message(text, session_id=None, progress=None):
            progress('계획과 작업 기록을 확인하고 있습니다.')
            reply = next(replies)
            if isinstance(reply, BaseException):
                raise reply
            return reply

        coordinator.message.side_effect = message
        constructor = Mock(return_value=coordinator)
        module = types.ModuleType('nexus.coordinator')
        module.Coordinator = constructor
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = {'state': str(root / 'state'), 'workspace': str(root / 'work')}
            with patch.dict(sys.modules, {'nexus.coordinator': module}), \
                 patch.object(launcher, 'defaults', return_value=paths), \
                 patch.object(launcher, 'start') as start, \
                 patch('nexus.models.Router') as router, \
                 patch('nexus.__main__.main', side_effect=AssertionError('Conversation must use Coordinator')), \
                 patch('builtins.input', side_effect=inputs), \
                 patch.object(sys, 'argv', ['launcher', 'run']), \
                 contextlib.redirect_stdout(output):
                code = launcher.main()
            stopped = (root / 'state/STOP').exists()
            self.assertEqual(start.call_count, 1)
            self.assertEqual(router.call_count, 1)
            self.assertFalse(router.call_args.kwargs.get('allow_cloud', False))
            self.assertEqual(router.call_args.args[1]['mode'], 'local')
        return code, output.getvalue(), coordinator, stopped

    def test_multiple_turns_preserve_session_and_render_readable_plan(self):
        plan = '사무실 화면 계획\n1. 작업 상태 표시\n2. 대화 기록 연결\n계획 승인 후 실행합니다.'
        code, output, coordinator, stopped = self.run_conversation(
            ['파트2 시작해', '상태', '계획 승인', '계속', '완료 확인', '종료'],
            [{'session_id': 'session-1', 'status': 'PLAN_REVIEW', 'message': plan, 'task_id': 'project-1'},
             {'session_id': 'session-1', 'status': 'PLAN_REVIEW', 'message': '계획 승인을 기다립니다.'},
             {'session_id': 'session-1', 'status': 'REVIEW_REQUIRED', 'message': '결과를 확인해 주세요.', 'files': ['office/index.html'], 'task_id': 'project-1'},
             {'session_id': 'session-1', 'status': 'REVIEW_REQUIRED', 'message': '사용자 확인을 기다립니다.'},
             {'session_id': 'session-1', 'status': 'COMPLETED', 'message': '사용자가 결과를 확인했습니다.'}])
        self.assertEqual(code, 0)
        self.assertEqual([call.args[0] for call in coordinator.message.call_args_list],
                         ['파트2 시작해', '상태', '계획 승인', '계속', '완료 확인'])
        self.assertIsNone(coordinator.message.call_args_list[0].kwargs['session_id'])
        self.assertTrue(all(call.kwargs['session_id'] == 'session-1' for call in coordinator.message.call_args_list[1:]))
        self.assertIn(plan, output)
        for text in ('상태', '계속', '계획 승인', '완료 확인', '중단', '종료',
                     '검토 필요', 'office/index.html', 'project-1', 'events.jsonl',
                     '계획과 작업 기록을 확인하고 있습니다.'):
            self.assertIn(text, output)
        self.assertNotIn('"session_id":', output)
        self.assertNotIn('Task:', output)
        self.assertFalse(stopped)

    def test_blank_input_and_eof_do_not_create_or_stop_work(self):
        code, output, coordinator, stopped = self.run_conversation(['  ', EOFError()], [])
        self.assertEqual(code, 0)
        coordinator.message.assert_not_called()
        self.assertFalse(stopped)
        self.assertIn('대화를 종료', output)

    def test_idle_keyboard_interrupt_does_not_set_global_stop(self):
        code, output, coordinator, stopped = self.run_conversation([KeyboardInterrupt()], [])
        self.assertEqual(code, 0)
        coordinator.message.assert_not_called()
        self.assertFalse(stopped)

    def test_running_keyboard_interrupt_sets_stop_and_closes(self):
        code, output, coordinator, stopped = self.run_conversation(['안내 파일 작성'], [KeyboardInterrupt()])
        self.assertEqual(code, 130)
        self.assertTrue(stopped)
        self.assertIn('중단', output)
        self.assertNotIn('완료했습니다', output)

    def test_blocked_turn_keeps_conversation_open(self):
        code, output, coordinator, stopped = self.run_conversation(
            ['작업', '상태', '종료'],
            [Blocked('계획 승인이 필요합니다'),
             {'session_id': 's', 'status': 'BLOCKED', 'message': '계획을 검토해 주세요.'}])
        self.assertEqual(code, 0)
        self.assertEqual(coordinator.message.call_count, 2)
        self.assertIn('계획 승인이 필요합니다', output)
        self.assertIn('진행 불가', output)
        self.assertFalse(stopped)

    def test_stop_is_routed_to_coordinator(self):
        code, output, coordinator, stopped = self.run_conversation(
            ['중단', '종료'], [{'session_id': 's', 'status': 'STOPPED', 'message': '작업 중단 상태입니다.'}])
        self.assertEqual(coordinator.message.call_args.args[0], '중단')
        self.assertIn('작업 중단 상태입니다.', output)

    def test_legacy_modes_remain_explicit(self):
        for mode, expected in [('codex', ['--allow-codex', 'ask-codex', '질문']),
                               ('nvidia', ['--config', 'config/local.json', '--allow-cloud', 'run', '질문'])]:
            with self.subTest(mode=mode), patch.object(sys, 'argv', ['launcher', mode]), \
                 patch.object(launcher, 'start') as start, patch('builtins.input', return_value='질문'), \
                 patch('nexus.__main__.main', return_value=({'status': 'BLOCKED'}, 2)) as cli, \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(launcher.main(), 2)
                cli.assert_called_once_with(expected)
                start.assert_not_called()

    def test_start_mode_remains_separate(self):
        with patch.object(sys, 'argv', ['launcher', 'start']), \
             patch.object(launcher, 'start', return_value={'local_service': 'ready'}) as start, \
             patch('builtins.input') as prompt, contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(launcher.main(), 0)
        start.assert_called_once_with()
        prompt.assert_not_called()
        self.assertIn('local_service', output.getvalue())


if __name__ == '__main__':
    unittest.main()
