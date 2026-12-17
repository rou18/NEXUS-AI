import json
import tempfile
import unittest
from pathlib import Path

from nexus.backlog import Backlog
from nexus.operations import (add_client, add_ledger, add_research, add_schedule,
                              ledger_report, list_clients, list_research,
                              list_schedule, paper_account, paper_order,
                              paper_report, project_cost, team_productivity,
                              update_client, update_schedule)
from nexus.state import Blocked, Store


class OperationsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name))

    def tearDown(self):
        self.store.db.close()
        self.tmp.cleanup()

    def test_project_cost_reads_real_events(self):
        self.store.event('deliver:demo', 'local_start', {'model': 'qwen3:8b'})
        self.store.event('deliver:demo', 'local_result',
                         {'prompt_tokens': 100, 'output_tokens': 40,
                          'elapsed_ms': 1200})
        self.store.event('deliver:other', 'local_start', {'model': 'qwen3:8b'})
        report = project_cost(self.store, 'demo')
        self.assertTrue(report['measured'])
        self.assertEqual(report['calls'], 1)
        self.assertEqual(report['models'], {'qwen3:8b': 1})
        self.assertEqual(report['prompt_tokens'], 100)
        self.assertEqual(report['output_tokens'], 40)
        self.assertIsNone(report['paid_cost'])

    def test_team_productivity_counts_real_backlog_work(self):
        queue = Backlog(self.store)
        target = ('tests.test_operations.OperationsTest.'
                  'test_project_cost_reads_real_events')
        check = [{'kind': 'test', 'target': target}]
        ident = queue.add('완료할 작업', checks=check)
        queue.claim(ident, 'T2-1')
        queue.submit(ident, 'T2-1')
        queue.request_review(ident, 'T2-1')
        queue.verify(ident, {}, reviewer='QA-1')
        queue.complete(ident)
        blocked = queue.add('막힌 작업', checks=check)
        queue.claim(blocked, 'T2-1')
        queue.reject(blocked, '테스트 실패', now=None)
        report = team_productivity(self.store, 'T2')
        self.assertEqual(report['total'], 2)
        self.assertEqual(report['done'], 1)
        self.assertEqual(report['blocked'], 0)
        self.assertGreaterEqual(report['rework_attempts'], 1)
        self.assertIsNotNone(report['average_cycle_seconds'])
        self.assertEqual(team_productivity(self.store, 'T9')['measured'], False)

    def test_team_productivity_counts_real_workforce_work(self):
        # A real workforce run records team_activity and no backlog row, so a
        # team that actually did the work must not report zero.
        task = self.store.create('유튜브 영상')
        self.store.event(task, 'team_activity', {
            'run_id': task, 'agent_id': task + ':T1-2', 'role': 'T1-2',
            'status': 'assigned', 'assignment': 'research: 조사'})
        for status in ('running', 'completed'):
            self.store.event(task, 'team_activity', {
                'run_id': task, 'agent_id': task + ':T1-2', 'role': 'T1-2',
                'status': status, 'assignment': 'research: 조사'})
        self.store.event(task, 'team_activity', {
            'run_id': task, 'agent_id': task + ':T1-3', 'role': 'T1-3',
            'status': 'failed', 'assignment': 'media: 영상'})
        self.store.event(task, 'workforce_reassigned', {
            'step': 'media', 'from': 'T1-3', 'to': 'T1-4', 'reason': 'TTS 실패'})
        report = team_productivity(self.store, 'T1')
        self.assertEqual(report['total'], 2)
        self.assertEqual(report['done'], 1)
        self.assertEqual(report['blocked'], 1)
        self.assertGreaterEqual(report['rework_attempts'], 1)
        self.assertTrue(report['measured'])
        self.assertEqual(report['completion_rate'], 50.0)
        self.assertEqual(team_productivity(self.store, 'T3')['measured'], False)

    def test_client_intake_and_artifact_update(self):
        artifact = Path(self.store.root) / 'out.txt'
        artifact.write_text('result', encoding='utf-8')
        row = add_client(self.store, title='업무 요청', scope='요청 범위를 충분히 씁니다',
                         priority=2, requirements=['요구 1'])
        self.assertEqual(row['status'], 'OPEN')
        self.assertEqual(list_clients(self.store)[0]['id'], row['id'])
        updated = update_client(self.store, row['id'], status='DELIVERED',
                                artifact='out.txt')
        self.assertEqual(updated['status'], 'DELIVERED')
        self.assertEqual(updated['artifact'], 'out.txt')
        with self.assertRaises(Blocked):
            update_client(self.store, row['id'], artifact='../escape.txt')

    def test_ledger_report_and_correction(self):
        first = add_ledger(self.store, project='p1', kind='income',
                           category='계약', amount=1000, currency='KRW')
        add_ledger(self.store, project='p1', kind='expense', category='호스팅',
                   amount=300, currency='KRW')
        add_ledger(self.store, project='p1', kind='income', category='정정',
                   amount=-200, currency='KRW', corrects=first['id'])
        report = ledger_report(self.store, project='p1')
        bucket = report['projects']['p1']
        self.assertEqual(bucket['income'], 800)
        self.assertEqual(bucket['expense'], 300)
        self.assertEqual(bucket['net'], 500)
        with self.assertRaises(Blocked):
            add_ledger(self.store, project='p1', kind='income', category='x',
                       amount=-1, currency='KRW')

    def test_research_note_rejects_private_urls(self):
        note = add_research(self.store, symbol='005930', title='연구',
                            source_url='https://example.com/report',
                            hypothesis='실적 개선이 이어질 수 있다는 가설입니다',
                            risks=['금리 상승'])
        self.assertEqual(note['mode'], 'research-only')
        self.assertIsNone(note['prices'])
        self.assertEqual(len(list_research(self.store, symbol='005930')), 1)
        with self.assertRaises(Blocked):
            add_research(self.store, symbol='005930', title='연구',
                         source_url='http://127.0.0.1/report',
                         hypothesis='내부 주소는 출처가 될 수 없습니다')

    def test_paper_orders_are_simulated_only(self):
        account = paper_account(self.store, initial_cash=100000)
        self.assertEqual(account['cash'], 100000)
        buy = paper_order(self.store, symbol='AAA', side='buy', quantity=10,
                          price=100, fee_pct=0, slippage_pct=0)
        self.assertFalse(buy['real_order'])
        self.assertEqual(buy['executed_price'], 100)
        report = paper_report(self.store)
        self.assertEqual(report['cash'], 99000)
        self.assertEqual(report['positions']['AAA']['quantity'], 10)
        self.assertEqual(report['pnl'], 0)
        paper_order(self.store, symbol='AAA', side='sell', quantity=5,
                    price=110, fee_pct=0, slippage_pct=0)
        report = paper_report(self.store)
        self.assertEqual(report['cash'], 99550)
        self.assertEqual(report['positions']['AAA']['quantity'], 5)
        self.assertEqual(report['pnl'], 100)
        with self.assertRaises(Blocked):
            paper_order(self.store, symbol='AAA', side='sell', quantity=50,
                        price=110, fee_pct=0, slippage_pct=0)

    def test_paper_report_uses_the_latest_order_when_timestamps_tie(self):
        paper_account(self.store, initial_cash=100000)
        paper_order(self.store, symbol='AAA', side='buy', quantity=10, price=100,
                    fee_pct=0, slippage_pct=0, now=10.0)
        paper_order(self.store, symbol='AAA', side='sell', quantity=5, price=120,
                    fee_pct=0, slippage_pct=0, now=10.0)
        report = paper_report(self.store)
        self.assertEqual(report['positions']['AAA']['last_price'], 120)

    def test_content_schedule_rejects_publishing(self):
        blog = add_schedule(self.store, channel='blog', title='블로그 글',
                            topic='NEXUS 운영 기록', due_at=10)
        video = add_schedule(self.store, channel='youtube', title='영상',
                            topic='로컬 모델', due_at=20, shorts=True)
        self.assertEqual(blog['status'], 'PLANNED')
        self.assertTrue(video['shorts'])
        self.assertEqual(len(list_schedule(self.store, channel='youtube')), 1)
        update_schedule(self.store, blog['id'], status='DRAFT')
        self.assertEqual(len(list_schedule(self.store, due_before=15)), 1)
        with self.assertRaises(Blocked):
            update_schedule(self.store, blog['id'], status='PUBLISHED')
        with self.assertRaises(Blocked):
            add_schedule(self.store, channel='blog', title='x', topic='y',
                         due_at=1, shorts=True)


if __name__ == '__main__':
    unittest.main()
