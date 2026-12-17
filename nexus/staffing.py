"""Staffing contract for the 37 logical profiles (SPRINT 41 / PHASE 2).

`workforce.select_agent` already ranks members by tool, role term, verified
growth and current load. This module adds the rules the 37-person report needs
and that are checkable without a model call:

- one explicit contract per profile: capabilities, difficulty band, authority
- a workload limit per member, counted from real open steps
- conflict prevention inside one task
- reassignment of steps that wait too long
- handover of a failed task to another member of the same team
- team-lead review and integration of member outputs
- per-agent performance from real task records, never from the roster

It is a deterministic contract layer. It does not start models, grant OS
permissions or approve its own work.
"""
import time
import tempfile
from uuid import uuid4
from contextlib import contextmanager
from pathlib import Path

from .organization import TEAMS, profile, roster, team_profiles
from .state import Blocked

# S45 실행 근거의 승인된 범위. 런타임에 보고서 파일을 권한 근거로 읽지 않는다.
_EXECUTION_STATUS = {
    agent: status for status, ids in {
        'ACTIVE': 'HQ-0 T1-L T1-2 T2-L T2-2 T3-L T3-3 T4-3 T6-L T6-2 T6-4',
        'PARTIAL': 'T1-1 T1-3 T1-4 T2-3 T3-2 T4-2 T4-5 T5-1 T6-1',
        'DISPLAY_ONLY': 'T3-1 T3-4 T3-5 T4-L T4-1 T4-4 T6-3 T6-5',
        'BLOCKED': 'T1-5 T2-1 T2-4 T2-5 T5-L T5-2 T5-3 T5-4 T5-5',
    }.items() for agent in ids.split()
}


# S54 운영 등급은 직원별 도구 가용성과 별개다. HTTP 입력이나 환경 변수로 해제하지 않는다.
# S57: 납품 미완료 팀은 운영 경로에서 차단한다. T2는 DISABLED(명시 검증 폴더만),
# T3·T5는 TEST_ONLY(격리 작업 폴더만)로 같은 게이트를 쓴다.
TEAM_GRADES = {'T2': 'DISABLED', 'T3': 'TEST_ONLY', 'T5': 'TEST_ONLY'}
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_verification_roots = set()
_verification_temp = tempfile.gettempdir()


@contextmanager
def verification_directory(*, preserve=False):
    """검증 전용 새 작업 공간만 해당 프로세스에서 한시적으로 허용한다."""
    parent = Path(__file__).resolve().parents[1] / '.nexus-temp' / 'sprint52_53' if preserve else None
    if parent:
        parent.mkdir(exist_ok=True, parents=True)
        if parent.resolve() != parent:
            raise Blocked('검증 폴더 연결 변경')
        root = parent / ('t2-' + uuid4().hex[:12])
        root.mkdir()
    else:
        root = Path(tempfile.mkdtemp(prefix='nx55-', dir=_verification_temp)).resolve()
    _verification_roots.add(root)
    try:
        yield root
    finally:
        _verification_roots.discard(root)


def _inside(state, workspace, root):
    root = Path(root).resolve()
    state_root = Path(state).resolve()
    if not state_root.is_relative_to(root):
        return False
    if workspace is None:
        return True
    return Path(workspace).resolve().is_relative_to(root)


def execution_allowed(team, state, workspace=None):
    grade = TEAM_GRADES.get(team)
    if grade not in ('DISABLED', 'TEST_ONLY'):
        return True
    if not state:
        return False
    if any(_inside(state, workspace, root) for root in _verification_roots):
        return True
    if grade == 'DISABLED':
        return False
    # TEST_ONLY: 격리 시험 상태(.nexus-temp)와 격리 작업 폴더(하위 폴더)만 허용.
    # 실제 운영 폴더(.nexus, sandbox 루트)는 차단한다.
    sandbox = (_PROJECT_ROOT / 'sandbox').resolve()
    state_isolated = Path(state).resolve().is_relative_to(_PROJECT_ROOT / '.nexus-temp')
    work_isolated = workspace is None or (
        Path(workspace).resolve().is_relative_to(_PROJECT_ROOT / '.nexus-temp') or
        (Path(workspace).resolve().is_relative_to(sandbox)
         and Path(workspace).resolve() != sandbox))
    if state_isolated and work_isolated:
        return True
    return not _inside(state, workspace, _PROJECT_ROOT)


def require_execution(store, team, task_id=None, workspace=None):
    if execution_allowed(team, getattr(store, 'root', None), workspace):
        return
    grade = TEAM_GRADES.get(team) or 'DISABLED'
    label = 'DISABLED' if grade == 'DISABLED' else 'TEST_ONLY'
    reason = f'{team} {label} · 운영 실행 차단. 별도 격리 검증만 허용'
    if store is not None:
        store.event(task_id or '', 'runtime_blocked', {'team': team, 'reason': reason})
    raise Blocked(reason)


def execution_status(agent):
    return _EXECUTION_STATUS.get(agent, 'UNVERIFIED')


def eligible(agent):
    return execution_status(agent) in ('ACTIVE', 'PARTIAL')


def check_dependencies(task, step):
    completed = {s['id'] for s in (task.get('workforce') or {}).get('steps', [])
                 if s.get('status') == 'COMPLETED'}
    pending = set(step.get('depends_on') or []) - completed
    if pending:
        raise Blocked('선행 단계 미완료: ' + ', '.join(sorted(pending)))


def check_assignment(store, task):
    store.check_stop()
    if (task.get('superseded_by') or task.get('status') in _CLOSED + (
            'PLAN_REVIEW', 'APPROVAL_REQUIRED', 'PLAN_APPROVAL_REQUIRED',
            'AWAITING_APPROVAL', 'PENDING_APPROVAL', 'REVIEW_REQUIRED')):
        raise Blocked('종료되었거나 승인·검토 대기 중인 업무입니다')


CAPACITY_PER_MEMBER = 2
LONG_WAIT_SECONDS = 120
DIFFICULTY_BANDS = ('low', 'normal', 'high')
_OPEN = ('PENDING', 'RUNNING', 'BLOCKED')
_DONE = ('COMPLETED',)
_FAILED = ('FAILED',)
_CLOSED = ('CANCELLED', 'DONE', 'COMPLETED', 'ROLLED_BACK', 'STOPPED')

# The order matters: the first matching term sets the specialty.
SPECIALTY_TERMS = {
    '시장': 'research', '트렌드': 'research', '조사': 'research', '자료': 'research',
    '대본': 'write', '원고': 'write', '작성': 'write',
    '영상': 'media', '음성': 'media', '편집': 'media', '썸네일': 'media',
    '채널': 'media', '운영': 'seo', 'SEO': 'seo',
    '요구사항': 'design', '설계': 'design',
    '백엔드': 'code', '프론트': 'code', '앱': 'code', '빌드': 'code',
    '유지보수': 'test', '통합': 'test', '회귀': 'test', '검증': 'test',
    '키워드': 'seo',
    '역질문': 'review', '품질': 'review', '결함': 'review', '보안': 'review',
    '인수': 'review',
    '실행': 'execute', '모델': 'execute', '도구': 'execute',
    '자원': 'execute', '성능': 'execute', '개선': 'experiment',
    '주식': 'market_data', 'ETF': 'market_data', '코인': 'market_data',
    '거시경제': 'market_data', '온체인': 'market_data',
    '퀀트': 'backtest', '백테스트': 'backtest', '리스크': 'risk', '위험': 'risk',
}

# A step id declares the tool and the difficulty it usually carries.
STEP_NEEDS = {
    'plan': ('plan', 'high'), 'decompose': ('plan', 'high'),
    'brief': ('plan', 'normal'), 'research': ('research', 'normal'),
    'write': ('write', 'normal'), 'script': ('write', 'normal'),
    'blog': ('write', 'normal'), 'draft': ('seo', 'normal'),
    'compose': ('write', 'normal'), 'seo': ('seo', 'high'),
    'youtube': ('media', 'high'), 'narration': ('media', 'high'),
    'video': ('media', 'high'), 'render': ('media', 'high'),
    'source': ('media', 'normal'), 'transcribe': ('media', 'high'),
    'implement': ('code', 'high'), 'build': ('code', 'high'),
    'prepare': ('code', 'normal'), 'test': ('test', 'high'),
    'verify': ('execute', 'high'), 'qa': ('review', 'high'),
    'review': ('review', 'high'), 'inventory': ('review', 'normal'),
    'static': ('review', 'normal'), 'container': ('execute', 'high'),
    'collect': ('review', 'normal'), 'select': ('media', 'normal'),
    'data': ('market_data', 'normal'), 'backtest': ('backtest', 'high'),
    'risk': ('review', 'high'), 'browser': ('test', 'high'),
    'handoff': ('delegate', 'normal'), 'report': ('report', 'high'),
}


def _specialty(row):
    role = row['role']
    for term, capability in SPECIALTY_TERMS.items():
        if term.casefold() in role.casefold():
            return capability
    return None


def _band(row, capability):
    """Difficulty band a profile may take without a lead.

    A member whose specialty matches the capability can take high difficulty;
    a member with the tool but another specialty takes normal; otherwise low.
    """
    if row['kind'] == 'lead':
        return 'high'
    if _specialty(row) == capability:
        return 'high'
    if capability in row['allowed_tools']:
        return 'normal'
    return 'low'


def contract(agent_id):
    """One checkable execution contract for a profile."""
    row = profile(agent_id)
    specialty = _specialty(row)
    return {
        'id': row['id'], 'team_id': row['team_id'], 'kind': row['kind'],
        'role': row['role'],
        'capabilities': list(row['allowed_tools']),
        'specialty': specialty, 'execution_status': execution_status(agent_id),
        'difficulty': {'low': 'low', 'normal': 'normal', 'high': 'high'}[
            'high' if row['kind'] == 'lead' else ('high' if specialty else 'normal')],
        'capacity': CAPACITY_PER_MEMBER,
        'authority': ('delegate' if 'delegate' in row['allowed_tools'] else 'execute'),
        'model_policy': row['model_policy'],
        'memory_scope': row['memory_scope'],
        'growth_enabled': row['growth_enabled'],
    }


def contracts():
    """All 37 contracts, validated. Raises when a profile cannot execute."""
    rows = roster()
    result, gaps = [], []
    for row in rows:
        item = contract(row['id'])
        result.append(item)
        if row['kind'] == 'member' and not item['specialty']:
            gaps.append({'agent_id': row['id'], 'reason': '전문 분야 판정 불가'})
        if not item['capabilities']:
            gaps.append({'agent_id': row['id'], 'reason': '실행 도구 없음'})
    if gaps:
        raise Blocked('직원 실행 계약 누락: ' + str(gaps[:3]))
    leads = [row for row in result if row['id'].endswith('-L')]
    if len(leads) != 6 or any(row['authority'] != 'delegate' for row in leads):
        raise Blocked('팀장 6명의 위임 권한이 확인되지 않습니다')
    if any(row['team_id'] == 'HQ' and row['id'] != 'HQ-0' for row in result):
        raise Blocked('총괄 조직은 1명이어야 합니다')
    return result


def needs_for(step_id, *, difficulty=None):
    """Tool and difficulty a step id requires."""
    tool, band = STEP_NEEDS.get(step_id, ('code', 'normal'))
    return tool, difficulty or band


def workload(store):
    """Open step count per owner across real tasks."""
    result = {}
    for task in store.tasks():
        if task.get('status') in _CLOSED or task.get('superseded_by'):
            continue
        for step in (task.get('workforce') or {}).get('steps') or []:
            owner = step.get('owner')
            if not owner:
                continue
            entry = result.setdefault(owner, {'open': 0, 'tasks': set()})
            if step.get('status') in _OPEN:
                entry['open'] += 1
                if step.get('status') == 'RUNNING':
                    entry['running'] = True
                entry['tasks'].add(task['id'])
    for agent_id, entry in result.items():
        entry['tasks'] = len(entry['tasks'])
        entry['capacity'] = CAPACITY_PER_MEMBER
        entry['full'] = entry['open'] >= CAPACITY_PER_MEMBER
    return result


def _task_owners(store, task_id):
    if not task_id:
        return set()
    try:
        task = store.task(task_id)
    except Blocked:
        return set()
    return {step.get('owner') for step in
            (task.get('workforce') or {}).get('steps') or [] if step.get('owner')}


def plan(store, *, team_id, need, difficulty='normal', task_id=None, exclude=(),
         want_lead=False):
    """Pick a member for a need, or raise Blocked with the measured reason.

    Rules: the tool must be allowed, the difficulty band must cover the need,
    open steps must stay under capacity, and a member cannot take a second
    step of the same task (conflict prevention).
    """
    if team_id not in TEAMS:
        raise Blocked('알 수 없는 팀: ' + str(team_id))
    if difficulty not in DIFFICULTY_BANDS:
        raise Blocked('알 수 없는 업무 난이도: ' + str(difficulty))
    require_execution(store, team_id, task_id)
    check_assignment(store, store.task(task_id) if task_id else {})
    rows = team_profiles(team_id)
    if want_lead:
        rows = [row for row in rows if row['kind'] == 'lead']
    else:
        rows = [row for row in rows if row['kind'] == 'member']
    load = workload(store)
    busy = _task_owners(store, task_id)
    order = {band: index for index, band in enumerate(DIFFICULTY_BANDS)}
    checked, candidates = [], []
    for row in rows:
        if row['id'] in exclude or row['id'] in busy:
            continue
        if not eligible(row['id']):
            checked.append({'agent_id': row['id'], 'reason': execution_status(row['id'])})
            continue
        item = contract(row['id'])
        if need not in item['capabilities']:
            continue
        if order[_band(row, need)] < order[difficulty]:
            continue
        entry = load.get(row['id']) or {}
        if entry.get('running') or entry.get('open', 0) >= CAPACITY_PER_MEMBER:
            checked.append({'agent_id': row['id'], 'reason': '업무량 상한'})
            continue
        candidates.append((0 if item['specialty'] == need else 1,
                           entry.get('open', 0), row['id']))
        checked.append({'agent_id': row['id'], 'reason': '가능'})
    if not candidates:
        raise Blocked(f'{team_id}/{need} 담당자 없음: ' + str(checked[:4]))
    candidates.sort()
    return {'agent_id': candidates[0][2], 'need': need,
            'difficulty': difficulty, 'team_id': team_id,
            'checked': checked}


def conflicts(store):
    """Same member with two open steps of one task is a conflict."""
    found = []
    for task in store.tasks():
        if task.get('status') in _CLOSED or task.get('superseded_by'):
            continue
        counts = {}
        for step in (task.get('workforce') or {}).get('steps') or []:
            owner = step.get('owner')
            if owner and step.get('status') in _OPEN:
                counts.setdefault(owner, []).append(step.get('id'))
        for owner, steps in counts.items():
            if len(steps) > 1:
                found.append({'task': task['id'], 'agent_id': owner,
                              'steps': steps})
    return found


def reassign_long_waiting(store, *, threshold=LONG_WAIT_SECONDS, now=None):
    """Move a PENDING step to a free member after it waits too long.

    The step keeps its id and artifacts; only the owner changes, and the event
    records the old owner, the new owner and the measured wait. A team with no
    free member keeps the step and is reported as `stuck`.
    """
    now = time.time() if now is None else now
    moved, stuck = [], []
    for task in store.tasks():
        if task.get('status') in _CLOSED or task.get('superseded_by'):
            continue
        for step in (task.get('workforce') or {}).get('steps') or []:
            if step.get('status') != 'PENDING':
                continue
            started = step.get('assigned_at') or step.get('started_at') or task.get('created_at') or now
            waited = now - started
            if waited < threshold:
                continue
            owner = step.get('owner')
            if not owner:
                continue
            row = profile(owner)
            need, band = needs_for(step.get('id'), difficulty=step.get('difficulty'))
            try:
                check_dependencies(task, step)
                choice = plan(store, team_id=row['team_id'], need=need,
                              difficulty=band, task_id=task['id'],
                              exclude=(owner,))
            except Blocked as exc:
                stuck.append({'task': task['id'], 'step': step.get('id'),
                              'agent_id': owner, 'waited_seconds': round(waited, 1),
                              'reason': str(exc)[:200]})
                continue
            _transfer(task, step, choice['agent_id'], now)
            task.setdefault('staffing', []).append({
                'step': step.get('id'), 'from': owner,
                'to': choice['agent_id'], 'reason': 'long_waiting',
                'waited_seconds': round(waited, 1), 'at': now})
            store.save(task)
            store.event(task['id'], 'staffing_reassigned', {
                'step': step.get('id'), 'from': owner,
                'to': choice['agent_id'], 'waited_seconds': round(waited, 1)})
            moved.append({'task': task['id'], 'step': step.get('id'),
                          'from': owner, 'to': choice['agent_id'],
                          'waited_seconds': round(waited, 1)})
    return {'moved': moved, 'stuck': stuck, 'threshold': threshold}


def _transfer(task, step, target, now):
    old = step['owner']
    step.update(owner=target, assigned_at=now)
    # An owner may still have other roles on the task.
    wf = task['workforce']
    for row in list(wf.get('assignment') or []):
        if row.get('agent_id') != old:
            continue
        new = dict(row, agent_id=target, role=profile(target)['role'])
        if any(s.get('owner') == old for s in wf['steps']):
            wf['assignment'].append(new)
        else:
            row.update(new)
        break


def handover_failed(store, *, task_id, reason, to_agent=None):
    """Give a failed task to another member of the same team.

    The result is a staffing record and an event. The task itself is not
    marked complete: the new owner still has to produce the artifact.
    """
    task = store.task(task_id)
    steps = (task.get('workforce') or {}).get('steps') or []
    failed = next((step for step in steps if step.get('status') in _FAILED), None)
    if failed is None:
        raise Blocked('실패 단계가 없어 인수인계할 수 없습니다')
    owner = failed.get('owner')
    row = profile(owner)
    if task.get('status') in _CLOSED or task.get('superseded_by'):
        raise Blocked('종료되었거나 대체된 업무입니다')
    need, band = needs_for(failed.get('id'), difficulty=failed.get('difficulty'))
    excluded = {owner}
    if to_agent is not None:
        excluded.update(p['id'] for p in team_profiles(row['team_id']) if p['id'] != to_agent)
    check_dependencies(task, failed)
    choice = plan(store, team_id=row['team_id'], need=need, difficulty=band,
                  task_id=task_id, exclude=excluded)
    record = {'task': task_id, 'step': failed.get('id'), 'from': owner,
              'to': choice['agent_id'], 'reason': str(reason)[:300],
              'at': time.time()}
    failed.setdefault('failed_attempts', []).append({
        key: failed.pop(key) for key in ('detail', 'artifacts', 'started_at', 'finished_at')
        if key in failed})
    failed['failed_attempts'][-1].update(owner=owner, reason=record['reason'])
    _transfer(task, failed, record['to'], record['at'])
    failed['status'] = 'PENDING'
    task.setdefault('staffing', []).append(
        {'step': failed.get('id'), 'from': owner, 'to': choice['agent_id'],
         'reason': 'failed_handover', 'detail': str(reason)[:300],
         'at': record['at']})
    store.save(task)
    store.event(task_id, 'staffing_handover', record)
    return record


def lead_review(store, *, task_id):
    """Team-lead integration check over the members' real outputs."""
    task = store.task(task_id)
    steps = (task.get('workforce') or {}).get('steps') or []
    teams = {profile(step['owner'])['team_id'] for step in steps
             if step.get('owner')}
    if len(teams) != 1:
        raise Blocked('한 팀의 업무만 팀장 검토할 수 있습니다: ' + str(sorted(teams)))
    team_id = teams.pop()
    lead = team_id + '-L'
    lead_row = profile(lead)
    missing = [step.get('id') for step in steps
               if not step.get('owner') or step.get('status') not in _DONE]
    members = sorted({step.get('owner') for step in steps if step.get('owner')})
    verdict = 'PASS' if not missing else 'FAIL'
    record = {'task': task_id, 'team_id': team_id, 'lead': lead,
              'lead_role': lead_row['role'],
              'members': members, 'missing': missing, 'verdict': verdict,
              'at': time.time()}
    store.event(task_id, 'team_lead_review', record)
    return record


def performance(store):
    """Per-agent outcome counts from real task records."""
    result = {}

    def entry(agent_id):
        return result.setdefault(agent_id, {
            'agent_id': agent_id, 'assigned': 0, 'completed': 0,
            'failed': 0, 'open': 0, 'tasks': 0})

    for task in store.tasks():
        owners = set()
        for step in (task.get('workforce') or {}).get('steps') or []:
            owner = step.get('owner')
            if not owner:
                continue
            for failure in step.get('failed_attempts') or []:
                if isinstance(failure, dict) and failure.get('owner'):
                    prior = entry(failure['owner'])
                    prior['assigned'] += 1
                    prior['failed'] += 1
                    owners.add(failure['owner'])
            item = entry(owner)
            item['assigned'] += 1
            owners.add(owner)
            if step.get('status') in _DONE:
                item['completed'] += 1
            elif step.get('status') in _FAILED:
                item['failed'] += 1
            elif step.get('status') in _OPEN:
                item['open'] += 1
        for owner in owners:
            entry(owner)['tasks'] += 1
    return result


def snapshot(store):
    """Aggregate staffing state for the evidence file."""
    load = workload(store)
    rows = []
    for item in contracts():
        entry = load.get(item['id']) or {}
        rows.append({**item, 'open_steps': entry.get('open', 0),
                     'open_tasks': entry.get('tasks', 0),
                     'full': bool(entry.get('full'))})
    return {
        'total': len(rows),
        'capacity_per_member': CAPACITY_PER_MEMBER,
        'over_capacity': [row['id'] for row in rows
                          if row['open_steps'] > CAPACITY_PER_MEMBER],
        'conflicts': conflicts(store),
        'contracts': rows,
        'performance': performance(store),
    }
