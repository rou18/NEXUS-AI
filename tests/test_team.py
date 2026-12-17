import threading
import unittest
from concurrent.futures import wait
from unittest.mock import patch

from nexus.state import Blocked
from nexus.team import run_review, SPECIALTIES


class TeamReviewTests(unittest.TestCase):
    def setUp(self):
        self.models = {
            'team_dispatch': 'qwen3:8b', 'team_scope': 'qwen3:8b',
            'team_code': 'qwen2.5-coder:14b', 'team_lead': 'qwen3:8b',
        }
        self.models = {**dict.fromkeys(SPECIALTIES,'qwen3:8b'), **self.models}
        self.context = {'task_id': 'sample', 'goal': 'review current office', 'files':[{'path':'office.mjs'}]}
        self.assignments = {'assignments':[{'role':'team_scope','evidence':'office.mjs','question':'Compare display fields against the approved criteria.'},
                                           {'role':'team_code','evidence':'office.mjs','question':'Check whether events survive a reconnect.'}]}

    def run_team(self, invoke, check_stop=lambda: None, emit=None):
        return run_review(self.context, invoke=invoke, check_stop=check_stop,
                          models=self.models, emit=emit)

    def test_lead_assigns_parallel_specialists_and_reads_both_responses(self):
        barrier = threading.Barrier(2, timeout=3)
        packets = {}
        event_threads = []
        runs = set()

        def invoke(role, packet, run):
            runs.add(run)
            packets[role] = packet
            if role == 'team_dispatch':
                return self.assignments
            if role in ('team_code', 'team_scope'):
                barrier.wait()
            return {'text': 'output from ' + role}

        result = self.run_team(invoke, emit=lambda *_: event_threads.append(threading.get_ident()))
        self.assertEqual(result['status'], 'REVIEWED')
        self.assertEqual(runs, {result['run_id']})
        self.assertEqual(set(event_threads), {threading.get_ident()})
        self.assertIn(self.assignments['assignments'][1]['question'], packets['team_code']['assignment'])
        self.assertIn(self.assignments['assignments'][0]['question'], packets['team_scope']['assignment'])
        self.assertNotIn('output from team_scope', str(packets['team_code']))
        self.assertIn('output from team_scope', str(packets['team_lead']))
        self.assertIn('output from team_code', str(packets['team_lead']))
        self.assertGreater(result['overlap_ms'], 0)
        self.assertEqual(result['synthesis'], 'output from team_lead')
        self.assertEqual([r['model'] for r in result['agents']], ['qwen3:8b', 'qwen2.5-coder:14b'])

    def test_sibling_failure_preserves_other_response_and_skips_synthesis(self):
        def invoke(role, packet, run):
            if role == 'team_dispatch':
                return self.assignments
            if role == 'team_scope':
                raise Blocked('local model unavailable')
            self.assertEqual(role, 'team_code')
            return {'text': 'code response'}

        result = self.run_team(invoke)
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertIsNone(result['synthesis'])
        self.assertEqual(result['agents'][1]['output']['text'], 'code response')
        self.assertEqual(result['agents'][0]['error'], 'local model unavailable')

    def test_stop_before_dispatch_and_during_review(self):
        stopped = threading.Event()
        def check_stop():
            if stopped.is_set():
                raise Blocked('stop requested')
        seen = []
        def invoke(role, packet, run):
            seen.append(role)
            if role == 'team_dispatch':
                return self.assignments
            stopped.set()
            return {'text': 'discard after stop'}
        result = self.run_team(invoke, check_stop)
        self.assertEqual(result['status'], 'STOPPED')
        self.assertNotIn('team_lead', seen)
        self.assertIsNone(result['synthesis'])
        seen.clear()
        result = self.run_team(invoke, check_stop)
        self.assertEqual(result['status'], 'STOPPED')
        self.assertEqual(seen, [])

    def test_structured_outputs_cannot_request_actions(self):
        result = self.run_team(lambda *_: dict(self.assignments, command='overwrite a file'))
        self.assertEqual(result['status'], 'BLOCKED')
        self.assertEqual(result['agents'], [])
        self.assertIsNone(result['synthesis'])

    def test_invalid_duties_cannot_dispatch_and_only_invalid_dispatch_retries_once(self):
        for duties in (['복합 업무'], ['office.mjs 확인'], ['대상 파일의 업무와 작업 내용 검토를 요청합니다.'],
                       ['Check office.mjs test coverage.', 'Check office.mjs test coverage!']):
            seen = []
            def invoke(role, packet, run):
                seen.append(role)
                self.assertEqual(role,'team_dispatch')
                return {'assignments':[{'role':'team_qa','evidence':'office.mjs','question':d} for d in duties]}
            result = self.run_team(invoke)
            self.assertEqual(seen, ['team_dispatch', 'team_dispatch'])
            self.assertEqual(result['status'], 'BLOCKED')
            self.assertEqual(result['agents'], [])
        seen = []
        def offline(role, packet, run):
            seen.append(role)
            raise Blocked('transport unavailable')
        self.assertEqual(self.run_team(offline)['status'], 'BLOCKED')
        self.assertEqual(seen, ['team_dispatch'])

    def test_valid_repair_preserves_first_rejection_and_uses_only_repaired_duties(self):
        attempts = []
        def invoke(role, packet, run):
            if role == 'team_dispatch':
                attempts.append(packet)
                if len(attempts)==1:
                    return {'assignments':[{'role':'team_qa','evidence':'missing.js','question':'복합 업무'}]}
                return self.assignments
            return {'text':'검토 결과'}
        result = self.run_team(invoke)
        self.assertEqual(result['status'],'REVIEWED')
        self.assertEqual(len(attempts),2)
        self.assertIn('plan_feedback',attempts[1])
        self.assertTrue(result['rejected_dispatch']['invalid_roster'])
        self.assertEqual(len(result['agents']),2)

    def test_interrupt_releases_workers_and_persists_a_stopped_review(self):
        stopped = threading.Event()
        interrupted = False
        events = []
        def check_stop():
            if stopped.is_set():
                raise Blocked('stopped')
        def interrupt_once(*args, **kwargs):
            nonlocal interrupted
            if not interrupted:
                interrupted = True
                raise KeyboardInterrupt()
            return wait(*args, **kwargs)
        def invoke(role, packet, run):
            if role == 'team_dispatch':
                return self.assignments
            self.assertTrue(stopped.wait(3))
            check_stop()
        with patch('nexus.team.wait', interrupt_once):
            result = run_review(self.context, invoke=invoke, check_stop=check_stop, models=self.models,
                                request_stop=stopped.set, emit=lambda kind, data: events.append((kind, data)))
        self.assertEqual(result['status'], 'STOPPED')
        self.assertEqual(events[-1][0], 'team_review_result')
        self.assertTrue(all(agent['status'] == 'stopped' for agent in result['agents']))
