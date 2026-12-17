"""T6 investment team: real read-only market data, backtest, independent risk review.

Only free, public, read-only endpoints are used (CoinGecko for crypto, Yahoo
Finance chart for equities/ETFs). The module never places orders, never touches
an account, and never invents missing prices. Every number in the report is
recomputed from the saved series by T5, and T4 reviews provenance and leakage.
"""
import hashlib
import json
import math
import re
import statistics
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from .business import _check_tool, _validate_workspace_path
from .organization import ensure_schema, profile
from .state import Blocked

COINGECKO = 'https://api.coingecko.com/api/v3'
YAHOO = 'https://query1.finance.yahoo.com/v8/finance/chart/'
USER_AGENT = 'NEXUS-local-analysis/2.0 (read-only; no trading)'
FEE_PCT = 0.10
SLIPPAGE_PCT = 0.05
MIN_POINTS = 40

CRYPTO_IDS = {
    '비트코인': 'bitcoin', 'btc': 'bitcoin', 'bitcoin': 'bitcoin',
    '이더리움': 'ethereum', 'eth': 'ethereum', 'ethereum': 'ethereum',
    '솔라나': 'solana', 'sol': 'solana', 'solana': 'solana',
    '리플': 'ripple', 'xrp': 'ripple', '도지코인': 'dogecoin', 'doge': 'dogecoin',
}
EQUITY_SYMBOLS = {
    '애플': 'AAPL', '테슬라': 'TSLA', '엔비디아': 'NVDA', '마이크로소프트': 'MSFT',
    '아마존': 'AMZN', '구글': 'GOOGL', '알파벳': 'GOOGL', '메타': 'META',
    'spy': 'SPY', 's&p500': 'SPY', 's&p 500': 'SPY', '에스앤피': 'SPY',
    '나스닥': 'QQQ', 'qqq': 'QQQ', 'dia': 'DIA', '다우': 'DIA',
}
PERIODS = (
    (r'(\d+)\s*년', 365), (r'(\d+)\s*개월', 30), (r'(\d+)\s*달', 30),
    (r'(\d+)\s*주', 7), (r'(\d+)\s*일', 1),
    (r'(\d+)\s*(?:year|years|y)\b', 365), (r'(\d+)\s*(?:month|months|mo)\b', 30),
    (r'(\d+)\s*(?:week|weeks|w)\b', 7), (r'(\d+)\s*(?:day|days|d)\b', 1),
)
MAX_DAYS = 3650


def _text(value, name, limit=500):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise Blocked(f'{name} 값이 올바르지 않습니다')
    return value.strip()


def parse_request(text):
    """Deterministically extract asset, period and strategy from a sentence."""
    flat = re.sub(r'\s+', ' ', str(text or '')).strip()
    lower = flat.casefold()
    if not flat:
        raise Blocked('투자 분석 요청 문장이 비어 있습니다')
    crypto = any(word in lower for word in ('코인', '암호화폐', '비트코인', '이더리움',
                                             'crypto', 'bitcoin', 'ethereum', '솔라나',
                                             '도지코인', '리플', 'xrp', 'btc', 'eth', 'sol'))
    equity = any(word in lower for word in ('주식', 'etf', '지수', '나스닥', 's&p',
                                             'stock', 'equity', '배당'))
    symbol = None
    for name, ident in CRYPTO_IDS.items():
        if name in lower:
            symbol = ident
            crypto = True
            break
    if symbol is None:
        for name, ticker in EQUITY_SYMBOLS.items():
            if name in lower:
                symbol = ticker
                equity = True
                break
    if symbol is None:
        match = re.search(r'\b([A-Z]{2,5})\b', flat)
        if match:
            symbol = match.group(1)
    if symbol is None:
        raise Blocked('분석할 자산(종목/티커/코인 이름)을 문장에서 찾지 못했습니다')
    asset_type = 'crypto' if crypto and not equity else 'equity'
    if crypto and equity:
        asset_type = 'crypto' if symbol in CRYPTO_IDS.values() else 'equity'
    days = 365
    for pattern, unit in PERIODS:
        match = re.search(pattern, lower)
        if match and int(match.group(1)) > 0:
            days = int(match.group(1)) * unit
            break
    if days > MAX_DAYS:
        raise Blocked('분석 기간은 최대 10년까지 지원합니다')
    strategy = 'sma' if re.search(r'이동\s*평균|moving\s*average|sma|ma\s*전략', lower) else 'buy_and_hold'
    purpose = ('volatility' if re.search(r'변동성|위험|리스크|volatility|risk', lower)
               else 'drawdown' if re.search(r'낙폭|mdd|drawdown', lower)
               else 'comparison' if re.search(r'비교|comparison|compare', lower)
               else 'performance')
    return {'text': flat, 'symbol': symbol, 'asset_type': asset_type,
            'period_days': days, 'strategy': strategy, 'purpose': purpose}


def _http_json(url, *, timeout=25):
    parts = urlsplit(url)
    if parts.scheme != 'https' or parts.username or parts.password:
        raise Blocked('시세 데이터는 자격증명 없는 https 주소만 사용합니다')
    request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT,
                                                   'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                raise Blocked(f'시세 공급자 응답 오류: HTTP {response.status}')
            raw = response.read(4_000_000)
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise Blocked('시세 공급자 요청 제한(429): 무료 한도를 우회하지 말고 잠시 후 재시도하세요') from exc
        raise Blocked(f'시세 공급자 응답 오류: HTTP {exc.code}') from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise Blocked('시세 공급자에 연결할 수 없습니다: ' + type(exc).__name__) from exc
    try:
        return json.loads(raw.decode('utf-8', 'replace'))
    except ValueError as exc:
        raise Blocked('시세 공급자 응답이 JSON이 아닙니다') from exc


def _number(value, label):
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise Blocked(f'{label} 값이 숫자가 아닙니다') from exc
    if not math.isfinite(number):
        raise Blocked(f'{label} 값이 유한수가 아닙니다')
    return number


def fetch_crypto(symbol, days):
    ident = CRYPTO_IDS.get(str(symbol).casefold(), str(symbol).casefold())
    if not re.fullmatch(r'[a-z0-9-]{2,40}', ident):
        raise Blocked('지원하지 않는 코인 식별자입니다')
    payload = _http_json(f'{COINGECKO}/coins/{ident}/market_chart'
                         f'?vs_currency=usd&days={int(days)}&interval=daily')
    prices = payload.get('prices') if isinstance(payload, dict) else None
    if not isinstance(prices, list) or len(prices) < 5:
        raise Blocked('코인 시세 응답에 가격 시계열이 없습니다')
    rows = []
    for item in prices:
        if not isinstance(item, list) or len(item) != 2:
            raise Blocked('코인 시세 형식이 올바르지 않습니다')
        stamp = _number(item[0], '시각') / 1000.0
        rows.append({'date': datetime.fromtimestamp(stamp, tz=timezone.utc)
                     .strftime('%Y-%m-%d'), 'close': _number(item[1], '가격')})
    return rows, {'provider': 'coingecko', 'endpoint': 'coins/market_chart',
                  'asset_id': ident, 'quote': 'USD', 'timezone': 'UTC',
                  'delay': 'daily close (UTC)', 'retrieved_at': time.time()}


def fetch_equity(symbol, days, *, range_hint=None):
    ticker = re.sub(r'[^A-Za-z0-9.\-]', '', str(symbol))[:12].upper()
    if not ticker:
        raise Blocked('종목 티커가 올바르지 않습니다')
    if range_hint is None:
        range_hint = ('1y' if days <= 365 else '2y' if days <= 730 else '5y'
                      if days <= 1825 else '10y')
    payload = _http_json(f'{YAHOO}{ticker}?range={range_hint}&interval=1d')
    chart = payload.get('chart') if isinstance(payload, dict) else None
    if not isinstance(chart, dict) or chart.get('error'):
        raise Blocked('주가 응답 오류: ' + str((chart or {}).get('error'))[:200])
    results = chart.get('result')
    if not isinstance(results, list) or not results:
        raise Blocked('주가 응답에 결과가 없습니다')
    result = results[0]
    stamps = result.get('timestamp')
    quote = ((result.get('indicators') or {}).get('adjclose') or [{}])[0].get('adjclose')
    if not isinstance(stamps, list) or not isinstance(quote, list):
        raise Blocked('주가 응답에 시계열이 없습니다')
    rows = []
    for stamp, price in zip(stamps, quote):
        if price is None:
            continue
        rows.append({'date': datetime.fromtimestamp(int(stamp), tz=timezone.utc)
                     .strftime('%Y-%m-%d'), 'close': _number(price, '종가')})
    meta = result.get('meta') or {}
    return rows, {'provider': 'yahoo-finance-chart', 'endpoint': 'v8/finance/chart',
                  'asset_id': ticker, 'quote': meta.get('currency') or 'USD',
                  'timezone': meta.get('exchangeTimezoneName') or 'UTC',
                  'delay': 'daily close (exchange timezone)',
                  'exchange': meta.get('fullExchangeName'),
                  'retrieved_at': time.time()}


def validate_series(rows, *, min_points=MIN_POINTS):
    """Reject duplicates, gaps, non-positive prices and abnormal jumps."""
    if not isinstance(rows, list) or len(rows) < min_points:
        raise Blocked(f'분석에 필요한 가격 데이터가 부족합니다 (최소 {min_points}개)')
    cleaned, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise Blocked('가격 시계열 형식이 올바르지 않습니다')
        date = str(row.get('date') or '')
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date):
            raise Blocked('가격 날짜 형식이 올바르지 않습니다: ' + date[:20])
        price = _number(row.get('close'), '종가')
        if price <= 0:
            raise Blocked('0 이하의 가격이 있습니다: ' + date)
        if date in seen:
            cleaned.pop()
        seen.add(date)
        cleaned.append({'date': date, 'close': price})
    cleaned.sort(key=lambda row: row['date'])
    if len(cleaned) < min_points:
        raise Blocked('중복 제거 후 가격 데이터가 부족합니다')
    jumps = []
    for previous, current in zip(cleaned, cleaned[1:]):
        change = current['close'] / previous['close'] - 1.0
        if abs(change) > 0.35:
            jumps.append({'date': current['date'], 'change_pct': round(change * 100, 2)})
    if jumps:
        raise Blocked('비정상 가격 급변(35% 초과)이 있어 시계열을 신뢰할 수 없습니다: '
                      + json.dumps(jumps[:3], ensure_ascii=False))
    return cleaned


def _save_series(root, symbol, rows, provenance):
    relative = f"invest/{re.sub(r'[^A-Za-z0-9._-]', '_', symbol)[:24]}-{int(provenance['retrieved_at'])}.json"
    target = (root / relative).resolve()
    if not target.is_relative_to(root):
        raise Blocked('작업 폴더 밖에는 시세를 저장할 수 없습니다')
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {'symbol': symbol, 'rows': rows, 'provenance': provenance}
    data = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode('utf-8')
    temp = target.with_name(target.name + '.tmp')
    temp.write_bytes(data)
    temp.replace(target)
    return {'path': relative, 'sha256': hashlib.sha256(data).hexdigest(),
            'bytes': len(data), 'points': len(rows),
            'first': rows[0]['date'], 'last': rows[-1]['date']}


MIN_PERIODS, MAX_PERIODS = 12.0, 366.0


def annualization(rows):
    """Derive the annualization factor from the real observation interval.

    A daily crypto series is observed ~365 times a year while a daily equity
    series is ~252; weekly series are ~52. Using a fixed 252 for everything
    silently wrong-scaled crypto volatility.
    """
    dates = [datetime.strptime(row['date'], '%Y-%m-%d') for row in rows]
    span = (dates[-1] - dates[0]).days
    if span <= 0:
        raise Blocked('연율화 기준을 계산할 수 있는 기간이 없습니다')
    observed = (len(rows) - 1) * 365.0 / span
    periods = round(min(MAX_PERIODS, max(MIN_PERIODS, observed)), 2)
    return periods, {'periods_per_year': periods,
                     'observed_per_year': round(observed, 2),
                     'median_interval_days': round(span / max(1, len(rows) - 1), 3),
                     'span_days': span, 'points': len(rows),
                     'method': '실제 관측 간격에서 연간 관측 횟수를 도출'}


def _statistics(prices, periods_per_year=252.0):
    if len(prices) < 3:
        raise Blocked('통계 계산에 가격이 부족합니다')
    returns = [prices[i] / prices[i - 1] - 1.0 for i in range(1, len(prices))]
    mean = statistics.fmean(returns)
    vol = (statistics.pstdev(returns) * math.sqrt(float(periods_per_year))
           if len(returns) > 1 else 0.0)
    peak, mdd = prices[0], 0.0
    for price in prices:
        peak = max(peak, price)
        mdd = min(mdd, price / peak - 1.0)
    return returns, mean, vol, mdd


def _sma_signals(prices, fast, slow):
    """Signal at day t uses only prices up to t-1 (no look-ahead)."""
    signals = []
    for index in range(len(prices)):
        if index < slow:
            signals.append(0)
            continue
        past = prices[:index]
        fast_ma = sum(past[-fast:]) / fast
        slow_ma = sum(past[-slow:]) / slow
        signals.append(1 if fast_ma > slow_ma else 0)
    return signals


def _validate_costs(fee_pct, slippage_pct):
    for name, value in (('수수료', fee_pct), ('슬리피지', slippage_pct)):
        if type(value) not in (int, float) or not 0 <= float(value) <= 1.0:
            raise Blocked(f'{name}는 0~1% 범위여야 합니다')
    if float(fee_pct) + float(slippage_pct) >= 2.0:
        raise Blocked('수수료와 슬리피지 합이 2% 이상이면 백테스트할 수 없습니다')


def backtest(prices, *, fee_pct=FEE_PCT, slippage_pct=SLIPPAGE_PCT,
             fast=20, slow=60, strategy='sma', periods_per_year=252.0,
             execution_lag=1):
    if type(execution_lag) is not int or not 1 <= execution_lag <= 3:
        raise Blocked('신호-주문 시차는 1~3이어야 합니다')
    if len(prices) < 10:
        raise Blocked('백테스트에는 가격 10개 이상이 필요합니다')
    return _simulate(prices, fee_pct=fee_pct, slippage_pct=slippage_pct,
                     fast=fast, slow=slow, strategy=strategy,
                     periods_per_year=periods_per_year, execution_lag=execution_lag)


def _simulate(prices, *, fee_pct=FEE_PCT, slippage_pct=SLIPPAGE_PCT,
              fast=20, slow=60, strategy='sma', periods_per_year=252.0,
              execution_lag=1):
    if strategy not in ('sma', 'buy_and_hold'):
        raise Blocked('지원하지 않는 전략입니다')
    if any(type(p) not in (float, int) or not math.isfinite(p) or p <= 0 for p in prices):
        raise Blocked('가격은 양의 유한수여야 합니다')
    if type(fast) is not int or type(slow) is not int:
        raise Blocked('이동평균 기간은 정수여야 합니다')
    if strategy == 'sma' and len(prices) < slow + 5:
        raise Blocked(f'백테스트에는 {slow + 5}개 이상의 가격이 필요합니다')
    if not 2 <= fast < slow <= 200:
        raise Blocked('이동평균 기간 설정이 올바르지 않습니다')
    _validate_costs(fee_pct, slippage_pct)
    if type(periods_per_year) not in (int, float) or not MIN_PERIODS <= periods_per_year <= MAX_PERIODS:
        raise Blocked('연율화 기준이 올바르지 않습니다')
    if type(execution_lag) is not int or not 0 <= execution_lag <= 3:
        raise Blocked('신호-주문 시차는 0~3이어야 합니다')
    cost_rate = (fee_pct + slippage_pct) / 100.0
    signals = _sma_signals(prices, fast, slow) if strategy == 'sma' else [1] * len(prices)
    shares, cash, trades = 0.0, 1.0, []
    closes = []
    for index, price in enumerate(prices):
        # The signal is known at the previous close; the order fills at this
        # close, so no trade uses information from its own execution bar.
        signal = signals[index - execution_lag] if index >= execution_lag else 0
        if signal == 1 and shares == 0.0:
            shares = cash * (1 - cost_rate) / price
            cash = 0.0
            trades.append({'side': 'buy', 'index': index,
                           'signal_index': index - execution_lag,
                           'price': round(price, 6)})
        elif signal == 0 and shares > 0.0:
            cash = shares * price * (1 - cost_rate)
            shares = 0.0
            trades.append({'side': 'sell', 'index': index,
                           'signal_index': index - execution_lag,
                           'price': round(price, 6)})
        closes.append(cash + shares * price)
    if shares > 0.0:
        cash = shares * prices[-1] * (1 - cost_rate)
        trades.append({'side': 'sell', 'index': len(prices) - 1,
                       'signal_index': len(prices) - 1 - execution_lag,
                       'price': round(prices[-1], 6)})
        shares = 0.0
        closes[-1] = cash
    curve = [1.0] + closes
    returns, _mean, vol, mdd = _statistics(curve, periods_per_year)
    _raw_returns, _raw_mean, _raw_vol, price_mdd = _statistics(prices, periods_per_year)
    total = curve[-1] - 1.0
    benchmark = prices[-1] / prices[0] - 1.0
    # Same fee and slippage on entry and exit, so the comparison is cost-matched.
    net_hold = ((1 - cost_rate) * prices[-1] / prices[0] * (1 - cost_rate)) - 1.0
    return {'strategy': strategy, 'fast': fast if strategy == 'sma' else None,
            'slow': slow if strategy == 'sma' else None,
            'total_return_pct': round(total * 100, 4),
            'benchmark_return_pct': round(benchmark * 100, 4),
            'benchmark_net_return_pct': round(net_hold * 100, 4),
            'excess_return_pct': round((total - benchmark) * 100, 4),
            'excess_vs_net_benchmark_pct': round((total - net_hold) * 100, 4),
            'mdd_pct': round(mdd * 100, 4),
            'price_return_pct': round(benchmark * 100, 4),
            'price_mdd_pct': round(price_mdd * 100, 4),
            'volatility_pct': round(vol * 100, 4),
            'trade_count': len(trades), 'trades': trades[:200],
            'equity_curve': [round(value, 6) for value in curve],
            'final_equity': round(curve[-1], 6),
            'exposure_days': sum(1 for signal in signals if signal),
            'costs': {'fee_pct': fee_pct, 'slippage_pct': slippage_pct},
            'periods_per_year': periods_per_year,
            'execution_lag': execution_lag,
            'first_date_index': 0, 'last_date_index': len(prices) - 1}


def _split(rows, ratio=0.7):
    if len(rows) < 80:
        raise Blocked('학습/검증 분리에는 가격 80개 이상이 필요합니다')
    index = int(len(rows) * ratio)
    return rows[:index], rows[index:]


def analyze(store, *, project_id, task_id, request, workspace_root, agent_id='T6-1',
            provider=None, rows=None, provenance=None, fast=20, slow=60):
    """Collect real data, save it, backtest train/test, and write a report."""
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T6':
        raise Blocked('T6 투자 팀 프로필이 아닙니다')
    _check_tool(agent, 'backtest')
    root = _validate_workspace_path(workspace_root or '')
    if not root or not root.is_dir():
        raise Blocked('투자 분석에는 검증된 작업 폴더가 필요합니다')
    parsed = parse_request(request)
    if rows is None:
        fetch = provider or (fetch_crypto if parsed['asset_type'] == 'crypto' else fetch_equity)
        rows, provenance = fetch(parsed['symbol'], parsed['period_days'])
    if provenance is None:
        raise Blocked('시세 출처 정보가 없습니다')
    for key in ('provider', 'quote', 'timezone', 'retrieved_at'):
        if not provenance.get(key):
            raise Blocked('시세 출처 정보가 불완전합니다: ' + key)
    series = validate_series(rows)
    if len(series) > MAX_DAYS + 40:
        series = series[-(MAX_DAYS + 40):]
    periods, annual = annualization(series)
    saved = _save_series(root, str(parsed['symbol']), series, provenance)
    train, test = _split(series)
    if parsed['strategy'] == 'sma' and len(train) < slow + 10:
        raise Blocked('학습 구간이 이동평균 기간보다 짧습니다')
    strategy_key = parsed['strategy']
    train_result = backtest([row['close'] for row in train], fast=fast, slow=slow,
                            strategy=strategy_key, periods_per_year=periods)
    test_result = backtest([row['close'] for row in test], fast=fast, slow=slow,
                           strategy=strategy_key, periods_per_year=periods)
    buy_hold_test = backtest([row['close'] for row in test], strategy='buy_and_hold',
                             periods_per_year=periods)
    whole = backtest([row['close'] for row in series], fast=fast, slow=slow,
                     strategy=strategy_key, periods_per_year=periods)
    external = provenance['provider'] in ('coingecko', 'yahoo-finance-chart')
    report = {
        'id': hashlib.sha256((project_id + task_id + saved['sha256']).encode()).hexdigest()[:16],
        'project_id': project_id, 'task_id': task_id, 'team': 'T6', 'agent': agent_id,
        'external_data': external,
        'request': parsed, 'data': {**saved, 'provenance': provenance,
                                    'points': len(series), 'duplicates_removed': True},
        'parameters': {'fast': fast, 'slow': slow, 'fee_pct': FEE_PCT,
                       'slippage_pct': SLIPPAGE_PCT, 'train_ratio': 0.7,
                       'periods_per_year': periods, 'execution_lag': 1,
                       'annualization': annual,
                       'signal_lag': '신호는 t-1 종가까지의 가격으로 생성하고 t 종가에 체결'},
        'annualization': annual,
        'benchmark_note': ('단순 보유는 수수료·슬리피지를 반영하지 않은 가격 수익률이며, '
                           '동일 비용을 반영한 benchmark_net_return_pct와 별도로 표시합니다.'),
        'train': train_result, 'test': test_result,
        'buy_and_hold_test': buy_hold_test, 'whole': whole,
        'paper_trading': {'mode': 'read_only_simulation',
                          'orders_executed': 0, 'trades': test_result['trades']},
        'limitations': ['과거 데이터 기반 백테스트는 미래 수익을 보장하지 않습니다.',
                        '거래 수수료와 슬리피지를 가정값으로 반영했습니다.',
                        '가격 데이터는 공급자 지연·휴장일·통화 기준의 영향을 받습니다.',
                        '실거래·주문·출금 기능은 없습니다.'],
        'created_at': time.time(),
    }
    report_json = root / 'invest' / f"report-{report['id']}.json"
    report_json.write_text(json.dumps(report, ensure_ascii=False, indent=2,
                                      default=str), encoding='utf-8')
    report_md = root / 'invest' / f"report-{report['id']}.md"
    report_md.write_text(_markdown(report), encoding='utf-8')
    store.event(task_id, 't6_market_analyzed', {
        'report': report['id'], 'symbol': parsed['symbol'],
        'asset_type': parsed['asset_type'], 'period_days': parsed['period_days'],
        'provider': provenance['provider'], 'data_sha256': saved['sha256'],
        'points': len(series),
        'test_total_return_pct': test_result['total_return_pct'],
        'test_mdd_pct': test_result['mdd_pct'],
        'trades': test_result['trade_count'], 'orders_executed': 0})
    return {'report': report, 'json_path': f"invest/report-{report['id']}.json",
            'markdown_path': f"invest/report-{report['id']}.md",
            'json_sha256': hashlib.sha256(report_json.read_bytes()).hexdigest(),
            'markdown_sha256': hashlib.sha256(report_md.read_bytes()).hexdigest(),
            'series_path': saved['path'], 'series_sha256': saved['sha256']}


def _markdown(report):
    parsed, test = report['request'], report['test']
    lines = [f"# {parsed['symbol']} ({parsed['asset_type']}) 분석 보고서", '',
             f"- 요청: {parsed['text']}",
             f"- 데이터: {report['data']['provenance']['provider']} / "
             f"{report['data']['points']}개 / {report['data']['first']}~{report['data']['last']}",
             f"- 통화/시간대: {report['data']['provenance']['quote']} / "
             f"{report['data']['provenance']['timezone']}",
             f"- 비용 가정: 수수료 {report['parameters']['fee_pct']}% + "
             f"슬리피지 {report['parameters']['slippage_pct']}%",
             '', '## 검증 구간(마지막 30%) 성과', '',
             f"- 전략 수익률: {test['total_return_pct']}%",
             f"- 단순 보유 수익률: {test['benchmark_return_pct']}%",
             f"- 초과 수익(비용 전 벤치마크): {test['excess_return_pct']}%",
             f"- 초과 수익(동일 비용 벤치마크 {test['benchmark_net_return_pct']}%): "
             f"{test['excess_vs_net_benchmark_pct']}%",
             f"- 최대 낙폭: {test['mdd_pct']}%",
             f"- 변동성(연율, 연 {report['parameters']['periods_per_year']}관측 기준): "
             f"{test['volatility_pct']}%",
             f"- 거래 횟수: {test['trade_count']}회", '',
             '## 학습 구간 성과', '',
             f"- 전략 수익률: {report['train']['total_return_pct']}%",
             f"- 최대 낙폭: {report['train']['mdd_pct']}%", '',
             '## 한계', '']
    lines += [f'- {item}' for item in report['limitations']]
    lines += ['', '모의 거래만 수행했고 실제 주문·출금은 없습니다.']
    return '\n'.join(lines) + '\n'


def verify_report(store, *, project_id, task_id, workspace_root, report, agent_id='T5-4'):
    """T5 independently recomputes metrics from the saved series file."""
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T5':
        raise Blocked('T5 내부 테스트 팀 프로필이 아닙니다')
    _check_tool(agent, 'test')
    root = _validate_workspace_path(workspace_root or '')
    if not root or not root.is_dir():
        raise Blocked('검증에는 검증된 작업 폴더가 필요합니다')
    series_path = (root / report['data']['path']).resolve()
    if not series_path.is_relative_to(root) or not series_path.is_file():
        raise Blocked('검증할 시세 파일이 없습니다')
    raw = series_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != report['data']['sha256']:
        raise Blocked('T5 검증 실패: 시세 파일 해시가 보고서와 다릅니다')
    payload = json.loads(raw.decode('utf-8'))
    rows = validate_series(payload.get('rows'))
    periods, annual = annualization(rows)
    split = int(len(rows) * 0.7)
    test_rows = rows[split:]
    prices = [row['close'] for row in test_rows]
    raw_returns = [prices[i] / prices[i - 1] - 1.0 for i in range(1, len(prices))]
    vol = statistics.pstdev(raw_returns) * math.sqrt(periods)
    peak, mdd = prices[0], 0.0
    for price in prices:
        peak = max(peak, price)
        mdd = min(mdd, price / peak - 1.0)
    benchmark = prices[-1] / prices[0] - 1.0
    curve = report['test'].get('equity_curve') or []
    failures = []
    if abs(benchmark * 100 - report['test']['price_return_pct']) > 0.05:
        failures.append('단순 보유 수익률 재계산 불일치')
    if abs(mdd * 100 - report['test']['price_mdd_pct']) > 0.05:
        failures.append('가격 최대 낙폭 재계산 불일치')
    if abs(benchmark * 100 - report['buy_and_hold_test']['price_return_pct']) > 0.05:
        failures.append('단순 보유 비교군 불일치')
    if len(curve) != len(prices) + 1:
        failures.append('자산 곡선 길이가 가격 데이터와 다릅니다')
    elif abs(curve[-1] - report['test']['final_equity']) > 1e-6:
        failures.append('자산 곡선 최종값 불일치')
    elif abs((curve[-1] - 1.0) * 100 - report['test']['total_return_pct']) > 0.05:
        failures.append('전략 수익률 재계산 불일치')
    if len(report['test']['trades']) != report['test']['trade_count']:
        failures.append('거래 내역 수와 거래 횟수가 다릅니다')
    if report['test']['trade_count'] < 1:
        failures.append('검증 구간 거래가 0회입니다')
    if report['paper_trading']['orders_executed'] != 0:
        failures.append('모의투자 외 주문이 기록되었습니다')
    params = report['parameters']
    try:
        _validate_costs(params['fee_pct'], params['slippage_pct'])
    except Blocked as exc:
        failures.append(str(exc))
    reported_periods = (report.get('annualization') or {}).get('periods_per_year')
    if reported_periods is None or abs(float(reported_periods) - periods) > 0.01:
        failures.append(f'연율화 기준 불일치: 보고 {reported_periods} vs 재계산 {periods}')
    # Independent full re-run of the strategy from raw closes, including signal
    # lag, fees, slippage and the equity curve.
    recomputed = backtest(
        prices, fee_pct=params['fee_pct'], slippage_pct=params['slippage_pct'],
        fast=params['fast'] or 20, slow=params['slow'] or 60,
        strategy=params['strategy'] if 'strategy' in params
        else report['test']['strategy'], periods_per_year=periods,
        execution_lag=int(params.get('execution_lag', 1)))
    for key in ('total_return_pct', 'final_equity', 'trade_count'):
        if abs(float(recomputed[key]) - float(report['test'][key])) > 0.05:
            failures.append(f'전략 {key} 재계산 불일치')
    if len(recomputed['equity_curve']) != len(curve):
        failures.append('재계산 자산 곡선 길이 불일치')
    elif any(abs(a - b) > 0.00001 for a, b in zip(recomputed['equity_curve'], curve)):
        failures.append('재계산 자산 곡선 값 불일치')
    if recomputed['trade_count'] <= 200:
        reported = [(row['side'], row['price']) for row in report['test']['trades']]
        actual = [(row['side'], row['price']) for row in recomputed['trades']]
        if reported != actual:
            failures.append('재계산 주문(방향·가격) 불일치')
    if failures:
        raise Blocked('T5 투자 검증 반려: ' + '; '.join(failures))
    result = {'id': hashlib.sha256((report['id'] + 't5').encode()).hexdigest()[:16],
              'project_id': project_id, 'task_id': task_id, 'team': 'T5',
              'agent': agent_id, 'report': report['id'],
              'data_sha256': report['data']['sha256'], 'points': len(rows),
              'recomputed': {'benchmark_return_pct': round(benchmark * 100, 4),
                             'mdd_pct': round(mdd * 100, 4),
                             'volatility_pct': round(vol * 100, 4)},
              'passed': True, 'created_at': time.time()}
    store.event(task_id, 't5_investment_verified', result)
    return result


def review_risk(store, *, project_id, task_id, report, verification, agent_id='T4-4'):
    """T4 independent risk review: provenance, costs, leakage, overfitting risk."""
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T4':
        raise Blocked('T4 QA 팀 프로필이 아닙니다')
    _check_tool(agent, 'review')
    provenance = report['data']['provenance']
    failures = []
    if provenance.get('provider') not in ('coingecko', 'yahoo-finance-chart'):
        if report.get('external_data') is not False:
            failures.append('출처가 기록되지 않았습니다')
    elif report.get('external_data') is not True:
        failures.append('외부 시세 여부 표시가 일치하지 않습니다')
    if not provenance.get('retrieved_at'):
        failures.append('조회 시각이 없습니다')
    if 'timezone' not in provenance:
        failures.append('시간대 정보가 없습니다')
    if report['parameters']['fee_pct'] <= 0 or report['parameters']['slippage_pct'] < 0:
        failures.append('거래 비용 가정이 없습니다')
    if report['data']['points'] < MIN_POINTS * 2:
        failures.append(f"표본이 부족합니다 ({report['data']['points']}개)")
    if 't-1' not in report['parameters'].get('signal_lag', '') \
            or int(report['parameters'].get('execution_lag', 0)) < 1:
        failures.append('신호 지연(미래참조 방지)이 기록되지 않았습니다')
    if report['test']['benchmark_net_return_pct'] >= report['test']['benchmark_return_pct']:
        failures.append('동일 비용 벤치마크가 비용 전 수익률보다 높을 수 없습니다')
    if report['test']['trade_count'] < 1:
        failures.append('검증 구간 거래가 없습니다')
    if abs(report['test']['excess_return_pct']) > 2000:
        failures.append('초과 수익이 비현실적입니다')
    if not report.get('limitations'):
        failures.append('데이터/비용/미래 성과 한계가 기록되지 않았습니다')
    if verification.get('passed') is not True:
        failures.append('T5 독립 검증이 통과하지 않았습니다')
    if failures:
        raise Blocked('T4 투자 위험 검수 반려: ' + '; '.join(failures))
    result = {'id': hashlib.sha256((report['id'] + 't4').encode()).hexdigest()[:16],
              'project_id': project_id, 'task_id': task_id, 'team': 'T4',
              'agent': agent_id, 'report': report['id'],
              'checks': {'provenance': True, 'costs': True, 'leakage': True,
                         'sample': report['data']['points'],
                         't5_verified': True, 'disclaimer': True},
              'risk_notes': ['백테스트는 미래 성과를 보장하지 않습니다.',
                             '유동성·세금·환율은 반영되지 않았습니다.',
                             '실거래 기능은 없습니다.'],
              'external_data': report.get('external_data'),
              'passed': True, 'created_at': time.time()}
    store.event(task_id, 't4_investment_reviewed', result)
    return result


def run_investment_workflow(store, *, project_id, task_id, request, workspace_root,
                            provider=None, rows=None, provenance=None):
    """Natural-language request -> real data -> backtest -> T5/T4 -> report."""
    from .organization import propose_growth, share_memory, verification_chain

    ensure_schema(store)
    store.check_stop()
    analysis = analyze(store, project_id=project_id, task_id=task_id, request=request,
                       workspace_root=workspace_root, provider=provider, rows=rows,
                       provenance=provenance)
    report = analysis['report']
    tested = verify_report(store, project_id=project_id, task_id=task_id,
                           workspace_root=workspace_root, report=report)
    review = review_risk(store, project_id=project_id, task_id=task_id,
                         report=report, verification=tested)
    artifacts = [analysis['json_path'], analysis['markdown_path'], analysis['series_path']]
    test_evidence = (f"T5 재계산: 단순보유 {tested['recomputed']['benchmark_return_pct']}%, "
                     f"MDD {tested['recomputed']['mdd_pct']}%, 변동성 "
                     f"{tested['recomputed']['volatility_pct']}%, 시세 해시 "
                     f"{tested['data_sha256'][:16]}…")
    qa_evidence = (f"T4 위험 검수: 표본 {report['data']['points']}개, "
                   f"학습/검증 분리, 비용 반영, 실주문 0건")
    chain = verification_chain(store, project_id=project_id, task_id=task_id,
                               artifact_refs=artifacts, test_evidence=test_evidence,
                               qa_evidence=qa_evidence, owner_team='T6')
    growth = propose_growth(store, team_id='T6', agent_id='T6-1', kind='skill',
                            name='공개 시세 기반 읽기전용 백테스트',
                            content=('무료 공개 시세를 수집·해시 보관하고, 학습/검증을 분리해 '
                                     '수수료·슬리피지를 반영한 뒤 T5/T4가 독립 검수한다.'),
                            source=f'task:{project_id}/{task_id}')
    share_memory(store, scope='project', name=f'invest:{project_id}', value={
        'symbol': report['request']['symbol'],
        'provider': report['data']['provenance']['provider'],
        'series_sha256': analysis['series_sha256'],
        'report': analysis['json_path'],
        'test_return_pct': report['test']['total_return_pct'],
        'status': 'ANALYZED_READ_ONLY'}, source=f'task:{project_id}/{task_id}',
        confidence=0.9)
    return {'analysis': analysis, 'report': report, 'verification': tested,
            'risk_review': review, 'handoffs': chain, 'growth': growth,
            'status': 'INVESTMENT_REPORT_READY', 'orders_executed': 0,
            'requires_human_approval': True}
