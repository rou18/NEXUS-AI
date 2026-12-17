"""NEXUS 2.0 logical organization: 37 profiles, team handoffs and growth versions.

This module is a deterministic contract layer. It does not start 37 models or
processes, grant OS permissions, or let a model approve its own work.
"""
import json
import re
import time
import uuid

from .state import Blocked

TEAMS = {
    'HQ': ('총괄 기획', '전사 의도 분석·전략·자원·우선순위·분쟁 해결·최종 보고', ()),
    'T1': ('유튜브 운영', '채널 운영·콘텐츠 기획·성과',
           ('시장·트렌드 조사', '대본 작성', '영상·음성 제작', '편집·썸네일', '채널 운영·분석')),
    'T2': ('개발', '플러그인·앱·웹·자동화 제작·유지',
           ('요구사항·설계', '백엔드·플러그인', '프론트·UI', '앱·통합', '빌드·유지보수')),
    'T3': ('블로그 운영', '블로그 운영·검색 유입·품질',
           ('키워드 분석', '자료 조사', '원고 작성', '편집·SEO', '운영·분석')),
    'T4': ('QA', '독립 품질 평가·오류 검증·역질문·반려',
           ('요구사항 역질문', '품질 평가', '결함 재현', '보안·정책', '인수 기준 검수')),
    'T5': ('내부 테스트/R&D', '실제 실행 시험·모델·도구 평가·내부 개선',
           ('기능 실행', '통합·회귀', '모델·도구 평가', '자원·성능', '개선 실험')),
    'T6': ('투자', '주식·ETF·코인 분석·전략·위험 관리',
           ('주식·ETF 분석', '코인·온체인 분석', '거시경제', '퀀트·백테스트', '리스크 관리')),
}

_TOOLS = {
    'HQ': ('plan', 'delegate', 'review', 'report'),
    'T1': ('research', 'write', 'media', 'publish_draft'),
    'T2': ('code', 'test', 'build', 'review'),
    'T3': ('research', 'write', 'seo', 'publish_draft'),
    'T4': ('review', 'reproduce', 'reject', 'approve_quality'),
    'T5': ('execute', 'test', 'benchmark', 'experiment'),
    'T6': ('market_data', 'backtest', 'risk', 'report'),
}

_MODEL = {
    'HQ': 'local_planner',
    'T1': 'local_general',
    'T2': 'local_code',
    'T3': 'local_general',
    'T4': 'local_review',
    'T5': 'local_review',
    'T6': 'local_general',
}

GROWTH_KINDS = ('knowledge', 'skill', 'prompt', 'tool')


def _profile(agent_id, team_id, kind, role):
    team, purpose, _ = TEAMS[team_id]
    tools = _TOOLS[team_id]
    if kind == 'lead':
        tools = tuple(dict.fromkeys(tools + ('delegate',)))
    return {
        'id': agent_id, 'team_id': team_id, 'team': team, 'kind': kind,
        'role': role, 'purpose': purpose, 'allowed_tools': tools,
        'model_policy': _MODEL[team_id], 'memory_scope': 'agent:' + agent_id,
        'growth_enabled': True,
    }


def roster():
    """Return the fixed 1 + 6 leads + 30 members = 37 logical profiles."""
    rows = [_profile('HQ-0', 'HQ', 'head', '총괄 기획')]
    for team_id, (team, _purpose, members) in TEAMS.items():
        if team_id == 'HQ':
            continue
        rows.append(_profile(team_id + '-L', team_id, 'lead', team + ' 팀장'))
        for index, role in enumerate(members, 1):
            rows.append(_profile(f'{team_id}-{index}', team_id, 'member', role))
    validate_roster(rows)
    return rows


def validate_roster(rows):
    if not isinstance(rows, list) or len(rows) != 37:
        raise Blocked('조직은 총괄 1 + 팀장 6 + 팀원 30 = 37명이어야 합니다')
    ids, by_team = set(), {}
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {
                'id', 'team_id', 'team', 'kind', 'role', 'purpose', 'allowed_tools',
                'model_policy', 'memory_scope', 'growth_enabled'}):
            raise Blocked('조직 프로필 형식 오류')
        if (not isinstance(row['id'], str) or not re.fullmatch(r'[A-Z0-9-]{2,12}', row['id'])
                or row['id'] in ids or row['team_id'] not in TEAMS
                or row['kind'] not in ('head', 'lead', 'member')
                or not isinstance(row['role'], str) or not 1 <= len(row['role']) <= 80
                or not isinstance(row['allowed_tools'], tuple) or not row['allowed_tools']
                or not isinstance(row['model_policy'], str)
                or not isinstance(row['memory_scope'], str) or not row['memory_scope']
                or row['growth_enabled'] is not True):
            raise Blocked('조직 프로필 값 오류')
        ids.add(row['id'])
        by_team.setdefault(row['team_id'], []).append(row)
    if len(by_team.get('HQ', [])) != 1 or by_team['HQ'][0]['kind'] != 'head':
        raise Blocked('총괄은 1명이어야 합니다')
    if set(by_team) != set(TEAMS):
        raise Blocked('6개 사업팀과 총괄 조직이 모두 필요합니다')
    for team_id in TEAMS:
        if team_id == 'HQ':
            continue
        rows_for_team = by_team[team_id]
        leads = [row for row in rows_for_team if row['kind'] == 'lead']
        members = [row for row in rows_for_team if row['kind'] == 'member']
        if len(leads) != 1 or len(members) != 5:
            raise Blocked('각 팀은 팀장 1명과 팀원 5명이어야 합니다: ' + team_id)
    return True


def profile(agent_id):
    for row in roster():
        if row['id'] == agent_id:
            return row
    raise Blocked('알 수 없는 조직 프로필: ' + str(agent_id))


def team_profiles(team_id):
    if team_id not in TEAMS:
        raise Blocked('알 수 없는 팀: ' + str(team_id))
    return [row for row in roster() if row['team_id'] == team_id]


def org_summary():
    rows = roster()
    teams = []
    for team_id, (name, purpose, _members) in TEAMS.items():
        rows_for_team = [row for row in rows if row['team_id'] == team_id]
        teams.append({'team_id': team_id, 'name': name, 'purpose': purpose,
                      'lead': next(row['id'] for row in rows_for_team if row['kind'] == 'lead')
                      if team_id != 'HQ' else None,
                      'members': len(rows_for_team)})
    return {'total': len(rows), 'head': 1, 'leads': 6, 'members': 30, 'teams': teams}


def _text(value, field, limit=4000):
    if (not isinstance(value, str) or not 1 <= len(value.strip()) <= limit
            or re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', value)):
        raise Blocked(f'{field} 값이 올바르지 않습니다')
    return value.strip()


def _refs(values):
    if not isinstance(values, (list, tuple)) or not 1 <= len(values) <= 20:
        raise Blocked('산출물 참조는 1~20개여야 합니다')
    result = []
    for value in values:
        if (not isinstance(value, str) or not 1 <= len(value) <= 200 or '\\' in value
                or value.startswith('/') or ':' in value or '..' in value.split('/')):
            raise Blocked('안전하지 않은 산출물 참조입니다')
        result.append(value)
    return tuple(dict.fromkeys(result))


def ensure_schema(store):
    with store.db:
        store.db.executescript('''
          CREATE TABLE IF NOT EXISTS org_handoffs(
            id TEXT PRIMARY KEY, project_id TEXT, task_id TEXT, from_team TEXT, to_team TEXT,
            purpose TEXT, artifact_refs TEXT, status TEXT, evidence TEXT,
            created_at REAL, updated_at REAL,
            from_agent TEXT, to_agent TEXT);
          CREATE TABLE IF NOT EXISTS org_growth_versions(
            id INTEGER PRIMARY KEY, team_id TEXT, agent_id TEXT, kind TEXT, name TEXT,
            version INTEGER, content TEXT, status TEXT, source TEXT, restored_from INTEGER,
            qa_evidence TEXT, created_at REAL);
        ''')
    columns = {row[1] for row in store.db.execute('PRAGMA table_info(org_handoffs)')}
    with store.db:
        if 'from_agent' not in columns:
            store.db.execute('ALTER TABLE org_handoffs ADD COLUMN from_agent TEXT')
        if 'to_agent' not in columns:
            store.db.execute('ALTER TABLE org_handoffs ADD COLUMN to_agent TEXT')


def _handoff_row(store, handoff_id):
    row = store.db.execute('SELECT * FROM org_handoffs WHERE id=?', (handoff_id,)).fetchone()
    if not row:
        raise Blocked('알 수 없는 팀 인계 기록')
    return dict(row)


def create_handoff(store, *, project_id, task_id, from_team, to_team, purpose, artifact_refs,
                   from_agent=None, to_agent=None):
    ensure_schema(store)
    store.check_stop()
    if from_team not in TEAMS or to_team not in TEAMS or from_team == to_team:
        raise Blocked('서로 다른 유효한 팀 사이의 인계만 허용합니다')
    if (from_agent is None) != (to_agent is None):
        raise Blocked('개인 인계는 보내는 직원과 받는 직원을 모두 지정해야 합니다')
    if from_agent is not None:
        people = {row['id']: row for row in roster()}
        sender, receiver = people.get(from_agent), people.get(to_agent)
        if (not sender or not receiver or sender['team_id'] != from_team
                or receiver['team_id'] != to_team or from_agent == to_agent):
            raise Blocked('인계 직원 ID가 팀과 일치하지 않습니다')
    project_id, task_id = _text(project_id, '프로젝트 ID', 80), _text(task_id, '작업 ID', 80)
    purpose = _text(purpose, '인계 목적', 500)
    refs = _refs(artifact_refs)
    ident = uuid.uuid4().hex
    now = time.time()
    with store.db:
        store.db.execute(
            'INSERT INTO org_handoffs(id, project_id, task_id, from_team, to_team, purpose, '
            'artifact_refs, status, evidence, created_at, updated_at, from_agent, to_agent) '
            'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (ident, project_id, task_id, from_team, to_team, purpose,
             json.dumps(refs, ensure_ascii=False), 'PENDING', None, now, now,
             from_agent, to_agent))
    store.event(task_id, 'org_handoff_created', {
        'handoff': ident, 'project': project_id, 'from': from_team, 'to': to_team,
        'purpose': purpose, 'artifact_refs': list(refs),
        'from_agent': from_agent, 'to_agent': to_agent})
    return _handoff_row(store, ident)


def accept_handoff(store, handoff_id, evidence):
    ensure_schema(store)
    store.check_stop()
    row = _handoff_row(store, handoff_id)
    if row['status'] != 'PENDING':
        raise Blocked('대기 중인 인계만 수락할 수 있습니다')
    evidence = _text(evidence, '수락 근거', 2000)
    with store.db:
        store.db.execute('UPDATE org_handoffs SET status=?, evidence=?, updated_at=? WHERE id=?',
                         ('ACCEPTED', evidence, time.time(), handoff_id))
    store.event(row['task_id'], 'org_handoff_accepted', {
        'handoff': handoff_id, 'to': row['to_team'], 'evidence': evidence})
    return _handoff_row(store, handoff_id)


def complete_handoff(store, handoff_id, evidence):
    ensure_schema(store)
    store.check_stop()
    row = _handoff_row(store, handoff_id)
    if row['status'] != 'ACCEPTED':
        raise Blocked('수락된 인계만 완료할 수 있습니다')
    evidence = _text(evidence, '완료 근거', 2000)
    with store.db:
        store.db.execute('UPDATE org_handoffs SET status=?, evidence=?, updated_at=? WHERE id=?',
                         ('COMPLETED', evidence, time.time(), handoff_id))
    store.event(row['task_id'], 'org_handoff_completed', {
        'handoff': handoff_id, 'from': row['from_team'], 'to': row['to_team'], 'evidence': evidence})
    return _handoff_row(store, handoff_id)


def list_handoffs(store, project_id=None):
    ensure_schema(store)
    if project_id is None:
        rows = store.db.execute('SELECT * FROM org_handoffs ORDER BY created_at, id').fetchall()
    else:
        rows = store.db.execute('SELECT * FROM org_handoffs WHERE project_id=? ORDER BY created_at, id',
                                (project_id,)).fetchall()
    return [dict(row) for row in rows]


def verification_chain(store, *, project_id, task_id, artifact_refs, test_evidence, qa_evidence, owner_team='T2'):
    """Record owner_team 개발 → 5팀 실행 검증 → 4팀 독립 QA as separate team handoffs."""
    development = create_handoff(store, project_id=project_id, task_id=task_id,
                                 from_team=owner_team, to_team='T5', purpose='실행 검증',
                                 artifact_refs=artifact_refs)
    development = accept_handoff(store, development['id'], test_evidence)
    development = complete_handoff(store, development['id'], test_evidence)
    qa = create_handoff(store, project_id=project_id, task_id=task_id,
                        from_team='T5', to_team='T4', purpose='독립 QA',
                        artifact_refs=artifact_refs)
    qa = accept_handoff(store, qa['id'], qa_evidence)
    qa = complete_handoff(store, qa['id'], qa_evidence)
    return {'development': development, 'qa': qa, 'teams': [owner_team, 'T5', 'T4']}


def _growth_row(store, version_id):
    row = store.db.execute('SELECT * FROM org_growth_versions WHERE id=?', (version_id,)).fetchone()
    if not row:
        raise Blocked('알 수 없는 성장 버전')
    return dict(row)


def propose_growth(store, *, team_id, agent_id, kind, name, content, source):
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != team_id:
        raise Blocked('성장 후보의 팀과 직원이 일치하지 않습니다')
    if kind not in GROWTH_KINDS:
        raise Blocked('지원하지 않는 성장 종류입니다')
    name = _text(name, '성장 이름', 120)
    content = _text(content, '성장 내용', 4000)
    source = _text(source, '성장 출처', 500)
    row = store.db.execute('''SELECT coalesce(max(version),0) FROM org_growth_versions
                              WHERE team_id=? AND agent_id=? AND kind=? AND name=?''',
                           (team_id, agent_id, kind, name)).fetchone()
    version = row[0] + 1
    with store.db:
        cur = store.db.execute('''INSERT INTO org_growth_versions
            (team_id,agent_id,kind,name,version,content,status,source,restored_from,qa_evidence,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
            (team_id, agent_id, kind, name, version, content, 'CANDIDATE', source, None, None, time.time()))
    ident = cur.lastrowid
    store.event(agent_id, 'org_growth_proposed', {
        'version_id': ident, 'team': team_id, 'kind': kind, 'name': name,
        'version': version, 'source': source})
    return _growth_row(store, ident)


def review_growth(store, version_id, *, approved, qa_evidence):
    ensure_schema(store)
    store.check_stop()
    row = _growth_row(store, version_id)
    if row['status'] != 'CANDIDATE':
        raise Blocked('검토 대기 중인 성장 후보만 심사할 수 있습니다')
    if approved is not True and approved is not False:
        raise Blocked('승인 여부는 명시적 bool이어야 합니다')
    qa_evidence = _text(qa_evidence, '독립 검증 근거', 2000)
    status = 'APPROVED' if approved else 'REJECTED'
    with store.db:
        store.db.execute('UPDATE org_growth_versions SET status=?, qa_evidence=? WHERE id=?',
                         (status, qa_evidence, version_id))
    store.event(row['agent_id'], 'org_growth_reviewed', {
        'version_id': version_id, 'status': status, 'qa_evidence': qa_evidence})
    return _growth_row(store, version_id)


def restore_growth(store, version_id, *, qa_evidence):
    ensure_schema(store)
    store.check_stop()
    target = _growth_row(store, version_id)
    if target['status'] != 'APPROVED':
        raise Blocked('승인된 성장 버전만 복원할 수 있습니다')
    qa_evidence = _text(qa_evidence, '복원 검증 근거', 2000)
    row = store.db.execute('''SELECT coalesce(max(version),0) FROM org_growth_versions
                              WHERE team_id=? AND agent_id=? AND kind=? AND name=?''',
                           (target['team_id'], target['agent_id'], target['kind'], target['name'])).fetchone()
    version = row[0] + 1
    with store.db:
        cur = store.db.execute('''INSERT INTO org_growth_versions
            (team_id,agent_id,kind,name,version,content,status,source,restored_from,qa_evidence,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
            (target['team_id'], target['agent_id'], target['kind'], target['name'], version,
             target['content'], 'APPROVED', 'restore:' + str(version_id), version_id,
             qa_evidence, time.time()))
    ident = cur.lastrowid
    store.event(target['agent_id'], 'org_growth_restored', {
        'version_id': ident, 'restored_from': version_id, 'version': version,
        'qa_evidence': qa_evidence})
    return _growth_row(store, ident)


def list_growth(store, *, team_id=None, agent_id=None):
    ensure_schema(store)
    clauses, values = [], []
    if team_id is not None:
        clauses.append('team_id=?'); values.append(team_id)
    if agent_id is not None:
        clauses.append('agent_id=?'); values.append(agent_id)
    where = (' WHERE ' + ' AND '.join(clauses)) if clauses else ''
    rows = store.db.execute('SELECT * FROM org_growth_versions' + where +
                            ' ORDER BY team_id, agent_id, kind, name, version', tuple(values)).fetchall()
    return [dict(row) for row in rows]


MEMORY_SCOPES = ('company', 'project') + tuple('team:' + team_id for team_id in TEAMS)
# Credentials must never be written into shared memory, so the store refuses
# them instead of keeping a reviewable copy of a key.
SECRET_VALUE = re.compile(
    r'(?i)bearer\s+[a-z0-9._-]{8,}|nvapi-[a-z0-9_-]{8,}|sk-[a-z0-9_-]{8,}'
    r'|(?:api[_-]?key|secret|password|token)\s*[:=]\s*\S{6,}')
SECRET_KEYS = {'api_key', 'apikey', 'secret', 'password', 'token',
               'authorization', 'access_token', 'refresh_token'}


def _refuse_secrets(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).strip().casefold() in SECRET_KEYS:
                raise Blocked('기억에는 비밀 정보를 저장할 수 없습니다')
            _refuse_secrets(item)
    elif isinstance(value, list):
        for item in value:
            _refuse_secrets(item)
    elif isinstance(value, str) and SECRET_VALUE.search(value):
        raise Blocked('기억에는 비밀 정보를 저장할 수 없습니다')


def share_memory(store, *, scope, name, value, source, confidence=0.8, ttl=31536000):
    """Record a reviewable shared memory entry for the company, a project, or one team."""
    ensure_schema(store)
    store.check_stop()
    if scope not in MEMORY_SCOPES:
        raise Blocked('허용되지 않은 공유 기억 범위입니다')
    name = _text(name, '기억 이름', 120)
    source = _text(source, '기억 출처', 500)
    if not isinstance(value, (str, dict, list)):
        raise Blocked('공유 기억 값은 문자열/객체/목록이어야 합니다')
    _refuse_secrets(value)
    if type(confidence) not in (int, float) or not 0 <= confidence <= 1:
        raise Blocked('공유 기억 신뢰도는 0~1이어야 합니다')
    if type(ttl) is not int or not 60 <= ttl <= 31536000:
        raise Blocked('공유 기억 보존 기간이 올바르지 않습니다')
    store.remember(scope, name, value, source=source, confidence=confidence, ttl=ttl)
    store.event('', 'org_memory_shared', {'scope': scope, 'name': name, 'source': source,
                                           'confidence': confidence})
    return {'scope': scope, 'name': name, 'source': source, 'confidence': confidence}


def read_shared_memory(store, *, scope, name):
    ensure_schema(store)
    if scope not in MEMORY_SCOPES:
        raise Blocked('허용되지 않은 공유 기억 범위입니다')
    return store.recall(scope, _text(name, '기억 이름', 120))


def search_shared_memory(store, *, scope, prefix='', limit=5, verified_only=False):
    """Find stored experience for the next similar task.

    Retrieval is by scope and name prefix, newest first. Expired rows are
    dropped, and `verified_only` also drops a lesson whose own record says it
    was not verified. A good lesson for one task is not applied blindly to
    another: the caller still has to check its stated conditions.
    """
    ensure_schema(store)
    if scope not in MEMORY_SCOPES:
        raise Blocked('허용되지 않은 공유 기억 범위입니다')
    prefix = _text(prefix or 'exp-', '기억 이름 접두사', 120)
    rows = store.db.execute(
        'SELECT * FROM memories WHERE category=? AND substr(name,1,length(?))=? '
        'ORDER BY id DESC', (scope, prefix, prefix))
    result = []
    now = time.time()
    for row in rows:
        if len(result) >= int(limit):
            break
        if row['expires'] <= now:
            continue
        item = dict(row)
        try:
            item['value'] = json.loads(item['value'])
        except (TypeError, ValueError):
            continue
        if verified_only:
            value = item['value'] if isinstance(item['value'], dict) else {}
            if value.get('verified') is not True:
                continue
            conditions = value.get('applies_when') or []
            if not isinstance(conditions, list) or not conditions:
                continue
        result.append(item)
    return result


def active_growth(store, *, team_id, agent_id, kind, name):
    rows = [row for row in list_growth(store, team_id=team_id, agent_id=agent_id)
            if row['kind'] == kind and row['name'] == name and row['status'] == 'APPROVED']
    return max(rows, key=lambda row: row['version']) if rows else None


def team_for_goal(goal, paths=()):
    """Deterministically route a goal/paths pair to its owning team plus T5/T4."""
    text = (goal or '').casefold()
    has_code = any(str(p).lower().endswith(('.py', '.js', '.mjs', '.cjs', '.html', '.css')) for p in (paths or ()))
    if has_code or any(k in text for k in ('앱', '웹', '플러그인', '프로그램', '자동화', '코드', '개발', '구현', 'api', 'ui', '사무실')):
        owner = 'T2'
    elif any(k in text for k in ('주식', '코인', '암호화폐', '투자', '백테스트', 'etf', '포트폴리오', '퀀트')):
        owner = 'T6'
    elif any(k in text for k in ('유튜브', 'youtube', '영상', '대본', '썸네일')):
        owner = 'T1'
    elif any(k in text for k in ('블로그', 'blog', 'seo', '원고', '포스팅')):
        owner = 'T3'
    else:
        owner = 'T2'
    return {
        'head': 'HQ-0',
        'owner_team': owner,
        'lead': owner + '-L',
        'verifier_team': 'T5',
        'verifier_lead': 'T5-L',
        'qa_team': 'T4',
        'qa_lead': 'T4-L',
    }


def org_snapshot(store):
    """Return read-only organization summary, 37 profiles, handoffs, and growth versions."""
    ensure_schema(store)
    handoffs = []
    for row in list_handoffs(store)[-50:]:
        item = dict(row)
        try:
            item['artifact_refs'] = json.loads(item['artifact_refs'])
        except (TypeError, json.JSONDecodeError):
            item['artifact_refs'] = []
        handoffs.append(item)
    return {
        'schema': 1,
        'summary': org_summary(),
        'profiles': roster(),
        'handoffs': handoffs,
        'growth': list_growth(store)[-100:],
    }

