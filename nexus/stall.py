"""Why a board task is not moving — a read-only diagnosis contract.

Every value comes from stored records (tasks, events, approvals, workforce
runs). A task with no evidence is reported as `no_activity`; it is never
labelled running, stalled or failed by guessing.
"""
import time

ACTIVE = {'PLANNED', 'APPROVED', 'RUNNING', 'QUEUED', 'REWORK',
          'APPROVAL_REQUIRED', 'PLAN_REVIEW', 'REQUEST_REVIEW', 'REVIEW_REQUIRED'}
WAITING = {'APPROVAL_REQUIRED', 'PLAN_REVIEW', 'REQUEST_REVIEW', 'REVIEW_REQUIRED'}
FINISHED = {'COMPLETED'}
FAILED = {'FAILED', 'BLOCKED', 'CANCELLED'}
# Kinds that mean "this attempt failed" for the retry-loop guard.
FAIL_MARKERS = ('rejected', 'failed', 'failure', 'invalidated', 'blocked')
LATENCY_SECONDS = 180
QUEUE_SECONDS = 60

CAUSES = {
    'completed': '완료',
    'failed': '실패',
    'blocked': '차단 — 사람 재개 필요',
    'awaiting_review': '사람 검토 대기',
    'awaiting_plan_approval': '계획 승인 대기',
    'approval_wait': '승인 대기',
    'queue_stalled': '큐 정체 — 실행 엔진이 가져가지 않음',
    'engine_not_connected': '실행 엔진 미연결',
    'model_latency': '모델 응답 지연',
    'restart_recovery_missing': '재시작 후 상태 복구 누락',
    'board_engine_mismatch': '보드와 엔진 상태 불일치',
    'retry_loop': '같은 오류 반복',
    'running': '정상 실행 중',
    'no_activity': '실행 기록 없음',
}


def _at(event):
    try:
        return float(event.get('at') or 0)
    except (TypeError, ValueError):
        return 0.0


def _tail_failures(events, limit=3):
    """The newest unbroken run of failed attempts, newest first."""
    rows = []
    for event in sorted(events, key=_at, reverse=True):
        kind = str(event.get('kind') or '')
        if not any(marker in kind for marker in FAIL_MARKERS):
            break
        rows.append(event)
        if len(rows) >= limit:
            break
    return rows


def _reason(event):
    data = event.get('data')
    if isinstance(data, dict):
        for key in ('reasons', 'reason', 'error', 'detail', 'status'):
            value = data.get(key)
            if isinstance(value, list) and value:
                return str(value[0])[:300]
            if isinstance(value, str) and value.strip():
                return value[:300]
    return str(event.get('kind') or '')[:300]


def _row(task, events, runs, approvals, now):
    status = str(task.get('status') or 'PLANNED')
    workforce = task.get('workforce') or {}
    engine = str(workforce.get('status') or '')
    task_events = [event for event in events
                   if str(event.get('task')) == str(task.get('id'))]
    task_events.sort(key=_at)
    last = task_events[-1] if task_events else None
    last_at = _at(last) if last else 0.0
    age = round(now - last_at, 1) if last_at else None
    run = next((row for row in sorted(runs, key=lambda r: float(r.get('started') or 0),
                                      reverse=True)
                if str(row.get('task')) == str(task.get('id'))), None)
    starts = [event for event in task_events if event.get('kind') == 'local_start']
    results = [event for event in task_events if event.get('kind') == 'local_result']
    open_call = bool(starts) and (not results or _at(results[-1]) < _at(starts[-1]))
    pend = [row for row in approvals
            if str(row.get('task')) == str(task.get('id'))
            and not row.get('used')]
    reasons = _tail_failures(task_events)
    steps = workforce.get('steps') or []
    step = next((item for item in steps
                 if item.get('status') in ('RUNNING', 'PENDING', 'BLOCKED')), None)
    owner = (step or {}).get('owner')
    result_files = task.get('result_files') or {}
    cause, stalled, recoverable = 'running', False, True

    if status in FINISHED:
        cause, stalled, recoverable = 'completed', False, False
    elif status in FAILED:
        cause = 'blocked' if status == 'BLOCKED' else 'failed'
        stalled, recoverable = False, status == 'BLOCKED'
    elif len(reasons) >= 3 or (workforce.get('attempts') or 0) >= 3:
        cause, stalled, recoverable = 'retry_loop', True, False
    elif (status in WAITING and not pend) or engine in ('REVIEW_REQUIRED', 'APPROVAL_REQUIRED') and not pend:
        if status == 'PLAN_REVIEW':
            cause = 'awaiting_plan_approval'
        else:
            cause = 'awaiting_review'
        stalled, recoverable = False, False
        if engine == 'REVIEW_REQUIRED' and not result_files:
            cause, stalled = 'board_engine_mismatch', True
    elif pend:
        cause, stalled = 'approval_wait', False
        recoverable = any(float(row.get('expires') or 0) <= 0
                          or float(row.get('expires') or 0) > now for row in pend)
    elif status == 'COMPLETED' and engine not in ('', 'COMPLETED') and not result_files:
        cause, stalled = 'board_engine_mismatch', True
    elif open_call and now - _at(starts[-1]) > LATENCY_SECONDS:
        cause, stalled = 'model_latency', True
    elif run and str(run.get('status')).upper() == 'RUNNING':
        heartbeat = float(run.get('heartbeat') or 0)
        lease = float(run.get('lease_until') or 0)
        if max(heartbeat, lease) <= now and not starts:
            cause, stalled = 'restart_recovery_missing', True
        elif not starts and now - float(run.get('started') or now) > QUEUE_SECONDS:
            cause, stalled = 'engine_not_connected', True
        else:
            cause, stalled = 'running', False
    elif status in ('PLANNED', 'APPROVED', 'QUEUED', 'RUNNING'):
        if status == 'RUNNING' or any(s.get('status') == 'RUNNING' for s in steps):
            cause = 'running' if age is not None and age <= LATENCY_SECONDS \
                else 'queue_stalled'
            stalled = cause == 'queue_stalled'
        elif age is not None and age > QUEUE_SECONDS:
            cause, stalled = 'queue_stalled', True
        else:
            cause, stalled, recoverable = 'no_activity', False, None
        if cause == 'queue_stalled':
            recoverable = True
    elif not last:
        cause, stalled, recoverable = 'no_activity', False, None
    else:
        cause, stalled = 'no_activity', False

    return {
        'task': task.get('id'),
        # Engine tasks store their text as `goal`; board rows use `title`.
        'title': str(task.get('title') or task.get('goal') or '')[:200],
        'status': status, 'engine_status': engine or None,
        'step': (step or {}).get('id'), 'owner': owner,
        'cause': cause, 'label': CAUSES.get(cause, cause),
        'stalled': bool(stalled), 'recoverable': recoverable,
        'age_seconds': age, 'last_event_at': last_at or None,
        'last_event': (last or {}).get('kind'),
        'last_model': next((event.get('data', {}).get('model')
                            for event in reversed(results)
                            if isinstance(event.get('data'), dict)), None),
        'reason': _reason(reasons[0]) if reasons else None,
        'artifact_paths': sorted(result_files)[:10],
        'evidence': [{'at': _at(event), 'kind': event.get('kind')}
                     for event in task_events[-5:]],
        'next_action': _next(cause),
    }


def _next(cause):
    return {
        'completed': '없음 — 완료된 업무입니다',
        'failed': '실패 원인을 확인한 뒤 같은 요구사항으로 재등록하세요',
        'blocked': '사람이 차단 사유를 확인하고 재개를 승인해야 합니다',
        'awaiting_review': '사용자 검토 결과를 반영하세요 (완료 아님)',
        'awaiting_plan_approval': '계획 승인 여부를 결정하세요',
        'approval_wait': '승인 대기 중 — 다른 업무는 계속 실행됩니다',
        'queue_stalled': '실행 엔진(워커)이 살아 있는지 확인하고 깨우세요',
        'engine_not_connected': '엔진 연결·모델 서버 주소를 확인하세요',
        'model_latency': '로컬 모델 응답 한도를 넘었습니다 — 재시도 또는 모델 교체',
        'restart_recovery_missing': '만료된 실행 임차를 회수해 같은 단계부터 재개하세요',
        'board_engine_mismatch': '보드 상태를 엔진의 실제 결과와 다시 맞추세요',
        'retry_loop': '자동 재시도를 멈추고 실패 단계만 사람이 재실행하세요',
        'running': '계속 실행 중입니다',
        'no_activity': '업무를 실행할 엔진에 배정하세요',
    }.get(cause, '원인을 확인하세요')


def diagnose(tasks, events, approvals=(), runs=(), now=None):
    """Return the per-task diagnosis contract plus a summary."""
    now = time.time() if now is None else now
    rows = [_row(task, list(events), list(runs), list(approvals), now)
            for task in tasks if isinstance(task, dict)]
    counts = {}
    for row in rows:
        counts[row['cause']] = counts.get(row['cause'], 0) + 1
    return {
        'schema': 1, 'at': now, 'tasks': rows, 'counts': counts,
        'stalled': sum(1 for row in rows if row['stalled']),
        'awaiting_human': sum(1 for row in rows if row['cause'].startswith('awaiting')),
        'approval_wait': counts.get('approval_wait', 0),
        'note': ('저장된 업무·이벤트·승인·실행 임차 기록만으로 판정했습니다. '
                 '기록이 없으면 no_activity이며 정체로 단정하지 않습니다.'),
    }


def diagnose_db(db, now=None):
    """Read the same contract from a live NEXUS state database."""
    import json
    tasks = []
    for (raw,) in db.execute('SELECT data FROM tasks ORDER BY rowid DESC LIMIT 50'):
        try:
            tasks.append(json.loads(raw))
        except (TypeError, ValueError):
            continue
    events = []
    for at, task, kind, raw in db.execute(
            'SELECT at, task, kind, data FROM events ORDER BY seq DESC LIMIT 800'):
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            data = {}
        events.append({'at': at, 'task': task, 'kind': kind, 'data': data})
    approvals = [dict(row) for row in db.execute(
        'SELECT task, used, reserved, expires FROM approvals')]
    runs = [dict(row) for row in db.execute(
        'SELECT task, status, started, heartbeat, lease_until, owner '
        'FROM workforce_runs ORDER BY started DESC LIMIT 50')]
    return diagnose(tasks, events, approvals, runs, now)
