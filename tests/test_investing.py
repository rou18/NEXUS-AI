"""T6 투자팀: 실제 공개 시세 수집·백테스트·T5/T4 독립 검수.

고정 시계열은 계산 검증용이며, 실제 공급자 호출은 NEXUS_MARKET_TESTS=1에서 실행한다.
"""
import json
import math
import os
import tempfile
import time
import unittest
from pathlib import Path

from nexus import investing
from nexus.state import Blocked, Store

PROVENANCE = {'provider': 'local-approved-fixture', 'quote': 'USD',
              'timezone': 'UTC', 'retrieved_at': 1.0, 'delay': 'fixture'}


def _series(days=300, start=100.0):
    rows = []
    for index in range(days):
        wave = math.sin(index / 9.0) * 4.0
        trend = index * 0.35
        rows.append({'date': f'2025-{1 + (index // 28) % 12:02d}-{1 + index % 28:02d}',
                     'close': round(start + trend + wave + (index % 7), 4)})
    # distinct, increasing dates are required; rebuild deterministically.
    rows = []
    for index in range(days):
        stamp = 1735689600 + index * 86400  # 2025-01-01 UTC
        from datetime import datetime, timezone
        date = datetime.fromtimestamp(stamp, tz=timezone.utc).strftime('%Y-%m-%d')
        wave = math.sin(index / 9.0) * 4.0
        rows.append({'date': date, 'close': round(start + index * 0.35 + wave + (index % 7), 4)})
    return rows


class ParsingTests(unittest.TestCase):
    def test_natural_language_requests_are_parsed_without_exact_wording(self):
        first = investing.parse_request('비트코인의 최근 1년 가격을 분석해줘')
        self.assertEqual((first['asset_type'], first['symbol'], first['period_days']),
                         ('crypto', 'bitcoin', 365))
        second = investing.parse_request('이동평균 전략과 단순 보유 전략을 비교해줘: SPY 6개월')
        self.assertEqual(second['strategy'], 'sma')
        self.assertEqual(second['symbol'], 'SPY')
        self.assertEqual(second['period_days'], 180)
        third = investing.parse_request('QQQ ETF의 변동성과 최대 낙폭을 알려줘')
        self.assertEqual(third['purpose'], 'volatility')
        self.assertEqual(third['symbol'], 'QQQ')
        with self.assertRaises(Blocked):
            investing.parse_request('그냥 분석해줘')
        with self.assertRaises(Blocked):
            investing.parse_request('비트코인 20년치 분석해줘')


class SeriesTests(unittest.TestCase):
    def test_duplicates_are_dropped_and_abnormal_jumps_rejected(self):
        rows = _series(60)
        rows.insert(10, dict(rows[10]))
        cleaned = investing.validate_series(rows, min_points=40)
        self.assertEqual(len({row['date'] for row in cleaned}), len(cleaned))
        broken = _series(60)
        broken[30]['close'] = broken[29]['close'] * 2
        with self.assertRaises(Blocked) as caught:
            investing.validate_series(broken, min_points=40)
        self.assertIn('급변', str(caught.exception))
        with self.assertRaises(Blocked):
            investing.validate_series(_series(10), min_points=40)


class AnnualizationTests(unittest.TestCase):
    def test_annualization_comes_from_the_observed_interval(self):
        daily, daily_meta = investing.annualization(_series(300))
        self.assertGreater(daily, 360)
        self.assertLess(daily, 370)
        weekly_rows = _series(300)[::7]
        weekly, weekly_meta = investing.annualization(weekly_rows)
        self.assertGreater(weekly, 50)
        self.assertLess(weekly, 54)
        self.assertEqual(weekly_meta['method'], '실제 관측 간격에서 연간 관측 횟수를 도출')
        self.assertGreaterEqual(daily_meta['points'], 300)


class BacktestTests(unittest.TestCase):
    def test_costs_and_benchmark_are_compared_on_the_same_terms(self):
        prices = [100.0 + index * 0.8 for index in range(80)]
        result = investing.backtest(prices, strategy='buy_and_hold', fast=5, slow=20)
        self.assertLess(result['benchmark_net_return_pct'],
                        result['benchmark_return_pct'])
        self.assertAlmostEqual(result['excess_vs_net_benchmark_pct'],
                               result['total_return_pct']
                               - result['benchmark_net_return_pct'], places=3)
        with self.assertRaises(Blocked):
            investing.backtest(prices, fee_pct=2.5)
        with self.assertRaises(Blocked):
            investing.backtest(prices, slippage_pct=-0.1)
        with self.assertRaises(Blocked):
            investing.backtest(prices, fee_pct=1.2, slippage_pct=0.9)

    def test_orders_fill_after_the_signal_bar(self):
        prices = ([100.0 + index for index in range(40)]
                  + [140.0 - index * 1.2 for index in range(40)])
        result = investing.backtest(prices, strategy='sma', fast=5, slow=20)
        self.assertGreaterEqual(result['trade_count'], 2)
        self.assertTrue(all(row['index'] == row['signal_index'] + 1
                            for row in result['trades']))

    def test_buy_and_hold_and_costs_are_real(self):
        prices = [100.0, 101.0, 103.0, 102.0, 108.0, 110.0, 109.0, 115.0,
                  118.0, 117.0, 120.0, 122.0, 121.0, 125.0, 127.0, 130.0]
        result = investing.backtest(prices, strategy='buy_and_hold')
        self.assertAlmostEqual(result['price_return_pct'], 30.0, places=4)
        free = investing.backtest(prices, strategy='buy_and_hold',
                                  fee_pct=0, slippage_pct=0)
        self.assertGreater(free['total_return_pct'], result['total_return_pct'])
        self.assertEqual(result['trade_count'], 2)
        self.assertLess(result['mdd_pct'], 0)

    def test_sma_signal_never_uses_the_current_price(self):
        prices = [100.0 + index for index in range(80)]
        base = investing._sma_signals(prices, 5, 20)
        tampered = list(prices)
        tampered[-1] = 1.0
        self.assertEqual(base[:-1], investing._sma_signals(tampered, 5, 20)[:-1])

    def test_sma_strategy_trades_on_a_reversal(self):
        prices = ([100.0 + index for index in range(70)]
                  + [160.0 - index * 1.5 for index in range(70)])
        result = investing.backtest(prices, strategy='sma', fast=5, slow=20)
        self.assertGreaterEqual(result['trade_count'], 2)
        self.assertLess(result['price_return_pct'], 0)
        # The SMA exit keeps most of the rally instead of riding the crash.
        self.assertGreater(result['total_return_pct'], result['price_return_pct'])


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / 'state')
        self.addCleanup(self.store.close)
        self.work = Path(self.temp.name) / 'work'
        self.work.mkdir()

    def _analyze(self, text='비트코인의 최근 1년 가격을 분석해줘', rows=None):
        return investing.analyze(
            self.store, project_id='p1', task_id='t1', request=text,
            workspace_root=self.work, rows=rows or _series(300),
            provenance=PROVENANCE)

    def test_report_is_saved_verified_and_reviewed(self):
        analysis = self._analyze()
        report = analysis['report']
        self.assertFalse(report['external_data'])
        self.assertEqual(report['data']['points'], 300)
        self.assertTrue((self.work / analysis['json_path']).is_file())
        self.assertTrue((self.work / analysis['markdown_path']).is_file())
        self.assertTrue((self.work / analysis['series_path']).is_file())
        published_orders = report['paper_trading']['orders_executed']
        self.assertEqual(published_orders, 0)
        tested = investing.verify_report(
            self.store, project_id='p1', task_id='t1', workspace_root=self.work,
            report=report)
        self.assertTrue(tested['passed'])
        reviewed = investing.review_risk(
            self.store, project_id='p1', task_id='t1', report=report,
            verification=tested)
        self.assertTrue(reviewed['passed'])
        self.assertFalse(reviewed['external_data'])

    def test_t5_rejects_a_tampered_series_file(self):
        analysis = self._analyze()
        target = self.work / analysis['series_path']
        payload = json.loads(target.read_text(encoding='utf-8'))
        payload['rows'][10]['close'] *= 1.2
        target.write_text(json.dumps(payload), encoding='utf-8')
        with self.assertRaises(Blocked) as caught:
            investing.verify_report(self.store, project_id='p1', task_id='t1',
                                    workspace_root=self.work,
                                    report=analysis['report'])
        self.assertIn('해시', str(caught.exception))

    def test_t5_rejects_a_tampered_equity_curve_or_annualization(self):
        analysis = self._analyze()
        report = json.loads(json.dumps(analysis['report']))
        report['test']['equity_curve'][5] += 0.01
        with self.assertRaises(Blocked) as caught:
            investing.verify_report(self.store, project_id='p1', task_id='t1',
                                    workspace_root=self.work, report=report)
        self.assertIn('재계산', str(caught.exception))
        report = json.loads(json.dumps(analysis['report']))
        report['annualization']['periods_per_year'] = 252
        with self.assertRaises(Blocked) as caught:
            investing.verify_report(self.store, project_id='p1', task_id='t1',
                                    workspace_root=self.work, report=report)
        self.assertIn('연율화', str(caught.exception))

    def test_t4_rejects_missing_cost_assumptions_and_disclaimer(self):
        analysis = self._analyze()
        report = json.loads(json.dumps(analysis['report']))
        report['parameters']['fee_pct'] = 0
        report['limitations'] = []
        with self.assertRaises(Blocked) as caught:
            investing.review_risk(self.store, project_id='p1', task_id='t1',
                                  report=report,
                                  verification={'passed': True})
        self.assertIn('비용', str(caught.exception))

    def test_workflow_links_t5_t4_handoffs_and_keeps_orders_at_zero(self):
        result = investing.run_investment_workflow(
            self.store, project_id='p1', task_id='t1',
            request='SPY ETF의 변동성과 최대 낙폭을 알려줘', workspace_root=self.work,
            rows=_series(300), provenance=PROVENANCE)
        self.assertEqual(result['status'], 'INVESTMENT_REPORT_READY')
        self.assertEqual(result['orders_executed'], 0)
        self.assertEqual(result['handoffs']['development']['to_team'], 'T5')
        self.assertEqual(result['handoffs']['qa']['to_team'], 'T4')
        self.assertTrue(result['risk_review']['passed'])
        self.assertEqual(result['report']['request']['symbol'], 'SPY')
        shared = self.store.recall('project', 'invest:p1')
        self.assertIsNotNone(shared)
        self.assertEqual(shared['value']['status'], 'ANALYZED_READ_ONLY')


@unittest.skipUnless(os.environ.get('NEXUS_MARKET_TESTS') == '1',
                     'explicit public market data integration')
class LiveMarketTests(unittest.TestCase):
    def test_real_public_providers_return_valid_series(self):
        coin, coin_meta = investing.fetch_crypto('bitcoin', 90)
        self.assertEqual(coin_meta['provider'], 'coingecko')
        self.assertGreaterEqual(len(investing.validate_series(coin, min_points=30)), 30)
        equity, equity_meta = investing.fetch_equity('SPY', 365)
        self.assertEqual(equity_meta['provider'], 'yahoo-finance-chart')
        self.assertGreaterEqual(len(investing.validate_series(equity)), 40)
        self.assertTrue(equity_meta['timezone'])


if __name__ == '__main__':
    unittest.main()
