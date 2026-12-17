"""NEXUS 픽셀 사무실 업무 보드.

사람이 직접 쓰는 로컬 업무 관리 웹 앱이다. 픽셀 HUD는 `task_board_assets/`의
정적 파일로 제공하고, 업무는 이 모듈이 소유한 SQLite 테이블에 저장한다.
외부 네트워크 호출·CDN·프레임워크·원격 바인딩은 없다. 127.0.0.1에서만 열린다.

실행: python -m nexus.task_board --port 8770
"""
import argparse
import hashlib
import http.client
import json
import os
import re
import socket
import sqlite3
import threading
import time
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .installation import ROOT, defaults
from .state import Blocked

ASSETS = Path(__file__).with_name('task_board_assets')
TITLE_LIMIT, DETAIL_LIMIT, BODY_LIMIT = 120, 2000, 16384
BOARD_NAME, BOARD_VERSION = 'nexus-task-board', 2
# A claim is a lease, not a permanent lock. The bridge renews it while the run
# is alive; a killed bridge stops renewing, and the row returns to the queue
# after this many seconds instead of staying claimed forever.
LEASE_SECONDS = 900
LEASE_EXPIRED = '임대 만료: 실행 소유자가 임대를 갱신하지 않았습니다'
LEASE_LOST = '임대 상실: 만료된 실행자의 결과는 반영하지 않았습니다'
# Repeated expiries without a single report mean something is structurally
# wrong (a task that always kills its executor); it must not requeue forever.
MAX_LEASE_EXPIRIES = 3
CANCELLED = '사용자 취소: 실행 소유자가 취소 요청을 확인했습니다'
# A killed executor keeps its row until the lease expires, which can be an
# hour. The owner string names host and process, so a restart on the same host
# can prove the old owner is gone and take the row back at once.
OWNER_GONE = '소유자 프로세스 종료: 실행 소유자가 사라져 업무를 대기열로 돌렸습니다'


def _process_start(pid):
    """Creation time of a local process, or None when it cannot be read."""
    try:
        import psutil
        return int(psutil.Process(pid).create_time())
    except Exception:
        return None


def owner_token(name='board-engine'):
    """Owner string with host, pid and process start time.

    A PID is not an identity: the OS reuses ids, so a recycled id made a dead
    owner look alive and the row waited for the lease (SPRINT 44 review). The
    creation time is recorded with the id; only the same id with the same
    creation time is the same process.
    """
    started = _process_start(os.getpid())
    token = '%s@%s#%d' % (name, socket.gethostname(), os.getpid())
    if started is not None:
        token += '@%d' % started
    return token


def _process_alive(pid, started=None):
    """True/False when proven, None when the process cannot be inspected.

    A live id with a different creation time is a different process, so the
    old owner is gone. A permission error is unknown, never dead: an unproven
    owner keeps its lease (SPRINT 45 P0-03).
    """
    if pid <= 0:
        return False
    try:
        import psutil
    except Exception:
        psutil = None
    if psutil is not None:
        try:
            process = psutil.Process(pid)
        except psutil.NoSuchProcess:
            return False
        except Exception:
            return None
        try:
            if started is not None and int(process.create_time()) != started:
                return False
            return bool(process.is_running())
        except Exception:
            return None
    if started is not None:
        # Without psutil the start time cannot be compared, so identity is
        # unproven. The lease stays in charge instead of a guess.
        return None
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False
    except Exception:
        return None
# Older builds lack /api/office; the browser names that server instead of
# showing an empty office.

TEAMS = {
    'head': '대표/총괄',
    'blog': '블로그팀',
    'youtube': '유튜브팀',
    'dev': '개발팀',
    'qa': 'QA팀',
    'invest': '투자팀',
}
STATUSES = ('대기', '계획중', '작업중', '검토중', '수정중', '완료', '차단')
PRIORITIES = ('높음', '보통', '낮음')
FIELDS = ('title', 'detail', 'team', 'status', 'priority', 'depends_on',
          'estimate_minutes', 'inputs', 'project')
# A task that has waited this long without changing state is reported for a
# human decision; it is not failed or retried automatically.
LONG_WAIT_MINUTES = 120
MAX_DEPENDENCIES = 20
STATE_ORDER = ('차단', '수정중', '검토중', '작업중', '계획중', '대기', '완료')
STATIC_TYPES = {
    '.html': 'text/html; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.mjs': 'text/javascript; charset=utf-8',
    '.js': 'text/javascript; charset=utf-8',
    '.svg': 'image/svg+xml',
    '.png': 'image/png',
}
TASK_ROUTE = re.compile(r'/api/tasks/([1-9][0-9]{0,18})\Z')
CANCEL_ROUTE = re.compile(r'/api/tasks/([1-9][0-9]{0,18})/cancel\Z')
REWORK_ROUTE = re.compile(r'/api/tasks/([1-9][0-9]{0,18})/rework\Z')
RETRY_ROUTE = re.compile(r'/api/tasks/([1-9][0-9]{0,18})/retry\Z')
PLAN_ROUTE = re.compile(r'/api/tasks/([1-9][0-9]{0,18})/approve-plan\Z')
FILES_ROUTE = re.compile(r'/api/tasks/([1-9][0-9]{0,18})/files(?:/(.+))?\Z')
HASH = re.compile(r'[0-9a-f]{64}\Z')
# A reviewed result may be sent back for rework a bounded number of times. One
# extra round is cheap for a real team; an unbounded loop is not, and a
# repeatedly rejected task must end up blocked for a human instead.
MAX_REWORK = 2


class PortInUse(RuntimeError):
    """The port already has a listener; a second board would split requests."""

    def __init__(self, port, info):
        super().__init__(f'{port} 포트에 이미 다른 서버가 실행 중입니다')
        self.port = port
        self.info = info

    @property
    def same_board(self):
        version = self.info.get('version')
        return (self.info.get('board') == BOARD_NAME
                and type(version) is int and version >= BOARD_VERSION)


def probe_port(port, host='127.0.0.1', timeout=0.8):
    """Describe what already listens on the port without disturbing it.

    Returns None when the port is free. On Windows SO_REUSEADDR is on by
    default in the stdlib server, so several builds can bind one port and
    the browser is routed to an older one; this probe names that server.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect((host, port))
    except OSError:
        return None
    finally:
        sock.close()
    info = {'board': None, 'version': None, 'pid': None}

    def get(path):
        connection = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            connection.request('GET', path)
            response = connection.getresponse()
            raw = response.read(4096)
            try:
                data = json.loads(raw.decode('utf-8'))
            except ValueError:
                data = None
            return response.status, response.getheader('X-Nexus-Board'), data
        finally:
            connection.close()

    try:
        status, header, data = get('/api/health')
        if header and header.isdigit():
            info['version'] = int(header)
        if status == 200 and isinstance(data, dict) and data.get('board') == BOARD_NAME:
            info['board'] = BOARD_NAME
            info['version'] = data.get('version')
            info['pid'] = data.get('pid')
        elif status == 404:
            # A build from before /api/health still answers the task board;
            # naming it as a board beats calling it an unrelated program.
            status, header, data = get('/api/tasks')
            if (status == 200 and isinstance(data, dict)
                    and 'tasks' in data and 'teams' in data):
                info['board'] = BOARD_NAME
    except (OSError, ValueError, http.client.HTTPException):
        pass
    return info


def port_owner_text(info):
    if info.get('board') == BOARD_NAME:
        version = info.get('version')
        if type(version) is int and version >= BOARD_VERSION:
            return f'NEXUS 보드 v{version} (PID {info.get("pid") or "미확인"})'
        return '구버전 NEXUS 보드 (/api/health 없음 · 종료 후 다시 시작 필요)'
    return 'NEXUS 보드가 아닌 다른 프로그램'


def status_lines(port, db_path, state_dir):
    """Read-only check of the server port, the board DB and the state DB."""
    info = probe_port(port)
    version = info.get('version') if info else None
    if info is None:
        server = '중지됨 (포트 사용 안 함)'
    elif info.get('board') == BOARD_NAME and type(version) is int:
        server = f'실행 중 · v{version} · PID {info.get("pid") or "미확인"}'
    elif info.get('board') == BOARD_NAME:
        server = '구버전 NEXUS 보드 실행 중 (종료 후 다시 시작 필요)'
    else:
        server = '다른 프로그램이 포트 사용 중'
    db_path, state_dir = Path(db_path), Path(state_dir)
    return [f'{port} 포트: {server}',
            f'업무 보드 저장소: {db_path} ({"있음" if db_path.is_file() else "없음"})',
            f'NEXUS 상태 기록: {state_dir} ({"있음" if (state_dir / "state.db").is_file() else "없음"})']


class Invalid(ValueError):
    """Rejected input with per-field messages. Always a 400, never a retry."""

    def __init__(self, fields):
        super().__init__(' · '.join(fields.values()))
        self.fields = fields


class Conflict(RuntimeError):
    """The request is valid but the current state forbids it (409)."""


def clean(payload, *, partial=False):
    """Validate one task payload; the server is the authority, not the browser."""
    if not isinstance(payload, dict):
        raise Invalid({'body': 'JSON 개체가 필요합니다'})
    unknown = sorted(set(payload) - set(FIELDS))
    if unknown:
        raise Invalid({'body': '허용되지 않은 항목: ' + ', '.join(unknown)})
    if partial and not payload:
        raise Invalid({'body': '변경할 항목이 없습니다'})
    fields = {}
    if not partial or 'title' in payload:
        title = payload.get('title')
        if not isinstance(title, str):
            raise Invalid({'title': '업무 제목은 문자열이어야 합니다'})
        title = title.strip()
        if not title:
            raise Invalid({'title': '업무 제목을 입력하세요'})
        if len(title) > TITLE_LIMIT:
            raise Invalid({'title': f'업무 제목은 {TITLE_LIMIT}자까지 쓸 수 있습니다'})
        fields['title'] = title
    if not partial or 'detail' in payload:
        detail = payload.get('detail', '')
        if not isinstance(detail, str):
            raise Invalid({'detail': '업무 설명은 문자열이어야 합니다'})
        detail = detail.strip()
        if len(detail) > DETAIL_LIMIT:
            raise Invalid({'detail': f'업무 설명은 {DETAIL_LIMIT}자까지 쓸 수 있습니다'})
        fields['detail'] = detail
    for key, allowed, label in (('team', TEAMS, '담당 팀'),
                                ('status', STATUSES, '상태'),
                                ('priority', PRIORITIES, '우선순위')):
        if partial and key not in payload:
            continue
        value = payload.get(key)
        if not isinstance(value, str) or value not in allowed:
            raise Invalid({key: f'{label} 값이 올바르지 않습니다'})
        fields[key] = value
    # Dependencies are board ids, validated against existing rows by the board.
    # An explicit empty list clears them; an omitted key leaves them unchanged.
    if not partial or 'depends_on' in payload:
        value = payload.get('depends_on', [])
        if not isinstance(value, list) or len(value) > MAX_DEPENDENCIES:
            raise Invalid({'depends_on': f'선행 업무는 0~{MAX_DEPENDENCIES}개 목록이어야 합니다'})
        ids = []
        for item in value:
            if type(item) is not int or item < 1:
                raise Invalid({'depends_on': '선행 업무 ID는 양의 정수여야 합니다'})
            if item not in ids:
                ids.append(item)
        fields['depends_on'] = ids
    if not partial or 'estimate_minutes' in payload:
        value = payload.get('estimate_minutes')
        if value is not None and (type(value) is not int or not 1 <= value <= 100000):
            raise Invalid({'estimate_minutes': '예상 소요시간은 1~100000분 정수여야 합니다'})
        fields['estimate_minutes'] = value
    # Inputs must stay inside the workspace: no absolute path, drive letter,
    # backslash or parent segment may name a host file.
    if not partial or 'inputs' in payload:
        value = payload.get('inputs', [])
        if not isinstance(value, list) or len(value) > 20:
            raise Invalid({'inputs': '입력 자료는 0~20개 목록이어야 합니다'})
        inputs = []
        for item in value:
            if (not isinstance(item, str) or not 1 <= len(item) <= 200
                    or '\\' in item or ':' in item or item.startswith('/')
                    or '..' in item.split('/')):
                raise Invalid({'inputs': '입력 자료는 작업 폴더 기준 상대 경로여야 합니다'})
            if item not in inputs:
                inputs.append(item)
        fields['inputs'] = inputs
    if not partial or 'project' in payload:
        value = payload.get('project')
        if value is not None and (not isinstance(value, str) or not 1 <= len(value.strip()) <= 80):
            raise Invalid({'project': '프로젝트 이름은 1~80자 문자열이어야 합니다'})
        fields['project'] = value.strip() if isinstance(value, str) else None
    return fields


def board_state(rows):
    """The room badge shows the most urgent state that is actually present."""
    present = {row['status'] for row in rows}
    for status in STATE_ORDER:
        if status in present:
            return status
    return '대기'


class Board:
    """SQLite-backed task store. One board per state path."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self._source = None
        self.db = sqlite3.connect(str(self.path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.lock, self.db:
            self.db.execute('''
                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '',
                    team TEXT NOT NULL,
                    status TEXT NOT NULL,
                    priority TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    depends_on TEXT NOT NULL DEFAULT '[]',
                    estimate_minutes INTEGER,
                    inputs TEXT NOT NULL DEFAULT '[]',
                    project TEXT
                )''')
            # Existing board databases predate dependency/timing columns.
            task_columns = {row[1] for row in self.db.execute('PRAGMA table_info(tasks)')}
            for name, kind in (('depends_on', "TEXT NOT NULL DEFAULT '[]'"),
                               ('estimate_minutes', 'INTEGER'),
                               ('inputs', "TEXT NOT NULL DEFAULT '[]'"),
                               ('project', 'TEXT')):
                if name not in task_columns:
                    self.db.execute(f'ALTER TABLE tasks ADD COLUMN {name} {kind}')
            # The board keeps its own rows; these two hold the durable link
            # to one engine task and the one queued delivery per board task.
            self.db.execute('''
                CREATE TABLE IF NOT EXISTS execution (
                    task INTEGER PRIMARY KEY,
                    nexus_id TEXT,
                    state TEXT NOT NULL,
                    board_status TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    engine_status TEXT,
                    error TEXT,
                    files TEXT NOT NULL DEFAULT '[]',
                    hashes TEXT NOT NULL DEFAULT '{}',
                    step INTEGER,
                    steps INTEGER,
                    rework INTEGER NOT NULL DEFAULT 0,
                    result_hash TEXT,
                    qa TEXT,
                    models TEXT,
                    team TEXT,
                    staff TEXT,
                    requested_at REAL NOT NULL,
                    started_at REAL,
                    updated_at REAL NOT NULL
                )''')
            # A duplicate click or an HTTP retry reuses the first board row.
            self.db.execute('''
                CREATE TABLE IF NOT EXISTS requests (
                    key TEXT PRIMARY KEY,
                    task INTEGER NOT NULL,
                    at REAL NOT NULL
                )''')
            self.db.execute('''
                CREATE TABLE IF NOT EXISTS execution_outbox (
                    task INTEGER PRIMARY KEY,
                    status TEXT NOT NULL,
                    operation TEXT NOT NULL DEFAULT 'run',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    waits INTEGER NOT NULL DEFAULT 0,
                    next_try REAL NOT NULL,
                    error TEXT,
                    owner TEXT,
                    lease_id TEXT,
                    lease_until REAL NOT NULL DEFAULT 0,
                    leases_expired INTEGER NOT NULL DEFAULT 0,
                    cancel_requested REAL,
                    created REAL NOT NULL,
                    updated REAL NOT NULL
                )''')
            # A durable record of what the run actually did, so a failure
            # cause survives a restart instead of only living in memory.
            self.db.execute('''
                CREATE TABLE IF NOT EXISTS execution_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task INTEGER NOT NULL,
                    at REAL NOT NULL,
                    kind TEXT NOT NULL,
                    lease_id TEXT,
                    detail TEXT
                )''')
            # Existing board databases predate the progress columns.
            columns = {row[1] for row in self.db.execute('PRAGMA table_info(execution)')}
            for name, kind in (('hashes', "TEXT NOT NULL DEFAULT '{}'"),
                               ('step', 'INTEGER'), ('steps', 'INTEGER'),
                               ('rework', 'INTEGER NOT NULL DEFAULT 0'),
                               ('result_hash', 'TEXT'), ('qa', 'TEXT'),
                               ('models', 'TEXT'), ('team', 'TEXT'),
                               ('staff', 'TEXT'), ('plan', 'TEXT')):
                if name not in columns:
                    self.db.execute(f'ALTER TABLE execution ADD COLUMN {name} {kind}')
            boxes = {row[1] for row in
                     self.db.execute('PRAGMA table_info(execution_outbox)')}
            if 'operation' not in boxes:
                self.db.execute("ALTER TABLE execution_outbox ADD COLUMN "
                                "operation TEXT NOT NULL DEFAULT 'run'")
            if 'rework_reason' not in boxes:
                self.db.execute('ALTER TABLE execution_outbox ADD COLUMN rework_reason TEXT')
            if 'waits' not in boxes:
                self.db.execute('ALTER TABLE execution_outbox ADD COLUMN '
                                'waits INTEGER NOT NULL DEFAULT 0')
            if 'plan_hash' not in boxes:
                self.db.execute('ALTER TABLE execution_outbox ADD COLUMN '
                                'plan_hash TEXT')
            for name, kind in (('owner', 'TEXT'), ('lease_id', 'TEXT'),
                               ('lease_until', 'REAL NOT NULL DEFAULT 0'),
                               ('leases_expired', 'INTEGER NOT NULL DEFAULT 0'),
                               ('cancel_requested', 'REAL')):
                if name not in boxes:
                    self.db.execute(f'ALTER TABLE execution_outbox '
                                    f'ADD COLUMN {name} {kind}')
            # An old key row has no body fingerprint; the first reuse of a
            # key fills it in, so an old board still refuses a different
            # request body sent with a key that already registered a task.
            request_columns = {row[1] for row in
                               self.db.execute('PRAGMA table_info(requests)')}
            if 'fingerprint' not in request_columns:
                self.db.execute("ALTER TABLE requests ADD COLUMN "
                                "fingerprint TEXT NOT NULL DEFAULT ''")

    @property
    def source(self):
        """Stable name of this board file, used to keep engine tasks apart.

        Two board databases can each hold a task with id 1; the engine must
        adopt only the task it created for this exact board file.
        """
        if self._source is None:
            self._source = hashlib.sha256(
                str(self.path.resolve()).casefold().encode('utf-8')).hexdigest()[:16]
        return self._source

    def close(self):
        with self.lock:
            self.db.close()

    @staticmethod
    def _task_data(row):
        """A task row with its list columns decoded for the API and callers."""
        data = dict(row)
        for name in ('depends_on', 'inputs'):
            try:
                value = json.loads(data.get(name) or '[]')
            except (TypeError, ValueError):
                value = []
            data[name] = value if isinstance(value, list) else []
        return data

    def tasks(self):
        with self.lock:
            return [self._task_data(row) for row in self.db.execute(
                'SELECT * FROM tasks ORDER BY updated_at DESC, id DESC')]

    def get(self, ident):
        with self.lock:
            row = self.db.execute('SELECT * FROM tasks WHERE id=?', (int(ident),)).fetchone()
        if row is None:
            raise KeyError('업무를 찾을 수 없습니다')
        return self._task_data(row)

    def _dependency_ids(self, ident):
        row = self.db.execute('SELECT depends_on FROM tasks WHERE id=?',
                              (int(ident),)).fetchone()
        if row is None:
            return []
        try:
            value = json.loads(row['depends_on'] or '[]')
        except (TypeError, ValueError):
            return []
        return [item for item in value if type(item) is int and item >= 1] \
            if isinstance(value, list) else []

    def _reaches(self, start, target, seen=None):
        """Whether following depends_on from start can arrive at target."""
        if start == target:
            return True
        seen = set() if seen is None else seen
        if start in seen:
            return False
        seen.add(start)
        return any(self._reaches(dep, target, seen)
                   for dep in self._dependency_ids(start))

    def _check_dependencies(self, ident, depends_on):
        """Validate existence, self-reference and cycles before any write."""
        for dep in depends_on:
            if ident is not None and dep == int(ident):
                raise Invalid({'depends_on': '업무는 자기 자신에 의존할 수 없습니다'})
            if self.db.execute('SELECT 1 FROM tasks WHERE id=?', (dep,)).fetchone() is None:
                raise Invalid({'depends_on': f'선행 업무 #{dep}가 없습니다'})
            if ident is not None and self._reaches(dep, int(ident)):
                raise Invalid({'depends_on': f'순환 의존성: #{dep}가 이 업무를 기다립니다'})

    def blocked_by(self, ident):
        """The unmet prerequisites of a task, with their real reason.

        'waiting' means the prerequisite may still finish; 'failed' means it
        stopped in 차단 and needs a human decision before this task can run.
        """
        blockers = []
        for dep in self._dependency_ids(ident):
            row = self.db.execute('SELECT t.id,t.title,t.status,e.state FROM tasks t '
                                  'LEFT JOIN execution e ON e.task=t.id WHERE t.id=?',
                                  (int(dep),)).fetchone()
            if row is None:
                blockers.append({'id': dep, 'title': None, 'status': None,
                                 'reason': 'missing'})
            elif row['status'] != '완료' or row['state'] not in (None, 'done'):
                blockers.append({'id': row['id'], 'title': row['title'],
                                 'status': row['status'],
                                 'reason': 'failed' if row['status'] == '차단'
                                 else 'waiting'})
        return blockers

    def create(self, fields):
        now = time.time()
        depends_on = fields.get('depends_on') or []
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self._check_dependencies(None, depends_on)
            cursor = self.db.execute(
                'INSERT INTO tasks(title,detail,team,status,priority,created_at,'
                'updated_at,depends_on,estimate_minutes,inputs,project) '
                'VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                (fields['title'], fields['detail'], fields['team'], fields['status'],
                 fields['priority'], now, now,
                 json.dumps(depends_on, ensure_ascii=False),
                 fields.get('estimate_minutes'),
                 json.dumps(fields.get('inputs') or [], ensure_ascii=False),
                 fields.get('project')))
            ident = cursor.lastrowid
        return self.get(ident)

    def update(self, ident, fields):
        current = self.get(ident)
        current.update(fields)
        depends_on = current.get('depends_on') or []
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self._check_dependencies(ident, depends_on)
            cursor = self.db.execute(
                'UPDATE tasks SET title=?,detail=?,team=?,status=?,priority=?,'
                'depends_on=?,estimate_minutes=?,inputs=?,project=?,updated_at=? '
                'WHERE id=?',
                (current['title'], current['detail'], current['team'],
                 current['status'], current['priority'],
                 json.dumps(depends_on, ensure_ascii=False),
                 current.get('estimate_minutes'),
                 json.dumps(current.get('inputs') or [], ensure_ascii=False),
                 current.get('project'), time.time(), int(ident)))
            if cursor.rowcount != 1:
                raise KeyError('업무를 찾을 수 없습니다')
        return self.get(ident)

    def patch(self, ident, changes):
        return self.update(ident, changes)

    def delete(self, ident):
        """A board row is removable only while no real engine run uses it."""
        with self.lock, self.db:
            execution = self.db.execute('SELECT state FROM execution WHERE task=?',
                                        (int(ident),)).fetchone()
            if execution and execution['state'] == 'running':
                raise Conflict('실행 중인 업무는 보드에서 삭제로 중단할 수 없습니다. '
                               '엔진 상태와 결과를 먼저 확인하세요')
            if execution:
                self.db.execute('DELETE FROM execution WHERE task=?', (int(ident),))
                self.db.execute('DELETE FROM execution_outbox WHERE task=?', (int(ident),))
            self.db.execute('DELETE FROM requests WHERE task=?', (int(ident),))
            cursor = self.db.execute('DELETE FROM tasks WHERE id=?', (int(ident),))
            if cursor.rowcount != 1:
                raise KeyError('업무를 찾을 수 없습니다')
        return {'deleted': int(ident)}

    # --- execution bridge ------------------------------------------------
    # The schema above keeps one engine task and one queued delivery per board
    # row. These methods are the only place the board writes that link.

    def request(self, key):
        """The task a browser retry or duplicate click already created."""
        with self.lock:
            row = self.db.execute('SELECT task FROM requests WHERE key=?',
                                  (key,)).fetchone()
        if row is None:
            return None
        try:
            return self.get(row['task'])
        except KeyError:
            return None

    def register(self, fields, key=None, fingerprint=''):
        """Store a new task, its key record and its delivery atomically.

        One transaction covers the task row, the idempotency key and the queued
        delivery. A crash can no longer leave a task whose key was never
        recorded (a retry would duplicate it) or a key without its task.
        """
        now = time.time()
        with self.lock, self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if key is not None:
                row = self.db.execute('SELECT * FROM requests WHERE key=?',
                                      (key,)).fetchone()
                if row is not None:
                    stored = row['fingerprint'] or ''
                    if stored and stored != fingerprint:
                        raise Conflict('같은 Idempotency-Key로 다른 내용을 등록할 수 '
                                       '없습니다. 새 업무에는 새 키를 쓰세요')
                    return self.get(row['task']), True, self.execution(row['task'])
            cursor = self.db.execute(
                'INSERT INTO tasks(title,detail,team,status,priority,created_at,'
                'updated_at,depends_on,estimate_minutes,inputs,project) '
                'VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                (fields['title'], fields['detail'], fields['team'],
                 fields['status'], fields['priority'], now, now,
                 json.dumps(fields.get('depends_on') or [], ensure_ascii=False),
                 fields.get('estimate_minutes'),
                 json.dumps(fields.get('inputs') or [], ensure_ascii=False),
                 fields.get('project')))
            ident = cursor.lastrowid
            if key is not None:
                self.db.execute(
                    'INSERT INTO requests(key,task,at,fingerprint) '
                    'VALUES(?,?,?,?)', (key, ident, now, fingerprint))
            execution = None
            if fields['status'] == '대기':
                # Only a task registered as waiting becomes real work; a
                # manual record stays a record. Existing rows never run.
                self.db.execute(
                    'INSERT INTO execution(task,state,board_status,attempts,'
                    'files,requested_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                    (ident, 'queued', '대기', 0, '[]', now, now))
                self.db.execute(
                    'INSERT INTO execution_outbox(task,status,attempts,next_try,'
                    'created,updated) VALUES(?,?,?,?,?,?)',
                    (ident, 'pending', 0, now, now, now))
                execution = self.execution(ident)
            task = self.get(ident)
        return task, False, execution

    def remember(self, key, ident):
        with self.lock, self.db:
            self.db.execute(
                'INSERT OR IGNORE INTO requests(key,task,at) VALUES(?,?,?)',
                (key, int(ident), time.time()))

    @staticmethod
    def _execution_data(row):
        data = dict(row)
        for name, empty in (('files', []), ('hashes', {})):
            if name in data:
                data[name] = json.loads(data[name]) if data[name] else empty
        for name in ('qa', 'models', 'plan'):
            if name in data:
                data[name] = json.loads(data[name]) if data[name] else None
        return data

    def execution(self, ident):
        with self.lock:
            row = self.db.execute('SELECT * FROM execution WHERE task=?',
                                  (int(ident),)).fetchone()
            outbox = self.db.execute('SELECT * FROM execution_outbox WHERE task=?',
                                     (int(ident),)).fetchone()
        if row is None:
            return None
        data = self._execution_data(row)
        data['outbox'] = dict(outbox) if outbox else None
        return data

    def executions(self):
        with self.lock:
            rows = self.db.execute('SELECT * FROM execution').fetchall()
            boxes = {row['task']: dict(row) for row in
                     self.db.execute('SELECT * FROM execution_outbox')}
        result = {}
        for row in rows:
            data = self._execution_data(row)
            data['outbox'] = boxes.get(row['task'])
            result[row['task']] = data
        return result

    def queue(self, ident):
        """One durable delivery per board task; re-queueing never adds another."""
        now = time.time()
        with self.lock, self.db:
            self.db.execute(
                'INSERT OR IGNORE INTO execution(task,state,board_status,attempts,files,'
                'requested_at,updated_at) VALUES(?,?,?,?,?,?,?)',
                (int(ident), 'queued', '대기', 0, '[]', now, now))
            self.db.execute(
                'INSERT OR IGNORE INTO execution_outbox(task,status,attempts,next_try,'
                'created,updated) VALUES(?,?,?,?,?,?)',
                (int(ident), 'pending', 0, now, now, now))
        return self.execution(ident)

    def request_accept(self, ident):
        """Queue the engine's result acceptance for a reviewed task.

        The human set 완료; the engine still has to accept the exact reviewed
        result. If it refuses, this write records the refusal as the board's
        current state, so a refused completion is never shown as done.
        """
        now = time.time()
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            execution = self.db.execute('SELECT state,engine_status FROM execution WHERE task=?',
                                        (int(ident),)).fetchone()
            if execution is None:
                return None
            outbox = self.db.execute(
                'SELECT status,operation,cancel_requested FROM execution_outbox '
                'WHERE task=?', (int(ident),)).fetchone()
            if outbox is not None and (outbox['cancel_requested'] is not None
                                       or outbox['status'] == 'cancelled'):
                # A cancelled task is never revived by an approval click: no
                # engine acceptance is queued and the row keeps its state.
                return None
            if (outbox is not None and outbox['status'] == 'pending'
                    and (outbox['operation'] or '') == 'accept'):
                # A double click must not reset the retry budget of the same
                # pending acceptance.
                return self.execution(ident)
            if (not outbox or outbox['status'] != 'blocked'
                    or execution['state'] != 'blocked'
                    or execution['engine_status'] != 'REVIEW_REQUIRED'):
                return None
            self.db.execute(
                "UPDATE execution_outbox SET status='pending',operation='accept',"
                'attempts=0,next_try=?,error=NULL,owner=NULL,lease_id=NULL,'
                'lease_until=0,updated=? WHERE task=?',
                (now, now, int(ident)))
            self.db.execute('UPDATE execution SET state=?,board_status=?,updated_at=? '
                            'WHERE task=?', ('queued', '완료', now, int(ident)))
        return self.execution(ident)

    def request_plan(self, ident, plan_hash):
        """Approve the exact plan the human reviewed and queue its execution.

        A delivery contract and every other project plan stops at PLAN_REVIEW.
        The board used to have no route to approve that plan, so a real user
        could register the work and never start it. Approval is bound to the
        hash of the current plan, and the engine still verifies the same plan
        before it writes any file.
        """
        if not isinstance(plan_hash, str) or not HASH.fullmatch(plan_hash):
            raise Invalid({'hash': '계획 해시 64자리(16진수)가 필요합니다'})
        now = time.time()
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            outbox = self.db.execute(
                'SELECT status,operation,cancel_requested,plan_hash '
                'FROM execution_outbox WHERE task=?', (int(ident),)).fetchone()
            execution = self.db.execute(
                'SELECT state,engine_status,plan FROM execution WHERE task=?',
                (int(ident),)).fetchone()
            if outbox is None or execution is None:
                return None
            if (outbox['cancel_requested'] is not None
                    or outbox['status'] == 'cancelled'):
                raise Conflict('취소된 업무의 계획은 승인할 수 없습니다')
            if outbox['status'] == 'claimed':
                raise Conflict('실행 중인 업무의 계획은 승인할 수 없습니다')
            if (outbox['status'] == 'pending'
                    and (outbox['operation'] or '') == 'plan'):
                if outbox['plan_hash'] != plan_hash:
                    raise Conflict('이미 다른 계획의 승인이 대기 중입니다')
                return self.execution(ident)
            if (execution['state'] != 'blocked'
                    or execution['engine_status'] != 'PLAN_REVIEW'):
                raise Conflict('계획 승인 대기 상태가 아닙니다: '
                               + str(execution['engine_status'] or '상태 없음'))
            try:
                plan = json.loads(execution['plan'] or '{}')
            except (TypeError, ValueError):
                plan = {}
            if plan.get('hash') != plan_hash:
                raise Conflict('화면에서 확인한 현재 계획의 해시와 다릅니다')
            self.db.execute(
                "UPDATE execution_outbox SET status='pending',operation='plan',"
                'attempts=0,next_try=?,error=NULL,plan_hash=?,owner=NULL,'
                'lease_id=NULL,lease_until=0,updated=? WHERE task=?',
                (now, plan_hash, now, int(ident)))
            self.db.execute(
                'UPDATE execution SET state=?,board_status=?,error=?,updated_at=? '
                'WHERE task=?',
                ('queued', '계획중', '승인된 계획을 실행합니다', now, int(ident)))
            self.db.execute(
                'UPDATE tasks SET status=?,updated_at=? WHERE id=?',
                ('계획중', now, int(ident)))
            self.db.execute(
                'INSERT INTO execution_events(task,at,kind,detail) VALUES(?,?,?,?)',
                (int(ident), now, 'plan_approval_requested', plan_hash))
        return self.execution(ident)

    def request_rework(self, ident, reason, max_rework=MAX_REWORK):
        """Send a reviewed result back for rework as a *new* engine revision.

        F-10: a rejection used to be recorded and then do nothing, because
        `Coordinator.resume()` correctly refuses to re-run a task that already
        sits in REVIEW_REQUIRED (its result is waiting for a human, not for a
        worker). The board therefore owns the rework, exactly as it owns the
        result acceptance: it queues an explicit `rework` delivery, and the
        bridge creates a new engine task that replaces the reviewed one.

        The old engine task and its result are never rewritten; that run is
        marked superseded so its result can no longer be accepted. A duplicate
        rejection click returns the delivery already queued instead of
        starting a second revision, and a cancelled/finished task cannot be
        put back to work.
        """
        if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 2000:
            raise Invalid({'reason': '재작업 사유는 1~2000자 문자열이어야 합니다'})
        text = reason.strip()
        now = time.time()
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            outbox = self.db.execute(
                'SELECT status,operation,cancel_requested FROM execution_outbox '
                'WHERE task=?', (int(ident),)).fetchone()
            if outbox is None:
                return None
            if (outbox['cancel_requested'] is not None
                    or outbox['status'] == 'cancelled'):
                raise Conflict('취소된 업무는 재작업할 수 없습니다')
            if outbox['status'] == 'claimed':
                raise Conflict('실행 중인 업무는 끝난 뒤에 재작업할 수 있습니다')
            if outbox['status'] == 'pending' and outbox['operation'] == 'accept':
                raise Conflict('결과 승인이 진행 중입니다')
            if (outbox['status'] == 'pending'
                    and (outbox['operation'] or '') == 'rework'):
                # The same rejection request was already accepted: one
                # revision, not one per click.
                return self.execution(ident)
            execution = self.db.execute(
                'SELECT state,engine_status,result_hash,rework FROM execution '
                'WHERE task=?', (int(ident),)).fetchone()
            if execution is None:
                return None
            if execution['state'] in ('done', 'cancelled'):
                raise Conflict('완료되었거나 취소된 업무는 재작업할 수 없습니다')
            if execution['engine_status'] != 'REVIEW_REQUIRED':
                raise Conflict('검토가 끝난 결과만 재작업할 수 있습니다: '
                               + str(execution['engine_status'] or '상태 없음'))
            count = (execution['rework'] or 0) + 1
            if count > max_rework:
                # Repeated failure is a human problem, not another run.
                self.db.execute(
                    "UPDATE execution_outbox SET status='failed',error=?,"
                    'owner=NULL,lease_id=NULL,lease_until=0,updated=? '
                    'WHERE task=?',
                    ('재작업 상한 초과: ' + str(max_rework) + '회', now, int(ident)))
                self.db.execute(
                    'UPDATE execution SET state=?,board_status=?,error=?,'
                    'updated_at=? WHERE task=?',
                    ('failed', '차단', '재작업 상한 초과: ' + str(max_rework) + '회',
                     now, int(ident)))
                self.db.execute(
                    'UPDATE tasks SET status=?,updated_at=? WHERE id=?',
                    ('차단', now, int(ident)))
                self.db.execute(
                    'INSERT INTO execution_events(task,at,kind,detail) '
                    'VALUES(?,?,?,?)',
                    (int(ident), now, 'rework_limit',
                     str(max_rework) + '회 초과: ' + text[:400]))
                return self.execution(ident)
            self.db.execute(
                "UPDATE execution_outbox SET status='pending',operation='rework',"
                'attempts=0,next_try=?,error=?,rework_reason=?,owner=NULL,lease_id=NULL,'
                'lease_until=0,updated=? WHERE task=?',
                (now, text, text, now, int(ident)))
            self.db.execute(
                'UPDATE execution SET state=?,board_status=?,error=?,rework=?,'
                'updated_at=? WHERE task=?',
                ('queued', '수정중', '재작업 요청: ' + text, count, now, int(ident)))
            self.db.execute(
                'UPDATE tasks SET status=?,updated_at=? WHERE id=?',
                ('수정중', now, int(ident)))
            self.db.execute(
                'INSERT INTO execution_events(task,at,kind,detail) VALUES(?,?,?,?)',
                (int(ident), now, 'rework_requested',
                 json.dumps({'rework': count, 'reason': text,
                             'reviewed_result_hash': execution['result_hash']},
                            ensure_ascii=False)[:500]))
        return self.execution(ident)

    def _event(self, ident, kind, detail=None, lease_id=None, now=None):
        """Append the measured history a restart must not lose."""
        moment = time.time() if now is None else float(now)
        with self.lock, self.db:
            self.db.execute(
                'INSERT INTO execution_events(task,at,kind,lease_id,detail) '
                'VALUES(?,?,?,?,?)',
                (int(ident), moment, str(kind)[:40], lease_id,
                 None if detail is None else str(detail)[:500]))

    def event(self, ident, kind, detail=None, lease_id=None, now=None):
        """Public name for the durable history write."""
        return self._event(ident, kind, detail=detail, lease_id=lease_id,
                           now=now)

    def events(self, ident=None):
        with self.lock:
            if ident is None:
                rows = self.db.execute(
                    'SELECT * FROM execution_events ORDER BY id').fetchall()
            else:
                rows = self.db.execute(
                    'SELECT * FROM execution_events WHERE task=? ORDER BY id',
                    (int(ident),)).fetchall()
        return [dict(row) for row in rows]

    def claim(self, *, owner=None, now=None, lease_seconds=LEASE_SECONDS):
        """Claim the due deliveries and return their board ids."""
        return list(self.claim_leases(owner=owner, now=now,
                                      lease_seconds=lease_seconds))

    def claim_leases(self, *, owner=None, now=None, lease_seconds=LEASE_SECONDS):
        """Claim the due deliveries in real priority order under a fenced lease.

        High-priority rows run first. A task a human parked in 차단/검토중/완료
        is not restarted while it waits for that human step; an explicit result
        acceptance or rework is still delivered because it is a different
        operation that the human asked for, not an automatic retry.

        The claim writes an owner, a lease id and an expiry, so a bridge killed
        mid-run no longer leaves the row claimed forever: `expire_leases`
        returns it to the queue and `sync` renews it while the run is alive.

        The returned mapping is task id -> lease id. Every later write by the
        executor carries that id, so a run whose lease expired (or a second
        executor that took the row over) can no longer report a result.
        """
        moment = time.time() if now is None else float(now)
        if type(lease_seconds) not in (int, float) or not 10 <= lease_seconds <= 3600:
            raise ValueError('임대 시간은 10~3600초여야 합니다')
        with self.lock, self.db:
            due = [row['task'] for row in self.db.execute(
                "SELECT o.task FROM execution_outbox o JOIN tasks t ON t.id=o.task "
                "WHERE o.status='pending' AND o.next_try<=? "
                "AND (o.operation IN ('accept','rework') OR t.status NOT IN "
                "('차단','완료','검토중','수정중')) "
                "ORDER BY CASE t.priority WHEN '높음' THEN 0 "
                "WHEN '보통' THEN 1 ELSE 2 END, t.created_at, t.id", (moment,))]
            claimed = {}
            for ident in due:
                # A real prerequisite order is enforced here, inside the same
                # claim transaction: a dependent task never reaches the engine
                # while its prerequisite is unfinished. A failed prerequisite
                # parks the row for a human instead of retrying forever.
                unmet = self.blocked_by(ident)
                if unmet:
                    failed = [row for row in unmet
                              if row['reason'] in ('failed', 'missing')]
                    if failed:
                        reason = '선행 업무 실패: ' + ', '.join(
                            f"#{row['id']}" for row in failed)
                        self.db.execute(
                            "UPDATE execution_outbox SET status='blocked',error=?,"
                            'owner=NULL,lease_id=NULL,lease_until=0,updated=? '
                            'WHERE task=? AND status=?',
                            (reason, moment, int(ident), 'pending'))
                        self.db.execute(
                            'UPDATE execution SET state=?,board_status=?,error=?,'
                            'updated_at=? WHERE task=?',
                            ('blocked', '차단', reason, moment, int(ident)))
                        self.db.execute(
                            'UPDATE tasks SET status=?,updated_at=? WHERE id=?',
                            ('차단', moment, int(ident)))
                        self.db.execute(
                            'INSERT INTO execution_events(task,at,kind,detail) '
                            'VALUES(?,?,?,?)',
                            (int(ident), moment, 'dependency_failed',
                             reason[:500]))
                    continue
                token = uuid.uuid4().hex
                changed = self.db.execute(
                    "UPDATE execution_outbox SET status='claimed',attempts=attempts+1,"
                    "owner=?,lease_id=?,lease_until=?,cancel_requested=NULL,updated=? "
                    "WHERE task=? AND status='pending'",
                    (owner, token, moment + float(lease_seconds),
                     moment, ident))
                if changed.rowcount == 1:
                    self.db.execute(
                        'UPDATE execution SET state=?,attempts=attempts+1,'
                        'started_at=coalesce(started_at,?),updated_at=? WHERE task=?',
                        ('running', moment, moment, ident))
                    self.db.execute(
                        'INSERT INTO execution_events(task,at,kind,lease_id,detail) '
                        'VALUES(?,?,?,?,?)',
                        (int(ident), moment, 'claimed', token,
                         str(owner or '')[:120]))
                    claimed[ident] = token
        return claimed

    def holds_lease(self, ident, lease_id, *, now=None):
        """Whether this exact token still owns a live, unexpired claim."""
        if not lease_id:
            return False
        moment = time.time() if now is None else float(now)
        with self.lock:
            row = self.db.execute(
                'SELECT status,lease_id,lease_until FROM execution_outbox '
                'WHERE task=?', (int(ident),)).fetchone()
        return bool(row) and row['status'] == 'claimed' \
            and row['lease_id'] == lease_id and row['lease_until'] > moment

    def renew(self, ident, *, now=None, lease_seconds=LEASE_SECONDS,
              lease_id=None):
        """Extend a live claim; a finished, pending or stolen row is untouched.

        A renewal without a token is only used by the board's own single-writer
        path. The bridge always passes its token, so an expired executor cannot
        revive a row that another executor now owns.
        """
        moment = time.time() if now is None else float(now)
        with self.lock, self.db:
            row = self.db.execute(
                'SELECT status,lease_id FROM execution_outbox WHERE task=?',
                (int(ident),)).fetchone()
            if row is None or row['status'] != 'claimed':
                return False
            if lease_id is not None and row['lease_id'] != lease_id:
                return False
            changed = self.db.execute(
                "UPDATE execution_outbox SET lease_until=?,updated=? "
                "WHERE task=? AND status='claimed' AND lease_id IS ? AND lease_until>?",
                (moment + float(lease_seconds), moment, int(ident),
                 row['lease_id'], moment))
        return changed.rowcount == 1

    def _requeue_locked(self, ident, moment, reason):
        """Return one claimed row to the queue inside an open transaction."""
        changed = self.db.execute(
            "UPDATE execution_outbox SET status='pending',next_try=?,"
            "error=?,owner=NULL,lease_id=NULL,lease_until=0,"
            # A run that never reported must not burn the retry
            # budget: the attempt it consumed is returned here.
            "attempts=CASE WHEN attempts>0 THEN attempts-1 ELSE 0 END,"
            "leases_expired=coalesce(leases_expired,0)+1,updated=? "
            "WHERE task=? AND status='claimed'",
            (moment, reason, moment, int(ident)))
        if changed.rowcount != 1:
            return None
        row = self.db.execute(
            'SELECT leases_expired FROM execution_outbox WHERE task=?',
            (int(ident),)).fetchone()
        exhausted = row is not None and row['leases_expired'] >= MAX_LEASE_EXPIRIES
        stop_reason = ('임대 만료가 ' + str(MAX_LEASE_EXPIRIES)
                       + '회 반복되어 실행을 중단했습니다')
        if exhausted:
            self.db.execute(
                "UPDATE execution_outbox SET status='failed',error=?,"
                'updated=? WHERE task=?', (stop_reason, moment, int(ident)))
            self.db.execute(
                'UPDATE tasks SET status=?,updated_at=? WHERE id=?',
                ('차단', moment, int(ident)))
        self.db.execute(
            'UPDATE execution SET state=?,error=?,updated_at=? WHERE task=?',
            ('failed' if exhausted else 'queued',
             stop_reason if exhausted else reason, moment, int(ident)))
        self.db.execute(
            'INSERT INTO execution_events(task,at,kind,lease_id,detail) '
            'VALUES(?,?,?,?,?)',
            (int(ident), moment, 'lease_expired', None,
             stop_reason if exhausted else reason))
        return ident

    def reclaim_stale_owners(self, now=None):
        """Requeue claims whose owner process is gone, before the lease expires.

        A killed bridge stops renewing its lease, but the stored expiry can be
        an hour away, so the row stayed running until then (SPRINT 41 and 43
        each lost one row this way). The owner string carries host and pid, so
        a local restart can prove the old owner is dead. A row owned by another
        host is left to the lease: its pid means nothing here.
        """
        moment = time.time() if now is None else float(now)
        host = socket.gethostname()
        reclaimed = []
        with self.lock, self.db:
            rows = self.db.execute(
                "SELECT task,owner FROM execution_outbox WHERE status='claimed'"
            ).fetchall()
            for row in rows:
                owner = str(row['owner'] or '')
                _, _, tail = owner.partition('@')
                hostpart, sep, pid_text = tail.partition('#')
                if not sep or hostpart != host:
                    continue
                pid_part, _, start_text = pid_text.partition('@')
                try:
                    pid = int(pid_part)
                except ValueError:
                    continue
                try:
                    started = int(start_text) if start_text else None
                except ValueError:
                    started = None
                # Alive or unprovable: only a proven-dead owner is reclaimed.
                if _process_alive(pid, started) is not False:
                    continue
                if self._requeue_locked(row['task'], moment, OWNER_GONE):
                    reclaimed.append(row['task'])
        return reclaimed

    def expire_leases(self, now=None):
        """Return the deliveries whose owner stopped renewing to the queue.

        The attempt counter is deliberately untouched: the run never reported
        a result, so charging the task for a dead process would burn the retry
        budget it still needs. The measured cause stays on the delivery and in
        the durable event log.
        """
        moment = time.time() if now is None else float(now)
        with self.lock, self.db:
            rows = self.db.execute(
                "SELECT task FROM execution_outbox WHERE status='claimed' "
                "AND lease_until>0 AND lease_until<=?", (moment,)).fetchall()
            expired = []
            for row in rows:
                if self._requeue_locked(row['task'], moment, LEASE_EXPIRED):
                    expired.append(row['task'])
        return expired

    def link(self, ident, nexus_id, *, lease_id=None):
        with self.lock, self.db:
            if not self._owns(self.db, ident, lease_id):
                return None
            self.db.execute('UPDATE execution SET nexus_id=?,updated_at=? WHERE task=?',
                            (nexus_id, time.time(), int(ident)))
            return nexus_id

    def set_operation(self, ident, operation, *, lease_id=None):
        """Move a claimed delivery to its next durable step.

        Plan approval is one operation and the run that follows is another, so
        a retry after a crash must not approve the same plan again.
        """
        if operation not in ('run', 'accept', 'rework', 'plan'):
            raise ValueError('알 수 없는 실행 작업입니다')
        with self.lock, self.db:
            if not self._owns(self.db, ident, lease_id):
                return None
            self.db.execute(
                'UPDATE execution_outbox SET operation=?,updated=? WHERE task=?',
                (operation, time.time(), int(ident)))
        return self.execution(ident)

    @staticmethod
    def _owns(db, ident, lease_id):
        """Whether this writer may still change the delivery row.

        Without a token the board's own single-writer path (the HTTP handler,
        a CLI repair) keeps working. With a token, a write lands only while the
        row is still claimed by that exact lease: an executor whose lease
        expired, or one whose row was taken over, can never overwrite a newer
        result. That is the fence SPRINT 37 requires.
        """
        # Serialize the comparison and the write across separate Board connections.
        db.execute('BEGIN IMMEDIATE')
        if lease_id is None:
            return True
        row = db.execute('SELECT status,lease_id,lease_until FROM execution_outbox '
                         'WHERE task=?', (int(ident),)).fetchone()
        return bool(row) and row['status'] == 'claimed' \
            and row['lease_id'] == lease_id and row['lease_until'] > time.time()

    def sync(self, ident, *, engine_status, state, board_status=None,
             error=None, files=None, progress=None, lease_id=None):
        """Copy the engine's real status; a later human column change wins.

        Returns None when the write was fenced out, so a stale executor knows
        its result was refused instead of believing it was recorded.
        """
        now = time.time()
        with self.lock, self.db:
            if not self._owns(self.db, ident, lease_id):
                return None
            return self._sync_locked(
                ident, engine_status=engine_status, state=state,
                board_status=board_status, error=error, files=files,
                progress=progress, now=now)

    def _sync_locked(self, ident, *, engine_status, state, board_status=None,
                     error=None, files=None, progress=None, now=None):
        now = time.time() if now is None else now
        with self.lock, self.db:
            row = self.db.execute('SELECT * FROM execution WHERE task=?',
                                  (int(ident),)).fetchone()
            if row is None:
                return None
            values = {'engine_status': engine_status, 'state': state,
                      'updated_at': now}
            if error is not None:
                values['error'] = error
            for name in ('step', 'steps', 'rework', 'result_hash', 'files',
                         'hashes', 'qa', 'models', 'team', 'staff', 'plan'):
                if not progress or name not in progress:
                    continue
                value = progress[name]
                values[name] = (json.dumps(value, ensure_ascii=False)
                                if isinstance(value, (dict, list)) else value)
            if files is not None:
                values['files'] = json.dumps(files, ensure_ascii=False)
            # A run that is still reporting progress still owns its lease.
            self.db.execute(
                "UPDATE execution_outbox SET lease_until=?,updated=? "
                "WHERE task=? AND status='claimed'",
                (now + LEASE_SECONDS, now, int(ident)))
            self.db.execute(
                'UPDATE execution SET ' + ','.join(f'{key}=?' for key in values)
                + ' WHERE task=?', (*values.values(), int(ident)))
            task = self.db.execute('SELECT status FROM tasks WHERE id=?',
                                   (int(ident),)).fetchone()
            if (board_status and task is not None
                    and task['status'] == (row['board_status'] or '')):
                # The board still shows what this bridge wrote last, so the new
                # real status replaces it. A later human choice is kept as is.
                self.db.execute('UPDATE tasks SET status=?,updated_at=? WHERE id=?',
                                (board_status, now, int(ident)))
                self.db.execute('UPDATE execution SET board_status=?,updated_at=? '
                                'WHERE task=?', (board_status, now, int(ident)))
        return self.execution(ident)

    def defer(self, ident, reason, delay, *, lease_id=None):
        """Keep a delivery pending with its real reason; nothing is finished."""
        now = time.time()
        with self.lock, self.db:
            if not self._owns(self.db, ident, lease_id):
                return None
            self.db.execute(
                "UPDATE execution_outbox SET status='pending',next_try=?,error=?,"
                'owner=NULL,lease_id=NULL,lease_until=0,updated=? WHERE task=?',
                (now + delay, reason, now, int(ident)))
            self.db.execute('UPDATE execution SET state=?,error=?,updated_at=? '
                            'WHERE task=?', ('queued', reason, now, int(ident)))
            # A stale 완료 in the human column would make the claim rule skip
            # this row forever. A run that reported a failure is not 완료.
            row = self.db.execute(
                'SELECT t.status AS task_status, e.board_status AS board_status '
                'FROM tasks t LEFT JOIN execution e ON e.task=t.id WHERE t.id=?',
                (int(ident),)).fetchone()
            if row and row['task_status'] == '완료' and row['board_status'] == '완료':
                self.db.execute('UPDATE tasks SET status=?,updated_at=? WHERE id=?',
                                ('차단', now, int(ident)))
                self.db.execute('UPDATE execution SET board_status=?,updated_at=? '
                                'WHERE task=?', ('차단', now, int(ident)))
        return self.execution(ident)

    def wait(self, ident, reason, delay, *, lease_id=None):
        """Wait for a real cluster resource without consuming the retry budget.

        A disconnected WORKER is not a failed task: the delivery stays queued,
        the measured reason is kept, and the wait counter only grows. When the
        node is back, the next claim assigns it again exactly once (the run
        lease still prevents a second concurrent executor).
        """
        now = time.time()
        with self.lock, self.db:
            if not self._owns(self.db, ident, lease_id):
                return None
            row = self.db.execute(
                'SELECT t.status AS task_status, e.board_status AS board_status '
                'FROM tasks t LEFT JOIN execution e ON e.task=t.id WHERE t.id=?',
                (int(ident),)).fetchone()
            self.db.execute(
                "UPDATE execution_outbox SET status='pending',next_try=?,error=?,"
                'waits=coalesce(waits,0)+1,'
                'attempts=CASE WHEN attempts>0 THEN attempts-1 ELSE 0 END,'
                'owner=NULL,lease_id=NULL,lease_until=0,updated=? WHERE task=?',
                (now + delay, reason, now, int(ident)))
            self.db.execute('UPDATE execution SET state=?,error=?,updated_at=? '
                            'WHERE task=?', ('queued', reason, now, int(ident)))
            if row and (row['task_status'] == (row['board_status'] or '')
                        or row['task_status'] in ('대기', '계획중', '작업중')):
                self.db.execute('UPDATE tasks SET status=?,updated_at=? WHERE id=?',
                                ('대기', now, int(ident)))
                self.db.execute('UPDATE execution SET board_status=?,updated_at=? '
                                'WHERE task=?', ('대기', now, int(ident)))
        return self.execution(ident)

    def finish(self, ident, state, *, engine_status=None, board_status=None,
               error=None, files=None, progress=None, lease_id=None):
        """Close a delivery as done, blocked (a human must act) or failed.

        Fenced by the lease token: an executor that lost its lease gets None
        and must not report the work as done or failed.
        """
        now = time.time()
        with self.lock, self.db:
            if not self._owns(self.db, ident, lease_id):
                return None
            # Cancellation is durable in the row, so it is enforced here and
            # not only in the bridge: any writer that arrives after the human
            # cancels (a late engine result, the HTTP accept path) closes the
            # row as cancelled instead of writing 완료 over the request.
            if state == 'done':
                cancel_row = self.db.execute(
                    'SELECT cancel_requested FROM execution_outbox WHERE task=?',
                    (int(ident),)).fetchone()
                if cancel_row is not None and cancel_row['cancel_requested'] is not None:
                    state, board_status, error = 'cancelled', '차단', CANCELLED
            # The operation is finished with the row: leaving `rework` behind
            # would make the next claim start yet another revision.
            self.db.execute(
                "UPDATE execution_outbox SET status=?,error=?,owner=NULL,"
                "lease_id=NULL,lease_until=0,cancel_requested=NULL,"
                "operation='run',updated=? WHERE task=?",
                (state, error, now, int(ident)))
            self.db.execute(
                'INSERT INTO execution_events(task,at,kind,lease_id,detail) '
                'VALUES(?,?,?,?,?)',
                (int(ident), now, 'finish:' + str(state)[:20], lease_id,
                 None if error is None else str(error)[:500]))
            # A finished task must not keep the earlier review notice as its error.
            return self._sync_locked(
                ident, engine_status=engine_status or '', state=state,
                board_status=board_status,
                error='' if state == 'done' else error,
                files=files, progress=progress, now=now)

    def cancel(self, ident, reason=CANCELLED):
        """Record a real user cancellation and return what actually changed.

        A queued delivery is cancelled immediately. A claimed one is marked so
        the owning executor sees the request, stops reporting and closes the
        row; its lease is not cleared here, because a live run must be allowed
        to finish its own cleanup and a second executor must not start the same
        work while it is still unwinding.
        """
        now = time.time()
        with self.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            row = self.db.execute(
                'SELECT status FROM execution_outbox WHERE task=?',
                (int(ident),)).fetchone()
            if row is None:
                return None
            if row['status'] == 'claimed':
                self.db.execute(
                    'UPDATE execution_outbox SET cancel_requested=?,updated=? '
                    'WHERE task=? AND status=?',
                    (now, now, int(ident), 'claimed'))
                self.db.execute(
                    'INSERT INTO execution_events(task,at,kind,detail) '
                    'VALUES(?,?,?,?)', (int(ident), now, 'cancel_requested',
                                        str(reason)[:500]))
                return {'cancelled': False, 'requested': True}
            if row['status'] in ('pending', 'blocked'):
                # A result waiting for a human (검토중) is cancellable as well as
                # a queued delivery: leaving `blocked` out made the most common
                # review state impossible to cancel.
                self.db.execute(
                    "UPDATE execution_outbox SET status='cancelled',error=?,"
                    'cancel_requested=?,updated=? WHERE task=?',
                    (reason, now, now, int(ident)))
                self.db.execute(
                    'UPDATE execution SET state=?,engine_status=?,board_status=?,error=?,updated_at=? '
                    'WHERE task=?', ('cancelled', 'CANCELLED', '차단', reason, now, int(ident)))
                self.db.execute(
                    'UPDATE tasks SET status=?,updated_at=? WHERE id=?',
                    ('차단', now, int(ident)))
                self.db.execute(
                    'INSERT INTO execution_events(task,at,kind,detail) '
                    'VALUES(?,?,?,?)', (int(ident), now, 'cancelled',
                                        str(reason)[:500]))
                return {'cancelled': True, 'requested': True}
        return {'cancelled': False, 'requested': False}

    def cancel_requested(self, ident):
        """The moment a human asked for cancellation, or None."""
        with self.lock:
            row = self.db.execute(
                'SELECT cancel_requested FROM execution_outbox WHERE task=?',
                (int(ident),)).fetchone()
        return row['cancel_requested'] if row is not None else None

    def release(self, ident, *, lease_id=None, reason='임대 해제'):
        """Drop the claim and return the row to the queue without a retry.

        Used when the executor knows it cannot finish (cancelled, step limit):
        the row must not stay claimed until the lease expires.
        """
        now = time.time()
        with self.lock, self.db:
            if not self._owns(self.db, ident, lease_id):
                return None
            self.db.execute(
                "UPDATE execution_outbox SET status='pending',next_try=?,"
                'error=?,owner=NULL,lease_id=NULL,lease_until=0,updated=? '
                'WHERE task=?', (now, reason, now, int(ident)))
            self.db.execute(
                'UPDATE execution SET state=?,error=?,updated_at=? WHERE task=?',
                ('queued', reason, now, int(ident)))
            self.db.execute(
                'INSERT INTO execution_events(task,at,kind,lease_id,detail) '
                'VALUES(?,?,?,?,?)',
                (int(ident), now, 'released', lease_id, str(reason)[:500]))
        return self.execution(ident)

    def hold(self, ident, reason, *, lease_id=None):
        """Park a task on a human prerequisite (for example a missing input).

        The delivery is closed as blocked, not failed: the retry budget is not
        consumed, and an explicit retry by a person puts it back in the queue.
        """
        now = time.time()
        text = str(reason)[:500]
        with self.lock, self.db:
            if not self._owns(self.db, ident, lease_id):
                return None
            row = self.db.execute('SELECT status FROM execution_outbox WHERE task=?',
                                  (int(ident),)).fetchone()
            if row is None:
                return None
            if row['status'] in ('cancelled', 'failed'):
                return self.execution(ident)
            self.db.execute(
                "UPDATE execution_outbox SET status='blocked',error=?,"
                'owner=NULL,lease_id=NULL,lease_until=0,updated=? WHERE task=?',
                (text, now, int(ident)))
            self.db.execute(
                'UPDATE execution SET state=?,board_status=?,error=?,updated_at=? '
                'WHERE task=?', ('blocked', '차단', text, now, int(ident)))
            self.db.execute('UPDATE tasks SET status=?,updated_at=? WHERE id=?',
                            ('차단', now, int(ident)))
            self.db.execute(
                'INSERT INTO execution_events(task,at,kind,detail) VALUES(?,?,?,?)',
                (int(ident), now, 'held', text))
        return self.execution(ident)

    def retry_blocked(self, ident):
        """Put a held or failed task back in the queue after a human fix."""
        now = time.time()
        with self.lock, self.db:
            row = self.db.execute(
                'SELECT status,operation FROM execution_outbox WHERE task=?',
                (int(ident),)).fetchone()
            if row is None:
                return None
            task_row = self.db.execute('SELECT status FROM tasks WHERE id=?',
                                       (int(ident),)).fetchone()
            if row['status'] == 'pending':
                # A pending row can be stuck because the human column already
                # says 완료/차단 and the claim rule skips it. An explicit retry
                # is the way back to a state the bridge may deliver again.
                if task_row is None or task_row['status'] not in ('차단', '완료'):
                    raise Conflict('이미 실행 대기 중인 업무입니다')
            elif row['status'] not in ('blocked', 'failed'):
                raise Conflict('차단되었거나 실패한 업무만 다시 대기로 돌릴 수 있습니다')
            execution = self.db.execute(
                'SELECT engine_status,result_hash FROM execution WHERE task=?',
                (int(ident),)).fetchone()
            # A run that already produced a reviewed result must not execute
            # again: the human retry only repeats the refused acceptance, with
            # the same pinned result hash.
            review = (execution is not None
                      and execution['engine_status'] == 'REVIEW_REQUIRED'
                      and bool(execution['result_hash']))
            operation = 'accept' if review else 'run'
            board_status = '검토중' if review else '대기'
            self.db.execute(
                "UPDATE execution_outbox SET status='pending',operation=?,"
                'attempts=0,next_try=?,error=NULL,owner=NULL,lease_id=NULL,'
                'lease_until=0,cancel_requested=NULL,updated=? WHERE task=?',
                (operation, now, now, int(ident)))
            self.db.execute(
                'UPDATE execution SET state=?,board_status=?,error=?,updated_at=? '
                'WHERE task=?', ('queued', board_status, None, now, int(ident)))
            self.db.execute('UPDATE tasks SET status=?,updated_at=? WHERE id=?',
                            (board_status, now, int(ident)))
            self.db.execute(
                'INSERT INTO execution_events(task,at,kind,detail) VALUES(?,?,?,?)',
                (int(ident), now, 'retry_operation', operation))
            self.db.execute(
                'INSERT INTO execution_events(task,at,kind,detail) VALUES(?,?,?,?)',
                (int(ident), now, 'retried', '사람이 차단 업무를 다시 대기로 돌렸습니다'))
        return self.execution(ident)

    def reconcile(self):
        """After a restart, deliver every claimed run again; none is lost.

        A deliberate restart returns a claimed row without charging a retry:
        the run never reported a failure, and a task must not exhaust its
        budget merely because the operator restarted the bridge.
        """
        now = time.time()
        with self.lock, self.db:
            self.db.execute(
                "UPDATE execution_outbox SET status='pending',next_try=?,updated=?,"
                "attempts=CASE WHEN attempts>0 THEN attempts-1 ELSE 0 END,"
                "owner=NULL,lease_id=NULL,lease_until=0 "
                "WHERE status='claimed'", (now, now))
            # A row parked only because a dead owner's lease expired is
            # claimable as soon as the bridge is back: no live clock set that
            # retry time, so a restart must not wait for it.
            self.db.execute(
                "UPDATE execution_outbox SET next_try=?,updated=? "
                "WHERE status='pending' AND error=?", (now, now, LEASE_EXPIRED))
            self.db.execute("UPDATE execution SET state='queued',updated_at=? "
                            "WHERE state='running'", (now,))
        return self.executions()

    def snapshot(self):
        tasks = self.tasks()
        executions = self.executions()
        now = time.time()
        long_waiting = 0
        for task in tasks:
            execution = executions.get(task['id'])
            task['execution'] = execution
            task['blocked_by'] = self.blocked_by(task['id'])
            task['elapsed_minutes'] = None
            task['overdue'] = False
            task['long_waiting'] = False
            if execution:
                started = execution.get('started_at') or execution.get('requested_at')
                ended = execution.get('updated_at') or started
                elapsed = (ended if execution.get('state') in ('done', 'failed',
                                                               'cancelled')
                           else now) - (started or ended)
                task['elapsed_minutes'] = round(max(0.0, elapsed) / 60, 1)
                estimate = task.get('estimate_minutes')
                task['overdue'] = bool(
                    estimate and task['status'] in ('대기', '계획중', '작업중')
                    and task['elapsed_minutes'] > estimate)
                task['long_waiting'] = bool(
                    task['status'] in ('대기', '계획중', '작업중')
                    and now - (execution.get('updated_at') or now)
                    > LONG_WAIT_MINUTES * 60)
                long_waiting += task['long_waiting']
        counts = {status: 0 for status in STATUSES}
        high = 0
        for task in tasks:
            if task['status'] in counts:
                counts[task['status']] += 1
            if task['priority'] == '높음':
                high += 1
        projects = {}
        for task in tasks:
            name = task.get('project') or '미지정'
            row = projects.setdefault(name, {
                'project': name, 'total': 0, 'done': 0, 'blocked': 0,
                'active': 0, 'waiting': 0, 'tasks': []})
            row['total'] += 1
            row['tasks'].append(task['id'])
            row['done'] += task['status'] == '완료'
            row['blocked'] += task['status'] == '차단'
            row['active'] += task['status'] in ('계획중', '작업중', '검토중', '수정중')
            row['waiting'] += task['status'] == '대기'
        teams = []
        for team_id, name in TEAMS.items():
            rows = [task for task in tasks if task['team'] == team_id]
            latest = max(rows, key=lambda task: task['updated_at'], default=None)
            teams.append({
                'id': team_id,
                'name': name,
                'total': len(rows),
                'active': sum(task['status'] in ('계획중', '작업중') for task in rows),
                'done': sum(task['status'] == '완료' for task in rows),
                'review': sum(task['status'] in ('검토중', '수정중') for task in rows),
                'blocked': sum(task['status'] == '차단' for task in rows),
                'waiting': sum(task['status'] == '대기' for task in rows),
                'state': board_state(rows),
                'latest': latest['title'] if latest else None,
            })
        return {
            'schema': 1,
            'at': time.time(),
            'tasks': tasks,
            'counts': counts,
            'summary': {
                'total': len(tasks),
                'active': counts['계획중'] + counts['작업중'],
                'done': counts['완료'],
                'review': counts['검토중'],
                'rework': counts['수정중'],
                'blocked': counts['차단'],
                'waiting': counts['대기'],
                'high': high,
                'long_waiting': long_waiting,
                'dependency_waiting': sum(1 for task in tasks if task['blocked_by']),
                'overdue': sum(1 for task in tasks if task['overdue']),
            },
            'projects': list(projects.values()),
            'teams': teams,
            'meta': {
                'teams': [{'id': team_id, 'name': name} for team_id, name in TEAMS.items()],
                'statuses': list(STATUSES),
                'priorities': list(PRIORITIES),
            },
        }


def office_view(state_dir, *, executions=None):
    """Fixed 37-person roster plus a read-only NEXUS state recording.

    The roster is the logical profile layer from `nexus.organization`; the live
    part is the existing read-only office snapshot. Missing or locked records
    are reported as unavailable, never replaced with invented activity.
    """
    from .organization import TEAMS as org_teams, roster
    profiles = [{'id': row['id'], 'team_id': row['team_id'], 'team': row['team'],
                 'kind': row['kind'], 'role': row['role'],
                 'model_policy': row['model_policy']} for row in roster()]
    teams = [{'id': team_id, 'name': name, 'purpose': purpose,
              'members': sum(1 for row in profiles if row['team_id'] == team_id)}
             for team_id, (name, purpose, _members) in org_teams.items()]
    view = {'schema': 1, 'at': time.time(), 'profiles': profiles, 'teams': teams,
            'available': False, 'code': None, 'error': None, 'live': None,
            'source': 'NEXUS state recording (read-only)'}
    if not (Path(state_dir) / 'state.db').is_file():
        view['code'], view['error'] = 'no-state-db', 'NEXUS 상태 기록이 없습니다'
        return view
    state = None
    try:
        from .office_data import ReadOnlyState, snapshot
        try:
            state = ReadOnlyState(state_dir)
        except Exception as exc:  # a locked state file must not break the board
            view['code'] = 'state-open-error'
            view['error'] = 'NEXUS 상태 기록을 열지 못했습니다: ' + type(exc).__name__
            return view
        try:
            view['live'] = snapshot(state, executions=executions)
        except Exception as exc:
            view['code'] = 'state-query-error'
            view['error'] = 'NEXUS 상태 기록을 읽지 못했습니다: ' + type(exc).__name__
            return view
    finally:
        if state is not None:
            state.close()
    view['code'] = 'ok'
    view['available'] = True
    return view


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # Windows SO_REUSEADDR lets a second build bind one port, so the browser
    # is routed to an older server whose routes differ. Bind exclusively and
    # refuse the duplicate instead of sharing the port.
    allow_reuse_address = False


class _Handler(BaseHTTPRequestHandler):
    server_version = 'NEXUS-BOARD'
    sys_version = ''

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *args):
        pass  # No request content or paths in logs.

    def _headers(self, code, length, content_type, cache='no-store', filename=None):
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(length))
        self.send_header('Cache-Control', cache)
        if filename:
            # A fixed header; the path is never copied into it.
            self.send_header('Content-Disposition', 'attachment')
            self.send_header('X-Content-SHA256', filename)
        self.send_header('X-Nexus-Board', str(BOARD_VERSION))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header(
            'Content-Security-Policy',
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header('Connection', 'close')
        self.end_headers()

    def _send(self, code, body, content_type, cache='no-store', filename=None):
        self._headers(code, len(body), content_type, cache, filename)
        if self.command != 'HEAD':
            self.wfile.write(body)

    def _json(self, code, value):
        body = json.dumps(value, ensure_ascii=False).encode('utf-8')
        self._send(code, body, 'application/json; charset=utf-8')

    def _not_found(self):
        self._send(404, '요청한 파일이 없습니다.'.encode('utf-8'), 'text/plain; charset=utf-8')

    def _path(self):
        parts = urlsplit(self.path)
        if parts.scheme or parts.netloc or parts.fragment:
            raise Invalid({'path': '요청 경로가 올바르지 않습니다'})
        raw = unquote(parts.path)
        if '\\' in raw or '\x00' in raw or any(part == '..' for part in raw.split('/')):
            raise Invalid({'path': '경로 이동은 허용되지 않습니다'})
        return raw, parts.query

    def _guard(self):
        """Loopback host, same-origin writes, no cross-site fetches."""
        port = self.server.server_port
        hosts = {f'127.0.0.1:{port}', f'localhost:{port}'}
        host = self.headers.get_all('Host', [])
        if self.client_address[0] != '127.0.0.1' or len(host) != 1 or host[0] not in hosts:
            self._json(403, {'error': '로컬 호스트 요청만 허용합니다'})
            return False
        origins = self.headers.get_all('Origin', [])
        if origins and any(origin not in {f'http://{host}' for host in hosts} for origin in origins):
            self._json(403, {'error': '다른 출처의 요청은 허용하지 않습니다'})
            return False
        if self.headers.get('Sec-Fetch-Site') not in (None, 'none', 'same-origin'):
            self._json(403, {'error': '다른 사이트에서 보낸 요청은 허용하지 않습니다'})
            return False
        return True

    def _body(self):
        if self.headers.get('Transfer-Encoding'):
            raise Invalid({'body': 'Transfer-Encoding은 지원하지 않습니다'})
        lengths = self.headers.get_all('Content-Length', [])
        if len(lengths) != 1:
            raise Invalid({'body': 'Content-Length가 하나 필요합니다'})
        try:
            length = int(lengths[0])
        except ValueError as exc:
            raise Invalid({'body': 'Content-Length가 올바르지 않습니다'}) from exc
        if not 2 <= length <= BODY_LIMIT:
            raise Invalid({'body': f'요청 본문은 2~{BODY_LIMIT}바이트여야 합니다'})
        if self.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
            raise Invalid({'body': 'application/json 형식이 필요합니다'})
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise Invalid({'body': '요청 본문을 끝까지 읽지 못했습니다'})
        try:
            return json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, ValueError) as exc:
            raise Invalid({'body': 'JSON 본문을 해석할 수 없습니다'}) from exc

    def _static(self, path):
        if path in ('/', '/index.html'):
            path = '/index.html'
        suffix = Path(path).suffix.lower()
        if suffix not in STATIC_TYPES:
            return self._not_found()
        target = (self.server.assets / path.lstrip('/')).resolve()
        if not target.is_relative_to(self.server.assets) or not target.is_file():
            return self._not_found()
        body = target.read_bytes()
        self._send(200, body, STATIC_TYPES[suffix], cache='no-cache')

    def _dispatch(self):
        if not self._guard():
            return
        try:
            path, query = self._path()
            board = self.server.board
            if self.command in ('GET', 'HEAD'):
                if path == '/api/health':
                    if query:
                        raise Invalid({'path': 'API는 쿼리 문자열을 받지 않습니다'})
                    return self._json(200, {'board': BOARD_NAME, 'version': BOARD_VERSION,
                                            'pid': os.getpid(),
                                            'started': self.server.started})
                if path == '/api/tasks':
                    if query:
                        raise Invalid({'path': 'API는 쿼리 문자열을 받지 않습니다'})
                    return self._json(200, board.snapshot())
                if path == '/api/compute':
                    if query:
                        raise Invalid({'path': 'API는 쿼리 문자열을 받지 않습니다'})
                    bridge = getattr(self.server, 'bridge', None)
                    manager = getattr(bridge, 'compute', None)
                    if manager is None:
                        from .compute import ComputeManager
                        manager = ComputeManager()
                    manager.refresh()
                    return self._json(200, manager.status())
                if path == '/api/office':
                    if query:
                        raise Invalid({'path': 'API는 쿼리 문자열을 받지 않습니다'})
                    return self._json(200, office_view(self.server.state_dir,
                                                        executions=self.server.board.executions()))
                if path == '/api/execution-events':
                    if query:
                        raise Invalid({'path': 'API는 쿼리 문자열을 받지 않습니다'})
                    return self._json(200, {'events': board.events()})
                match = FILES_ROUTE.fullmatch(path)
                if match:
                    if query:
                        raise Invalid({'path': 'API는 쿼리 문자열을 받지 않습니다'})
                    return self._files(int(match.group(1)), match.group(2))
                if path.startswith('/api/'):
                    return self._json(404, {'error': '없는 API 경로입니다'})
                return self._static(path)
            if path == '/api/tasks' and self.command == 'POST':
                keys = self.headers.get_all('Idempotency-Key', [])
                if len(keys) > 1:
                    raise Invalid({'Idempotency-Key': '헤더는 하나만 허용합니다'})
                key = keys[0] if keys else None
                if key is not None and not re.fullmatch(r'[A-Za-z0-9_-]{16,64}', key):
                    raise Invalid({'Idempotency-Key': '16~64자 영문·숫자·-_만 허용합니다'})
                fields = clean(self._body())
                fingerprint = json.dumps(fields, sort_keys=True,
                                         ensure_ascii=False)
                # One transaction stores the task, its key and its delivery.
                task, replayed, execution = board.register(fields, key,
                                                           fingerprint)
                if replayed:
                    return self._json(200, {'task': task,
                                            'execution': execution,
                                            'replayed': True})
                if execution is not None and self.server.bridge is not None:
                    self.server.bridge.wake()
                return self._json(201, {'task': task, 'execution': execution})
            match = REWORK_ROUTE.fullmatch(path)
            if match and self.command == 'POST':
                ident = int(match.group(1))
                body = self._body()
                if not isinstance(body, dict) or set(body) - {'reason'}:
                    raise Invalid({'body': '허용되지 않은 항목이 있습니다'})
                queued = board.request_rework(ident, body.get('reason', ''))
                if queued is None:
                    raise KeyError('업무를 찾을 수 없습니다')
                if queued['outbox']['operation'] == 'rework' \
                        and self.server.bridge is not None:
                    self.server.bridge.wake()
                return self._json(200, {'task': board.get(ident),
                                        'execution': queued})
            match = PLAN_ROUTE.fullmatch(path)
            if match and self.command == 'POST':
                ident = int(match.group(1))
                body = self._body()
                if not isinstance(body, dict) or set(body) != {'hash'} \
                        or not isinstance(body['hash'], str) \
                        or not HASH.fullmatch(body['hash']):
                    raise Invalid({'hash': '승인할 계획의 해시 64자리가 필요합니다'})
                queued = board.request_plan(ident, body['hash'])
                if queued is None:
                    raise KeyError('업무를 찾을 수 없습니다')
                if self.server.bridge is not None:
                    self.server.bridge.wake()
                return self._json(200, {'task': board.get(ident),
                                        'execution': queued})
            match = RETRY_ROUTE.fullmatch(path)
            if match and self.command == 'POST':
                ident = int(match.group(1))
                lengths = self.headers.get_all('Content-Length', [])
                body = {} if lengths == ['0'] else self._body()
                if not isinstance(body, dict) or set(body):
                    raise Invalid({'body': '허용되지 않은 항목이 있습니다'})
                queued = board.retry_blocked(ident)
                if queued is None:
                    raise KeyError('업무를 찾을 수 없습니다')
                if self.server.bridge is not None:
                    self.server.bridge.wake()
                return self._json(200, {'task': board.get(ident),
                                        'execution': queued})
            match = CANCEL_ROUTE.fullmatch(path)
            if match and self.command == 'POST':
                ident = int(match.group(1))
                lengths = self.headers.get_all('Content-Length', [])
                body = {} if lengths == ['0'] else self._body()
                if not isinstance(body, dict) or set(body) - {'reason'}:
                    raise Invalid({'body': '허용되지 않은 항목이 있습니다'})
                reason = body.get('reason', CANCELLED)
                if not isinstance(reason, str) or not reason.strip() \
                        or len(reason) > 300:
                    raise Invalid({'reason': '취소 사유는 1~300자 문자열이어야 합니다'})
                result = board.cancel(ident, reason.strip())
                if result is None:
                    raise KeyError('업무를 찾을 수 없습니다')
                if result['requested'] and self.server.bridge is not None:
                    self.server.bridge.wake()
                return self._json(200, {'task': board.get(ident),
                                        'execution': board.execution(ident),
                                        'cancel': result})
            match = TASK_ROUTE.fullmatch(path)
            if match:
                ident = int(match.group(1))
                if self.command == 'PUT':
                    return self._json(200, {'task': board.update(ident, clean(self._body()))})
                if self.command == 'PATCH':
                    fields = clean(self._body(), partial=True)
                    task = board.patch(ident, fields)
                    accepted = None
                    if fields.get('status') == '완료':
                        execution = board.execution(ident)
                        if (execution and execution['state'] == 'blocked'
                                and execution['engine_status'] == 'REVIEW_REQUIRED'):
                            # A reviewed result is finished only when the
                            # engine accepts the exact hash it produced.
                            accepted = board.request_accept(ident)
                            if self.server.bridge is not None:
                                self.server.bridge.wake()
                    return self._json(200, {'task': task,
                                            'accept_queued': bool(accepted),
                                            'execution': accepted})
                if self.command == 'DELETE':
                    return self._json(200, board.delete(ident))
            return self._json(404, {'error': '없는 API 경로입니다'})
        except Invalid as exc:
            self._json(400, {'error': str(exc), 'fields': exc.fields})
        except Conflict as exc:
            self._json(409, {'error': str(exc)})
        except KeyError as exc:
            self._json(404, {'error': str(exc.args[0])})
        except sqlite3.Error:
            self._json(500, {'error': 'SQLite 저장소 오류가 발생했습니다'})
        except Exception:
            self._json(500, {'error': '요청을 처리하지 못했습니다'})

    def _files(self, ident, raw=None):
        """List or download the result files the engine pinned for one task.

        Only a path that is already in the execution record can be read, so the
        route never becomes a general file browser. The resolved target must
        stay inside the workspace as well.
        """
        execution = self.server.board.execution(ident)
        if execution is None:
            raise KeyError('업무를 찾을 수 없습니다')
        files = execution.get('files') or []
        workspace = self.server.workspace
        hashes = execution.get('hashes') or {}
        revision = execution.get('result_hash')
        from .board_engine import read_task
        from .results import check_manifest, collaboration_preview
        child = None
        engine = read_task(self.server.state_dir, execution.get('nexus_id'))
        try:
            if files:
                if (execution.get('nexus_id') and engine is None
                        and (revision or execution.get('engine_status') in
                             ('BLOCKED', 'FAILED', 'REVIEW_REQUIRED', 'COMPLETED'))):
                    raise Blocked('보드와 연결된 실행 기록 누락')
                if len(files) != len(hashes) or set(files) != set(hashes):
                    raise Blocked('보드 파일과 해시 목록 불일치')
                # 실행 전 파일 목록에는 아직 승인 리비전이 없을 수 있다.
                if revision is None and engine and (engine.get('workforce') or {}).get('kind') == 'collaboration':
                    child = collaboration_preview(ident, execution, engine, workspace)
                elif revision or engine or execution.get('engine_status') in ('REVIEW_REQUIRED', 'COMPLETED'):
                    check_manifest(hashes, revision, engine=engine)
        except Blocked as exc:
            return self._json(409, {'error': str(exc)})
        if raw is None:
            rows = []
            for relative in files:
                target = (workspace / relative).resolve()
                ok = target.is_relative_to(workspace) and target.is_file()
                actual = None
                if ok:
                    try:
                        with target.open('rb') as stream:
                            actual = hashlib.file_digest(stream, 'sha256').hexdigest()
                    except OSError:
                        ok = False
                rows.append({'path': relative, 'sha256': hashes.get(relative),
                             'bytes': target.stat().st_size if ok else None,
                             'available': ok and actual == hashes.get(relative)})
            return self._json(200, {'task': ident, 'result_hash': revision, 'files': rows,
                                    **({'child': child} if child else {})})
        if raw not in files:
            raise KeyError('업무 결과물 목록에 없는 파일입니다')
        target = (workspace / raw).resolve()
        if not target.is_relative_to(workspace) or not target.is_file():
            raise KeyError('결과 파일이 없습니다')
        content_type = STATIC_TYPES.get(target.suffix.lower(),
                                        'application/octet-stream')
        data = target.read_bytes()
        actual = hashlib.sha256(data).hexdigest()
        if actual != hashes.get(raw):
            return self._json(409, {'error': '검수 후 파일 변경 또는 SHA256 누락'})
        self._send(200, data, content_type, filename=actual)

    def do_GET(self):
        self._dispatch()

    def do_HEAD(self):
        self._dispatch()

    def do_POST(self):
        self._dispatch()

    def do_PUT(self):
        self._dispatch()

    def do_PATCH(self):
        self._dispatch()

    def do_DELETE(self):
        self._dispatch()

    def do_OPTIONS(self):
        self._json(405, {'error': 'CORS를 지원하지 않습니다'})


def default_db():
    return ROOT / '.nexus' / 'task-board' / 'board.db'


def make_server(db_path=None, port=0, assets=None, state_dir=None, workspace=None):
    """Loopback-only server. Port 0 lets the OS pick a free port for tests."""
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError('포트 번호가 올바르지 않습니다')
    if port:
        owner = probe_port(port)
        if owner is not None:
            raise PortInUse(port, owner)
    server = _Server(('127.0.0.1', port), _Handler)
    server.board = Board(db_path or default_db())
    server.bridge = None  # main attaches the engine bridge; tests never do
    server.assets = Path(assets or ASSETS).resolve()
    server.state_dir = Path(state_dir or (ROOT / defaults()['state']))
    server.workspace = Path(workspace or (ROOT / defaults()['workspace'])).resolve()
    server.started = time.time()
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description='NEXUS 픽셀 사무실 업무 보드 (로컬 전용)')
    parser.add_argument('--db', help='SQLite 파일 경로 (기본: .nexus/task-board/board.db)')
    parser.add_argument('--port', type=int, default=8770)
    parser.add_argument('--state', help='NEXUS 상태 디렉터리 (기본: .nexus)')
    parser.add_argument('--open', action='store_true', help='시작 후 기본 브라우저를 엽니다')
    parser.add_argument('--no-run', action='store_true',
                        help='업무 보드만 열고 실행 엔진은 시작하지 않습니다')
    parser.add_argument('--status', action='store_true', help='실행 상태만 확인하고 종료합니다')
    args = parser.parse_args(argv)
    db_path = Path(args.db) if args.db else default_db()
    state_dir = Path(args.state) if args.state else ROOT / defaults()['state']
    if args.status:
        for line in status_lines(args.port, db_path, state_dir):
            print(line, flush=True)
        info = probe_port(args.port)
        return 0 if info and info.get('board') == BOARD_NAME else 1
    try:
        server = make_server(args.db, args.port, state_dir=args.state,
                             workspace=ROOT / defaults()['workspace'])
    except PortInUse as exc:
        if exc.same_board:
            print(f'이미 실행 중입니다: http://127.0.0.1:{exc.port}/ '
                  f'({port_owner_text(exc.info)})', flush=True)
            print('중복 실행하지 않았습니다. 열려 있는 화면을 그대로 쓰면 됩니다.', flush=True)
            if args.open:
                webbrowser.open(f'http://127.0.0.1:{exc.port}/')
            return 0
        print(f'{exc.port} 포트를 다른 서버가 사용 중입니다: {port_owner_text(exc.info)}', flush=True)
        print('중복 실행을 막기 위해 새 서버를 시작하지 않았습니다.', flush=True)
        print('작업 관리자에서 기존 python.exe(NEXUS 업무 보드)를 정상 종료한 뒤 다시 실행하세요.', flush=True)
        print(f'이전 실행 기록은 {db_path}에 그대로 남아 있습니다.', flush=True)
        return 2
    bridge = None
    if not args.no_run:
        from .board_engine import Bridge, default_config
        try:
            config, problem = default_config(), None
        except Blocked as exc:
            config, problem = None, str(exc)
        bridge = Bridge(server.board, server.state_dir,
                        ROOT / defaults()['workspace'], config, problem=problem)
        server.bridge = bridge
        bridge.start()
        if problem:
            print('업무 실행 엔진을 시작할 수 없습니다: ' + problem, flush=True)
    print(f"픽셀 사무실 업무 보드: http://127.0.0.1:{server.server_port}", flush=True)
    print(f"저장소: {server.board.path}", flush=True)
    print(f"NEXUS 상태 기록: {server.state_dir}", flush=True)
    if bridge:
        print('대기 상태로 등록한 업무는 기존 NEXUS 실행 엔진으로 전달됩니다.', flush=True)
    if args.open:
        webbrowser.open(f'http://127.0.0.1:{server.server_port}/')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if bridge:
            bridge.close()
        server.server_close()
        server.board.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
