"""Measured capability audit of the 37 logical organization profiles.

A profile is not a worker merely because it exists. This module joins the fixed
roster with the code paths that can actually assign or execute it, and with the
real sprint-40 artifact runs. Every status below is traceable to one of those
facts; nothing is upgraded because a character is drawn in the office.
"""
from .organization import roster, team_profiles

STATUSES = ('ACTIVE', 'PARTIAL', 'DISPLAY_ONLY', 'BLOCKED', 'UNVERIFIED')
TEAM_EXECUTORS = {
    'HQ': ('local planner (nexus.local role=planner)',),
    'T1': ('youtube_studio.run_workflow', 'nexus.workforce kind=youtube'),
    'T2': ('nexus.engine contract/plan', 'nexus.workforce kind=local_app',
           'nexus.isolation (Docker)'),
    'T3': ('blog_live.run_blog_topic_workflow', 'nexus.workforce kind=production'),
    'T4': ('nexus.qa', 'nexus.workforce kind=review'),
    'T5': ('nexus.devtools', 'nexus.investing verification'),
    'T6': ('nexus.investing.run_investment_workflow',),
}
BLOCKED_RESOURCES = {
    'T2': 'Docker 데몬 미실행: 생성 프로그램 단위 테스트 격리 실행 불가',
    'T1': '로컬 TTS/FFmpeg 영상 렌더 자원 미확인: 대본·자막까지만 검증',
    'T5': 'Docker 데몬 미실행: 격리 컨테이너 회귀 불가',
}


def _assignments(workforce_module=None):
    """Default owner of every step for each executable kind."""
    if workforce_module is None:
        from . import workforce as workforce_module
    result = {}
    for kind in ('youtube', 'production', 'local_app', 'review', 'investment',
                 'report'):
        try:
            result[kind] = {row['step']: row['agent_id']
                            for row in workforce_module._assignment(kind, None)}
        except Exception:
            result[kind] = {}
    return result


def audit(*, executed=None, installed_models=None, assignments=None,
          blocked=None):
    """Build the per-agent matrix.

    executed: {agent_id: [{'task': id, 'verified': bool, 'artifact': str}]}
    installed_models: names the local node reported (None means unknown)
    assignments: override for tests; default is the real workforce planner.
    blocked: {team_id: reason} for a resource the host cannot provide.
    """
    executed = executed or {}
    assignments = _assignments() if assignments is None else assignments
    blocked = BLOCKED_RESOURCES if blocked is None else blocked
    default_owner = {}
    for kind, rows in assignments.items():
        for step, agent_id in rows.items():
            default_owner.setdefault(agent_id, []).append(f'{kind}:{step}')
    rows = []
    for person in roster():
        team = person['team_id']
        evidence = executed.get(person['id']) or []
        verified = [row for row in evidence if row.get('verified')]
        assigned = default_owner.get(person['id']) or []
        if verified:
            status = 'ACTIVE'
            basis = '실제 산출물 ' + ', '.join(
                str(row.get('artifact')) for row in verified[:3])
        elif assigned:
            status = 'PARTIAL'
            basis = '기본 배정 단계: ' + ', '.join(assigned[:4])
            if team in blocked:
                basis += ' (자원 제한: ' + blocked[team] + ')'
        elif team in blocked:
            status = 'BLOCKED'
            basis = blocked[team]
        elif person['allowed_tools']:
            status = 'DISPLAY_ONLY'
            basis = ('어느 실행 단계의 기본 담당자도 아님; 대체 후보로만 선택 가능 '
                     '(도구: ' + ', '.join(person['allowed_tools']) + ')')
        else:
            status = 'UNVERIFIED'
            basis = '실행 경로 근거 없음'
        rows.append({
            'id': person['id'], 'team_id': team, 'team': person['team'],
            'kind': person['kind'], 'role': person['role'],
            'allowed_tools': list(person['allowed_tools']),
            'model_policy': person['model_policy'],
            'model_connected': None if installed_models is None else bool(
                installed_models),
            'default_steps': assigned,
            'executions': evidence,
            'artifact_verified': bool(verified),
            'status': status, 'basis': basis,
        })
    return {
        'schema': 1,
        'total': len(rows),
        'teams': sorted({row['team_id'] for row in rows}),
        'statuses': {status: sum(row['status'] == status for row in rows)
                     for status in STATUSES},
        'executors': {team: list(names) for team, names in TEAM_EXECUTORS.items()},
        'agents': rows,
        'note': ('ACTIVE는 실제 산출물, PARTIAL은 코드상 기본 배정만, '
                 'DISPLAY_ONLY는 실행 단계 기본 담당 경로 없음, BLOCKED는 자원 부재, '
                 'UNVERIFIED는 근거 없음입니다.'),
    }
