"""Autonomous backlog worker: real execution, independent QA, crash resume.

This is not a second scheduler. It drives the existing `Backlog` queue through
its documented states and reuses the workforce conventions: claimed work is
lease-bound with a fenced lease id, a long handler renews that lease from a
heartbeat thread, a failed execution is a real failure, and work whose
acceptance check cannot be executed is deferred instead of being marked DONE.

Execution is real. A declared `test` target is executed here, and
`Backlog.verify` re-runs the same target as the independent gate, so a
self-reported count can never complete a task. An `artifact`/`text` check names
a registered handler that produces the file; without one the worker defers.
"""
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

from .backlog import Backlog
from .state import Blocked, canonical

RESUME = 'python -m nexus --state <state> backlog-work'
ACTIVE = ('IN_PROGRESS', 'TESTING', 'REVIEW')
STOP_MARKERS = ('긴급 중단', 'STOP')
_HEARTBEAT_GRACE = 2.0


class _Heartbeat:
    """Renew this worker's fenced lease while a long handler keeps running.

    The heartbeat uses its own SQLite connection: renewing the lease on the
    runner's connection would commit or roll back the runner's open writes.
    A superseded owner learns it lost the lease instead of silently writing a
    stale result.
    """

    def __init__(self, store, ident, agent, lease, ttl, interval):
        self.path = Path(store.root) / 'state.db'
        self.ident, self.agent, self.lease = ident, agent, lease
        self.ttl, self.interval = ttl, interval
        self.started = 0
        self.renewals = 0
        self.lost = None
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def _renew(self):
        conn = sqlite3.connect(self.path, timeout=10)
        try:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT data FROM backlog WHERE id=?',
                               (self.ident,)).fetchone()
            if not row:
                raise Blocked('작업을 찾을 수 없습니다')
            task = json.loads(row[0])
            if task.get('status') not in ('IN_PROGRESS', 'TESTING'):
                raise Blocked('실행 중 작업만 잠금을 갱신할 수 있습니다')
            if task.get('owner') != self.agent or task.get('lease_id') != self.lease:
                raise Blocked('실행 소유권을 잃었습니다: 다른 작업자가 잠금을 회수했습니다')
            task['lease_until'] = time.time() + self.ttl
            task['updated_at'] = time.time()
            conn.execute('INSERT OR REPLACE INTO backlog VALUES(?,?)',
                         (self.ident, canonical(task)))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _loop(self):
        while not self._stop.wait(self.interval):
            try:
                self._renew()
            except Blocked as exc:
                self.lost = str(exc)
                return
            except Exception as exc:
                self.lost = type(exc).__name__ + ': ' + str(exc)[:200]
                return
            self.renewals += 1

    def start(self):
        self.started = time.time()
        self.thread.start()
        return self

    def check(self):
        if self.lost:
            raise Blocked('잠금 갱신 실패: ' + self.lost)

    def stop(self):
        self._stop.set()
        self.thread.join(timeout=_HEARTBEAT_GRACE)


class BacklogWorker:
    """Claim, execute, hand to QA, verify and complete real backlog work."""

    def __init__(self, store, *, agent='worker', reviewer='qa', per_agent=1,
                 ttl=900, handlers=None, clock=None, heartbeat_interval=None):
        import time as _time
        if not isinstance(agent, str) or not agent.strip() or len(agent) > 100:
            raise Blocked('작업자 이름은 1~100자여야 합니다')
        if not isinstance(reviewer, str) or not reviewer.strip() or len(reviewer) > 100:
            raise Blocked('검증자 이름은 1~100자여야 합니다')
        if reviewer == agent:
            raise Blocked('작업자와 독립 검증자는 달라야 합니다')
        if type(ttl) is not int or not 60 <= ttl <= 86400:
            raise Blocked('작업 잠금 시간은 60~86400초여야 합니다')
        if heartbeat_interval is None:
            heartbeat_interval = max(1.0, ttl / 3.0)
        if (type(heartbeat_interval) not in (int, float)
                or not 0.01 <= heartbeat_interval < ttl):
            raise Blocked('잠금 갱신 주기는 0.01초 이상, 잠금 시간 미만이어야 합니다')
        self.store = store
        self.queue = Backlog(store, per_agent=per_agent)
        self.agent, self.reviewer, self.ttl = agent, reviewer, ttl
        self.handlers = dict(handlers or {})
        self.clock = clock or _time.time
        self.heartbeat_interval = float(heartbeat_interval)
        self.root = Path(store.root)
        slug = re.sub(r'[^0-9A-Za-z가-힣._-]+', '-', agent).strip('-') or 'worker'
        self.checkpoint_path = self.root / ('backlog-run-' + slug + '.json')
        self.aggregate_path = self.root / 'backlog-run.json'

    # ------------------------------------------------------------------
    # Execution.
    # ------------------------------------------------------------------
    def executable(self, task):
        """True only when this worker can produce the acceptance evidence."""
        if task['id'] in self.handlers:
            return True
        for check in task.get('required_checks') or []:
            if check['kind'] == 'test' and check.get('target'):
                return True
            if check.get('handler') and check['handler'] in self.handlers:
                return True
        return False

    def execute(self, task):
        """Produce evidence from real work; raise Blocked when impossible."""
        ident = task['id']
        checks = task.get('required_checks') or []
        handler = self.handlers.get(ident)
        evidence = {'checks': [], 'tests': {'run': 0, 'failed': 0}}
        if handler is not None:
            produced = handler(self.store, task, {'kind': 'task'})
            if not isinstance(produced, dict) or not produced:
                raise Blocked('실행 핸들러가 증거를 반환하지 않았습니다: ' + ident)
            evidence.update(produced)
        for check in checks:
            if check['kind'] == 'test' and check.get('target'):
                result = self.queue._run_target(check['target'])
                evidence['tests']['run'] += result['run']
                evidence['tests']['failed'] += result['failed']
                evidence['checks'].append({'kind': 'test',
                                           'target': check['target'],
                                           'exit_code': result['exit_code'],
                                           'seconds': result['seconds']})
            elif check.get('handler'):
                produce = self.handlers.get(check['handler'])
                if produce is None:
                    raise Blocked('등록되지 않은 실행 핸들러입니다: ' + check['handler'])
                produced = produce(self.store, task, check)
                if not isinstance(produced, dict) or not produced:
                    raise Blocked('실행 핸들러가 증거를 반환하지 않았습니다: ' +
                                  check['handler'])
                claim = {'kind': check['kind'], 'handler': check['handler']}
                if check.get('path'):
                    claim['path'] = check['path']
                for key in ('sha256', 'bytes'):
                    if key in produced:
                        claim[key] = produced[key]
                evidence['checks'].append(claim)
                evidence.setdefault('handlers', []).append(
                    {'name': check['handler'],
                     **{key: produced[key] for key in ('bytes', 'detail')
                        if key in produced}})
            elif check['kind'] in ('artifact', 'text') and handler is None:
                raise Blocked('결과물 검사에는 실제 실행 핸들러가 필요합니다: ' +
                              str(check.get('path')))
        if evidence['tests']['run'] <= 0 and not evidence['checks']:
            raise Blocked('실행 가능한 인수 검사가 없습니다')
        return evidence

    # ------------------------------------------------------------------
    # Durable checkpoints. The database is the source of truth; these files
    # are per-worker resume notes, so two workers never overwrite each other.
    # ------------------------------------------------------------------
    def _atomic(self, path, payload):
        temporary = path.with_name(path.name + '.' + str(os.getpid()) + '.tmp')
        temporary.write_text(canonical(payload), encoding='utf-8')
        temporary.replace(path)

    def _checkpoint(self, done, deferred, failed, ident, note):
        payload = {'schema': 1, 'at': self.clock(), 'agent': self.agent,
                   'reviewer': self.reviewer, 'last_task': ident, 'note': note,
                   'done': [row['id'] for row in done],
                   'deferred': [row['id'] for row in deferred],
                   'failed': [row['id'] for row in failed],
                   'progress': self.queue.progress(),
                   'resume': RESUME}
        self._atomic(self.checkpoint_path, payload)
        self._atomic(self.aggregate_path, {
            'schema': 1, 'at': self.clock(), 'source': 'state.db',
            'progress': self.queue.progress(),
            'workers': sorted(path.name for path in
                              self.root.glob('backlog-run-*.json')),
            'last': {'worker': self.agent, 'task': ident, 'note': note[:200]},
            'resume': RESUME})
        self.store.event('backlog-run', 'backlog_worker_checkpoint', {
            'worker': self.agent, 'last_task': ident, 'note': note[:200],
            'done': len(done), 'deferred': len(deferred),
            'failed': len(failed)})
        return payload

    # ------------------------------------------------------------------
    # Failure handling: claimed work is never left IN_PROGRESS.
    # ------------------------------------------------------------------
    @staticmethod
    def _is_stop(reason):
        return any(marker in reason for marker in STOP_MARKERS)

    def _recover(self, ident, lease, reason, *, stop=False):
        """Return a failed claim to TODO/BLOCKED; False when it is not ours."""
        try:
            task = self.queue.task(ident)
        except Blocked:
            return False
        if task.get('status') not in ACTIVE:
            return False
        try:
            if stop:
                self.queue.defer(ident, self.agent, 'STOP: ' + reason[:300],
                                 lease=lease)
            else:
                self.queue.reject(ident, reason[:1500], lease=lease)
            return True
        except Blocked:
            # The lease may already have been taken over; never touch it then.
            try:
                self.queue.defer(ident, self.agent,
                                 '복구 보류: ' + reason[:200], lease=lease)
                return True
            except Blocked:
                return False

    # ------------------------------------------------------------------
    # Loop.
    # ------------------------------------------------------------------
    def run(self, limit=None):
        """Work until the queue is empty or `limit` tasks really completed."""
        if limit is not None and (type(limit) is not int or not 1 <= limit <= 10000):
            raise Blocked('실행 한도는 1~10000 정수여야 합니다')
        done, deferred, failed = [], [], []
        skipped = {}  # id -> reason kept when a deferred task is re-claimed
        renewals = 0
        while True:
            self.store.check_stop()
            if limit is not None and len(done) >= limit:
                break
            # Pick the next ready task this pass has not deferred yet: deferred
            # work stays ready, so re-claiming it would stop the whole run.
            candidates = [task for task in self.queue.ready()
                          if task['id'] not in skipped]
            if not candidates:
                break
            task = self.queue.claim(candidates[0]['id'], self.agent, ttl=self.ttl)
            ident, lease = task['id'], task.get('lease_id')
            if not self.executable(task):
                reason = ('실행 가능한 인수 검사가 없어 보류했습니다: ' +
                          str(task.get('title'))[:80])
                self.queue.defer(ident, self.agent, reason, lease=lease)
                skipped[ident] = reason
                deferred.append({'id': ident, 'title': task['title'], 'reason': reason})
                self._checkpoint(done, deferred, failed, ident, 'deferred')
                continue
            heartbeat = _Heartbeat(self.store, ident, self.agent, lease,
                                   self.ttl, self.heartbeat_interval).start()
            try:
                evidence = self.execute(task)
                heartbeat.check()
                # A STOP raised by a subprocess is checked here too, before any
                # result is submitted, so the work stays resumable.
                self.store.check_stop()
                self.queue.submit(ident, self.agent, lease=lease)
                self.queue.request_review(ident, self.agent, lease=lease)
                self.queue.verify(ident, evidence, reviewer=self.reviewer)
                self.queue.complete(ident)
            except Blocked as exc:
                reason = str(exc)
                stop = self._is_stop(reason)
                self._recover(ident, lease, reason, stop=stop)
                self._checkpoint(done, deferred, failed, ident,
                                 ('stopped: ' if stop else 'failed: ') + reason[:200])
                if stop:
                    raise
                failed.append({'id': ident, 'title': task['title'],
                               'reason': reason[:300]})
                continue
            except Exception as exc:  # an unexpected bug must not wedge the queue
                reason = type(exc).__name__ + ': ' + str(exc)
                self._recover(ident, lease, reason)
                failed.append({'id': ident, 'title': task['title'],
                               'reason': reason[:300]})
                self._checkpoint(done, deferred, failed, ident, 'failed: ' + reason[:200])
                continue
            finally:
                heartbeat.stop()
                renewals += heartbeat.renewals
            done.append({'id': ident, 'title': task['title'],
                         'tests': evidence.get('tests'),
                         'handlers': [row.get('name') for row in
                                      evidence.get('handlers') or []]})
            self._checkpoint(done, deferred, failed, ident, 'completed')
        return {'done': done, 'deferred': deferred, 'failed': failed,
                'total': len(done) + len(deferred) + len(failed),
                'renewals': renewals,
                'progress': self.queue.progress(),
                'checkpoint': str(self.checkpoint_path),
                'aggregate': str(self.aggregate_path)}
