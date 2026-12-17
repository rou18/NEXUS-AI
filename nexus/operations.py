"""C-grade operations: measured cost, intake, ledger, research and schedules.

Everything here is local bookkeeping. It never places an order, never moves
money, never contacts a client and never publishes content. Measured values
come from real NEXUS events; unknown values stay null instead of being guessed.
"""
import json
import math
import re
import sqlite3
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from .state import Blocked, canonical

CLIENT_STATUSES = ('OPEN', 'IN_PROGRESS', 'READY', 'DELIVERED', 'CANCELLED')
CONTENT_STATUSES = ('PLANNED', 'DRAFT', 'REVIEW', 'READY')
CONTENT_CHANNELS = ('blog', 'youtube')
LEDGER_KINDS = ('income', 'expense')
PAPER_SIDES = ('buy', 'sell')
SYMBOL = re.compile(r'^[A-Z0-9][A-Z0-9.-]{0,11}$')
CURRENCY = re.compile(r'^[A-Z]{3}$')
FORBIDDEN_HOST = ('localhost',)
PRIVATE_HOSTS = re.compile(r'^(?:127\.|10\.|192\.168\.|169\.254\.|'
                           r'172\.(?:1[6-9]|2\d|3[01])\.)')


def ensure_schema(store):
    store.db.executescript('''
      CREATE TABLE IF NOT EXISTS ops_clients(
        id TEXT PRIMARY KEY, title TEXT, scope TEXT, priority INTEGER,
        status TEXT, requirements TEXT, artifact TEXT, created_at REAL,
        updated_at REAL);
      CREATE TABLE IF NOT EXISTS ops_ledger(
        id TEXT PRIMARY KEY, project TEXT, kind TEXT, category TEXT,
        amount REAL, currency TEXT, occurred_at REAL, source TEXT,
        note TEXT, corrects TEXT, created_at REAL);
      CREATE TABLE IF NOT EXISTS ops_research(
        id TEXT PRIMARY KEY, symbol TEXT, title TEXT, source_url TEXT,
        hypothesis TEXT, risks TEXT, created_at REAL);
      CREATE TABLE IF NOT EXISTS ops_paper_account(
        id INTEGER PRIMARY KEY CHECK (id = 1), initial_cash REAL,
        cash REAL, updated_at REAL);
      CREATE TABLE IF NOT EXISTS ops_paper_orders(
        id TEXT PRIMARY KEY, symbol TEXT, side TEXT, quantity REAL,
        price REAL, fee REAL, slippage REAL, executed_price REAL,
        amount REAL, created_at REAL);
      CREATE TABLE IF NOT EXISTS ops_schedule(
        id TEXT PRIMARY KEY, channel TEXT, title TEXT, topic TEXT,
        due_at REAL, status TEXT, shorts INTEGER, detail TEXT,
        created_at REAL, updated_at REAL);
    ''')


def _now(now):
    if now is None:
        return time.time()
    if isinstance(now, bool) or not isinstance(now, (int, float)):
        raise Blocked('시각 값이 올바르지 않습니다')
    return float(now)


def _text(value, name, minimum=1, maximum=2000):
    if not isinstance(value, str):
        raise Blocked(name + '은(는) 문자열이어야 합니다')
    body = value.strip()
    if not minimum <= len(body) <= maximum:
        raise Blocked('%s은(는) %d~%d자여야 합니다' % (name, minimum, maximum))
    return body


def _money(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise Blocked(name + '은(는) 숫자여야 합니다')
    if not math.isfinite(value) or value == 0:
        raise Blocked(name + '은(는) 0이 아닌 유한한 값이어야 합니다')
    return round(float(value), 2)


def _list(value, name, maximum=20):
    if value is None:
        return []
    if not isinstance(value, (list, tuple)) or len(value) > maximum:
        raise Blocked(name + '은(는) %d개 이하의 목록이어야 합니다' % maximum)
    return [_text(row, name, 2, 300) for row in value]


# ----------------------------------------------------------------------
# C-01: measured cost per project from real model events.
# ----------------------------------------------------------------------
def project_cost(store, project):
    project = _text(project, '프로젝트 ID', 1, 120)
    ensure_schema(store)
    patterns = (project, 'deliver:' + project, project + ':%',
                'deliver:' + project + ':%')
    marks = ','.join('?' for _ in patterns)
    rows = store.db.execute(
        "SELECT kind, data FROM events WHERE task IN (" + marks + ") "
        "AND kind IN ('local_start','local_result','local_cache_hit')",
        patterns).fetchall()
    calls, hits, models = 0, 0, {}
    prompt_tokens = output_tokens = 0
    elapsed_ms = 0.0
    for kind, data in rows:
        try:
            payload = json.loads(data)
        except ValueError:
            continue
        if kind == 'local_start':
            calls += 1
            model = payload.get('model')
            if isinstance(model, str):
                models[model] = models.get(model, 0) + 1
        elif kind == 'local_cache_hit':
            hits += 1
        else:
            for key, target in (('prompt_tokens', 'prompt'),
                                ('output_tokens', 'output')):
                value = payload.get(key)
                if type(value) is int:
                    if target == 'prompt':
                        prompt_tokens += value
                    else:
                        output_tokens += value
            value = payload.get('elapsed_ms')
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                elapsed_ms += value
    paid = None  # local GGUF only; no paid provider was called
    return {'project': project, 'measured': bool(rows), 'calls': calls,
            'cache_hits': hits, 'models': models,
            'prompt_tokens': prompt_tokens, 'output_tokens': output_tokens,
            'elapsed_ms': round(elapsed_ms, 2),
            'paid_cost': paid, 'resource_usage': None,
            'scope': '로컬 GGUF 호출 기록에서 계산했으며, 측정할 수 없는 값은 null입니다.'}


# ----------------------------------------------------------------------
# C-02: team productivity from durable backlog work.
# ----------------------------------------------------------------------
def team_productivity(store, team):
    team = _text(team, '팀 ID', 1, 20)
    if not re.fullmatch(r'[A-Za-z0-9_-]+', team):
        raise Blocked('팀 ID 형식이 올바르지 않습니다')
    ensure_schema(store)
    from .backlog import Backlog  # creates the durable queue schema on demand
    Backlog(store)
    rows = [json.loads(row[0]) for row in store.db.execute(
        'SELECT data FROM backlog')]
    # A rejected task loses its owner, so the durable claim events are what
    # prove the team actually worked on it.
    team_tasks = {row['id'] for row in rows
                  if isinstance(row.get('owner'), str)
                  and row['owner'].startswith(team + '-')}
    for task, data in store.db.execute(
            "SELECT task, data FROM events WHERE kind='backlog_claimed'"):
        try:
            owner = json.loads(data).get('agent')
        except (ValueError, AttributeError):
            continue
        if isinstance(task, str) and task.startswith('backlog:') \
                and isinstance(owner, str) and owner.startswith(team + '-'):
            team_tasks.add(task[len('backlog:'):])
    mine = [row for row in rows if row['id'] in team_tasks]
    done = [row for row in mine if row.get('status') in ('VERIFIED', 'DONE')]
    blocked = [row for row in mine if row.get('status') == 'BLOCKED']
    active = [row for row in mine if row.get('status') in
              ('IN_PROGRESS', 'TESTING', 'REVIEW')]
    attempts = sum(int(row.get('attempts') or 0) for row in mine)
    events = {}
    for task, kind, at in store.db.execute(
            "SELECT task, kind, at FROM events WHERE kind IN "
            "('backlog_claimed','backlog_verified','backlog_completed')"):
        events.setdefault(task, {})[kind] = at
    cycles = []
    for row in done:
        task = events.get('backlog:' + row['id']) or {}
        start = task.get('backlog_claimed')
        end = task.get('backlog_verified') or task.get('backlog_completed')
        if isinstance(start, (int, float)) and isinstance(end, (int, float)) \
                and end >= start:
            cycles.append(end - start)
    average = round(sum(cycles) / len(cycles), 2) if cycles else None
    # Workforce runs record their work as team_activity, not as a backlog row,
    # so a team that really did the work reported zero here. Each member's
    # work in a run is one unit; the latest status of that unit wins.
    org = {}
    for task, data in store.db.execute(
            "SELECT task, data FROM events WHERE kind='team_activity' ORDER BY seq"):
        try:
            row = json.loads(data)
        except (ValueError, AttributeError):
            continue
        member = row.get('role')
        if not isinstance(member, str) or not member.startswith(team + '-'):
            continue
        unit = '%s:%s:%s' % (task, member,
                            row.get('step') or row.get('assignment') or '')
        status = row.get('status')
        if status in ('completed', 'succeeded'):
            org[unit] = 'DONE'
        elif status in ('blocked', 'failed', 'cancelled'):
            org[unit] = 'BLOCKED'
        elif status in ('assigned', 'queued', 'running', 'working'):
            org[unit] = 'IN_PROGRESS'
    # A reassignment is real rework: the failed step was given to another member.
    reassigned = 0
    for (data,) in store.db.execute(
            "SELECT data FROM events WHERE kind='workforce_reassigned'"):
        try:
            row = json.loads(data)
        except (ValueError, AttributeError):
            continue
        target = row.get('to')
        if isinstance(target, str) and target.startswith(team + '-'):
            reassigned += 1
    org_done = sum(1 for state in org.values() if state == 'DONE')
    org_blocked = sum(1 for state in org.values() if state == 'BLOCKED')
    org_active = sum(1 for state in org.values() if state == 'IN_PROGRESS')
    total = len(mine) + len(org)
    done_count = len(done) + org_done
    blocked_count = len(blocked) + org_blocked
    active_count = len(active) + org_active
    return {'team': team, 'total': total, 'done': done_count,
            'blocked': blocked_count, 'active': active_count,
            'rework_attempts': attempts + reassigned,
            'completion_rate': round(done_count / total * 100.0, 1) if total else None,
            'blocked_rate': round(blocked_count / total * 100.0, 1) if total else None,
            'average_cycle_seconds': average,
            'measured': bool(total),
            'scope': ('실제 backlog 행과 조직 업무(team_activity) 기록에서 계산합니다.'
                      if org else '실제 backlog 행과 이벤트에서 계산합니다.')}


# ----------------------------------------------------------------------
# C-06: client work intake; never contacts anyone.
# ----------------------------------------------------------------------
def add_client(store, *, title, scope, priority=5, requirements=(), artifact=None,
               now=None):
    ensure_schema(store)
    title = _text(title, '요청 제목', 3, 200)
    scope = _text(scope, '업무 범위', 10, 2000)
    if type(priority) is not int or not 1 <= priority <= 9:
        raise Blocked('우선순위는 1(높음)~9(낮음) 정수여야 합니다')
    required = _list(requirements, '요구사항')
    ref = None
    if artifact is not None:
        ref = _artifact(store, artifact)
    ident = uuid.uuid4().hex
    moment = _now(now)
    store.db.execute(
        'INSERT INTO ops_clients VALUES(?,?,?,?,?,?,?,?,?)',
        (ident, title, scope, priority, 'OPEN', canonical(required), ref,
         moment, moment))
    store.event('', 'ops_client_added', {'client': ident, 'title': title,
                                        'priority': priority})
    return client(store, ident)


def _artifact(store, relative):
    if not isinstance(relative, str) or not relative:
        raise Blocked('결과물 경로가 올바르지 않습니다')
    parsed = Path(relative)
    if parsed.is_absolute() or '..' in parsed.parts:
        raise Blocked('작업 폴더 밖 결과물은 연결할 수 없습니다')
    root = Path(store.root).resolve()
    target = (root / parsed).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise Blocked('연결할 결과물 파일이 없습니다: ' + relative)
    return parsed.as_posix()


def client(store, ident):
    row = store.db.execute('SELECT * FROM ops_clients WHERE id=?', (ident,)).fetchone()
    if not row:
        raise Blocked('알 수 없는 업무 요청입니다')
    keys = ('id', 'title', 'scope', 'priority', 'status', 'requirements',
            'artifact', 'created_at', 'updated_at')
    result = dict(zip(keys, row))
    result['requirements'] = json.loads(result['requirements'])
    return result


def update_client(store, ident, *, status=None, artifact=None, now=None):
    ensure_schema(store)
    current = client(store, ident)
    if status is not None:
        if status not in CLIENT_STATUSES:
            raise Blocked('업무 요청 상태가 올바르지 않습니다')
        current['status'] = status
    if artifact is not None:
        current['artifact'] = _artifact(store, artifact)
    if status is None and artifact is None:
        raise Blocked('변경할 상태나 결과물이 필요합니다')
    current['updated_at'] = _now(now)
    store.db.execute(
        'UPDATE ops_clients SET status=?, artifact=?, updated_at=? WHERE id=?',
        (current['status'], current['artifact'], current['updated_at'], ident))
    store.event('', 'ops_client_updated', {'client': ident,
                                          'status': current['status']})
    return client(store, ident)


def list_clients(store):
    ensure_schema(store)
    return [client(store, row[0]) for row in store.db.execute(
        'SELECT id FROM ops_clients ORDER BY priority, created_at')]


# ----------------------------------------------------------------------
# C-07: append-only revenue/expense ledger with corrections.
# ----------------------------------------------------------------------
def add_ledger(store, *, project, kind, category, amount, currency='KRW',
               occurred_at=None, source='manual', note='', corrects=None,
               now=None):
    ensure_schema(store)
    project = _text(project, '프로젝트 ID', 1, 120)
    if kind not in LEDGER_KINDS:
        raise Blocked('수입/지출 구분이 올바르지 않습니다')
    category = _text(category, '분류', 1, 80)
    value = _money(amount, '금액')
    if value < 0 and corrects is None:
        raise Blocked('정정 항목에만 음수 금액을 쓸 수 있습니다')
    if not CURRENCY.match(currency):
        raise Blocked('통화는 3자리 대문자 코드여야 합니다')
    occurred = _now(occurred_at)
    source = _text(source, '출처', 1, 80)
    if note:
        note = _text(note, '메모', 1, 500)
    if corrects is not None:
        row = store.db.execute('SELECT 1 FROM ops_ledger WHERE id=?',
                               (corrects,)).fetchone()
        if not row:
            raise Blocked('정정 대상 항목이 없습니다')
    ident = uuid.uuid4().hex
    store.db.execute('INSERT INTO ops_ledger VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                     (ident, project, kind, category, value, currency,
                      occurred, source, note, corrects, _now(now)))
    store.event('', 'ops_ledger_added', {'entry': ident, 'project': project,
                                       'kind': kind, 'amount': value})
    return {'id': ident, 'project': project, 'kind': kind,
            'category': category, 'amount': value, 'currency': currency,
            'occurred_at': occurred, 'source': source, 'note': note,
            'corrects': corrects}


def ledger_report(store, *, project=None, since=None, until=None):
    ensure_schema(store)
    query = 'SELECT project, kind, amount, currency FROM ops_ledger WHERE 1=1'
    params = []
    if project is not None:
        query += ' AND project=?'
        params.append(_text(project, '프로젝트 ID', 1, 120))
    if since is not None:
        query += ' AND occurred_at>=?'
        params.append(_now(since))
    if until is not None:
        query += ' AND occurred_at<=?'
        params.append(_now(until))
    rows = store.db.execute(query, params).fetchall()
    totals = {}
    for name, kind, amount, currency in rows:
        bucket = totals.setdefault(name, {'currency': currency,
                                          'income': 0.0, 'expense': 0.0})
        if kind == 'income':
            bucket['income'] += amount
        else:
            bucket['expense'] += amount
    for bucket in totals.values():
        bucket['income'] = round(bucket['income'], 2)
        bucket['expense'] = round(bucket['expense'], 2)
        bucket['net'] = round(bucket['income'] - bucket['expense'], 2)
    return {'projects': totals, 'entries': len(rows),
            'scope': '기록된 항목의 합계이며 실제 자금 이동이나 은행 연결이 아닙니다.'}


# ----------------------------------------------------------------------
# C-08: investment research notes; never invents a price.
# ----------------------------------------------------------------------
def add_research(store, *, symbol, title, source_url, hypothesis, risks=(),
                 now=None):
    ensure_schema(store)
    symbol = _text(symbol, '종목', 1, 12).upper()
    if not SYMBOL.match(symbol):
        raise Blocked('종목 형식이 올바르지 않습니다')
    title = _text(title, '연구 제목', 2, 200)
    url = _text(source_url, '출처 URL', 8, 500)
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise Blocked('올바르지 않은 출처 URL입니다') from exc
    if parts.scheme not in ('https', 'http') or not parts.netloc \
            or parts.username or parts.password:
        raise Blocked('출처 URL은 자격증명 없는 http(s) 주소여야 합니다')
    host = (parts.hostname or '').lower()
    if host in FORBIDDEN_HOST or PRIVATE_HOSTS.match(host) or ':' in host:
        raise Blocked('내부/로컬 주소는 출처로 쓸 수 없습니다')
    hypothesis = _text(hypothesis, '분석 가설', 20, 2000)
    risk_rows = _list(risks, '위험 요인', 10)
    ident = uuid.uuid4().hex
    store.db.execute('INSERT INTO ops_research VALUES(?,?,?,?,?,?,?)',
                     (ident, symbol, title, url, hypothesis,
                      canonical(risk_rows), _now(now)))
    store.event('', 'ops_research_added', {'research': ident, 'symbol': symbol,
                                         'host': parts.netloc})
    return {'id': ident, 'symbol': symbol, 'title': title, 'source_url': url,
            'hypothesis': hypothesis, 'risks': risk_rows,
            'mode': 'research-only', 'prices': None,
            'scope': '공개 출처 기반 연구 기록이며 시세를 지어내지 않습니다.'}


def list_research(store, *, symbol=None):
    ensure_schema(store)
    query = 'SELECT id FROM ops_research'
    params = []
    if symbol is not None:
        query += ' WHERE symbol=?'
        params.append(_text(symbol, '종목', 1, 12).upper())
    rows = []
    for (ident,) in store.db.execute(query + ' ORDER BY created_at DESC', params):
        row = store.db.execute('SELECT * FROM ops_research WHERE id=?',
                               (ident,)).fetchone()
        rows.append({'id': row[0], 'symbol': row[1], 'title': row[2],
                     'source_url': row[3], 'hypothesis': row[4],
                     'risks': json.loads(row[5]), 'created_at': row[6],
                     'mode': 'research-only', 'prices': None})
    return rows


# ----------------------------------------------------------------------
# C-09: paper trading only; no exchange, no real money, no leverage.
# ----------------------------------------------------------------------
def paper_account(store, *, initial_cash=1_000_000, now=None):
    ensure_schema(store)
    if isinstance(initial_cash, bool) or not isinstance(initial_cash, (int, float)) \
            or not math.isfinite(initial_cash) or initial_cash <= 0:
        raise Blocked('모의 초기 자금은 0보다 큰 숫자여야 합니다')
    row = store.db.execute('SELECT initial_cash, cash FROM ops_paper_account '
                           'WHERE id=1').fetchone()
    if row is None:
        store.db.execute('INSERT INTO ops_paper_account VALUES(1,?,?,?)',
                         (round(float(initial_cash), 2),
                          round(float(initial_cash), 2), _now(now)))
        store.event('', 'ops_paper_account', {'cash': float(initial_cash)})
    return paper_report(store)


def _positions(store):
    rows = store.db.execute(
        'SELECT symbol, side, quantity, executed_price FROM ops_paper_orders '
        'ORDER BY created_at').fetchall()
    held = {}
    for symbol, side, quantity, price in rows:
        row = held.setdefault(symbol, {'quantity': 0.0, 'cost': 0.0})
        if side == 'buy':
            row['quantity'] += quantity
            row['cost'] += quantity * price
        else:
            row['quantity'] -= quantity
            row['cost'] -= quantity * price
    return {symbol: row for symbol, row in held.items() if row['quantity'] > 1e-9}


def paper_order(store, *, symbol, side, quantity, price, fee_pct=0.10,
                slippage_pct=0.05, now=None):
    ensure_schema(store)
    if side not in PAPER_SIDES:
        raise Blocked('모의 주문 방향은 buy/sell이어야 합니다')
    symbol = _text(symbol, '종목', 1, 12).upper()
    if not SYMBOL.match(symbol):
        raise Blocked('종목 형식이 올바르지 않습니다')
    qty = _money(quantity, '수량')
    if qty < 0:
        raise Blocked('수량은 0보다 커야 합니다')
    quote = _money(price, '가격')
    if quote < 0:
        raise Blocked('가격은 0보다 커야 합니다')
    for value, name, upper in ((fee_pct, '수수료율', 5.0),
                               (slippage_pct, '슬리피지율', 5.0)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not 0 <= value <= upper:
            raise Blocked(name + '이 올바르지 않습니다')
    row = store.db.execute('SELECT initial_cash, cash FROM ops_paper_account '
                           'WHERE id=1').fetchone()
    if row is None:
        raise Blocked('먼저 모의 계좌를 만들어야 합니다')
    initial_cash, cash = row
    executed = round(quote * (1 + slippage_pct / 100.0) if side == 'buy'
                     else quote * (1 - slippage_pct / 100.0), 4)
    amount = round(executed * qty, 2)
    fee = round(amount * fee_pct / 100.0, 2)
    if side == 'buy':
        if cash < amount + fee:
            raise Blocked('모의 계좌 잔고가 부족합니다')
        cash = round(cash - amount - fee, 2)
    else:
        held = _positions(store).get(symbol)
        if held is None or held['quantity'] < qty:
            raise Blocked('보유하지 않은 수량은 모의 매도할 수 없습니다')
        cash = round(cash + amount - fee, 2)
    ident = uuid.uuid4().hex
    moment = _now(now)
    store.db.execute('INSERT INTO ops_paper_orders VALUES(?,?,?,?,?,?,?,?,?,?)',
                     (ident, symbol, side, qty, quote, fee, slippage_pct,
                      executed, amount, moment))
    store.db.execute('UPDATE ops_paper_account SET cash=?, updated_at=? WHERE id=1',
                     (cash, moment))
    store.event('', 'ops_paper_order', {'order': ident, 'symbol': symbol,
                                       'side': side, 'amount': amount})
    return {'id': ident, 'symbol': symbol, 'side': side, 'quantity': qty,
            'quote_price': quote, 'executed_price': executed, 'amount': amount,
            'fee': fee, 'slippage_pct': slippage_pct, 'cash': cash,
            'mode': 'paper', 'real_order': False, 'created_at': moment}


def paper_report(store):
    ensure_schema(store)
    row = store.db.execute('SELECT initial_cash, cash FROM ops_paper_account '
                           'WHERE id=1').fetchone()
    if row is None:
        return {'account': None, 'positions': {}, 'cash': None,
                'market_value': None, 'pnl': None, 'mode': 'paper',
                'real_order': False}
    initial_cash, cash = row
    positions = _positions(store)
    market_value = 0.0
    rows = {}
    for symbol, held in positions.items():
        # Two orders can share a created_at timestamp; without a tiebreaker
        # SQLite may return the older row and the report values the position
        # at a stale price.
        last = store.db.execute(
            'SELECT executed_price FROM ops_paper_orders WHERE symbol=? '
            'ORDER BY created_at DESC, rowid DESC LIMIT 1', (symbol,)).fetchone()
        price = last[0] if last else (held['cost'] / held['quantity']
                                      if held['quantity'] else 0.0)
        value = round(price * held['quantity'], 2)
        rows[symbol] = {'quantity': round(held['quantity'], 6),
                        'average_cost': round(held['cost'] / held['quantity'], 4)
                        if held['quantity'] else None,
                        'last_price': price, 'market_value': value}
        market_value += value
    market_value = round(market_value, 2)
    return {'account': 1, 'initial_cash': initial_cash, 'cash': cash,
            'positions': rows, 'market_value': market_value,
            'pnl': round(cash + market_value - initial_cash, 2),
            'mode': 'paper', 'real_order': False,
            'scope': '모의 체결만 기록하며 실제 주문·자금·레버리지를 사용하지 않습니다.'}


# ----------------------------------------------------------------------
# C-10 / C-11: blog and YouTube content schedules; no publishing.
# ----------------------------------------------------------------------
def add_schedule(store, *, channel, title, topic, due_at, shorts=False,
                 detail='', now=None):
    ensure_schema(store)
    if channel not in CONTENT_CHANNELS:
        raise Blocked('콘텐츠 채널은 blog 또는 youtube여야 합니다')
    title = _text(title, '콘텐츠 제목', 2, 200)
    topic = _text(topic, '콘텐츠 주제', 3, 500)
    due = _now(due_at)
    if type(shorts) is not bool:
        raise Blocked('쇼츠 여부는 bool이어야 합니다')
    if shorts and channel != 'youtube':
        raise Blocked('쇼츠는 유튜브 일정에만 설정할 수 있습니다')
    if detail:
        detail = _text(detail, '상세', 1, 1000)
    ident = uuid.uuid4().hex
    moment = _now(now)
    store.db.execute('INSERT INTO ops_schedule VALUES(?,?,?,?,?,?,?,?,?,?)',
                     (ident, channel, title, topic, due, 'PLANNED',
                      int(shorts), detail, moment, moment))
    store.event('', 'ops_schedule_added', {'schedule': ident, 'channel': channel})
    return schedule(store, ident)


def schedule(store, ident):
    row = store.db.execute('SELECT * FROM ops_schedule WHERE id=?',
                           (ident,)).fetchone()
    if not row:
        raise Blocked('알 수 없는 콘텐츠 일정입니다')
    keys = ('id', 'channel', 'title', 'topic', 'due_at', 'status', 'shorts',
            'detail', 'created_at', 'updated_at')
    result = dict(zip(keys, row))
    result['shorts'] = bool(result['shorts'])
    return result


def update_schedule(store, ident, *, status, now=None):
    current = schedule(store, ident)
    if status not in CONTENT_STATUSES:
        raise Blocked('콘텐츠 상태는 PLANNED/DRAFT/REVIEW/READY 중 하나여야 합니다 '
                      '(실제 게시는 하지 않습니다)')
    current['status'] = status
    current['updated_at'] = _now(now)
    store.db.execute('UPDATE ops_schedule SET status=?, updated_at=? WHERE id=?',
                     (status, current['updated_at'], ident))
    store.event('', 'ops_schedule_updated', {'schedule': ident, 'status': status})
    return schedule(store, ident)


def list_schedule(store, *, channel=None, due_before=None):
    ensure_schema(store)
    query = 'SELECT id FROM ops_schedule WHERE 1=1'
    params = []
    if channel is not None:
        if channel not in CONTENT_CHANNELS:
            raise Blocked('콘텐츠 채널이 올바르지 않습니다')
        query += ' AND channel=?'
        params.append(channel)
    if due_before is not None:
        query += ' AND due_at<=?'
        params.append(_now(due_before))
    return [schedule(store, row[0]) for row in
            store.db.execute(query + ' ORDER BY due_at', params)]
