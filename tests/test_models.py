import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    from nexus.models import Router, MockModel
    from nexus.state import Store, Blocked
except ImportError:
    Router = None


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(Router, 'NVIDIA router not implemented')
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name))
        self.addCleanup(self.store.close)
        self.config = {'mode': 'nvidia', 'free_verified_at': time.time()-1,
                       'free_valid_until': time.time()+600, 'remaining_requests': 10,
                       'daily_requests': 10, 'task_tokens': 50000, 'max_output_tokens': 1000,
                       'rpm': 60, 'tpm': 100000, 'free_only': True, 'auto_charge': False,
                       'worker_model': 'nvidia/nemotron-3.5-bolt-e4b',
                       'critic_model': 'nvidia/nemotron-3.5-bolt-e4b', 'retries': 1}
        self.router = Router(self.store, self.config, allow_cloud=True)
        self.keypatch = patch('nexus.models.get_key', return_value='test-key')
        self.keypatch.start()
        self.addCleanup(self.keypatch.stop)

    def test_success_logs_usage_without_content(self):
        body = {'choices': [{'message': {'content': json.dumps(MockModel().worker('x', 'x'))},
                             'finish_reason': 'stop'}], 'usage': {'total_tokens': 123}}
        with patch('nexus.models.http_post', return_value=(200, {}, body)):
            result = self.router.worker('hello', 'task')
        self.assertEqual(result['actions'][0]['path'], 'add.py')
        self.assertIn('123', (self.store.root / 'events.jsonl').read_text())
        self.assertNotIn('test-key', (self.store.root / 'events.jsonl').read_text())

    def test_deprecated_llama_free_endpoint_is_blocked(self):
        self.config['worker_model'] = 'meta/llama-3.3-70b-instruct'
        with patch('nexus.models.http_post') as post:
            with self.assertRaises(Blocked):
                self.router.worker('goal', 'task')
            post.assert_not_called()

    def test_explicit_local_cap_policy_without_provider_balance(self):
        self.config.update(quota_policy='local_cap', local_cap_approved=True,
                           daily_requests=10, rpm=2)
        self.config.pop('remaining_requests')
        body = {'choices': [{'finish_reason': 'stop', 'message':
            {'content': json.dumps(MockModel().worker('goal', 'task'))}}]}
        with patch('nexus.models.http_post', return_value=(200, {}, body)):
            self.assertIn('actions', self.router.worker('goal', 'task'))

    def test_local_cap_cannot_enable_without_approval_or_exceed_caps(self):
        for change in ({'local_cap_approved': False}, {'daily_requests': 11}, {'rpm': 3}):
            cfg = dict(self.config, quota_policy='local_cap', local_cap_approved=True, daily_requests=10, rpm=2)
            cfg.update(change)
            with patch('nexus.models.http_post') as post:
                with self.assertRaises(Blocked):
                    Router(self.store, cfg, allow_cloud=True).worker('goal', 'task')
                post.assert_not_called()

    def test_401_402_stop_without_fallback(self):
        verified=time.time()
        for index,code in enumerate((401, 402)):
            self.config['free_verified_at'] = verified+index-.5
            with self.subTest(code=code), patch('nexus.models.time.time',return_value=verified+index), patch('nexus.models.http_post', return_value=(code, {}, {})) as post:
                with self.assertRaises(Blocked):
                    self.router.worker('goal', str(code))
                self.assertEqual(post.call_count, 1)
                with self.assertRaises(Blocked):self.router.worker('goal', str(code)+'-still-locked')
                self.assertEqual(post.call_count,1)

    def test_429_retry_after_checkpoint_no_early_retry(self):
        with patch('nexus.models.http_post', return_value=(429, {'retry-after': '120'}, {})) as post:
            with self.assertRaises(Blocked):
                self.router.worker('goal', 'task')
            self.assertEqual(post.call_count, 1)
        self.assertGreater(self.store.recall('provider', 'cooldown')['value'], time.time()+110)

    def test_timeout_reserves_budget_and_stops(self):
        with patch('nexus.models.http_post', side_effect=TimeoutError):
            with self.assertRaises(Blocked):
                self.router.worker('goal', 'task')
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM calls').fetchone()[0], 1)

    def test_malformed_response_blocked(self):
        for body in ({}, {'choices': [None]}, {'choices': [{'finish_reason': 'length', 'message': {'content': '{}'}}]},
                     {'choices': [{'finish_reason': 'stop', 'message': {'content': 'not json'}}]}):
            with patch('nexus.models.http_post', return_value=(200, {}, body)):
                with self.assertRaises(Blocked):
                    self.router.worker('goal', 'task')

    def test_cost_and_consent_fail_closed(self):
        for change in ({'free_only': False}, {'auto_charge': True}, {'remaining_requests': 0},
                       {'free_valid_until': time.time()-1}, {'worker_model': 'codex'}, {'mode': 'openai'}):
            with self.subTest(change=change), patch('nexus.models.http_post') as post:
                with self.assertRaises(Blocked):
                    Router(self.store, dict(self.config, **change), allow_cloud=True).worker('goal', 'task')
                post.assert_not_called()
        with self.assertRaises(Blocked):
            Router(self.store, self.config).worker('goal', 'task')

    def test_retry_rechecks_free_expiry(self):
        self.config['free_valid_until'] = time.time() + .2
        with patch('nexus.models.http_post', return_value=(429, {'retry-after': '1'}, {})) as post:
            with self.assertRaises(Blocked):
                self.router.worker('goal', 'task')
            self.assertEqual(post.call_count, 1)

    def test_native_tool_call_is_proposal_only(self):
        plan = MockModel().worker('goal', 'task')
        response = {'choices': [{'finish_reason': 'tool_calls', 'message': {'content': None,
            'tool_calls': [{'id': 'call_1', 'type': 'function', 'function':
                           {'name': 'submit_plan', 'arguments': json.dumps(plan)}}]}}]}
        with patch('nexus.models.http_post', return_value=(200, {}, response)) as post:
            result = self.router.worker('goal', 'task')
        self.assertEqual(result, plan)
        self.assertEqual(post.call_args.args[0]['tools'][0]['function']['name'], 'submit_plan')
        schema = post.call_args.args[0]['tools'][0]['function']['parameters']
        variants = schema['properties']['checks']['items'].get('oneOf', [])
        exact = [v for v in variants if v['properties']['kind']['enum'] == ['text_equals']]
        self.assertTrue(exact, 'Text comparison must have a dedicated complete tool schema')
        self.assertIn('expected', exact[0]['required'])

    def test_forced_tool_request_rejects_plain_content(self):
        self.config['require_tool_call'] = True
        body = {'choices': [{'finish_reason': 'stop', 'message':
            {'content': json.dumps(MockModel().worker('goal', 'task'))}}]}
        with patch('nexus.models.http_post', return_value=(200, {}, body)):
            with self.assertRaises(Blocked):
                self.router.worker('goal', 'task')

    def test_401_circuit_blocks_next_call_until_reverified(self):
        with patch('nexus.models.http_post', return_value=(401, {}, {})) as post:
            for _ in range(2):
                with self.assertRaises(Blocked):
                    self.router.worker('goal', 'task')
            self.assertEqual(post.call_count, 1)

    def test_short_429_retries_with_reserved_budget(self):
        body = {'choices': [{'finish_reason': 'stop', 'message':
            {'content': json.dumps(MockModel().worker('goal', 'task'))}}]}
        with patch('nexus.models.http_post', side_effect=[(429, {'retry-after': '1'}, {}), (200, {}, body)]):
            result = self.router.worker('goal', 'task')
        self.assertIn('actions', result)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM calls').fetchone()[0], 2)


if __name__ == '__main__':
    unittest.main()
