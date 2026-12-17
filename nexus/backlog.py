"""Durable work backlog: priorities, dependencies, leases and evidence checks.

The backlog is the long-run execution queue of NEXUS-AI. It is a separate
control-plane table (not the per-task state machine in `state.py`): one row per
unit of work, ordered by priority, gated by dependencies, claimed with a lease
so two agents never execute the same unit, and completed only when this module
can re-derive the acceptance evidence from disk.

State machine:
    TODO -> IN_PROGRESS -> TESTING -> REVIEW -> VERIFIED -> DONE
    BLOCKED isolates work whose retry budget is exhausted; `unblock` returns
    it to TODO with a fresh budget after a human decision. A lease that
    outlives its process is reclaimed by `_expire`, which also counts the
    attempt so crash loops cannot spin forever.

Every transition holds a single BEGIN IMMEDIATE transaction, so a second
process either waits or sees the committed state. Evidence is never trusted
on its own: artifact hashes are recomputed from the file, text checks are
re-read, and a claimed test run must be non-empty and failure-free.
"""
import hashlib
import json
import re
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .state import Blocked, canonical, digest, redact

STATUSES = ('TODO', 'IN_PROGRESS', 'TESTING', 'REVIEW', 'VERIFIED', 'DONE', 'BLOCKED')
SATISFIED = ('VERIFIED', 'DONE')
ACTIVE = ('IN_PROGRESS', 'TESTING')
MAX_BACKOFF = 7200
DEFAULT_MAX_ATTEMPTS = 3
CHECK_KINDS = ('test', 'artifact', 'text')
# A declared test check names a real unittest target, so verification can
# re-run it instead of trusting a count the submitter reported.
TEST_TARGET = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$')


def backoff(attempts):
    """Bounded exponential retry delay in seconds (30, 60, 120, ...)."""
    if type(attempts) is not int or attempts < 1:
        raise ValueError('attempts must be >= 1')
    return min(30 * 2 ** (attempts - 1), MAX_BACKOFF)


class Backlog:
    """Persistent, priority-ordered work queue with evidence-gated completion."""

    def __init__(self, store, *, per_agent=2):
        if type(per_agent) is not int or not 1 <= per_agent <= 32:
            raise ValueError('per_agent must be 1..32')
        self.store = store
        self.per_agent = per_agent
        with store.db:
            store.db.execute(
                'CREATE TABLE IF NOT EXISTS backlog(id TEXT PRIMARY KEY, data TEXT NOT NULL)')
            store.db.execute(
                'CREATE TABLE IF NOT EXISTS backlog_checkpoints('
                'task TEXT PRIMARY KEY, data TEXT NOT NULL)')

    # ------------------------------------------------------------------
    # Storage helpers. Mutations run inside one write transaction.
    # ------------------------------------------------------------------
    @contextmanager
    def _transaction(self):
        own = not self.store.db.in_transaction
        try:
            if own:
                self.store.db.execute('BEGIN IMMEDIATE')
            yield
            if own:
                self.store.db.commit()
        except BaseException:
            if own:
                self.store.db.rollback()
            raise

    def _load(self, ident):
        if not isinstance(ident, str) or not ident:
            raise Blocked('작업 ID가 필요합니다')
        row = self.store.db.execute('SELECT data FROM backlog WHERE id=?', (ident,)).fetchone()
        if not row:
            raise Blocked('알 수 없는 백로그 작업: ' + ident[:40])
        return json.loads(row[0])

    def _all(self):
        return [json.loads(row[0]) for row in
                self.store.db.execute('SELECT data FROM backlog ORDER BY rowid')]

    def _put(self, task):
        self.store.db.execute('INSERT OR REPLACE INTO backlog VALUES(?,?)',
                              (task['id'], canonical(task)))

    def _log(self, ident, kind, data):
        now = time.time()
        safe = canonical(redact(data))
        cur = self.store.db.execute('INSERT INTO events(at,task,kind,data) VALUES(?,?,?,?)',
                                    (now, 'backlog:' + ident, kind, safe))
        with (self.store.root / 'events.jsonl').open('a', encoding='utf-8') as f:
            f.write(canonical({'schema': 1, 'seq': cur.lastrowid, 'at': now,
                               'task': 'backlog:' + ident, 'kind': kind,
                               'data': json.loads(safe)}) + '\n')

    @staticmethod
    def _now(value):
        if value is None:
            return time.time()
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise Blocked('시각 값이 올바르지 않습니다')
        return float(value)

    # ------------------------------------------------------------------
    # Input validation.
    # ------------------------------------------------------------------
    @staticmethod
    def _validate_checks(checks):
        if not isinstance(checks, (list, tuple)) or not checks:
            raise Blocked('완료 조건(검사) 없이 작업을 추가할 수 없습니다')
        result, seen = [], set()
        for check in checks:
            if not isinstance(check, dict):
                raise Blocked('검사 기준은 객체여야 합니다')
            kind = check.get('kind')
            if kind not in CHECK_KINDS:
                raise Blocked('알 수 없는 검사 종류: ' + str(kind)[:30])
            item = {'kind': kind}
            # A check may name a registered execution handler that produces the
            # artifact/text itself; the worker refuses the check when the handler
            # is missing instead of trusting a hand-written claim.
            handler = check.get('handler')
            if handler is not None:
                if not isinstance(handler, str) or not TEST_TARGET.match(handler):
                    raise Blocked('실행 핸들러 이름은 식별자 형식이어야 합니다')
                item['handler'] = handler
            payload = check.get('input')
            if payload is not None:
                if not isinstance(payload, dict) or len(canonical(payload)) > 8000:
                    raise Blocked('검사 입력(input)은 8000자 이하의 객체여야 합니다')
                item['input'] = payload
            if kind == 'test':
                target = check.get('target')
                if target is not None:
                    if not isinstance(target, str) or not TEST_TARGET.match(target):
                        raise Blocked('test 검사 대상은 모듈.테스트 형식의 문자열이어야 합니다')
                    item['target'] = target
            if kind != 'test':
                path = check.get('path')
                if not isinstance(path, str) or not path:
                    raise Blocked(kind + ' 검사에는 상대 경로가 필요합니다')
                parsed = Path(path)
                if parsed.is_absolute() or any(part == '..' for part in parsed.parts):
                    raise Blocked('작업 폴더 밖 경로는 검사로 쓸 수 없습니다')
                item['path'] = path.replace('\\', '/')
            if kind == 'artifact':
                min_bytes = check.get('min_bytes')
                if min_bytes is not None:
                    if type(min_bytes) is not int or not 1 <= min_bytes <= 10_000_000:
                        raise Blocked('artifact 검사의 min_bytes는 1 이상 정수여야 합니다')
                    item['min_bytes'] = min_bytes
            if kind == 'text':
                expected = check.get('expected')
                contains = check.get('contains')
                min_chars = check.get('min_chars')
                if expected is not None:
                    if not isinstance(expected, str) or not expected:
                        raise Blocked('text 검사의 expected는 비어 있지 않은 문자열이어야 합니다')
                    item['expected'] = expected
                if contains is not None:
                    if (not isinstance(contains, (list, tuple))
                            or not 1 <= len(contains) <= 20
                            or any(not isinstance(value, str) or not 1 <= len(value) <= 200
                                   for value in contains)):
                        raise Blocked('text 검사의 contains는 1~20개의 1~200자 문자열이어야 합니다')
                    item['contains'] = list(contains)
                if min_chars is not None:
                    if type(min_chars) is not int or not 1 <= min_chars <= 1_000_000:
                        raise Blocked('text 검사의 min_chars는 1 이상 정수여야 합니다')
                    item['min_chars'] = min_chars
                if not any(key in item for key in ('expected', 'contains', 'min_chars')):
                    raise Blocked('text 검사에는 expected, contains, min_chars 중 하나가 필요합니다')
            key = canonical(item)
            if key not in seen:
                seen.add(key)
                result.append(item)
        return result

    def _path(self, relative):
        if not isinstance(relative, str) or not relative:
            raise Blocked('상대 경로가 필요합니다')
        parsed = Path(relative)
        if parsed.is_absolute() or any(part == '..' for part in parsed.parts):
            raise Blocked('작업 폴더 밖 경로는 읽을 수 없습니다')
        root = Path(self.store.root).resolve()
        target = (root / parsed).resolve()
        if target != root and root not in target.parents:
            raise Blocked('작업 폴더 밖 경로는 읽을 수 없습니다')
        return target

    def _read(self, relative):
        try:
            return self._path(relative).read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError):
            return None

    def _raw(self, relative):
        try:
            return self._path(relative).read_bytes()
        except OSError:
            return None

    # ------------------------------------------------------------------
    # Queue construction.
    # ------------------------------------------------------------------
    def add(self, title, *, priority=5, depends_on=(), checks=({'kind': 'test'},),
            max_attempts=DEFAULT_MAX_ATTEMPTS, now=None):
        if not isinstance(title, str) or not title.strip() or len(title) > 500:
            raise Blocked('작업 제목은 1~500자여야 합니다')
        if type(priority) is not int or not 1 <= priority <= 9:
            raise Blocked('우선순위는 1(높음)~9(낮음) 정수여야 합니다')
        if type(max_attempts) is not int or not 1 <= max_attempts <= 9:
            raise Blocked('재시도 한도는 1~9회여야 합니다')
        required = self._validate_checks(checks)
        deps = []
        for dep in depends_on or ():
            if not isinstance(dep, str) or not dep:
                raise Blocked('의존성 ID는 문자열이어야 합니다')
            if dep not in deps:
                deps.append(dep)
        moment = self._now(now)
        if isinstance(depends_on, str):
            raise Blocked('의존성은 ID 목록이어야 합니다')
        ident = uuid.uuid4().hex
        task = {'id': ident, 'title': title.strip(), 'priority': priority,
                'status': 'TODO', 'depends_on': deps, 'required_checks': required,
                'max_attempts': max_attempts, 'attempts': 0, 'owner': None,
                'lease_until': 0, 'retry_after': 0.0, 'created_at': moment,
                'updated_at': moment, 'blocked_reason': None, 'evidence': None,
                'evidence_errors': None, 'rejection_reason': None,
                'verified_by': None, 'started_at': None}
        with self._transaction():
            for dep in deps:
                self._load(dep)
            self._put(task)
            self._log(ident, 'backlog_added', {'title': task['title'], 'priority': priority,
                                               'depends_on': deps})
        return ident

    def task(self, ident):
        return self._load(ident)

    def tasks(self):
        return self._all()

    # ------------------------------------------------------------------
    # Selection, leases and crash recovery.
    # ------------------------------------------------------------------
    def _ready(self, moment):
        by_id = {task['id']: task for task in self._all()}
        ready = []
        for task in by_id.values():
            if task['status'] != 'TODO':
                continue
            if task.get('retry_after', 0.0) > moment:
                continue
            if any(by_id[dep]['status'] not in SATISFIED
                   for dep in task.get('depends_on', []) if dep in by_id):
                continue
            ready.append(task)
        return sorted(ready, key=lambda t: (t.get('priority', 5),
                                            t.get('created_at', 0.0), t['id']))

    def next_ready(self, now=None):
        moment = self._now(now)
        with self._transaction():
            self._expire(moment)
            ready = self._ready(moment)
        return ready[0] if ready else None

    def ready(self, now=None):
        """Every currently ready task in selection order, not just the first."""
        moment = self._now(now)
        with self._transaction():
            self._expire(moment)
            return self._ready(moment)

    def _active_count(self, agent):
        return sum(1 for task in self._all()
                   if task['status'] in ACTIVE and task.get('owner') == agent)

    def _expire(self, moment):
        expired = []
        for task in self._all():
            if task['status'] not in ACTIVE:
                continue
            lease = task.get('lease_until') or 0
            if not lease or lease > moment:
                continue
            attempts = task.get('attempts', 0) + 1
            task.update(attempts=attempts, owner=None, lease_until=0, lease_id=None,
                        updated_at=moment)
            if attempts >= task.get('max_attempts', DEFAULT_MAX_ATTEMPTS):
                task.update(status='BLOCKED',
                            blocked_reason='잠금 만료가 반복되어 작업을 격리했습니다')
                self._log(task['id'], 'backlog_isolated',
                          {'attempts': attempts, 'reason': 'lease expired'})
            else:
                task.update(status='TODO', retry_after=moment + backoff(attempts))
                self._log(task['id'], 'backlog_lease_expired',
                          {'attempts': attempts, 'retry_after': task['retry_after']})
            self._put(task)
            expired.append(task['id'])
        return expired

    def expire(self, now=None):
        moment = self._now(now)
        with self._transaction():
            return self._expire(moment)

    def claim(self, ident, agent, *, ttl=900, now=None):
        if not isinstance(agent, str) or not agent.strip() or len(agent) > 100:
            raise Blocked('담당자 이름은 1~100자여야 합니다')
        if type(ttl) is not int or not 60 <= ttl <= 86400:
            raise Blocked('작업 잠금 시간은 60~86400초여야 합니다')
        moment = self._now(now)
        with self._transaction():
            self._expire(moment)
            task = self._load(ident)
            if task['status'] != 'TODO':
                raise Blocked('대기(TODO) 상태의 작업만 잠글 수 있습니다: ' + task['status'])
            for dep in task.get('depends_on', []):
                if self._load(dep)['status'] not in SATISFIED:
                    raise Blocked('선행 작업이 끝나지 않았습니다: ' + dep[:12])
            if task.get('retry_after', 0.0) > moment:
                raise Blocked('재시도 대기 중입니다: 남은 대기 ' +
                              str(round(task['retry_after'] - moment, 1)) + '초')
            if self._active_count(agent) >= self.per_agent:
                raise Blocked('에이전트 동시 업무 한도(' + str(self.per_agent) + ')에 도달했습니다')
            task.update(status='IN_PROGRESS', owner=agent, lease_until=moment + ttl,
                        lease_id=uuid.uuid4().hex, started_at=moment,
                        updated_at=moment)
            self._put(task)
            self._log(ident, 'backlog_claimed',
                      {'agent': agent, 'ttl': ttl, 'lease_until': task['lease_until'],
                       'lease_id': task['lease_id']})
        return self.task(ident)

    def claim_next(self, agent, *, ttl=900, now=None):
        moment = self._now(now)
        claimed = None
        with self._transaction():
            self._expire(moment)
            if self._active_count(agent) < self.per_agent:
                ready = self._ready(moment)
                if ready:
                    task = ready[0]
                    task.update(status='IN_PROGRESS', owner=agent,
                                lease_until=moment + ttl, lease_id=uuid.uuid4().hex,
                                started_at=moment, updated_at=moment)
                    self._put(task)
                    self._log(task['id'], 'backlog_claimed',
                              {'agent': agent, 'ttl': ttl, 'selected': 'priority',
                               'lease_id': task['lease_id']})
                    claimed = dict(task)
        return self.task(claimed['id']) if claimed else None

    def _assert_owner(self, task, agent, lease):
        """Fence a stale worker: a superseded lease can never act on the task."""
        if task.get('owner') != agent:
            raise Blocked('담당자 본인만 이 작업을 갱신할 수 있습니다')
        if lease is not None and task.get('lease_id') != lease:
            raise Blocked('이전 작업자의 결과는 제출할 수 없습니다: 잠금 소유권이 없습니다')

    def heartbeat(self, ident, agent, *, ttl=900, lease=None, now=None):
        if type(ttl) is not int or not 60 <= ttl <= 86400:
            raise Blocked('작업 잠금 갱신 시간은 60~86400초여야 합니다')
        moment = self._now(now)
        with self._transaction():
            task = self._load(ident)
            if task['status'] not in ACTIVE:
                raise Blocked('실행 중 작업만 잠금을 갱신할 수 있습니다')
            self._assert_owner(task, agent, lease)
            task.update(lease_until=moment + ttl, updated_at=moment)
            self._put(task)
        return self.task(ident)

    # ------------------------------------------------------------------
    # Hand-off and evidence-gated completion.
    # ------------------------------------------------------------------
    def submit(self, ident, agent, *, lease=None, now=None):
        moment = self._now(now)
        with self._transaction():
            task = self._load(ident)
            if task['status'] != 'IN_PROGRESS':
                raise Blocked('작업 담당자만 결과를 제출할 수 있습니다')
            self._assert_owner(task, agent, lease)
            task.update(status='TESTING', updated_at=moment)
            self._put(task)
        return self.task(ident)

    def request_review(self, ident, agent, *, lease=None, now=None):
        moment = self._now(now)
        with self._transaction():
            task = self._load(ident)
            if task['status'] != 'TESTING':
                raise Blocked('테스트 제출 상태에서만 검토를 요청할 수 있습니다')
            self._assert_owner(task, agent, lease)
            task.update(status='REVIEW', lease_until=0, lease_id=None, updated_at=moment)
            self._put(task)
            self._log(ident, 'backlog_review_requested', {'agent': agent})
        return self.task(ident)

    def _run_target(self, target):
        """Run one declared unittest target here; no caller supplies the result."""
        started = time.time()
        try:
            # The declared targets live in the repository, not in the run's
            # artifact folder, so run them from the project root.
            project = Path(__file__).resolve().parents[1]
            proc = subprocess.run([sys.executable, '-m', 'unittest', target],
                                  cwd=str(project), capture_output=True,
                                  text=True, timeout=900)
        except (OSError, subprocess.SubprocessError):
            return {'target': target, 'exit_code': None, 'run': 0, 'failed': 1,
                    'seconds': round(time.time() - started, 2), 'output': ''}
        output = ((proc.stdout or '') + (proc.stderr or '')).strip()
        match = re.search(r'Ran (\d+) tests?', output)
        run = int(match.group(1)) if match else 0
        failed = 0
        if proc.returncode != 0:
            counts = re.findall(r'(?:failures|errors)=(\d+)', output)
            failed = max(1, sum(int(value) for value in counts))
        return {'target': target, 'exit_code': proc.returncode, 'run': run,
                'failed': failed, 'seconds': round(time.time() - started, 2),
                'output': output[-2000:]}

    def _inspect(self, task, evidence, *, run_targets=True):
        """Return (problems, reruns); a declared test is executed here."""
        if not isinstance(evidence, dict):
            return ['완료 증거가 없습니다'], []
        tests = evidence.get('tests')
        claims = evidence.get('checks')
        claims = claims if isinstance(claims, list) else []
        by_key = {}
        for claim in claims:
            if isinstance(claim, dict):
                by_key[(claim.get('kind'), claim.get('path'))] = claim
        problems, reruns = [], []
        for check in task.get('required_checks') or []:
            kind = check['kind']
            if kind == 'test':
                target = check.get('target')
                if target and run_targets:
                    # A declared target is never trusted on the submitter's word:
                    # it is executed here and must pass for real.
                    result = self._run_target(target)
                    reruns.append(result)
                    if result['exit_code'] != 0:
                        problems.append('선언한 테스트 재실행 실패: ' + target)
                    elif result['run'] <= 0:
                        problems.append('선언한 테스트가 실제로 실행되지 않았습니다: ' + target)
                    elif result['failed']:
                        problems.append('재실행한 테스트 실패가 남아 있습니다: ' + target)
                elif not isinstance(tests, dict):
                    problems.append('테스트 실행 증거 없음')
                elif type(tests.get('run')) is not int or tests['run'] <= 0:
                    problems.append('실제로 실행된 테스트가 없습니다')
                elif type(tests.get('failed')) is not int or tests['failed'] != 0:
                    problems.append('테스트 실패가 남아 있습니다')
            elif kind == 'artifact':
                claim = by_key.get((kind, check['path']))
                if not claim or not isinstance(claim.get('sha256'), str):
                    problems.append('결과물 해시 증거 없음: ' + check['path'])
                    continue
                raw = self._raw(check['path'])
                if raw is None:
                    problems.append('결과물 파일 없음: ' + check['path'])
                    continue
                if not raw.strip():
                    problems.append('결과물이 비어 있습니다: ' + check['path'])
                    continue
                # Binary artifacts hash raw bytes; existing text artifacts were
                # recorded as the digest of their decoded text, so both pass.
                candidates = {hashlib.sha256(raw).hexdigest()}
                try:
                    candidates.add(digest(raw.decode('utf-8')))
                except UnicodeDecodeError:
                    pass
                if claim['sha256'] not in candidates:
                    problems.append('결과물 해시 불일치: ' + check['path'])
                elif check.get('min_bytes') and len(raw) < check['min_bytes']:
                    problems.append('결과물이 최소 크기(' + str(check['min_bytes']) +
                                    '바이트)에 못 미칩니다: ' + check['path'])
            elif kind == 'text':
                text = self._read(check['path'])
                if text is None:
                    problems.append('검사 파일 없음: ' + check['path'])
                elif not text.strip():
                    problems.append('검사 파일이 비어 있습니다: ' + check['path'])
                elif 'expected' in check and text != check['expected']:
                    problems.append('파일 내용 불일치: ' + check['path'])
                else:
                    missing = [value for value in check.get('contains') or []
                               if value not in text]
                    if missing:
                        problems.append('필수 내용 누락: ' + check['path'] + ' — ' +
                                        ', '.join(missing[:3]))
                    elif check.get('min_chars') and len(text.strip()) < check['min_chars']:
                        problems.append('내용이 최소 길이(' + str(check['min_chars']) +
                                        '자)에 못 미칩니다: ' + check['path'])
        return problems, reruns

    def verify(self, ident, evidence, *, reviewer, now=None):
        """Independent QA gate; re-derives evidence from disk, never trusts it."""
        if not isinstance(reviewer, str) or not reviewer.strip() or len(reviewer) > 100:
            raise Blocked('검증자 이름은 1~100자여야 합니다')
        moment = self._now(now)
        problems = []
        task = self._load(ident)
        if task['status'] != 'REVIEW':
            raise Blocked('검토 대기(REVIEW) 상태만 완료 검증할 수 있습니다')
        if task.get('owner') and reviewer == task['owner']:
            raise Blocked('작업 담당자와 다른 독립 검증자가 필요합니다')
        # Re-derivation runs before the write transaction: a declared test can
        # take minutes and must never hold the queue's write lock.
        problems, reruns = self._inspect(task, evidence)
        record = dict(evidence) if isinstance(evidence, dict) else {}
        if reruns:
            record['reruns'] = reruns
        with self._transaction():
            task = self._load(ident)
            if task['status'] != 'REVIEW':
                raise Blocked('검토 대기(REVIEW) 상태만 완료 검증할 수 있습니다')
            if problems:
                attempts = task.get('attempts', 0) + 1
                task.update(attempts=attempts, evidence_errors=problems,
                            owner=None, lease_until=0, updated_at=moment)
                if attempts >= task.get('max_attempts', DEFAULT_MAX_ATTEMPTS):
                    task.update(status='BLOCKED',
                                blocked_reason='완료 검증 실패가 반복되어 격리했습니다')
                    self._log(ident, 'backlog_isolated',
                              {'attempts': attempts, 'reason': 'verification'})
                else:
                    task.update(status='TODO', retry_after=moment + backoff(attempts))
                self._put(task)
                self._log(ident, 'backlog_verification_rejected',
                          {'problems': problems[:8], 'attempts': attempts})
            else:
                task.update(status='VERIFIED', evidence=redact(record),
                            evidence_errors=None, verified_by=reviewer,
                            verified_at=moment, lease_until=0, lease_id=None,
                            updated_at=moment)
                self._put(task)
                self._log(ident, 'backlog_verified', {'reviewer': reviewer})
        if problems:
            raise Blocked('완료 검증 실패: 허위 또는 불충분한 완료 보고 — ' +
                          '; '.join(problems[:4]))
        return self.task(ident)

    def complete(self, ident, *, now=None):
        moment = self._now(now)
        with self._transaction():
            task = self._load(ident)
            if task['status'] != 'VERIFIED':
                raise Blocked('검증(VERIFIED)된 작업만 완료할 수 있습니다')
            task.update(status='DONE', updated_at=moment)
            self._put(task)
            self._log(ident, 'backlog_done', {'verified_by': task.get('verified_by')})
        return self.task(ident)

    def reject(self, ident, reason, *, lease=None, now=None):
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
            raise Blocked('반려 사유는 1~2000자여야 합니다')
        moment = self._now(now)
        with self._transaction():
            task = self._load(ident)
            if task['status'] not in ('IN_PROGRESS', 'TESTING', 'REVIEW'):
                raise Blocked('실행/검토 중 작업만 반려할 수 있습니다')
            if lease is not None and task.get('lease_id') != lease:
                raise Blocked('이전 작업자의 결과는 반려할 수 없습니다: 잠금 소유권이 없습니다')
            attempts = task.get('attempts', 0) + 1
            task.update(attempts=attempts, owner=None, lease_until=0,
                        rejection_reason=reason[:1000], updated_at=moment)
            if attempts >= task.get('max_attempts', DEFAULT_MAX_ATTEMPTS):
                task.update(status='BLOCKED',
                            blocked_reason='재시도 한도 소진: ' + reason[:500])
                self._log(ident, 'backlog_isolated',
                          {'attempts': attempts, 'reason': 'rejected'})
            else:
                task.update(status='TODO', retry_after=moment + backoff(attempts))
                self._log(ident, 'backlog_rejected',
                          {'attempts': attempts, 'reason': reason[:500]})
            self._put(task)
        return self.task(ident)

    def block(self, ident, reason, *, now=None):
        if not isinstance(reason, str) or not reason.strip():
            raise Blocked('차단 사유가 필요합니다')
        moment = self._now(now)
        with self._transaction():
            task = self._load(ident)
            if task['status'] in ('DONE', 'VERIFIED'):
                raise Blocked('이미 끝난 작업은 차단할 수 없습니다')
            task.update(status='BLOCKED', blocked_reason=reason[:2000],
                        owner=None, lease_until=0, lease_id=None, updated_at=moment)
            self._put(task)
            self._log(ident, 'backlog_blocked', {'reason': reason[:500]})
        return self.task(ident)

    def unblock(self, ident, *, now=None):
        moment = self._now(now)
        with self._transaction():
            task = self._load(ident)
            if task['status'] != 'BLOCKED':
                raise Blocked('차단(BLOCKED) 상태의 작업만 해제할 수 있습니다')
            task.update(status='TODO', attempts=0, retry_after=moment,
                        blocked_reason=None, evidence_errors=None,
                        updated_at=moment)
            self._put(task)
            self._log(ident, 'backlog_unblocked', {'previous': 'human decision'})
        return self.task(ident)

    def defer(self, ident, agent, reason, *, lease=None, now=None):
        """Return claimed work to TODO without spending its retry budget."""
        if not isinstance(reason, str) or not reason.strip():
            raise Blocked('보류 사유가 필요합니다')
        moment = self._now(now)
        with self._transaction():
            task = self._load(ident)
            if task['status'] not in ACTIVE:
                raise Blocked('본인이 잠근 작업만 보류할 수 있습니다')
            self._assert_owner(task, agent, lease)
            task.update(status='TODO', owner=None, lease_until=0, lease_id=None,
                        retry_after=moment, deferred_reason=reason[:500],
                        updated_at=moment)
            self._put(task)
            self._log(ident, 'backlog_deferred', {'reason': reason[:300]})
        return self.task(ident)

    def checkpoint(self, ident, data, *, now=None):
        """Persist intermediate progress so a later failure loses nothing."""
        if not isinstance(data, dict) or not data:
            raise Blocked('체크포인트는 비어 있지 않은 객체여야 합니다')
        moment = self._now(now)
        with self._transaction():
            task = self._load(ident)
            if task['status'] in ('VERIFIED', 'DONE'):
                raise Blocked('이미 끝난 작업에는 체크포인트를 남길 수 없습니다')
            payload = canonical({'task': ident, 'at': moment,
                                 'status': task['status'], 'data': redact(data)})
            self.store.db.execute(
                'INSERT OR REPLACE INTO backlog_checkpoints VALUES(?,?)', (ident, payload))
            task.update(checkpoint={'at': moment, 'status': task['status'],
                                    'keys': sorted(data)[:20]}, updated_at=moment)
            self._put(task)
            self._log(ident, 'backlog_checkpointed', {'keys': sorted(data)[:20]})
        return self.checkpoint_of(ident)

    def checkpoint_of(self, ident):
        row = self.store.db.execute(
            'SELECT data FROM backlog_checkpoints WHERE task=?', (ident,)).fetchone()
        return json.loads(row[0]) if row else None

    def handoff(self, ident, reason, *, agent=None, now=None):
        """Isolate limit-blocked work and record how a human can resume it."""
        if not isinstance(reason, str) or not reason.strip():
            raise Blocked('인계 사유가 필요합니다')
        moment = self._now(now)
        with self._transaction():
            task = self._load(ident)
            if task['status'] in ('VERIFIED', 'DONE'):
                raise Blocked('이미 끝난 작업은 인계할 수 없습니다')
            if agent is not None and task.get('owner') not in (None, agent):
                raise Blocked('다른 담당자의 작업을 인계할 수 없습니다')
            record = {'kind': 'usage_limit', 'reason': reason[:500], 'at': moment,
                      'previous_status': task['status'],
                      'resume': 'backlog-unblock ' + ident + ' (사람 승인 후 재개)',
                      'checkpoint': self.checkpoint_of(ident)}
            task.update(status='BLOCKED', blocked_reason=reason[:2000], owner=None,
                        lease_until=0, lease_id=None, handoff=record, updated_at=moment)
            self._put(task)
            self._log(ident, 'backlog_handoff', record)
        return self.task(ident)

    # ------------------------------------------------------------------
    # Reporting and plan loading.
    # ------------------------------------------------------------------
    def progress(self):
        tasks = self._all()
        counts = {status: 0 for status in STATUSES}
        for task in tasks:
            counts[task['status']] = counts.get(task['status'], 0) + 1
        finished = counts.get('DONE', 0) + counts.get('VERIFIED', 0)
        total = len(tasks)
        return {'total': total, 'counts': counts,
                'percent': round(100.0 * finished / total, 1) if total else 0.0,
                'ready': len(self._ready(time.time())),
                'blocked': [{'id': t['id'], 'title': t['title'],
                             'reason': t.get('blocked_reason')}
                            for t in tasks if t['status'] == 'BLOCKED']}

    def load_plan(self, path):
        """Load a verifiable plan file into the queue; dependencies must be ordered."""
        try:
            data = json.loads(Path(path).read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            raise Blocked('백로그 계획 파일을 읽지 못했습니다: ' + type(exc).__name__)
        entries = data.get('tasks') if isinstance(data, dict) else None
        if not isinstance(entries, list) or not entries:
            raise Blocked('백로그 계획에는 tasks 배열이 필요합니다')
        mapping, created, seen = {}, [], set()
        for entry in entries:
            if not isinstance(entry, dict):
                raise Blocked('계획 작업은 객체여야 합니다')
            plan_id = entry.get('id')
            if not isinstance(plan_id, str) or not plan_id or plan_id in seen:
                raise Blocked('계획 작업 ID가 없거나 중복됩니다: ' + str(plan_id)[:40])
            seen.add(plan_id)
            deps = []
            for dep in entry.get('depends_on') or ():
                if dep not in mapping:
                    raise Blocked('계획 의존성 순서 오류: ' + str(dep)[:40] +
                                  ' (앞선 작업이 먼저 와야 합니다)')
                deps.append(mapping[dep])
            ident = self.add(entry.get('title'), priority=entry.get('priority', 5),
                             depends_on=deps,
                             checks=entry.get('checks') or [{'kind': 'test'}],
                             max_attempts=entry.get('max_attempts', DEFAULT_MAX_ATTEMPTS))
            mapping[plan_id] = ident
            created.append(ident)
        return {'count': len(created), 'mapping': mapping}
