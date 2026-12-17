import json
import tempfile
import unittest
from pathlib import Path

from nexus.backlog import Backlog, backoff
from nexus.state import Store, Blocked, digest


class BacklogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root)
        self.addCleanup(self.store.close)
        self.backlog = Backlog(self.store, per_agent=2)

    def file(self, relative='out.txt', text='결과물'):
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')
        return {'kind': 'artifact', 'path': relative, 'sha256': digest(text)}

    def review(self, ident, *, agent='worker', now=None):
        self.backlog.claim(ident, agent, now=now)
        self.backlog.submit(ident, agent, now=now)
        self.backlog.request_review(ident, agent, now=now)

    def test_add_validates_priority_checks_and_dependencies(self):
        with self.assertRaises(Blocked):
            self.backlog.add('t', priority='1')
        with self.assertRaises(Blocked):
            self.backlog.add('t', checks=())
        with self.assertRaises(Blocked):
            self.backlog.add('t', checks=[{'kind': 'artifact'}])
        with self.assertRaises(Blocked):
            self.backlog.add('t', checks=[{'kind': 'artifact', 'path': '../outside.txt'}])
        with self.assertRaises(Blocked):
            self.backlog.add('t', depends_on=['missing'])
        self.assertIsNone(self.backlog.next_ready())

    def test_priority_then_age_selects_the_next_ready_work(self):
        low = self.backlog.add('low', priority=7, now=100)
        high = self.backlog.add('high', priority=1, now=101)
        self.assertEqual(self.backlog.next_ready(now=102)['id'], high)
        self.backlog.claim(high, 'worker-1', now=102)
        self.assertEqual(self.backlog.claim_next('worker-2', now=103)['id'], low)

    def test_dependency_gate_keeps_dependent_work_unavailable(self):
        first = self.backlog.add('first', checks=[{'kind': 'test'}])
        second = self.backlog.add('second', depends_on=[first])
        ready = self.backlog.next_ready(now=200)
        self.assertEqual(ready['id'], first)
        self.assertNotEqual(ready['id'], second)
        self.review(first, now=200)
        self.backlog.verify(first, {'tests': {'run': 2, 'failed': 0}}, reviewer='qa', now=201)
        self.backlog.complete(first, now=202)
        self.assertEqual(self.backlog.next_ready(now=203)['id'], second)

    def test_claim_prevents_duplicate_execution(self):
        ident = self.backlog.add('work')
        self.backlog.claim(ident, 'worker-1')
        with self.assertRaises(Blocked):
            self.backlog.claim(ident, 'worker-2')
        self.assertEqual(self.backlog.task(ident)['owner'], 'worker-1')
        self.assertIsNone(self.backlog.claim_next('worker-2'))

    def test_agent_concurrency_limit(self):
        solo = Backlog(self.store, per_agent=1)
        one = solo.add('one')
        two = solo.add('two')
        solo.claim(one, 'worker')
        with self.assertRaises(Blocked):
            solo.claim(two, 'worker')
        self.assertIsNone(solo.claim_next('worker'))
        self.assertEqual(solo.claim(two, 'worker-2')['status'], 'IN_PROGRESS')

    def test_expired_lease_requeues_with_backoff(self):
        ident = self.backlog.add('work')
        task = self.backlog.claim(ident, 'worker', ttl=60, now=1000)
        self.assertEqual(task['lease_until'], 1060)
        self.assertEqual(self.backlog.expire(now=1060), [ident])
        task = self.backlog.task(ident)
        self.assertEqual((task['status'], task['attempts'], task['owner']), ('TODO', 1, None))
        self.assertGreater(task['retry_after'], 1060)
        with self.assertRaises(Blocked):
            self.backlog.claim(ident, 'worker', now=1061)
        self.assertEqual(task['retry_after'], 1060 + backoff(1))
        self.assertEqual(
            self.backlog.claim(ident, 'worker', now=task['retry_after'])['status'],
            'IN_PROGRESS')

    def test_reject_isolates_after_retry_budget(self):
        ident = self.backlog.add('work', max_attempts=2)
        self.backlog.claim(ident, 'worker', now=100)
        self.backlog.reject(ident, '테스트 실패', now=101)
        task = self.backlog.task(ident)
        self.assertEqual((task['status'], task['attempts']), ('TODO', 1))
        self.backlog.claim(ident, 'worker', now=task['retry_after'])
        self.backlog.reject(ident, '다시 실패', now=task['retry_after'] + 1)
        task = self.backlog.task(ident)
        self.assertEqual(task['status'], 'BLOCKED')
        self.assertIsNone(self.backlog.next_ready())
        self.assertIn('재시도 한도 소진', task['blocked_reason'])

    def test_verification_rejects_missing_or_wrong_artifact(self):
        ident = self.backlog.add('work', checks=[{'kind': 'artifact', 'path': 'out.txt'}])
        self.review(ident)
        wrong = {'checks': [self.file('out.txt', '가짜')]}
        wrong['checks'][0]['sha256'] = '0' * 64
        wrong['tests'] = {'run': 1, 'failed': 0}
        with self.assertRaises(Blocked) as caught:
            self.backlog.verify(ident, wrong, reviewer='qa')
        self.assertIn('완료 검증 실패', str(caught.exception))
        task = self.backlog.task(ident)
        self.assertEqual(task['status'], 'TODO')
        self.assertTrue(any('해시 불일치' in p for p in task['evidence_errors']))

    def test_verification_passes_with_real_evidence_and_completes(self):
        ident = self.backlog.add('work', checks=[{'kind': 'artifact', 'path': 'out.txt'}])
        self.review(ident)
        evidence = {'checks': [self.file()], 'tests': {'run': 1, 'failed': 0}}
        task = self.backlog.verify(ident, evidence, reviewer='qa')
        self.assertEqual(task['status'], 'VERIFIED')
        self.assertEqual(task['verified_by'], 'qa')
        self.assertEqual(self.backlog.complete(ident)['status'], 'DONE')
        progress = self.backlog.progress()
        self.assertEqual((progress['counts']['DONE'], progress['percent']), (1, 100.0))

    def test_verification_requires_independent_reviewer(self):
        ident = self.backlog.add('work')
        self.review(ident, agent='worker')
        with self.assertRaises(Blocked):
            self.backlog.verify(ident, {'tests': {'run': 1, 'failed': 0}}, reviewer='worker')
        self.assertEqual(self.backlog.task(ident)['status'], 'REVIEW')
        self.assertEqual(self.backlog.verify(
            ident, {'tests': {'run': 1, 'failed': 0}}, reviewer='qa')['status'], 'VERIFIED')

    def test_verification_requires_executed_passing_tests(self):
        for evidence in ({'tests': {'run': 0, 'failed': 0}},
                         {'tests': {'run': 2, 'failed': 1}}, {}):
            ident = self.backlog.add('work')
            self.review(ident)
            with self.subTest(evidence=evidence), self.assertRaises(Blocked):
                self.backlog.verify(ident, evidence, reviewer='qa')
            self.assertNotEqual(self.backlog.task(ident)['status'], 'VERIFIED')

    def test_verification_rechecks_text_content(self):
        ident = self.backlog.add('notes', checks=[
            {'kind': 'text', 'path': 'notes.txt', 'expected': '완료'}])
        self.review(ident)
        (self.root / 'notes.txt').write_text('미완료', encoding='utf-8')
        with self.assertRaises(Blocked):
            self.backlog.verify(ident, {'tests': {'run': 1, 'failed': 0}}, reviewer='qa')
        task = self.backlog.task(ident)
        self.assertEqual(task['status'], 'TODO')
        (self.root / 'notes.txt').write_text('완료', encoding='utf-8')
        self.review(ident, now=task['retry_after'])
        self.assertEqual(self.backlog.verify(
            ident, {'tests': {'run': 1, 'failed': 0}}, reviewer='qa')['status'], 'VERIFIED')

    def test_block_and_unblock(self):
        ident = self.backlog.add('work')
        self.assertEqual(self.backlog.block(ident, '외부 승인 대기')['status'], 'BLOCKED')
        self.assertIsNone(self.backlog.next_ready())
        task = self.backlog.unblock(ident)
        self.assertEqual((task['status'], task['attempts'], task['blocked_reason']),
                         ('TODO', 0, None))
        self.assertEqual(self.backlog.claim(ident, 'worker')['status'], 'IN_PROGRESS')

    def test_progress_counts_and_blocked_list(self):
        done = self.backlog.add('done')
        blocked = self.backlog.add('blocked')
        self.backlog.add('open')
        self.review(done)
        self.backlog.verify(done, {'tests': {'run': 1, 'failed': 0}}, reviewer='qa')
        self.backlog.complete(done)
        self.backlog.block(blocked, '외부 승인 대기')
        progress = self.backlog.progress()
        self.assertEqual(progress['total'], 3)
        self.assertEqual(progress['counts']['DONE'], 1)
        self.assertEqual(progress['percent'], 33.3)
        self.assertEqual(progress['blocked'][0]['id'], blocked)

    def test_state_survives_store_reopen(self):
        ident = self.backlog.add('work')
        self.review(ident)
        self.backlog.verify(ident, {'tests': {'run': 1, 'failed': 0}}, reviewer='qa')
        other_store = Store(self.root)
        self.addCleanup(other_store.close)
        other = Backlog(other_store)
        self.assertEqual(other.task(ident)['status'], 'VERIFIED')
        self.assertEqual(other.complete(ident)['status'], 'DONE')

    def test_repository_plan_has_sixty_verifiable_tasks(self):
        path = Path(__file__).resolve().parents[1] / 'docs' / 'NEXUS_BACKLOG_PLAN.json'
        result = self.backlog.load_plan(path)
        self.assertEqual(result['count'], 60)
        tasks = self.backlog.tasks()
        self.assertEqual(len(tasks), 60)
        self.assertEqual(len({task['title'] for task in tasks}), 60)
        self.assertTrue(all(task['status'] == 'TODO' for task in tasks))
        self.assertTrue(all(task['required_checks'] for task in tasks))
        idents = set(result['mapping'].values())
        self.assertTrue(all(all(dep in idents for dep in task['depends_on'])
                            for task in tasks))

    def test_plan_rejects_unordered_dependency(self):
        path = self.root / 'plan.json'
        path.write_text(json.dumps({'tasks': [
            {'id': 'X-1', 'title': 'first', 'depends_on': ['X-9'],
             'checks': [{'kind': 'test'}]}]}), encoding='utf-8')
        with self.assertRaises(Blocked):
            self.backlog.load_plan(path)
        self.assertEqual(self.backlog.tasks(), [])

    def test_cli_plan_status_and_claim_next(self):
        from nexus.__main__ import main
        plan = Path(__file__).resolve().parents[1] / 'docs' / 'NEXUS_BACKLOG_PLAN.json'
        state = str(self.root / 'cli-state')
        result, code = main(['--state', state, 'backlog-plan', str(plan)])
        self.assertEqual((code, result['count']), (0, 60))
        result, code = main(['--state', state, 'backlog-status'])
        self.assertEqual((code, result['total']), (0, 60))
        result, code = main(['--state', state, 'backlog-claim-next', '--agent', 'worker'])
        self.assertEqual((code, result['status']), (0, 'IN_PROGRESS'))
        result, code = main(['--state', state, 'backlog-claim-next', '--agent', 'worker'])
        self.assertEqual((code, result['status']), (0, 'IN_PROGRESS'))

    def test_cli_verify_round_trip_with_real_evidence(self):
        from nexus.__main__ import main
        state = str(self.root / 'cli-verify')
        plan = self.root / 'tiny-plan.json'
        plan.write_text(json.dumps({'tasks': [
            {'id': 'T-1', 'title': 'write out', 'checks': [
                {'kind': 'text', 'path': 'out.txt', 'expected': 'ok'}]}]}),
            encoding='utf-8')
        result, code = main(['--state', state, 'backlog-plan', str(plan)])
        self.assertEqual((code, result['count']), (0, 1))
        ident = result['mapping']['T-1']
        (Path(state) / 'out.txt').write_text('ok', encoding='utf-8')
        self.assertEqual(main(['--state', state, 'backlog-claim', ident,
                               '--agent', 'worker'])[0]['status'], 'IN_PROGRESS')
        main(['--state', state, 'backlog-submit', ident, '--agent', 'worker'])
        main(['--state', state, 'backlog-review-request', ident, '--agent', 'worker'])
        evidence = self.root / 'evidence.json'
        evidence.write_text(json.dumps({'tests': {'run': 1, 'failed': 0}}),
                            encoding='utf-8')
        result, code = main(['--state', state, 'backlog-verify', ident,
                             '--reviewer', 'qa', '--evidence', str(evidence)])
        self.assertEqual((code, result['status']), (0, 'VERIFIED'))
        result, code = main(['--state', state, 'backlog-complete', ident])
        self.assertEqual((code, result['status']), (0, 'DONE'))

    def test_backoff_is_bounded_and_monotonic(self):
        self.assertEqual([backoff(n) for n in (1, 2, 3)], [30, 60, 120])
        self.assertLessEqual(backoff(20), 7200)
        with self.assertRaises(ValueError):
            backoff(0)


if __name__ == '__main__':
    unittest.main()
