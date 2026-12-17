import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from nexus.state import Store, Blocked


class CodexBridgeTests(unittest.TestCase):
    def setUp(self):
        from nexus import codex_bridge
        self.bridge = codex_bridge
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name))
        self.addCleanup(self.store.close)
        self.limits = {'ordinaryUsageAllowed': True, 'rateLimits': {'limitId': 'codex',
            'primary': {'usedPercent': 20}, 'secondary': {'usedPercent': 10},
            'spendControlReached': False, 'rateLimitReachedType': None}}

    def test_only_verified_included_usage_allowed(self):
        self.bridge.check_allowance('chatgpt', self.limits)
        for auth, limits in [('apiKey', self.limits), ('chatgpt', {}),
            ('chatgpt', dict(self.limits, ordinaryUsageAllowed=False)),
            ('chatgpt', dict(self.limits, ordinaryUsageAllowed=None)),
            ('chatgpt', dict(self.limits, rateLimits={'primary': {'usedPercent': 95}}))]:
            with self.assertRaises(Blocked): self.bridge.check_allowance(auth, limits)

    def test_spend_lock_and_exhausted_windows_block(self):
        for change in ({'spendControlReached': True}, {'rateLimitReachedType': 'rate_limit_reached'},
                       {'primary': {'usedPercent': 80}}, {'secondary': None}):
            limits = dict(self.limits, rateLimits=dict(self.limits['rateLimits'], **change))
            with self.assertRaises(Blocked): self.bridge.check_allowance('chatgpt', limits)

    def test_no_consent_no_process(self):
        with patch.object(self.bridge, 'allowance') as quota:
            with self.assertRaises(Blocked): self.bridge.ask(self.store, 'hello', approved=False)
            quota.assert_not_called()

    def test_daily_cap_and_stop_prevent_launch(self):
        for _ in range(2): self.store.event('', 'codex_start', {})
        with patch.object(self.bridge, 'allowance') as quota:
            with self.assertRaises(Blocked): self.bridge.ask(self.store, 'hello', approved=True)
            quota.assert_not_called()
        self.store.stop()
        with self.assertRaises(Blocked): self.bridge.ask(self.store, 'hello', approved=True)

    def test_advice_does_not_create_broker_task_or_approval(self):
        with patch.object(self.bridge, 'allowance', return_value={'auth_type': 'chatgpt', 'limits': self.limits}), \
             patch.object(self.bridge, 'invoke', return_value={'advice': 'Review result', 'usage': {'output_tokens': 10}}):
            result = self.bridge.ask(self.store, 'hello', approved=True)
        self.assertTrue(result['advisory_only'])
        self.assertEqual(self.store.tasks(), [])
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM approvals').fetchone()[0], 0)

    def test_cli_has_no_api_fallback_or_shell_permissions(self):
        with patch.object(self.bridge, 'executable', return_value='codex'):
            cmd = self.bridge.command('schema.json')
        self.assertIn('--ignore-user-config', cmd)
        self.assertIn('read-only', cmd)
        self.assertIn('forced_login_method="chatgpt"', cmd)
        self.assertIn('features.shell_tool=false', cmd)
        self.assertNotIn('--dangerously-bypass-approvals-and-sandbox', cmd)

    def test_stop_during_allowance_check_prevents_model_start(self):
        def stopped(_store):
            self.store.stop()
            return {'auth_type': 'chatgpt', 'limits': self.limits}
        with patch.object(self.bridge, 'allowance', side_effect=stopped), \
             patch.object(self.bridge, 'invoke') as invoke:
            with self.assertRaises(Blocked): self.bridge.ask(self.store, 'hello', approved=True)
            invoke.assert_not_called()

    def test_cli_warning_item_is_not_tool_execution(self):
        import json
        stream = [{'type':'item.completed','item':{'type':'error','message':'non-fatal warning'}},
            {'type':'item.completed','item':{'type':'agent_message','text':'{"advice":"hello"}'}},
            {'type':'turn.completed','usage':{'output_tokens':3}}]
        answer = self.bridge.parse_events(self.store, '\n'.join(json.dumps(x) for x in stream))
        self.assertEqual(answer['advice'], 'hello')
        for extra in ({'type':'turn.failed'}, {'type':'error'},
            {'type':'item.started','item':{'type':'command_execution'}}):
            with self.assertRaises(Blocked):
                self.bridge.parse_events(self.store, '\n'.join(json.dumps(x) for x in stream+[extra]))

    def test_api_key_environment_cannot_override_subscription_auth(self):
        with patch.dict('os.environ', {'CODEX_API_KEY':'test-key','OPENAI_API_KEY':'test-key'}):
            env = self.bridge.environment()
        self.assertFalse('CODEX_API_KEY' in env)
        self.assertFalse('OPENAI_API_KEY' in env)


if __name__ == '__main__': unittest.main()
