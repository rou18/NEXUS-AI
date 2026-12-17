"""Human-owned control plane. Never expose Store methods as model tools."""
import hashlib
import inspect
import json
import os
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


SCHEMA_VERSION = 1


class Blocked(RuntimeError):
    """Fail-closed policy or external prerequisite."""


class InfrastructureError(Blocked):
    """The environment could not run the task at all (not a capability failure).

    Growth accounting treats this differently from a manuscript that was
    produced but rejected by QA: an infrastructure failure must not consume the
    one-per-task experiment quota or the cooldown.
    """


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def redact(value):
    if isinstance(value, dict):
        return {k: '[REDACTED]' if any(s in k.lower() for s in ('key', 'secret', 'authorization', 'password'))
                else redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        value = re.sub(r'(?i)Bearer\s+\S+|nvapi-[A-Za-z0-9_-]+|sk-[A-Za-z0-9_-]+', '[REDACTED]', value)
        key = os.environ.get('NVIDIA_API_KEY')
        return value.replace(key, '[REDACTED]') if key else value
    return value


class Store:
    def __init__(self, root, *, stop_source=None):
        self.stop_source = stop_source
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        # The same Store may be exercised by concurrent publisher threads; SQLite
        # serializes writes and BEGIN IMMEDIATE protects the reservation.
        self.db = sqlite3.connect(self.root / 'state.db', timeout=10,
                                  check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        # Optional lease guard installed by workforce.run. Every control-plane
        # write (task state, events) revalidates ownership before touching disk.
        self.write_guard = None
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, data TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, at REAL, task TEXT, kind TEXT, data TEXT);
          CREATE TABLE IF NOT EXISTS approvals(id TEXT PRIMARY KEY, task TEXT, hash TEXT, action TEXT,
            expires REAL DEFAULT 0, used INTEGER DEFAULT 0);
          CREATE TABLE IF NOT EXISTS calls(id INTEGER PRIMARY KEY, at REAL, task TEXT, reserved INTEGER);
          CREATE TABLE IF NOT EXISTS memories(id INTEGER PRIMARY KEY, category TEXT, name TEXT,
            value TEXT, source TEXT, confidence REAL, at REAL, expires REAL);
          CREATE TABLE IF NOT EXISTS checkpoints(task TEXT, path TEXT, before BLOB, after TEXT,
            PRIMARY KEY(task,path));
          CREATE TABLE IF NOT EXISTS publish_intents(
            id TEXT PRIMARY KEY, task TEXT, project TEXT, approval TEXT,
            action_hash TEXT, kind TEXT, draft TEXT, draft_sha256 TEXT,
            title_sha256 TEXT, content_sha256 TEXT, qa_sha256 TEXT,
            editor_origin TEXT, status TEXT, remote_post_id TEXT, remote_link TEXT,
            remote_title TEXT, evidence TEXT, error TEXT, created_at REAL, updated_at REAL);
          CREATE INDEX IF NOT EXISTS publish_intents_task ON publish_intents(task, action_hash);
        ''')
        # Existing local databases may predate the publish-safety migration.
        columns = {row[1] for row in self.db.execute('PRAGMA table_info(approvals)')}
        if 'reserved' not in columns:
            self.db.execute('ALTER TABLE approvals ADD COLUMN reserved INTEGER DEFAULT 0')
        # The stamp is written after every forward-only migration above, so a
        # deployment can refuse to open a database a newer build produced.
        current = self.db.execute('PRAGMA user_version').fetchone()[0]
        if current < SCHEMA_VERSION:
            self.db.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')
        self.db.commit()

    def close(self):
        self.db.close()

    def _check_write(self, conn=None):
        """Revalidate ownership; guards that accept a connection join our transaction."""
        guard = self.write_guard
        if guard is None:
            return
        try:
            wants_conn = bool(inspect.signature(guard).parameters)
        except (TypeError, ValueError):
            wants_conn = False
        if wants_conn:
            target = conn if conn is not None else self.db
            started = not self.db.in_transaction
            try:
                guard(target)
            except Exception:
                # A rejected guard may have left its own write pending; a caller
                # that opened no transaction would otherwise keep it uncommitted.
                if started and self.db.in_transaction:
                    self.db.rollback()
                raise
        else:
            guard()

    def event(self, task, kind, data):
        self._check_write(self.db)
        self._event(task, kind, data)

    def _event(self, task, kind, data):
        now = time.time()
        safe = canonical(redact(data))
        with self.db:
            cur = self.db.execute('INSERT INTO events(at,task,kind,data) VALUES(?,?,?,?)', (now, task, kind, safe))
        # SQLite is authoritative; JSONL is a convenient local mirror.
        with (self.root / 'events.jsonl').open('a', encoding='utf-8') as f:
            f.write(canonical({'schema': 1, 'seq': cur.lastrowid, 'at': now, 'task': task,
                               'kind': kind, 'data': json.loads(safe)}) + '\n')

    def _new_task(self, goal):
        if not isinstance(goal, str) or not goal.strip() or len(goal) > 8000:
            raise Blocked('목표는 1~8000자여야 합니다')
        ident = uuid.uuid4().hex
        task = {'id': ident, 'goal': redact(goal), 'original_goal': redact(goal),
                'created_at': time.time(), 'status': 'PLANNED', 'attempts': 0,
                'cursor': 0, 'plan': None, 'evidence': {}, 'next_action': 'worker'}
        return task

    def create(self, goal, *, board_context=None):
        task = self._new_task(goal)
        ident = task['id']
        if board_context is not None:
            allowed = {'workspace', 'provider', 'intent_pending', 'force_project',
                       'board_task', 'board_source', 'auto_plan', 'delivery_kind',
                       'rework_of', 'revision', 'rework_token'}
            if set(board_context) - allowed:
                raise Blocked('알 수 없는 보드 실행 속성')
            task.update(board_context)
        self.save(task)
        self.event(ident, 'task_created', {'goal': redact(goal)})
        return ident

    def link_project_step(self, parent, step, contract, context, *, replacing=None):
        """Insert a project child and link it before either can become visible."""
        child = self._new_task(step['goal'])
        child.update(parent_id=parent['id'], step_id=step['id'],
                     contract=contract, contract_hash=digest(contract),
                     workspace=parent['workspace'], provider=parent['provider'],
                     request_context=context)
        index = parent['step_cursor']
        children = list(parent['children'])
        changes = {'children': children}
        if replacing:
            if children[index] != replacing:
                raise Blocked('교체할 하위 업무가 변경됐습니다')
            child['replaces'] = replacing
            children[index] = child['id']
            changes['failed_attempts'] = [*parent.get('failed_attempts', []), replacing]
        elif len(children) == index:
            children.append(child['id'])
        else:
            raise Blocked('하위 업무 중복 등록')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self._check_write(self.db)
            if self.task(parent['id']) != parent:
                raise Blocked('상위 업무 상태가 변경됐습니다')
            self.db.execute('INSERT INTO tasks VALUES(?,?)', (child['id'], canonical(child)))
            self.db.execute('UPDATE tasks SET data=? WHERE id=?',
                            (canonical(dict(parent, **changes)), parent['id']))
        parent.update(changes)
        self.event(child['id'], 'task_created', {'goal': child['goal'], 'parent': parent['id']})
        return child['id']

    def save(self, task):
        """Write task state atomically with the ownership re-check.

        The guard used to run before the write on its own transaction, so a
        takeover could commit in between and the stale owner still overwrote
        the new state. Holding BEGIN IMMEDIATE makes the takeover wait, and the
        guard now runs inside that same transaction, so a superseded owner
        rolls back without writing anything.
        """
        ident = task['id']
        data = canonical(task)
        own = not self.db.in_transaction
        try:
            if own:
                self.db.execute('BEGIN IMMEDIATE')
            self._check_write(self.db)
            self.db.execute('INSERT OR REPLACE INTO tasks VALUES(?,?)', (ident, data))
            if own:
                self.db.commit()
        except Exception:
            if own:
                self.db.rollback()
            raise
        self._event(ident, 'state', {'status': task['status'], 'next_action': task['next_action']})

    def task(self, ident):
        row = self.db.execute('SELECT data FROM tasks WHERE id=?', (ident,)).fetchone()
        if not row:
            raise Blocked('알 수 없는 작업 ID')
        return json.loads(row[0])

    def tasks(self):
        return [json.loads(r[0]) for r in self.db.execute('SELECT data FROM tasks ORDER BY rowid DESC')]

    def check_stop(self):
        if self.stop_source is not None:
            self.stop_source.check_stop()
        if (self.root / 'STOP').exists():
            # STOP must reach real child processes (FFmpeg, TTS, node), not only
            # the next Python checkpoint.
            from .cancel import terminate_all
            terminate_all(self.root, reason='STOP')
            raise Blocked('긴급 중단 상태: 하위 프로세스를 종료했습니다. 사람이 clear-stop 후 resume 하세요')

    def stop(self):
        (self.root / 'STOP').touch()
        self.event('', 'stop', {})

    def clear_stop(self):
        # A second process must not erase STOP before the active runner sees it.
        with self.lock('project-runner.lock'), self.lock():
            (self.root / 'STOP').unlink(missing_ok=True)
            self.event('', 'clear_stop', {})

    @contextmanager
    def lock(self, name='runner.lock'):
        if name not in ('runner.lock', 'project-runner.lock', 'conversation.lock',
                        'browser.lock'):
            raise ValueError('Unknown control lock')
        # OS releases the lock on process exit, so no stale takeover race. The
        # Windows/POSIX branch lives in one module shared with deploy/backup.
        from .platform_support import file_lock
        with file_lock(self.root / name, message='다른 실행이 진행 중입니다'):
            yield

    def request_approval(self, task, action):
        hashed = digest(action)
        row = self.db.execute('SELECT id FROM approvals WHERE task=? AND hash=? AND used=0', (task, hashed)).fetchone()
        if row:
            return row[0]
        ident = uuid.uuid4().hex
        with self.db:
            self.db.execute('INSERT INTO approvals(id,task,hash,action) VALUES(?,?,?,?)',
                            (ident, task, hashed, canonical(action)))
        self.event(task, 'approval_requested', {'id': ident, 'hash': hashed, 'kind': action['kind']})
        return ident

    def approve(self, ident, ttl=300):
        if not 0 < ttl <= 900:
            raise Blocked('승인 유효기간은 최대 900초')
        with self.db:
            cur = self.db.execute('UPDATE approvals SET expires=? WHERE id=? AND used=0', (time.time()+ttl, ident))
        if not cur.rowcount:
            raise Blocked('승인 요청이 없거나 이미 사용됨')
        self.event('', 'human_approved', {'id': ident, 'ttl': ttl})

    def consume_approval(self, task, action):
        with self.db:
            cur = self.db.execute('UPDATE approvals SET used=1, reserved=0 WHERE task=? AND hash=? AND used=0 AND expires>?',
                                  (task, digest(action), time.time()))
        if not cur.rowcount:
            ident = self.request_approval(task, action)
            raise Blocked('건별 사용자 승인 필요: ' + ident)
        self.event(task, 'approval_consumed', {'hash': digest(action)})

    def consume_approval_id(self, ident):
        with self.db:
            cur = self.db.execute('UPDATE approvals SET used=1, reserved=0 WHERE id=? AND used=0',
                                  (ident,))
        if not cur.rowcount:
            raise Blocked('이미 사용했거나 없는 승인입니다')
        self.event('', 'approval_consumed_by_id', {'id': ident})

    def invalidate_approvals(self, task, *, reason):
        """A changed draft or an unverifiable publish makes prior approvals unusable."""
        with self.db:
            cur = self.db.execute('UPDATE approvals SET used=1, reserved=0 WHERE task=? AND used=0',
                                  (task,))
        if cur.rowcount:
            self.event(task, 'approvals_invalidated', {'count': cur.rowcount, 'reason': reason[:500]})
        return cur.rowcount

    # ------------------------------------------------------------------
    # Durable publish intents: one external side effect per approval/action.
    # ------------------------------------------------------------------
    def _reserve_intent(self, task, action, approval_id, *, min_ttl, repeatable_completed):
        """Atomically bind a human approval (when required) to one side effect.

        The approval and intent are reserved in a single BEGIN IMMEDIATE
        transaction, so two processes cannot both pass the check and act.
        """
        hashed = digest(action)
        now = time.time()
        try:
            self.db.execute('BEGIN IMMEDIATE')
            if approval_id is not None:
                row = self.db.execute('SELECT * FROM approvals WHERE id=?',
                                      (approval_id,)).fetchone()
                if (not row or row['task'] != task or row['hash'] != hashed
                        or row['used'] != 0 or (row['reserved'] or 0) != 0):
                    raise Blocked('이 작업에 대한 사용 가능한 사람 승인이 없습니다')
                if row['expires'] <= now + min_ttl:
                    raise Blocked('승인 유효기간이 실행 시간보다 짧습니다: 사람이 다시 승인하세요')
            previous = self.db.execute(
                'SELECT status FROM publish_intents WHERE task=? AND action_hash=?',
                (task, hashed)).fetchall()
            statuses = {item['status'] for item in previous}
            if statuses & {'PREPARED', 'EXECUTING', 'UNKNOWN'}:
                raise Blocked('이 작업 의도는 이미 예약되었거나 결과 확인 대기 중입니다')
            if 'PUBLISHED' in statuses:
                raise Blocked('이 승인/초안은 이미 게시되었습니다: 중복 게시를 차단했습니다')
            if not repeatable_completed and statuses & {'FILLED'}:
                raise Blocked('이 편집기 입력은 이미 완료되었습니다: 중복 입력을 차단했습니다')
            ident = uuid.uuid4().hex
            self.db.execute(
                '''INSERT INTO publish_intents
                   (id,task,project,approval,action_hash,kind,draft,draft_sha256,title_sha256,
                    content_sha256,qa_sha256,editor_origin,status,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (ident, task, action.get('project_id'), approval_id, hashed,
                 action.get('kind'), action.get('draft'), action.get('draft_sha256'),
                 action.get('title_sha256'), action.get('content_sha256'),
                 action.get('qa_sha256'), action.get('editor_origin'), 'PREPARED', now, now))
            if approval_id is not None:
                self.db.execute('UPDATE approvals SET reserved=1 WHERE id=? AND used=0',
                                (approval_id,))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        self.event(task, 'publish_intent_reserved', {
            'intent': ident, 'approval': approval_id, 'action_hash': hashed,
            'draft_sha256': action.get('draft_sha256'), 'kind': action.get('kind')})
        return self.publish_intent(ident)

    def reserve_publish_intent(self, task, action, approval_id, *, min_ttl):
        """Reserve one publish attempt bound to an unexpired human approval."""
        return self._reserve_intent(task, action, approval_id, min_ttl=min_ttl,
                                    repeatable_completed=False)

    def reserve_editor_intent(self, task, action, approval_id=None, *, min_ttl=0):
        """Reserve one editor write; typing/autosave is an external side effect.

        A sandbox fill needs no approval but still gets a durable intent, so a
        crash after typing is never reported as an untouched failure.
        """
        return self._reserve_intent(task, action, approval_id, min_ttl=min_ttl,
                                    repeatable_completed=True)

    def publish_intent(self, ident):
        row = self.db.execute('SELECT * FROM publish_intents WHERE id=?', (ident,)).fetchone()
        if not row:
            raise Blocked('알 수 없는 게시 의도 기록')
        return dict(row)

    def publish_intents(self, task=None):
        if task is None:
            rows = self.db.execute('SELECT * FROM publish_intents ORDER BY created_at, id').fetchall()
        else:
            rows = self.db.execute('SELECT * FROM publish_intents WHERE task=? ORDER BY created_at, id',
                                   (task,)).fetchall()
        return [dict(row) for row in rows]

    def start_publish_intent(self, ident):
        with self.db:
            cur = self.db.execute(
                "UPDATE publish_intents SET status='EXECUTING', updated_at=? WHERE id=? AND status='PREPARED'",
                (time.time(), ident))
        if not cur.rowcount:
            raise Blocked('게시 의도를 실행 상태로 전환할 수 없습니다')
        self.event(self.publish_intent(ident)['task'], 'publish_intent_started', {'intent': ident})
        return self.publish_intent(ident)

    def fail_publish_intent(self, ident, *, status, error, remote=None):
        """Record FAILED (no click happened) or UNKNOWN (click may have happened)."""
        if status not in ('FAILED', 'UNKNOWN'):
            raise ValueError('Unknown publish intent failure status')
        now = time.time()
        remote = remote or {}
        try:
            self.db.execute('BEGIN IMMEDIATE')
            row = self.db.execute('SELECT * FROM publish_intents WHERE id=?', (ident,)).fetchone()
            if not row:
                raise Blocked('알 수 없는 게시 의도 기록')
            if row['status'] in ('PUBLISHED', 'FAILED'):
                self.db.rollback()
                return dict(row)
            self.db.execute(
                '''UPDATE publish_intents SET status=?, error=?,
                   remote_post_id=coalesce(?, remote_post_id),
                   remote_link=coalesce(?, remote_link),
                   remote_title=coalesce(?, remote_title), updated_at=? WHERE id=?''',
                (status, str(error)[:1500], remote.get('id'), remote.get('link'),
                 remote.get('title'), now, ident))
            if status == 'FAILED':
                # No click happened: release the reservation so the same live
                # approval can be used for one explicit retry.
                self.db.execute('UPDATE approvals SET reserved=0 WHERE id=? AND used=0',
                                (row['approval'],))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        self.event(row['task'], 'publish_intent_failed', {
            'intent': ident, 'status': status, 'error': str(error)[:500], 'remote': remote})
        return self.publish_intent(ident)

    def complete_editor_intent(self, ident, *, status, evidence):
        """Mark a fill as FILLED and consume its bound approval, if any."""
        if status not in ('FILLED', 'PUBLISHED'):
            raise ValueError('Unknown editor intent completion status')
        now = time.time()
        try:
            self.db.execute('BEGIN IMMEDIATE')
            row = self.db.execute('SELECT * FROM publish_intents WHERE id=?', (ident,)).fetchone()
            if not row:
                raise Blocked('알 수 없는 편집기 의도 기록')
            if row['status'] in ('FILLED', 'PUBLISHED'):
                self.db.rollback()
                return dict(row)
            if row['status'] not in ('EXECUTING', 'UNKNOWN'):
                raise Blocked('실행 중이거나 결과 미확인 상태의 편집기 의도만 완료할 수 있습니다')
            self.db.execute(
                '''UPDATE publish_intents SET status=?, evidence=?, error=NULL, updated_at=?
                   WHERE id=?''',
                (status, json.dumps(redact(evidence), ensure_ascii=False)[:12000], now, ident))
            if row['approval']:
                self.db.execute('UPDATE approvals SET used=1, reserved=0 WHERE id=?',
                                (row['approval'],))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        self.event(row['task'], 'editor_intent_completed', {
            'intent': ident, 'status': status, 'approval': row['approval']})
        return self.publish_intent(ident)

    def note_intent_target(self, ident, *, post_id, link=None):
        """Persist the editor's real target post identity before an action."""
        with self.db:
            self.db.execute(
                '''UPDATE publish_intents SET remote_post_id=coalesce(remote_post_id, ?),
                   remote_link=coalesce(remote_link, ?), updated_at=? WHERE id=?''',
                (None if post_id is None else str(post_id), link, time.time(), ident))
        return self.publish_intent(ident)

    def recover_pending_intents(self, progress_dir=None, *, reason='process restart'):
        """Resolve intents left PREPARED/EXECUTING by a dead process.

        PREPARED means the child never started the side effect, so it is FAILED
        and its approval is released. EXECUTING may already have clicked or
        typed, so it is conservatively isolated as UNKNOWN and never retried.
        """
        rows = self.db.execute(
            "SELECT * FROM publish_intents WHERE status IN ('PREPARED','EXECUTING')"
            ' ORDER BY created_at').fetchall()
        recovered = []
        for row in rows:
            progress = {}
            if progress_dir is not None:
                path = Path(progress_dir) / (row['id'] + '.json')
                try:
                    value = json.loads(path.read_text(encoding='utf-8'))
                    progress = value if isinstance(value, dict) else {}
                except (OSError, ValueError):
                    progress = {}
            target = progress.get('pre_publish_post_id')
            link = progress.get('pre_publish_link')
            if row['status'] == 'PREPARED' and not progress:
                item = self.fail_publish_intent(
                    row['id'], status='FAILED',
                    error='프로세스 종료: 부작용 시작 전 예약이 남아 있었습니다 (' + reason + ')')
            else:
                if target is not None:
                    self.note_intent_target(row['id'], post_id=target, link=link)
                item = self.fail_publish_intent(
                    row['id'], status='UNKNOWN',
                    error='프로세스 종료: 부작용이 이미 발생했을 수 있습니다 (' + reason + ')',
                    remote={'id': target, 'link': link})
            recovered.append({'intent': row['id'], 'kind': row['kind'],
                              'status': item['status']})
        return recovered

    def complete_publish_intent(self, ident, *, remote, evidence):
        """Atomically mark PUBLISHED and consume the bound human approval."""
        now = time.time()
        try:
            self.db.execute('BEGIN IMMEDIATE')
            row = self.db.execute('SELECT * FROM publish_intents WHERE id=?', (ident,)).fetchone()
            if not row:
                raise Blocked('알 수 없는 게시 의도 기록')
            if row['status'] == 'PUBLISHED':
                self.db.rollback()
                return dict(row)
            if row['status'] not in ('EXECUTING', 'UNKNOWN'):
                raise Blocked('실행 중이거나 결과 미확인 상태의 게시 의도만 완료할 수 있습니다')
            self.db.execute(
                '''UPDATE publish_intents SET status='PUBLISHED', remote_post_id=?, remote_link=?,
                   remote_title=?, evidence=?, error=NULL, updated_at=? WHERE id=?''',
                (remote.get('id'), remote.get('link'), remote.get('title'),
                 json.dumps(redact(evidence), ensure_ascii=False)[:12000], now, ident))
            self.db.execute('UPDATE approvals SET used=1, reserved=0 WHERE id=?', (row['approval'],))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        self.event(row['task'], 'publish_intent_published', {
            'intent': ident, 'approval': row['approval'], 'remote': remote})
        return self.publish_intent(ident)

    def resolve_publish_intent(self, ident, *, published, evidence, remote=None):
        """Human-driven reconciliation of an UNKNOWN result. Never auto-retries."""
        row = self.publish_intent(ident)
        if row['status'] != 'UNKNOWN':
            raise Blocked('결과 미확인(UNKNOWN) 상태의 게시 의도만 확인할 수 있습니다')
        if published is True:
            return self.complete_publish_intent(ident, remote=remote or {}, evidence=evidence)
        if published is not False:
            raise Blocked('게시 여부는 명시적 bool이어야 합니다')
        now = time.time()
        with self.db:
            self.db.execute("UPDATE publish_intents SET status='FAILED', evidence=?, updated_at=? WHERE id=?",
                            (json.dumps(redact(evidence), ensure_ascii=False)[:12000], now, ident))
            # The old approval must not be silently reused after an unclear result.
            self.db.execute('UPDATE approvals SET used=1, reserved=0 WHERE id=?', (row['approval'],))
        self.event(row['task'], 'publish_intent_resolved_unpublished', {'intent': ident})
        return self.publish_intent(ident)

    def reserve(self, task, tokens, *, daily, task_tokens, remaining, since=0):
        if any(type(x) is not int or x <= 0 for x in (tokens, daily, task_tokens, remaining)):
            raise Blocked('무료 요청/토큰 한도 확인 필요')
        now = time.time()
        day = now - now % 86400  # documented UTC budget day
        try:
            self.db.execute('BEGIN IMMEDIATE')
            daily_used = self.db.execute('SELECT count(*) FROM calls WHERE at>=?', (day,)).fetchone()[0]
            used = self.db.execute('SELECT count(*) FROM calls WHERE at>=?', (since,)).fetchone()[0]
            task_used = self.db.execute('SELECT coalesce(sum(reserved),0) FROM calls WHERE task=?', (task,)).fetchone()[0]
            if daily_used >= daily or used >= remaining or task_used + tokens > task_tokens:
                raise Blocked('무료 요청/토큰 예산 소진: 체크포인트 후 중단')
            self.db.execute('INSERT INTO calls(at,task,reserved) VALUES(?,?,?)', (now, task, tokens))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    def remember(self, category, name, value, *, source, confidence, ttl):
        if not source or not 0 <= confidence <= 1:
            raise Blocked('기억 출처/신뢰도 필요')
        with self.db:
            self.db.execute('INSERT INTO memories(category,name,value,source,confidence,at,expires) VALUES(?,?,?,?,?,?,?)',
                            (category, name, canonical(redact(value)), source, confidence, time.time(), time.time()+ttl))

    def recall(self, category, name):
        row = self.db.execute('SELECT * FROM memories WHERE category=? AND name=? ORDER BY id DESC LIMIT 1',
                              (category, name)).fetchone()
        if not row or row['expires'] <= time.time():
            return None
        result = dict(row)
        result['value'] = json.loads(result['value'])
        return result
