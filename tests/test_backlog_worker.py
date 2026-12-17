import json
import tempfile
import time
import unittest
from pathlib import Path

from nexus.backlog import Backlog
from nexus.backlog_worker import BacklogWorker
from nexus.state import Blocked, Store

FAST = 'tests.test_backlog.BacklogTests.test_backoff_is_bounded_and_monotonic'
MISSING = 'tests.test_backlog.BacklogTests.test_this_case_does_not_exist'


class BacklogWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root)
        self.addCleanup(self.store.close)
        self.queue = Backlog(self.store)

    # ------------------------------------------------------------------
    # Real execution and independent re-derivation.
    # ------------------------------------------------------------------
    def test_worker_executes_a_declared_target_and_completes(self):
        ident = self.queue.add('real work', checks=[
            {'kind': 'test', 'target': FAST}])
        result = BacklogWorker(self.store).run(1)
        self.assertEqual([row['id'] for row in result['done']], [ident])
        self.assertEqual(result['done'][0]['tests']['run'], 1)
        task = self.queue.task(ident)
        self.assertEqual(task['status'], 'DONE')
        self.assertEqual(task['evidence']['reruns'][0]['exit_code'], 0)
        self.assertEqual(result['progress']['counts']['DONE'], 1)

    def test_verification_reruns_the_declared_target(self):
        """A self-reported passing count cannot complete a declared target."""
        ident = self.queue.add('gate', checks=[{'kind': 'test', 'target': MISSING}])
        self.queue.claim(ident, 'worker')
        self.queue.submit(ident, 'worker')
        self.queue.request_review(ident, 'worker')
        with self.assertRaises(Blocked):
            self.queue.verify(ident, {'tests': {'run': 5, 'failed': 0}},
                              reviewer='qa')
        task = self.queue.task(ident)
        self.assertNotEqual(task['status'], 'VERIFIED')
        self.assertTrue(any('재실행' in problem for problem in task['evidence_errors']))

    def test_worker_defers_work_it_cannot_execute(self):
        good = self.queue.add('good', priority=1, checks=[
            {'kind': 'test', 'target': FAST}])
        blocked = self.queue.add('needs a handler', priority=1, checks=[
            {'kind': 'artifact', 'path': 'nope.txt'}])
        result = BacklogWorker(self.store).run(2)
        self.assertEqual([row['id'] for row in result['done']], [good])
        self.assertEqual([row['id'] for row in result['deferred']], [blocked])
        task = self.queue.task(blocked)
        self.assertEqual((task['status'], task['attempts']), ('TODO', 0))
        self.assertIn('인수 검사가 없어', task['deferred_reason'])

    def test_invalid_target_is_rejected_when_the_work_is_added(self):
        for target in ('../escape', 'tests..bad', '', 7):
            with self.subTest(target=target), self.assertRaises(Blocked):
                self.queue.add('bad', checks=[{'kind': 'test', 'target': target}])

    # ------------------------------------------------------------------
    # Checkpoint, resume and hand-off.
    # ------------------------------------------------------------------
    def test_worker_writes_a_resume_checkpoint(self):
        ident = self.queue.add('one', checks=[{'kind': 'test', 'target': FAST}])
        result = BacklogWorker(self.store).run(1)
        payload = json.loads(Path(result['checkpoint']).read_text(encoding='utf-8'))
        self.assertEqual(payload['done'], [ident])
        self.assertEqual(payload['last_task'], ident)
        self.assertEqual(payload['progress']['counts']['DONE'], 1)
        self.assertIn('backlog-work', payload['resume'])
        other = Store(self.root)
        self.addCleanup(other.close)
        self.assertEqual(Backlog(other).task(ident)['status'], 'DONE')

    def test_checkpoint_survives_a_failed_transition(self):
        ident = self.queue.add('work')
        self.queue.checkpoint(ident, {'stage': 'research', 'sources': 3})
        with self.assertRaises(Blocked):
            self.queue.verify(ident, {'tests': {'run': 1, 'failed': 0}},
                              reviewer='qa')
        saved = self.queue.checkpoint_of(ident)
        self.assertEqual(saved['data']['stage'], 'research')
        self.assertEqual(saved['status'], 'TODO')

    def test_usage_limit_handoff_isolates_and_records_resume(self):
        ident = self.queue.add('work')
        self.queue.claim(ident, 'worker')
        task = self.queue.handoff(ident, '모델 사용 한도 도달(MODEL_LIMIT)',
                                  agent='worker')
        self.assertEqual((task['status'], task['owner']), ('BLOCKED', None))
        self.assertEqual(task['handoff']['kind'], 'usage_limit')
        self.assertIn('backlog-unblock', task['handoff']['resume'])
        self.assertIn('사용 한도', task['blocked_reason'])
        self.assertEqual(self.queue.unblock(ident)['status'], 'TODO')

    def test_interrupted_research_preserves_partial_sources(self):
        from nexus.workforce import _sources_for_topic

        def search(query, limit=4):
            return [{'title': 'a', 'url': 'https://example.com/a'}]

        def fetch(url):
            return {'title': 'a', 'content': '본문 ' * 200}

        with self.assertRaises(Blocked):
            _sources_for_topic('테스트 주제', store=self.store,
                                search_fn=search, fetch_fn=fetch,
                                validate_fn=lambda url: url)
        files = list((self.root / 'research').glob('partial-*.json'))
        self.assertEqual(len(files), 1)
        payload = json.loads(files[0].read_text(encoding='utf-8'))
        self.assertEqual(payload['count'], 1)
        self.assertEqual(payload['sources'][0]['url'], 'https://example.com/a')

    def test_stop_blocks_the_worker_before_it_claims_anything(self):
        self.queue.add('one', checks=[{'kind': 'test', 'target': FAST}])
        self.store.stop()
        with self.assertRaises(Blocked):
            BacklogWorker(self.store).run(1)
        self.assertEqual(self.queue.progress()['counts']['TODO'], 1)

    def test_worker_rejects_a_shared_agent_and_reviewer(self):
        with self.assertRaises(Blocked):
            BacklogWorker(self.store, agent='same', reviewer='same')

    # ------------------------------------------------------------------
    # P0: long leases, fencing, unexpected failures and STOP.
    # ------------------------------------------------------------------
    def test_heartbeat_keeps_a_long_handler_lease_alive(self):
        ident = self.queue.add('slow', checks=[
            {'kind': 'text', 'path': 'slow.txt', 'contains': ['done'],
             'handler': 'slow'}], max_attempts=1)

        def slow(store, task, check):
            time.sleep(0.4)
            path = Path(store.root) / 'slow.txt'
            path.write_text('done', encoding='utf-8')
            return {'path': 'slow.txt', 'bytes': 4}

        worker = BacklogWorker(self.store, handlers={'slow': slow},
                               heartbeat_interval=0.05)
        result = worker.run(1)
        self.assertEqual([row['id'] for row in result['done']], [ident])
        self.assertGreaterEqual(result['renewals'], 1)
        task = self.queue.task(ident)
        self.assertEqual(task['status'], 'DONE')
        self.assertEqual(task['verified_by'], 'qa')

    def test_a_second_worker_leaves_a_live_task_alone(self):
        ident = self.queue.add('live', checks=[
            {'kind': 'test', 'target': FAST}])
        self.queue.claim(ident, 'worker', ttl=900)
        result = BacklogWorker(self.store).run()
        self.assertEqual(result['done'], [])
        self.assertEqual(self.queue.task(ident)['status'], 'IN_PROGRESS')

    def test_stale_lease_cannot_submit_after_a_takeover(self):
        ident = self.queue.add('taken')
        first = self.queue.claim(ident, 'worker', ttl=60, now=1000)
        self.queue.expire(now=1200)
        second = self.queue.claim(ident, 'worker', ttl=60, now=1300)
        self.assertNotEqual(first['lease_id'], second['lease_id'])
        with self.assertRaises(Blocked):
            self.queue.submit(ident, 'worker', lease=first['lease_id'], now=1400)
        with self.assertRaises(Blocked):
            self.queue.reject(ident, 'stale', lease=first['lease_id'], now=1400)
        self.assertEqual(self.queue.submit(ident, 'worker',
                                           lease=second['lease_id'], now=1400)['status'],
                         'TESTING')

    def test_unexpected_exception_never_leaves_the_task_in_progress(self):
        ident = self.queue.add('boom', checks=[
            {'kind': 'text', 'path': 'x.txt', 'contains': ['x'], 'handler': 'boom'}],
            max_attempts=2)

        def boom(store, task, check):
            raise RuntimeError('handler exploded')

        result = BacklogWorker(self.store, handlers={'boom': boom}).run(1)
        self.assertEqual(result['done'], [])
        self.assertEqual([row['id'] for row in result['failed']], [ident])
        task = self.queue.task(ident)
        self.assertEqual(task['status'], 'TODO')
        self.assertEqual(task['attempts'], 1)
        self.assertIn('RuntimeError', result['failed'][0]['reason'])

    def test_stop_during_execution_keeps_work_resumable(self):
        ident = self.queue.add('stopme', checks=[
            {'kind': 'text', 'path': 's.txt', 'contains': ['s'], 'handler': 'stopme'}],
            max_attempts=1)

        def stopme(store, task, check):
            (Path(store.root) / 'partial.txt').write_text('partial', encoding='utf-8')
            store.stop()
            return {'path': 's.txt', 'bytes': 1}

        worker = BacklogWorker(self.store, handlers={'stopme': stopme})
        with self.assertRaises(Blocked):
            worker.run(1)
        task = self.queue.task(ident)
        self.assertEqual((task['status'], task['attempts']), ('TODO', 0))
        self.assertTrue((self.root / 'partial.txt').is_file())
        payload = json.loads((self.root / 'backlog-run-worker.json')
                             .read_text(encoding='utf-8'))
        self.assertEqual(payload['last_task'], ident)
        self.assertTrue(payload['note'].startswith('stopped:'))
        self.store.clear_stop()

    def test_workers_keep_separate_checkpoints_and_one_aggregate(self):
        one = self.queue.add('one', checks=[{'kind': 'test', 'target': FAST}])
        two = self.queue.add('two', checks=[{'kind': 'test', 'target': FAST}])
        first = BacklogWorker(self.store, agent='worker-a').run(1)
        second = BacklogWorker(self.store, agent='worker-b').run(1)
        self.assertEqual(Path(first['checkpoint']).name, 'backlog-run-worker-a.json')
        self.assertEqual(Path(second['checkpoint']).name, 'backlog-run-worker-b.json')
        self.assertTrue(Path(first['checkpoint']).is_file())
        self.assertTrue(Path(second['checkpoint']).is_file())
        aggregate = json.loads(Path(second['aggregate']).read_text(encoding='utf-8'))
        self.assertEqual(aggregate['progress']['counts']['DONE'], 2)
        self.assertEqual(len(aggregate['workers']), 2)
        self.assertEqual(aggregate['last']['worker'], 'worker-b')
        self.assertEqual(self.queue.task(one)['status'], 'DONE')
        self.assertEqual(self.queue.task(two)['status'], 'DONE')


if __name__ == '__main__':
    unittest.main()
