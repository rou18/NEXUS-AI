"""Real operations snapshot for the AI office.

Every value below is read from persisted execution records (tasks, events,
approvals, publish intents, growth versions, local model events). Missing data
is reported as missing -- no token counts, progress percentages or scores are
invented.
"""
import json
import sqlite3
import time
from pathlib import Path

from .organization import TEAMS, roster

ACTIVE_STATES = ('assigned', 'queued', 'running', 'working', 'planning', 'merging')
TERMINAL = ('completed', 'succeeded', 'failed', 'blocked', 'cancelled', 'done')


class ReadOnlyState:
    """Small adapter so the UI can read a live state directory without writing."""

    def __init__(self, state_dir):
        self.root = Path(state_dir).resolve()
        uri = (self.root / 'state.db').as_uri() + '?mode=ro'
        self.db = sqlite3.connect(uri, uri=True, timeout=0.5)
        self.db.row_factory = sqlite3.Row

    def close(self):
        self.db.close()


def _json(value):
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return {}


def _safe(db, sql, args=()):
    """Older state files may lack newer tables; report empty, never invent."""
    try:
        return db.execute(sql, args).fetchall()
    except sqlite3.Error:
        return []


def _latest_activity(db):
    latest = {}
    rows = db.execute("SELECT at, task, data FROM events WHERE kind='team_activity' "
                      "ORDER BY seq").fetchall()
    for at, task, raw in rows:
        data = _json(raw)
        agent = data.get('role') or data.get('agent_id')
        if not isinstance(agent, str):
            continue
        latest[agent] = {'at': at, 'task': task, **data}
    return latest


def _closed(task):
    return task.get('status') in ('CANCELLED', 'COMPLETED', 'FAILED', 'DONE', 'ROLLED_BACK', 'STOPPED')


def _task_index(db, limit=30, *, executions=None):
    rows = db.execute('SELECT data FROM tasks ORDER BY rowid DESC LIMIT ?', (limit,)).fetchall()
    tasks, current = [], {}
    for row in rows:
        data = _json(row[0])
        execution = (executions or {}).get(data.get('board_task')) or {}
        if (execution.get('state') == 'cancelled' and execution.get('nexus_id')
                and execution['nexus_id'] == data.get('id')):
            # 늦은 원본 응답은 DB에 보존하고 조회 복사본에만 취소를 투영한다.
            data['status'] = 'CANCELLED'
            data['workforce'] = dict(data.get('workforce') or {}, status='CANCELLED')
        tasks.append(data)
        if _closed(data):
            continue
        workforce = data.get('workforce') or {}
        for step in workforce.get('steps') or []:
            if step.get('status') in ('PENDING', 'BLOCKED', 'RUNNING'):
                # The owning task's status matters: a step of a BLOCKED task is
                # waiting for a human resume, not queued for execution.
                current.setdefault(step.get('owner'), {
                    'task_id': data.get('id'), 'step': step.get('id'),
                    'purpose': step.get('purpose'), 'status': step.get('status'),
                    'task_status': data.get('status')})
    return tasks, current


def agent_status(activity, task, owned, now):
    """One employee's state from the latest event and the real task record.

    A stale 'working' event used to keep an employee busy after the task ended,
    and a reassigned step left the previous owner shown as running. Both are
    corrected here from the stored task and step, never from a guess.
    """
    activity = activity or {}
    status = activity.get('status') or 'idle'
    if task and (_closed(task) or task.get('status') == 'REVIEW_REQUIRED'):
        return 'idle'
    workforce = (task or {}).get('workforce') or {}
    steps = workforce.get('steps') or []
    step = next((row for row in steps
                 if row.get('id') == activity.get('step')), None)
    closed_task = bool(task) and (
        _closed(task) or workforce.get('status') in
        ('COMPLETED', 'FAILED', 'BLOCKED', 'REVIEW_REQUIRED'))
    if status in TERMINAL:
        status = 'idle'
    if status in ACTIVE_STATES and task:
        if closed_task:
            status = ('blocked' if (task.get('status') == 'BLOCKED'
                                    or workforce.get('status') == 'BLOCKED')
                      else 'idle')
        elif step is not None and step.get('status') in ('COMPLETED', 'FAILED',
                                                        'SKIPPED'):
            status = 'idle'
        elif (step is not None and step.get('owner') not in
              (None, activity.get('role'))):
            # The step was reassigned; the old owner has no current work.
            status = 'idle'
    if status in ACTIVE_STATES and now - float(activity.get('at') or 0) > 180:
        status = 'unconfirmed'
    if (owned and owned.get('task_status') == 'BLOCKED'
            and status in ('assigned', 'queued', 'unconfirmed')):
        status = 'blocked'
    return status


def _latest_models(db):
    """Last model actually called per task, never the configured policy."""
    latest = {}
    starts = {}
    for at, task, kind, raw in db.execute(
            "SELECT at, task, kind, data FROM events WHERE kind IN ('local_start','local_result') ORDER BY seq"):
        data = _json(raw)
        key = task, data.get('model'), data.get('role')
        if kind == 'local_start':
            starts[key] = data.get('node')
        elif data.get('model'):
            latest[task] = {'model': data['model'], 'at': at, 'role': data.get('role'),
                            'node': data.get('node') or starts.pop(key, None)}
    return latest


def _done_steps(task):
    workforce = task.get('workforce') or {}
    return {step.get('id') for step in workforce.get('steps') or []
            if step.get('status') in ('COMPLETED', 'DONE', 'SKIPPED')}


def _start_hint(task, step, blocked_by):
    """What can be checked before a queued step starts -- never a made-up ETA."""
    if task.get('status') == 'BLOCKED':
        return '사람 재개 필요'
    if blocked_by:
        return '선행 단계 대기: ' + ', '.join(blocked_by)
    if step.get('status') == 'BLOCKED':
        return '차단 사유 확인 필요'
    if task.get('status') in ('PLANNED', 'APPROVED'):
        return '실행 엔진 배정 대기'
    return '즉시 시작 가능'


def _queue(tasks):
    """Real pending/blocked steps with priority, dependency and queue order."""
    rows = []
    for task in tasks:
        if _closed(task) or task.get('status') == 'REVIEW_REQUIRED':
            continue
        workforce = task.get('workforce') or {}
        done = _done_steps(task)
        for step in workforce.get('steps') or []:
            if step.get('status') not in ('PENDING', 'BLOCKED'):
                continue
            blocked_by = [name for name in (step.get('depends_on') or [])
                          if name not in done]
            rows.append({'task': task.get('id'), 'step': step.get('id'),
                         'owner': step.get('owner'),
                         'purpose': step.get('purpose'),
                         'status': step.get('status'),
                         'task_status': task.get('status'),
                         'priority': workforce.get('priority') or 'internal',
                         'depends_on': step.get('depends_on') or [],
                         'blocked_by': blocked_by,
                         'start_hint': _start_hint(task, step, blocked_by),
                         'attempts': workforce.get('attempts') or 0,
                         'reassigned_from': step.get('reassigned_from')})
    # A user-priority task is served first; within one priority the board's own
    # newest-first task order is preserved, so the shown rank is the real one.
    rows.sort(key=lambda row: (row['priority'] != 'user', row['task'] or ''))
    for position, row in enumerate(rows, start=1):
        row['position'] = position
    return rows


def _stage(task, diagnosis):
    """대기/진행/검수/차단/완료 from the stored task + engine state only."""
    status = str(task.get('status') or '')
    engine = str((task.get('workforce') or {}).get('status') or '')
    cause = str((diagnosis or {}).get('cause') or '')
    if status in ('BLOCKED', 'FAILED', 'CANCELLED', 'STOPPED') or cause == 'blocked':
        return '차단'
    if status == 'COMPLETED':
        return '완료'
    review_states = ('REVIEW_REQUIRED', 'APPROVAL_REQUIRED', 'PLAN_REVIEW',
                     'REQUEST_REVIEW', 'PLAN_APPROVAL_REQUIRED', 'AWAITING_APPROVAL')
    if status in review_states or engine in review_states or status in ('검토중', '수정중'):
        return '검수'
    if status in ('작업중', 'RUNNING', 'WORKING') or engine in ('RUNNING', 'WORKING'):
        return '진행'
    return '대기'


def _task_rows(tasks, queue, approval_rows, diagnosis, now, qa_events=None):
    """One row per real task for the employee panel and the work summary."""
    positions = {(row['task'], row['step']): row['position'] for row in queue}
    by_task = {row.get('task'): row for row in diagnosis.get('tasks', [])}
    approvals = {}
    for row in approval_rows:
        if row.get('status') == '승인 대기':
            approvals.setdefault(row.get('task'), []).append(row)
    rows = []
    for task in tasks:
        if not isinstance(task.get('id'), str):
            continue
        steps = (task.get('workforce') or {}).get('steps') or []
        step = next((item for item in steps
                     if item.get('status') in ('RUNNING', 'PENDING', 'BLOCKED')), None)
        diag = by_task.get(task.get('id')) or {}
        stage = _stage(task, diag)
        pending = approvals.get(task.get('id'), [])
        result_files = task.get('result_files') or {}
        verdict = (qa_events or {}).get(task['id'])
        if verdict is None:
            verdict = ((task.get('delivery') or {}).get('qa') or {}).get('approved')
        if verdict is None:
            verdict = (task.get('content_qa') or {}).get('passed') if isinstance(task.get('content_qa'), dict) else None
        evidence = task.get('evidence') or {}
        critic = evidence.get('qa_verdict') or (evidence.get('critic') or {}).get('status')
        qa = 'PASS' if verdict is True else 'FAIL' if verdict is False else (
            critic if critic in ('PASS', 'FAIL', 'BLOCKED') else None)
        rows.append({
            'id': task.get('id'),
            'qa': qa, 'revision': task.get('revision'), 'rework_of': task.get('rework_of'),
            'title': str(task.get('title') or task.get('goal') or '')[:200],
            'team': task.get('team'), 'status': task.get('status'),
            'stage': stage,
            'engine_status': (task.get('workforce') or {}).get('status'),
            'step': (step or {}).get('id'), 'owner': (step or {}).get('owner'),
            'purpose': (step or {}).get('purpose'),
            'queue_position': positions.get((task.get('id'), (step or {}).get('id'))),
            'approvals': [{'id': row.get('id'), 'kind': row.get('kind'),
                           'remaining': (round(float(row.get('expires') or 0) - now)
                                         if float(row.get('expires') or 0) > now else None)}
                          for row in pending],
            'blocked_reason': diag.get('reason') if stage == '차단' else None,
            'next_action': diag.get('next_action') if stage == '차단' else None,
            'result_files': sorted(result_files)[:10],
            'last_event_at': diag.get('last_event_at'),
        })
    rows.sort(key=lambda row: (row['stage'] == '완료', row['stage'] == '대기',
                               row['title']))
    return rows


def _approval_rows(db, tasks, now):
    """Real approval requests with their own status and an exact task owner.

    Most existing rows have no employee column, so the owner comes only from
    the task's actual workforce step. A task with zero or several owners is
    reported without a single owner; it is never assigned to a team lead.
    """
    owners, running_owner = {}, {}
    for task in tasks:
        task_id = task.get('id')
        if not isinstance(task_id, str):
            continue
        workforce = task.get('workforce') or {}
        for step in workforce.get('steps') or []:
            owner = step.get('owner')
            if isinstance(owner, str) and owner:
                owners.setdefault(task_id, set()).add(owner)
                # An approval raised while one step runs belongs to that step,
                # not to every owner the task ever had.
                if step.get('status') == 'RUNNING':
                    running_owner.setdefault(task_id, set()).add(owner)
    rows = []
    for row in _safe(db, 'SELECT id, task, hash, action, expires, used, reserved '
                         'FROM approvals ORDER BY (used=0 AND reserved=0 AND expires=0) DESC, rowid DESC LIMIT 20'):
        used = int(row['used'] or 0)
        reserved = int(row['reserved'] or 0)
        expires = float(row['expires'] or 0)
        if used:
            status = '승인 완료'
        elif reserved:
            status = '예약됨'
        elif expires and expires <= now:
            status = '만료'
        else:
            status = '승인 대기'
        candidates = sorted(owners.get(row['task'], ()))
        running = running_owner.get(row['task'], set())
        owner = next(iter(running)) if len(running) == 1 else None
        if owner is None and len(candidates) == 1:
            owner = candidates[0]
        action = _json(row['action'])
        kind = action.get('kind') if isinstance(action, dict) else None
        rows.append({
            'id': row['id'], 'task': row['task'], 'hash': row['hash'],
            'awaiting_human': status == '승인 대기' and not expires,
            'kind': kind if isinstance(kind, str) else '미확인',
            'owner': owner, 'owners': candidates,
            'expires': expires, 'used': used, 'reserved': reserved,
            'status': status,
        })
    return rows


def _runs(db, now):
    """Live leases with heartbeat age; expired RUNNING is unconfirmed."""
    rows = []
    for row in _safe(db, 'SELECT * FROM workforce_runs ORDER BY started DESC LIMIT 20'):
        item = dict(row)
        lease = float(item.get('lease_until') or 0)
        heartbeat = float(item.get('heartbeat') or 0)
        status = item.get('status')
        if status == 'RUNNING' and max(lease, heartbeat) <= now:
            status = 'unconfirmed'
        rows.append({'task': item.get('task'), 'status': status,
                     'owner': item.get('owner'), 'fence': item.get('fence'),
                     'started': item.get('started'),
                     'heartbeat': heartbeat or None, 'lease_until': lease or None,
                     'recovered_from': item.get('recovered_from')})
    return rows


def _usage(db):
    rows = _safe(db, 'SELECT count(*), coalesce(sum(reserved),0) FROM calls')
    calls = rows[0] if rows else (0, 0)
    local = {'calls': 0, 'prompt_tokens': 0, 'output_tokens': 0,
             'measured_calls': 0, 'elapsed_ms': 0}
    for row in _safe(db, "SELECT data FROM events WHERE kind='local_result'"):
        data = _json(row[0])
        local['calls'] += 1
        for key in ('prompt_tokens', 'output_tokens'):
            if type(data.get(key)) is int:
                local[key] += data[key]
                local['measured_calls'] += 1
        if type(data.get('elapsed_ms')) is int:
            local['elapsed_ms'] += data.get('elapsed_ms')
    return {'reserved_calls': calls[0], 'reserved_tokens': calls[1],
            'local': local,
            'note': ('토큰 수는 로컬 모델이 실제로 보고한 값만 합산했습니다. '
                     '보고값이 없는 호출은 0이 아니라 measured_calls로 구분합니다.')}


def _intents(db):
    rows = _safe(db, 'SELECT status, count(*) FROM publish_intents GROUP BY status')
    counts = {row[0]: row[1] for row in rows}
    unknown = []
    for row in _safe(db, "SELECT id, kind, status, remote_post_id, error FROM publish_intents "
                         "WHERE status IN ('PREPARED','EXECUTING','UNKNOWN') "
                         "ORDER BY created_at DESC LIMIT 10"):
        unknown.append(dict(row))
    return {'counts': counts, 'open': unknown}


def _errors(db):
    rows = _safe(
        db,
        "SELECT at, task, kind, data FROM events WHERE kind IN ("
        "'t4_blog_factcheck_rejected','t4_youtube_review_rejected','t4_youtube_studio_rejected',"
        "'t5_editor_rejected','t4_investment_review_rejected','publish_intent_failed',"
        "'t5_youtube_studio_rejected','t3_blog_growth_failure_recorded',"
        "'workforce_reassigned','workforce_run_interrupted') "
        "ORDER BY seq DESC LIMIT 20")
    result = []
    for at, task, kind, raw in rows:
        data = _json(raw)
        result.append({'at': at, 'task': task, 'kind': kind,
                       'reason': str(data.get('reasons') or data.get('error') or
                                     data.get('status') or '')[:300]})
    return result


def _team_lessons(db, now):
    # Same eligibility rules as organization.search_memory, without schema
    # creation on this read-only connection. Never publish memory contents.
    counts = {}
    for row in _safe(db, "SELECT category, value FROM memories WHERE category LIKE 'team:%' "
                         "AND name LIKE 'exp-%' AND expires>?", (now,)):
        value = _json(row['value'])
        if not isinstance(value, dict) or value.get('verified') is not True:
            continue
        if isinstance(value.get('applies_when'), list) and value['applies_when']:
            team = row['category'].split(':', 1)[1]
            counts[team] = counts.get(team, 0) + 1
    return counts


def snapshot(state, *, now=None, executions=None):
    """Build the office view from persisted records only."""
    now = time.time() if now is None else now
    db = state.db
    latest = _latest_activity(db)
    models = _latest_models(db)
    tasks, current = _task_index(db, executions=executions)
    recent = {}
    for task in tasks:
        evidence = task.get('evidence') or {}
        owner = task.get('agent_id') or evidence.get('agent')
        if not isinstance(owner, str):
            continue
        checks = [c for c in evidence.get('checks') or []
                  if isinstance(c, dict) and type(c.get('ok')) is bool]
        rows = recent.setdefault(owner, [])
        if len(rows) < 5:
            inference = models.get(task.get('id')) or {}
            rows.append({'task': task.get('id'), 'status': task.get('status'),
                         'model_actual': inference.get('model'), 'node': inference.get('node'),
                         'title': str(task.get('title') or task.get('goal') or '')[:150],
                         'checks': len(checks), 'failed': [c.get('name') for c in checks if not c['ok']]})
    queue = _queue(tasks)
    runs = _runs(db, now)
    stopped = (Path(state.root) / 'STOP').exists()
    # Workforce runs keep task['status'] at PLANNED and record RUNNING only in
    # task['workforce'], so looking at status alone hides a task that is really
    # running and the office shows every employee as idle.
    running_tasks = [task for task in tasks
                     if not _closed(task) and task.get('status') not in ('REVIEW_REQUIRED', 'BLOCKED')
                     and (task.get('status') == 'RUNNING'
                          or (task.get('workforce') or {}).get('status') == 'RUNNING')]
    pending = _safe(db, 'SELECT count(*) FROM approvals WHERE used=0')
    approvals = pending[0][0] if pending else 0
    actionable = _safe(db, 'SELECT count(*) FROM approvals '
                         'WHERE used=0 AND reserved=0 AND expires>?', (now,))
    resumable = actionable[0][0] if actionable else 0
    approval_rows = _approval_rows(db, tasks, now)
    growth = {}
    for row in list_growth_direct(db):
        growth.setdefault(row['team_id'], []).append(row)
    applied = {}
    for row in _safe(db, 'SELECT agent_id, kind, name, outcome, count(*) AS n '
                         'FROM growth_usage GROUP BY agent_id, kind, name, outcome'):
        entry = applied.setdefault(row['agent_id'], {})
        key = f"{row['kind']}:{row['name']}"
        item = entry.setdefault(key, {'uses': 0, 'success': 0, 'failure': 0})
        item['uses'] += row['n']
        item[row['outcome']] = row['n']
    by_id = {task.get('id'): task for task in tasks
             if isinstance(task.get('id'), str)}
    agents = []
    for member in roster():
        activity = latest.get(member['id']) or {}
        owned = current.get(member['id'])
        if owned and activity.get('task') and activity['task'] != owned['task_id']:
            owned = None
        status = agent_status(activity, by_id.get(activity.get('task')), owned, now)
        if status == 'idle':
            owned = None
        own_versions = [row for row in growth.get(member['team_id'], [])
                        if row['agent_id'] == member['id'] and row['status'] == 'APPROVED'
                        and not str(row['source'] or '').startswith('baseline:')]
        active = max(own_versions, key=lambda row: row['version']) if own_versions else None
        inference = models.get(activity.get('task')) or {}
        actual = activity.get('model_actual') or inference.get('model')
        agents.append({
            'id': member['id'], 'team': member['team_id'], 'role': member['role'],
            'kind': member['kind'], 'model': member['model_policy'],
            'model_policy': member['model_policy'],
            'model_actual': actual,
            'model_node': inference.get('node') if actual == inference.get('model') else None,
            'state': {'assigned': 'queued'}.get(status, status),
            'current': owned,
            'recent_work': recent.get(member['id'], []),
            'last_activity': ({'at': activity.get('at'), 'task': activity.get('task'),
                               'assignment': activity.get('assignment'),
                               'detail': activity.get('detail'),
                               'step': activity.get('step'),
                               'model_actual': activity.get('model_actual'),
                               'started_at': activity.get('started_at'),
                               'finished_at': activity.get('finished_at')}
                              if activity else None),
            'growth_active_version': (active['version'] if active else None),
            'growth_candidate_count': sum(1 for row in growth.get(member['team_id'], [])
                                          if row['agent_id'] == member['id']
                                          and row['status'] == 'CANDIDATE'),
            'applied_skills': applied.get(member['id'], {}),
        })
    lessons = _team_lessons(db, now)
    per_team = {}
    for team_id, (name, _purpose, members) in TEAMS.items():
        rows = growth.get(team_id, [])
        per_team[team_id] = {
            'verified_lessons': lessons.get(team_id, 0),
            'team': name, 'members': len(members),
            'candidates': sum(1 for row in rows if row['status'] == 'CANDIDATE'),
            'approved': sum(1 for row in rows if row['status'] == 'APPROVED'),
            'rejected': sum(1 for row in rows if row['status'] == 'REJECTED'),
        }
    measured = []
    for row in _safe(db, 'SELECT team_id, agent_id, phase, metrics, status, created_at '
                         'FROM growth_runs ORDER BY created_at DESC LIMIT 20'):
        measured.append({'team': row['team_id'], 'agent': row['agent_id'],
                         'phase': row['phase'], 'status': row['status'],
                         'metrics': _json(row['metrics']), 'at': row['created_at']})
    handoffs = []
    for row in _safe(db, 'SELECT * FROM org_handoffs ORDER BY updated_at DESC LIMIT 20'):
        handoffs.append(dict(row))
    deliverables = {}
    for task in tasks:
        for path, value in (task.get('result_files') or {}).items():
            deliverables.setdefault(path, value)
    from .stall import diagnose
    events = []
    for at, task, kind, raw in _safe(db, 'SELECT at, task, kind, data FROM events '
                                         'ORDER BY seq DESC LIMIT 800'):
        events.append({'at': at, 'task': task, 'kind': kind, 'data': _json(raw)})
    diagnosis = diagnose(tasks, events, approval_rows, runs, now)
    qa_events = {}
    for row in _safe(db, "SELECT task, data FROM events WHERE kind='production_qa' ORDER BY seq DESC LIMIT 100"):
        result = _json(row['data'])
        if isinstance(result, dict) and type(result.get('passed')) is bool:
            qa_events.setdefault(row['task'], result['passed'])
    task_rows = _task_rows(tasks, queue, approval_rows, diagnosis, now, qa_events)
    stages = {}
    for row in task_rows:
        stages[row['stage']] = stages.get(row['stage'], 0) + 1
    return {
        'schema': 1, 'at': now, 'stopped': stopped,
        'summary': {'agents': len(agents),
                    'head': sum(1 for row in agents if row['kind'] == 'head'),
                    'leads': sum(1 for row in agents if row['kind'] == 'lead'),
                    'members': sum(1 for row in agents if row['kind'] == 'member'),
                    'running_tasks': len(running_tasks),
                    'approvals_pending': approvals,
                    'approvals_actionable': resumable,
                    'growth_candidates': sum(1 for row in growth.values() for item in row
                                             if item['status'] == 'CANDIDATE'),
                    'handoffs': len(handoffs),
                    'queued_steps': sum(1 for row in queue
                                        if row.get('task_status') != 'BLOCKED'),
                    'blocked_steps': sum(1 for row in queue
                                         if row.get('task_status') == 'BLOCKED'),
                    'interrupted_runs': sum(1 for row in runs
                                            if row['status'] == 'INTERRUPTED')},
        'queue': queue, 'runs': runs, 'tasks': task_rows, 'stages': stages,
        'agents': agents, 'teams': per_team, 'measured_growth': measured,
        'handoffs': handoffs, 'approvals': {'pending': approvals,
                                            'actionable': resumable,
                                            'rows': approval_rows},
        'usage': _usage(db), 'intents': _intents(db), 'errors': _errors(db),
        'deliverables': deliverables, 'diagnosis': diagnosis,
        'notice': ('모든 값은 저장된 실행 기록에서만 계산했습니다. '
                   '기록이 없는 항목은 비워 두고 추정하지 않습니다.'),
    }


def list_growth_direct(db):
    return [dict(row) for row in _safe(
        db, 'SELECT * FROM org_growth_versions ORDER BY team_id, version')]


def ops_line(state):
    """One compact status line for the existing Team Office header."""
    owned = False
    if isinstance(state, (str, Path)):
        try:
            state = ReadOnlyState(state)
            owned = True
        except sqlite3.Error:
            return '운영 기록 확인 불가'
    try:
        view = snapshot(state)
    except sqlite3.Error:
        return '운영 기록 확인 불가'
    finally:
        if owned:
            state.close()
    usage = view['usage']['local']
    parts = ['STOP 중단됨' if view['stopped'] else 'STOP 정상',
             f"승인 대기 {view['approvals']['pending']}",
             f"실행 중 {view['summary']['running_tasks']}",
             f"성장 후보 {view['summary']['growth_candidates']}",
             f"대기 {view['summary']['queued_steps']}",
             f"차단 {view['summary']['blocked_steps']}",
             f"로컬 호출 {usage['calls']}"]
    if view['intents']['counts'].get('UNKNOWN'):
        parts.append(f"게시 UNKNOWN {view['intents']['counts']['UNKNOWN']}")
    if view['errors']:
        parts.append(f"최근 오류 {len(view['errors'])}")
    return ' · '.join(parts)
