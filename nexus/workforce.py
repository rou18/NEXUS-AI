"""General natural-language work routing for the 37-profile organization.

The module is deterministic at its control boundary: it decides whether a
sentence is an execution request or a read-only status question, decomposes the
request into dependent steps, assigns real roster profiles, executes the
available tool path, and records the actual evidence. It never invents a
completion for a step that did not run.
"""
import os
import re
import threading
import time
import unicodedata
import uuid

from . import staffing
from .conversation import REPORT, blog_topic
from .organization import (
    accept_handoff, complete_handoff, create_handoff, ensure_schema, org_snapshot, profile,
)
from .state import Blocked, digest
import hashlib
from pathlib import Path

NEGATION = re.compile(
    r'(?:실행|시작|진행|만들|작성|제작|개발|고치|수정|게시|올리|발행)(?:을|를)?\s*'
    r'(?:하지|하지\s*말|하지마|하지\s*마|금지|말아|멈춰|중단)'
    r'|(?:실행|진행|작업)\s*(?:하지\s*말|하지마|금지)'
    r'|(?:그냥|우선|먼저)?\s*(?:상태|현황|진행\s*상황)\s*(?:만|만을)?\s*'
    r'(?:확인|조회|알려|보고|보여)'
)
STATUS = re.compile(
    r'상태|현황|진행\s*상황|어디까지|얼마나\s*(?:했|진행|됐)|뭐\s*했|무엇을\s*했'
    r'|결과\s*(?:만|를)?\s*(?:알려|보고|보여)|보고서|현재\s*작업'
)
ACTION = re.compile(
    r'만들|작성|써\s*줘|써줘|집필|제작|개발|구현|고쳐|수정|실행|진행|재개|분석'
    r'|정리|올려|게시|발행|조사|검색'
)
BLOG = re.compile(r'블로그|blog|원고|포스트|포스팅')
YOUTUBE = re.compile(r'유튜브|youtube|영상|대본|썸네일')
INVEST = re.compile(r'주식|코인|암호화폐|투자|백테스트|etf|포트폴리오|퀀트')
CODE = re.compile(
    r'프로그램|스크립트|앱|애플리케이션|웹\s*페이지|웹페이지|웹사이트|사이트|플러그인'
    r'|자동화|코드|개발|구현|파일\s*(?:을|를)?\s*정리|\bapp\b|\bprogram\b|\bscript\b'
)

TEAM_WORDS = {'T1': '유튜브', 'T2': '개발', 'T3': '블로그', 'T4': 'QA',
              'T5': '내부 테스트/R&D', 'T6': '투자'}

# A step declares the capability it needs; the team lead picks the member who
# actually has that tool, verified experience and the least current load.
CAPABILITY_BY_STEP = {
    'decompose': 'plan', 'plan': 'code', 'implement': 'code', 'verify': 'execute',
    'qa': 'review', 'research': 'research', 'write': 'write', 'draft': 'seo',
    'brief': 'plan', 'blog': 'write', 'handoff': 'delegate', 'youtube': 'media',
    'script': 'write',
    'narration': 'media', 'video': 'media', 'data': 'market_data',
    'backtest': 'backtest', 'risk': 'review', 'browser': 'test',
    # SPRINT 32: independent review, cross-task report and vertical shorts.
    'inventory': 'review', 'static': 'review', 'container': 'execute',
    'collect': 'review', 'compose': 'write',
    'source': 'media', 'transcribe': 'media', 'select': 'media',
    'render': 'media', 'prepare': 'code', 'build': 'code',
}
ROLE_TERMS = {
    # Earlier terms are a closer match for the capability.
    'research': ('조사', '자료', '동향', '분석', '트렌드'),
    'write': ('작성', '집필', '대본'),
    'seo': ('편집', 'SEO', '운영'),
    'media': ('영상', '음성', '편집'),
    'execute': ('실행', '통합', '모델', '개선'),
    'review': ('품질', '인수', '보안', '검수', '결함'),
    'code': ('백엔드', '프론트', '앱', '빌드', '요구사항'),
    'design': ('요구사항', '설계'),
    'market_data': ('주식', '코인', 'ETF', '거시', '시장'),
    'backtest': ('퀀트', '백테스트'),
    'risk': ('리스크', '위험'),
    'test': ('통합', '회귀', '검증', '측정'),
}


def _current_load(store, ignore_task=None):
    """Count real pending/running steps per owner across live tasks."""
    load = {}
    if store is None:
        return load
    for task in store.tasks():
        if ignore_task and task.get('id') == ignore_task:
            continue
        workforce = task.get('workforce') or {}
        if task.get('status') not in ('RUNNING', 'PLANNED', 'REVIEW_REQUIRED'):
            continue
        for step in workforce.get('steps') or []:
            if step.get('status') in ('PENDING', 'RUNNING', 'BLOCKED'):
                owner = step.get('owner')
                if owner:
                    if step.get('status') == 'RUNNING':
                        load[owner] = staffing.CAPACITY_PER_MEMBER
                    else:
                        load[owner] = load.get(owner, 0) + 1
    return load


def _growth_score(store):
    """Verified growth versions and real success/failure history by agent."""
    if store is None:
        return {}, {}
    from .organization import list_growth
    verified, usage = {}, {}
    try:
        for row in list_growth(store):
            if (row['status'] == 'APPROVED'
                    and not str(row['source'] or '').startswith('baseline:')):
                verified[row['agent_id']] = verified.get(row['agent_id'], 0) + 1
        for row in store.db.execute(
                'SELECT agent_id, outcome, count(*) AS n FROM growth_usage '
                'GROUP BY agent_id, outcome').fetchall():
            entry = usage.setdefault(row['agent_id'], {'success': 0, 'failure': 0})
            entry[row['outcome']] = row['n']
    except Exception:
        return {}, {}
    return verified, usage


def select_agent(store, team_id, capability, *, exclude=(), load=None,
                 selected=(), role_key=None, difficulty='normal', preview=False):
    """Pick a real roster member by tool, role fit, verified record and load."""
    from .organization import team_profiles
    from .staffing import CAPACITY_PER_MEMBER, DIFFICULTY_BANDS, _band
    if difficulty not in DIFFICULTY_BANDS:
        raise Blocked('알 수 없는 업무 난이도')
    if not preview:
        if store is None:
            # 순수 조회(저장소 없음)에서는 실행하지 않고 차단 팀이면 후보 없음으로 답한다.
            if not staffing.execution_allowed(team_id, None):
                return None
        else:
            staffing.require_execution(store, team_id)
    load = _current_load(store) if load is None else load
    if team_id == 'HQ' or capability == 'delegate':
        agent = 'HQ-0' if team_id == 'HQ' else team_id + '-L'
        if (agent in exclude or load.get(agent, 0) >= CAPACITY_PER_MEMBER
                or (not preview and not staffing.eligible(agent))):
            return None
        return agent if capability in profile(agent)['allowed_tools'] else None
    verified, usage = _growth_score(store)
    rows = [row for row in team_profiles(team_id) if row['kind'] == 'member'
            and capability in row['allowed_tools']]
    rows = [row for row in rows if (preview or staffing.eligible(row['id']))
            and load.get(row['id'], 0) < CAPACITY_PER_MEMBER
            and DIFFICULTY_BANDS.index(_band(row, role_key or capability)) >= DIFFICULTY_BANDS.index(difficulty)]
    terms = ROLE_TERMS.get(role_key or capability, ())
    ranked = []
    for row in rows:
        score = 0
        for index, term in enumerate(terms):
            if term.casefold() in row['role'].casefold():
                score += max(2, 6 - 2 * index)
                break
        score += 2 * verified.get(row['id'], 0)
        record = usage.get(row['id']) or {}
        if record.get('success', 0) > record.get('failure', 0):
            score += 1
        score -= 2 * load.get(row['id'], 0)
        if row['id'] in selected:
            score -= 5  # avoid assigning one member the same run twice
        if row['id'] in exclude:
            continue
        ranked.append((-score, row['id'], row))
    if not ranked:
        return None
    ranked.sort()
    return ranked[0][2]['id']


def _assignment(kind, store=None, *, exclude=(), selected=(), task_id=None, replacements=None):
    """Team-lead assignment from capabilities, not a fixed ID table."""
    from .organization import profile as get_profile
    from .staffing import needs_for
    preview = task_id is None
    if not preview:
        staffing.check_assignment(store, store.task(task_id))
    load = _current_load(store, task_id)
    chosen, rows = set(selected), []
    for step_id, fallback, _purpose, _deps in _steps(kind, ''):
        capability = CAPABILITY_BY_STEP.get(step_id, 'code')
        role_key = {'plan': 'design', 'implement': 'code'}.get(step_id, capability)
        if not preview:
            # 실행 계약 변환과 브라우저 기능 실행에도 기존 도구와 high 등급을 모두 요구한다.
            role_key = {'plan': 'code', 'browser': 'execute'}.get(step_id, role_key)
        team_id = 'HQ' if capability == 'plan' else get_profile(fallback)['team_id']
        difficulty = needs_for(step_id)[1]
        preferred = (replacements or {}).get(step_id)
        agent_id = select_agent(store, team_id, capability, exclude=exclude,
                                load=load, selected=chosen, role_key=role_key,
                                difficulty=difficulty, preview=preview)
        if preferred and preferred not in exclude:
            from .organization import team_profiles
            others = {p['id'] for p in team_profiles(team_id) if p['id'] != preferred}
            agent_id = select_agent(store, team_id, capability, exclude=others,
                                    load=load, role_key=role_key, difficulty=difficulty) or agent_id
        if agent_id is None:
            raise Blocked(f'{team_id}/{capability} 담당자 없음 또는 업무량 상한')
        load[agent_id] = load.get(agent_id, 0) + 1
        chosen.add(agent_id)
        rows.append({'agent_id': agent_id, 'tool': capability,
                     'step': step_id, 'planning_only': preview,
                     'execution_status': staffing.execution_status(agent_id),
                     'role': get_profile(agent_id)['role'],
                     'team_id': get_profile(agent_id)['team_id']})
    return rows


def _flat(text):
    return re.sub(r'\s+', ' ', unicodedata.normalize('NFKC', text or '').strip())


def analyze_request(text):
    """Classify a sentence without relying on the sentence's exact wording."""
    flat = _flat(text)
    lower = flat.casefold()
    negated = bool(NEGATION.search(flat))
    asks_status = bool(STATUS.search(flat))
    has_action = bool(ACTION.search(flat))
    if negated:
        kind = 'status' if asks_status or '상태' in flat or '현황' in flat else 'refusal'
    elif REPORT.search(flat) and not has_action:
        # "지금까지 지시한 모든 업무 보고" is read-only; it used to become a
        # new 'NEXUS AI 전체 계획' project in the user UAT.
        kind = 'status'
    elif asks_status and not has_action:
        kind = 'status'
    elif BLOG.search(lower) and YOUTUBE.search(lower):
        kind = 'collaboration'
    elif BLOG.search(lower):
        kind = 'blog'
    elif YOUTUBE.search(lower):
        kind = 'youtube'
    elif INVEST.search(lower):
        kind = 'investment'
    elif CODE.search(lower):
        kind = 'project'
    else:
        kind = 'general'
    return {'kind': kind, 'execute': kind in ('blog', 'youtube', 'collaboration',
                                             'investment', 'project', 'general'),
            'negated': negated, 'status': asks_status, 'topic': _topic(flat, kind)}


def wants(text):
    analysis = analyze_request(text)
    return analysis['kind'] != 'general' or analysis['negated']


def _topic(text, kind):
    if kind in ('blog', 'collaboration'):
        found = blog_topic(text)
        if found:
            return found
    patterns = (
        re.compile(r'["“”\'‘’]([^"“”\'‘’]{2,120})["“”\'‘’]'),
        re.compile(r'(?:주제|토픽|키워드)\s*(?:는|은|이|가|:)\s*([^.!?]{2,120})'),
        re.compile(r'([^.!?]{2,120}?)\s*(?:주제|토픽|키워드)\s*(?:로|으로)'),
        re.compile(r'([^.!?]{2,120}?)\s*(?:에\s*대한|에\s*대해|에\s*관한|에\s*관해)\s*'
                   r'(?:영상|대본|유튜브|콘텐츠|블로그|글|원고)'),
        re.compile(r'([^.!?]{2,120}?)\s*(?:영상|대본)\s*(?:을|를)?\s*'
                   r'(?:만들|제작|작성|써)'),
    )
    for pattern in patterns:
        match = pattern.search(text)
        if match:
            value = re.sub(r'\s+', ' ', match.group(1)).strip(' "\'“”‘’[](){}.,!?')
            value = re.sub(r'^(?:블로그|유튜브|blog|youtube)(?:팀)?(?:와|과|랑)?\s*'
                           r'(?:유튜브|블로그|youtube|blog)?(?:팀)?[이가은를]*\s*',
                           '', value, flags=re.I)
            value = re.sub(r'^(?:협업해서|협업해|협업|함께|같이)\s*', '', value)
            if 2 <= len(value) <= 120:
                return value
    return ''


def _steps(kind, topic):
    if kind == 'blog':
        return [
            ('decompose', 'HQ-0', '요청을 조사·집필·검수·게시초안으로 분해', []),
            ('research', 'T3-2', f'공개 웹에서 "{topic}" 원문 수집', ['decompose']),
            ('write', 'T3-3', '수집 원문만 근거로 한국어 원고 작성', ['research']),
            ('qa', 'T4-2', '원문 인용·수치·근거 독립 사실 검수', ['write']),
            ('draft', 'T3-4', '통과한 원고로 게시 초안 작성', ['qa']),
            ('browser', 'T5-2', '게시 버튼 미클릭 브라우저 사전 점검', ['draft']),
        ]
    if kind == 'youtube':
        return [
            ('decompose', 'HQ-0', '요청을 조사·대본·영상·검증으로 분해', []),
            ('research', 'T1-2', f'공개 웹에서 "{topic}" 원문 수집', ['decompose']),
            ('script', 'T1-2', '출처 인용 시간표 대본 작성', ['research']),
            ('narration', 'T1-3', '로컬 TTS 음성 합성·무음 검증', ['script']),
            ('video', 'T1-3', 'FFmpeg 영상·자막 합성·썸네일·패키지', ['narration']),
            ('verify', 'T5-3', 'MP4·음성·자막·썸네일 독립 측정', ['video']),
            ('qa', 'T4-3', '영상·음성·자막·출처 독립 검수', ['verify']),
        ]
    if kind == 'production':
        # SPRINT 31: the board's own content-production order. Each step keeps
        # the real owner and its artifact, so a failure names one team.
        return [
            ('brief', 'HQ-0', '요청과 결과물 규격·QA 기준 정리', []),
            ('research', 'T3-2', '실제 구현 자료와 공개 출처 수집', ['brief']),
            ('blog', 'T3-3', '근거 기반 블로그 초안 작성', ['research']),
            ('handoff', 'T3-L', '검증된 자료를 유튜브팀에 인계', ['blog']),
            ('youtube', 'T1-2', '대본 및 로컬 영상 제작', ['handoff']),
            ('qa', 'T4-3', '주제·사실·기술·링크·영상 품질 독립 검수', ['youtube']),
        ]
    if kind == 'review':
        return [
            ('inventory', 'T4-1', '검수 대상 파일과 해시 수집', []),
            ('static', 'T4-1', '구조·문서·시험·자리표시자·비밀값 검사', ['inventory']),
            ('container', 'T5-1', '격리 컨테이너에서 실제 시험 실행', ['static']),
            ('qa', 'T4-1', '독립 검수 보고서 작성', ['container']),
        ]
    if kind == 'report':
        return [
            ('collect', 'HQ-0', '참조 업무 실행 기록 수집', []),
            ('verify', 'T5-1', '결과 파일 SHA256 재계산', ['collect']),
            ('compose', 'T3-3', '실측 근거로 종합 보고서 작성', ['verify']),
            ('qa', 'T4-3', '수치·근거 대조 검수', ['compose']),
        ]
    if kind == 'video':
        return [
            ('research', 'T3-2', '공개 출처 수집과 자료집 검증', []),
            ('render', 'T1-2', '대본·로컬 TTS·FFmpeg 16:9 렌더', ['research']),
            ('qa', 'T4-3', 'MP4·음성·자막·인용 독립 검수', ['render']),
        ]
    if kind == 'local_app':
        return [
            ('prepare', 'T2-1', '새 프로젝트 폴더·격리 가용성 확인', []),
            ('build', 'T2-2', '코드 생성과 Docker 격리 검사', ['prepare']),
            ('qa', 'T4-1', '납품 파일 해시·독립 QA 재검사', ['build']),
        ]
    if kind == 'shorts':
        return [
            ('source', 'T1-2', '사용 권한·원본 영상 규격 확인', []),
            ('transcribe', 'T1-3', 'faster-whisper 한국어 음성 인식', ['source']),
            ('select', 'T1-2', '로컬 모델이 실제 자막 구간 선택', ['transcribe']),
            ('render', 'T1-3', 'FFmpeg 9:16 세로 영상 렌더', ['select']),
            ('qa', 'T4-3', '세로 규격·길이·음성·자막 독립 검수', ['render']),
        ]
    if kind == 'collaboration':
        return [
            ('decompose', 'HQ-0', '블로그·유튜브 협업 업무로 분해', []),
            ('blog', 'T3-3', '블로그 조사·집필·사실검수', ['decompose']),
            ('handoff', 'T3-L', '검증된 조사자료를 T1에 인계', ['blog']),
            ('youtube', 'T1-2', '인계 자료로 대본·영상·검수', ['handoff']),
        ]
    if kind == 'investment':
        return [
            ('decompose', 'HQ-0', '투자 분석 요청을 데이터·백테스트·리스크로 분해', []),
            ('data', 'T6-4', '무료 읽기 전용 가격 시계열 확인', ['decompose']),
            ('backtest', 'T6-4', '거래 비용·슬리피지 포함 백테스트', ['data']),
            ('risk', 'T4-4', '데이터 누출·과최적화 독립 검수', ['backtest']),
        ]
    return [
        ('decompose', 'HQ-0', '요청을 설계·구현·실행 검사로 분해', []),
        ('plan', 'T2-1', '자연어 요구사항을 내부 실행 계약으로 변환', ['decompose']),
        ('implement', 'T2-2', '승인된 계획의 실제 파일 구현', ['plan']),
        ('verify', 'T5-1', '실제 실행·구문 검사', ['implement']),
        ('qa', 'T4-1', '산출물 인수 기준 독립 검수', ['verify']),
    ]


def _activity(store, task_id, rows, status, detail):
    for row in rows:
        member = profile(row['agent_id'])
        store.event(task_id, 'team_activity', {
            'run_id': task_id,
            'agent_id': task_id + ':' + member['id'],
            'role': member['id'],
            'role_label': member['role'],
            'model': member['model_policy'],
            'status': status,
            'assignment': row['tool'] + ': ' + row['role'],
            'detail': detail[:500],
        })


def _file_hashes(root, files):
    """Hash the real artifacts a step produced, so resume can trust them."""
    from pathlib import Path
    result = {}
    for value in files or ():
        if not isinstance(value, str) or not value:
            continue
        path = (Path(root) / value).resolve()
        if not path.is_relative_to(Path(root).resolve()) or not path.is_file():
            continue
        import hashlib
        result[value] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def _save_step(store, task, step_id, status, detail='', *, artifacts=None):
    owner = None
    for step in task['workforce']['steps']:
        if step['id'] == step_id:
            if status in ('RUNNING', 'COMPLETED'):
                staffing.check_dependencies(task, step)
            owner = step.get('owner')
            now = time.time()
            step['status'] = status
            step['detail'] = detail[:500]
            if status == 'RUNNING' and not step.get('started_at'):
                step['started_at'] = now
            step['finished_at'] = now if status in ('COMPLETED', 'FAILED') else None
            if artifacts is not None:
                step['artifacts'] = artifacts
    store.save(task)
    if not owner:
        return
    try:
        member = profile(owner)
    except Blocked:
        return
    actual = None
    if step_id in ('research', 'write', 'script'):
        row = store.db.execute(
            "SELECT data FROM events WHERE task=? AND kind='local_result' "
            'ORDER BY seq DESC LIMIT 1', (task['id'],)).fetchone()
        if row:
            try:
                import json as _json
                actual = (_json.loads(row['data']) or {}).get('model')
            except (TypeError, ValueError):
                actual = None
    step = next((item for item in task['workforce']['steps'] if item['id'] == step_id), {})
    store.event(task['id'], 'team_activity', {
        'run_id': task['id'], 'agent_id': task['id'] + ':' + owner,
        'role': owner, 'role_label': member['role'],
        'model': member['model_policy'], 'model_actual': actual,
        'status': {'COMPLETED': 'completed', 'FAILED': 'failed'}.get(status, 'working'),
        'step': step_id, 'assignment': step.get('purpose') or '',
        'detail': detail[:500], 'started_at': step.get('started_at'),
        'finished_at': step.get('finished_at')})


def _valid_step(root, step):
    """A completed step stays valid only while its recorded files still match."""
    from pathlib import Path
    artifacts = step.get('artifacts') or {}
    for relative, expected in artifacts.items():
        path = (Path(root) / relative).resolve()
        if not path.is_relative_to(Path(root).resolve()) or not path.is_file():
            return False
        import hashlib
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            return False
    return True


def _invalidate_step(task, step_id):
    """Invalidate one step and every dependent step, transitively."""
    pending = {step_id}
    changed = set()
    while pending:
        current = pending.pop()
        if current in changed:
            continue
        changed.add(current)
        for step in task['workforce']['steps']:
            if current in (step.get('depends_on') or []):
                pending.add(step['id'])
    for step in task['workforce']['steps']:
        if step['id'] in changed:
            step['status'] = 'PENDING'
            step['detail'] = '재개 전 산출물 검증에서 무효화되었습니다'
            step['finished_at'] = None
            step['invalidated_at'] = time.time()
    return sorted(changed)


def _revalidate_steps(root, task):
    """Drop completed steps whose files changed or disappeared, plus dependents."""
    invalidated = []
    for step in list(task['workforce']['steps']):
        if step.get('status') == 'COMPLETED' and not _valid_step(root, step):
            invalidated.extend(_invalidate_step(task, step['id']))
    return sorted(set(invalidated))


LEASE_SECONDS = 120
_HEARTBEAT_SECONDS = 30


def _pid_alive(pid):
    """Whether a local process id still exists (never signals it)."""
    if os.name == 'nt':
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(
                handle, ctypes.byref(code))
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _owner_alive(owner):
    """A lease held by a killed process must be resumable, not 'busy'."""
    match = re.match(r'^pid-(\d+)-[0-9a-f]{12}$', str(owner or ''))
    if not match:
        return True  # an unknown owner keeps the live-lease rule
    pid = int(match.group(1))
    return pid == os.getpid() or _pid_alive(pid)


def _reusable(root, meta, files):
    """A crash after review reuses the stored files instead of re-running."""
    if not isinstance(meta, dict) or not meta.get('review') or not files:
        return False
    for name, sha in files.items():
        path = Path(root) / name
        if not path.is_file():
            return False
        if hashlib.sha256(path.read_bytes()).hexdigest() != sha:
            return False
    return True


def _ensure_run_schema(store):
    """Run table with an explicit owner, renewable lease and fencing token."""
    store.db.executescript('''
      CREATE TABLE IF NOT EXISTS workforce_runs(
        task TEXT PRIMARY KEY, started REAL, status TEXT, note TEXT,
        owner TEXT, heartbeat REAL, lease_until REAL, fence INTEGER DEFAULT 0,
        recovered_from TEXT);
    ''')
    columns = {row[1] for row in store.db.execute('PRAGMA table_info(workforce_runs)')}
    additions = {
        'owner': 'TEXT', 'heartbeat': 'REAL', 'lease_until': 'REAL',
        'fence': 'INTEGER DEFAULT 0', 'recovered_from': 'TEXT',
    }
    for name, kind in additions.items():
        if name not in columns:
            store.db.execute(f'ALTER TABLE workforce_runs ADD COLUMN {name} {kind}')
    store.db.commit()


def _claim_run(store, task_id, *, note='', owner=None, lease_seconds=LEASE_SECONDS):
    """Claim one live run with a renewable lease; never steal a live lease.

    A long task renews ``lease_until`` from a heartbeat thread. Only a lease
    whose heartbeat actually stopped (process death or hang) can be taken over,
    and the new owner receives a higher fence token so the previous owner can no
    longer release or complete it.
    """
    if type(lease_seconds) not in (int, float) or not 10 <= lease_seconds <= 3600:
        raise Blocked('실행 임대 시간은 10~3600초여야 합니다')
    _ensure_run_schema(store)
    now = time.time()
    owner = owner or os.environ.get('NEXUS_RUN_OWNER') or (
        f'pid-{os.getpid()}-' + uuid.uuid4().hex[:12])
    recovered = None
    try:
        store.db.execute('BEGIN IMMEDIATE')
        row = store.db.execute('SELECT * FROM workforce_runs WHERE task=?', (task_id,)).fetchone()
        fence = 1
        if row and row['status'] == 'RUNNING':
            lease_until = float(row['lease_until'] or 0)
            heartbeat = float(row['heartbeat'] or 0)
            live = max(lease_until, heartbeat)
            if live > now and _owner_alive(row['owner']):
                raise Blocked('이 작업은 이미 실행 중입니다: 중복 실행을 차단했습니다')
            fence = int(row['fence'] or 0) + 1
            recovered = row['owner']
        elif row:
            fence = int(row['fence'] or 0) + 1
            if row['status'] == 'INTERRUPTED':
                recovered = row['owner']
        store.db.execute(
            'INSERT OR REPLACE INTO workforce_runs VALUES(?,?,?,?,?,?,?,?,?)',
            (task_id, now, 'RUNNING', note[:300], owner, now, now + lease_seconds,
             fence, recovered))
        store.db.commit()
    except Exception:
        store.db.rollback()
        raise
    lease = {'task': task_id, 'started': now, 'owner': owner, 'fence': fence,
             'lease_until': now + lease_seconds, 'recovered_from': recovered}
    if recovered:
        store.event(task_id, 'workforce_lease_taken', {
            'task': task_id, 'previous_owner': recovered, 'owner': owner,
            'fence': fence, 'reason': 'heartbeat가 끊긴 실행의 임대를 회수했습니다'})
    return lease


def _heartbeat(store, lease, *, lease_seconds=LEASE_SECONDS, conn=None):
    """Renew this owner's lease; a superseded owner learns it lost the run.

    The heartbeat runs on its own SQLite connection so it never shares a
    transaction with the main runner. Sharing one connection across threads
    would let a heartbeat commit/rollback the runner's open writes (or raise
    "cannot start a transaction within a transaction").
    """
    if not isinstance(lease, dict) or lease.get('owner') is None:
        raise Blocked('실행 임대 정보가 없습니다')
    import sqlite3
    now = time.time()
    # A guard called inside Store.save hands over the runner's connection so the
    # ownership re-check and the state write share one transaction.
    own = conn is None
    conn = conn or sqlite3.connect(store.root / 'state.db', timeout=10)
    try:
        cur = conn.execute(
            "UPDATE workforce_runs SET heartbeat=?, lease_until=? "
            "WHERE task=? AND owner=? AND fence=? AND status='RUNNING'",
            (now, now + lease_seconds, lease['task'], lease['owner'], lease['fence']))
        changed = cur.rowcount
        if own:
            conn.commit()
    finally:
        if own:
            conn.close()
    if not changed:
        raise Blocked('실행 소유권을 잃었습니다: 다른 실행 주체가 임대를 회수했습니다')
    lease['lease_until'] = now + lease_seconds
    return lease


def _assert_lease(store, lease):
    """Block a superseded owner before it writes or releases shared state."""
    if lease is None:
        return
    _heartbeat(store, lease)


def _release_run(store, task_id, status, *, lease=None):
    """Release only the caller's own claim; a stale owner cannot clear a new one."""
    _ensure_run_schema(store)
    if lease is None:
        with store.db:
            store.db.execute('UPDATE workforce_runs SET status=? WHERE task=?',
                             (status, task_id))
        return {'task': task_id, 'status': status, 'fenced': False}
    with store.db:
        cur = store.db.execute(
            'UPDATE workforce_runs SET status=?, lease_until=? '
            'WHERE task=? AND owner=? AND fence=?',
            (status, time.time(), task_id, lease.get('owner'), lease.get('fence')))
    if not cur.rowcount:
        raise Blocked('이전 실행 주체는 새 실행의 예약을 해제할 수 없습니다')
    return {'task': task_id, 'status': status, 'fenced': True,
            'owner': lease.get('owner'), 'fence': lease.get('fence')}


def recover_runs(store, *, grace=0):
    """Mark expired RUNNING leases as INTERRUPTED so resume can re-claim them."""
    _ensure_run_schema(store)
    now = time.time()
    rows = store.db.execute(
        "SELECT * FROM workforce_runs WHERE status='RUNNING' AND "
        'coalesce(lease_until, started + 3600) < ?', (now - grace,)).fetchall()
    recovered = []
    for row in rows:
        with store.db:
            cur = store.db.execute(
                "UPDATE workforce_runs SET status='INTERRUPTED' "
                "WHERE task=? AND owner=? AND fence=? AND status='RUNNING'",
                (row['task'], row['owner'], row['fence']))
        if cur.rowcount:
            recovered.append({'task': row['task'], 'owner': row['owner'],
                              'fence': row['fence']})
            store.event(row['task'], 'workforce_run_interrupted', {
                'owner': row['owner'], 'fence': row['fence'],
                'previous_status': 'RUNNING',
                'reason': 'heartbeat 없이 임대가 만료되어 재개 가능 상태로 표시했습니다'})
    return recovered


class _LeaseKeeper:
    """Renew a live lease while long model/file work is still running."""

    def __init__(self, store, lease, *, interval=_HEARTBEAT_SECONDS):
        self.store, self.lease = store, lease
        self.interval = interval
        self._stop = threading.Event()
        self.lost = None
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self):
        while not self._stop.wait(self.interval):
            try:
                _heartbeat(self.store, self.lease)
            except Blocked as exc:
                self.lost = str(exc)
                return

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self.thread.join(timeout=2)
        return False

    def check(self, conn=None):
        if self.lost:
            raise Blocked(self.lost)
        _heartbeat(self.store, self.lease, conn=conn)


def memory_visible(store, *, agent_id, scope, name):
    """A team may read its own team memory plus company/project knowledge."""
    from .organization import profile as get_profile, read_shared_memory
    member = get_profile(agent_id)
    allowed = {'company', 'project', 'agent:' + agent_id,
               'team:' + member['team_id']}
    if scope not in allowed:
        raise Blocked('이 직원은 해당 기억 범위를 읽을 권한이 없습니다: ' + str(scope))
    return read_shared_memory(store, scope=scope, name=name)


def enqueue_backlog(store, goal, *, approval_id, priority='internal'):
    """Add human-approved autonomous backlog work; nothing runs without approval."""
    if priority not in ('user', 'internal'):
        raise Blocked('업무 우선순위는 user/internal이어야 합니다')
    row = store.db.execute('SELECT * FROM approvals WHERE id=?', (approval_id,)).fetchone()
    if not row or row['used'] != 0 or (row['expires'] or 0) <= time.time():
        raise Blocked('백로그 등록에는 사용 가능한 사람 승인이 필요합니다')
    ident = store.create(goal)
    task = store.task(ident)
    task['backlog'] = {'status': 'APPROVED', 'approval': approval_id,
                       'priority': priority, 'enqueued_at': time.time()}
    task['status'] = 'BACKLOG'
    task['next_action'] = '사람 승인된 백로그입니다. 사용자 요청이 없을 때만 시작합니다.'
    store.save(task)
    store.event(ident, 'workforce_backlog_enqueued', {
        'approval': approval_id, 'priority': priority, 'goal': goal[:300]})
    return {'task': ident, 'priority': priority, 'status': 'BACKLOG'}


def next_backlog(store):
    """Pick approved internal work only when no user request is waiting."""
    rows = []
    for task in store.tasks():
        backlog = task.get('backlog') or {}
        if (backlog.get('status') == 'APPROVED' and task.get('status') == 'BACKLOG'
                and (task.get('workforce') or {}).get('priority') != 'user'):
            rows.append(task)
    if not rows:
        return None
    rows.sort(key=lambda task: (task['backlog'].get('priority') != 'user',
                                task['backlog'].get('enqueued_at') or 0))
    return {'task': rows[0]['id'], 'goal': rows[0].get('original_goal') or '',
            'approval': rows[0]['backlog'].get('approval')}


def resource_plan(store):
    """Honest local resource plan: one shared model, measured facts only."""
    running = [task for task in store.tasks() if task.get('status') == 'RUNNING']
    local = store.db.execute(
        "SELECT count(*) FROM events WHERE kind='local_result' AND at>=?",
        (time.time() - 3600,)).fetchone()[0]
    return {'gpu': 'RX 9060 XT 16GB (configured target, not measured by this code)',
            'ram_gb': 32,
            'max_concurrent_local_models': 1,
            'policy': '37개 모델을 동시에 올리지 않고 하나의 로컬 Ollama 모델을 공유합니다',
            'running_tasks': len(running), 'local_calls_last_hour': local,
            'vram_used_mb': None,
            'measured_note': 'VRAM 사용량은 공급자 보고가 없어 추정하지 않습니다.'}


def bottleneck_report(store):
    """Deterministic backlog evidence for HQ scaling decisions (no auto-hiring)."""
    tasks = store.tasks()
    queued, running = {}, []
    for task in tasks:
        workforce = task.get('workforce') or {}
        if workforce.get('status') == 'RUNNING':
            running.append(task['id'])
        for step in workforce.get('steps') or []:
            if step.get('status') in ('PENDING', 'BLOCKED'):
                owner = step.get('owner') or 'unknown'
                queued[owner] = queued.get(owner, 0) + 1
    hot = sorted(queued.items(), key=lambda item: (-item[1], item[0]))[:3]
    return {'running_tasks': running, 'queued_by_owner': dict(queued),
            'bottlenecks': [{'owner': owner, 'queued_steps': count} for owner, count in hot],
            'recommendation': ('대기 업무가 많은 담당자에게 추가 인력이 필요합니다. '
                               '신규 채용·증설은 사람 승인 전까지 하지 않습니다.'
                               if hot and hot[0][1] >= 3 else '현재 인력으로 처리 가능한 범위입니다.')}


def _report_entry(task, *, detail=False):
    status = str(task.get('status') or '')
    goal = str(task.get('original_goal') or task.get('goal') or '')
    lines = [f"- {task['id'][:8]} [{status}] {goal[:70]}"]
    if task.get('next_action'):
        lines.append('  원인/다음: ' + str(task['next_action'])[:200].replace('\n', ' '))
    workforce = task.get('workforce') or {}
    if workforce.get('assignment'):
        owners = sorted({row.get('team_id') for row in workforce['assignment']
                         if row.get('team_id')})
        if owners:
            lines.append('  담당 팀: ' + ', '.join(owners))
    elif task.get('kind') == 'project':
        lines.append('  담당 팀: T2')
    files = list(task.get('result_files') or {})
    if files:
        lines.append('  결과물: ' + ', '.join(map(str, files[:3]))
                     + (f' 외 {len(files) - 3}개' if len(files) > 3 else ''))
    if detail and workforce.get('steps'):
        failed = [step for step in workforce['steps']
                  if step.get('status') in ('BLOCKED', 'FAILED')]
        if failed:
            lines.append('  실패 단계: ' + ', '.join(
                f"{step.get('id')}({step.get('owner')})" for step in failed[:4]))
    return lines


def status_report(store):
    """Read-only report: finished work, failed work, why and where the output is."""
    tasks = store.tasks()[:20]
    snapshot = org_snapshot(store)
    done = [task for task in tasks if task.get('status') in ('COMPLETED', 'REVIEW_REQUIRED')]
    blocked = [task for task in tasks if task.get('status') in ('BLOCKED', 'FAILED')]
    active = [task for task in tasks if task not in done and task not in blocked]
    lines = [f"조직: 총괄 {snapshot['summary']['head']}명, 팀장 "
             f"{snapshot['summary']['leads']}명, 팀원 {snapshot['summary']['members']}명 "
             f"(총 {snapshot['summary']['total']}명)",
             f"작업 {len(tasks)}건 — 완료 {len(done)} / 실패·차단 {len(blocked)} / "
             f"진행 {len(active)}"]
    if not tasks:
        lines.append('등록된 작업이 없습니다.')
    if done:
        lines.append('완료:')
        for task in done:
            lines.extend(_report_entry(task))
    if blocked:
        lines.append('실패·차단:')
        for task in blocked:
            lines.extend(_report_entry(task, detail=True))
    if active:
        lines.append('진행 중:')
        for task in active:
            lines.extend(_report_entry(task, detail=True))
    handoffs = snapshot['handoffs']
    growth = snapshot['growth']
    lines.append(f"팀 인계 기록 {len(handoffs)}건, 성장 버전 기록 {len(growth)}건.")
    return '\n'.join(lines)


def _sources_for_topic(topic, *, search_fn=None, fetch_fn=None, limit=4,
                        store=None, validate_fn=None):
    from . import blog_live, web_research
    terms = blog_live._topic_terms(topic)
    search = search_fn or web_research.search_public_web
    fetch = fetch_fn or web_research.fetch_source
    validate = validate_fn or web_research.validate_public_url
    rows, rejected, seen = [], [], set()
    for query in (topic, topic + ' 동향', topic + ' 사례'):
        try:
            results = search(query, limit=limit)
        except Blocked:
            continue
        for item in results:
            url = validate(item['url'])
            if url.rstrip('/') in seen:
                continue
            try:
                page = fetch(url)
            except Blocked:
                continue
            content = re.sub(r'\s+', ' ', str(page.get('content') or ''))
            if len(content) < 400:
                continue
            seen.add(url.rstrip('/'))
            source = {'title': str(page.get('title') or item.get('title') or url)[:200],
                      'url': url, 'snippet': content[:400]}
            if page.get('published_at'):
                source['published_at'] = page['published_at']
            if not blog_live._topic_matches(page, terms):
                rejected.append(dict(source, eligible=False, reason='off_topic'))
                continue
            rows.append(source)
            if len(rows) >= limit:
                break
        if len(rows) >= 2:
            break
    if len(rows) < 2:
        if store is not None and (rows or rejected):
            # 수집 기록에는 제외 이유를 보존하되 대본에는 적합 판정 자료만 전달한다.
            collected = [dict(row, eligible=True) for row in rows] + rejected
            from pathlib import Path as _Path
            from .state import canonical as _canonical
            archive = _Path(store.root) / 'research'
            archive.mkdir(parents=True, exist_ok=True)
            slug = re.sub(r'[^0-9A-Za-z가-힣]+', '-', topic.casefold())
            slug = slug.strip('-')[:60] or 'topic'
            target = archive / ('partial-' + slug + '.json')
            target.write_text(_canonical({'schema': 1, 'topic': topic,
                                          'at': time.time(), 'count': len(collected),
                                          'eligible_count': len(rows),
                                          'sources': collected}), encoding='utf-8')
            store.event('', 'research_partial_preserved', {
                'topic': topic[:120], 'count': len(collected), 'eligible_count': len(rows),
                'path': target.relative_to(_Path(store.root)).as_posix()})
        raise Blocked('실제 웹 조사에서 유튜브 대본 근거를 2개 이상 확보하지 못했습니다')
    return rows


# Steps whose real completion was already recorded before the task failed. The
# plan is saved at the end, so without this a T4 rejection loses the research and
# writing progress and blames the research step for the QA failure.
_STEP_EVIDENCE = {
    'blog': {'research': ('t3_blog_live_researched', 't3_blog_research_reused'),
             'write': ('t3_blog_manuscript_generated',),
             'qa': ('t4_blog_factcheck_passed',)},
}


def _completed_from_evidence(store, ident, kind):
    known = _STEP_EVIDENCE.get(kind) or {}
    if not known:
        return set()
    rows = store.db.execute('SELECT DISTINCT kind FROM events WHERE task=?',
                            (ident,)).fetchall()
    kinds = {row['kind'] for row in rows}
    return {step for step, events in known.items() if kinds.intersection(events)}


def _blog(store, task, topic, root, progress=None, dossier=None):
    from .blog_live import run_blog_topic_workflow
    if progress:
        progress('T3 블로그팀이 실제 공개 웹 조사와 원고 작성을 시작합니다.')
    result = run_blog_topic_workflow(
        store, project_id=task['id'], task_id=task['id'], topic=topic,
        workspace_root=root, dossier=dossier,
        owners={s['id']: s['owner'] for s in task['workforce']['steps']})
    review, draft = result['qa_review'], result['publish_draft']
    task.update(status='REVIEW_REQUIRED', blog={
        'topic': topic, 'dossier': result['dossier']['id'],
        'dossier_archive': (result.get('dossier_archive') or {}).get('path'),
        'manuscript': result['manuscript']['id'], 'review': review['id'],
        'draft': draft['json_path'], 'artifact': result['artifact']['path'],
        'status': result['status'],
        'skill_version': (result.get('skill') or {}).get('version_id')},
        result_files={result['artifact']['path']: result['artifact']['sha256'],
                      draft['json_path']: draft['json_sha256'],
                      draft['preview_path']: draft['preview_sha256']},
        next_action=('T3 조사→AI 원고→T4 사실검수→게시 초안을 완료했습니다.\n'
                     f"제목: {result['manuscript']['title']}\n"
                     f"분량: {review['words']}단어, 출처 {review['source_count']}개, "
                     f"검증 인용 {len(review['verified_quotes'])}건\n"
                     f"원고: {result['artifact']['path']}\n"
                     f"게시 초안: {draft['json_path']}\n"
                     '실제 게시는 사람 승인 전까지 하지 않았습니다.'))
    return result


def _youtube(store, task, topic, root, sources, progress=None, dossier=None):
    from .youtube_studio import run_workflow
    if progress:
        progress('T1 유튜브팀이 실제 조사·대본·음성·영상 합성을 시작합니다.')
    result = run_workflow(
        store, project_id=task['id'], task_id=task['id'], topic=topic,
        sources=sources, workspace_root=root, dossier=dossier, content=True)
    video, review = result['video'], result['qa_review']
    package, thumbnail = result['package'], result['thumbnail']
    content_qa = result.get('content_qa') or {}
    failed = bool(content_qa) and content_qa.get('passed') is False
    task.update(status='REVIEW_REQUIRED', youtube={
        'topic': topic, 'video': video['path'], 'script': result['script']['id'],
        'review': review['id'], 'status': result['status'],
        'dossier': (result.get('dossier') or {}).get('id'),
        'dossier_archive': (result.get('dossier_archive') or {}).get('path'),
        'subtitles': video['subtitles']['path'], 'thumbnail': thumbnail['path'],
        'package': package['json_path'], 'narration': result['narration']['id'],
        't5': result['t5_verification']['id'],
        'content_qa': content_qa.get('id'),
        'content_qa_status': content_qa.get('status'),
        'content_qa_percent': content_qa.get('score_percent'),
        'content_qa_failed': failed,
        'content_qa_fixes': (content_qa.get('fix_requests') or [])[:5]},
        result_files={video['path']: video['sha256'],
                      video['subtitles']['path']: video['subtitles']['sha256'],
                      thumbnail['path']: thumbnail['sha256'],
                      package['json_path']: package['json_sha256'],
                      package['markdown_path']: package['markdown_sha256']},
        next_action=('T1 실제 조사→로컬 LLM 대본→로컬 TTS 음성→FFmpeg MP4·자막→T5/T4 독립 검수를 완료했습니다.\n'
                     f"영상: {video['path']} ({review['duration_seconds']}초, "
                     f"음성 {len(result['narration']['tracks'])}트랙, 인용 {len(review['citations'])}건)\n"
                     f"자막: {video['subtitles']['path']}\n"
                     f"썸네일: {thumbnail['path']}\n"
                     f"업로드 패키지: {package['json_path']}\n"
                     + (f"콘텐츠 QA {content_qa.get('earned')}/{content_qa.get('available')} "
                        f"({content_qa.get('score_percent')}%) 미달 — 완료 아님, "
                        f"실패 단계 {content_qa.get('failed_stage')}. "
                        '수정 요청: ' + '; '.join((content_qa.get('fix_requests') or [])[:3])
                        + '\n' if failed else
                        f"콘텐츠 QA {content_qa.get('score_percent')}% 통과\n"
                        if content_qa else '')
                     + '실제 업로드는 사람 승인 전까지 하지 않았습니다.'))
    return result


def run(coordinator, text, progress=None, ident=None, priority='user',
        kind=None):
    """Execute a natural-language request through assigned roster profiles.

    `kind` lets the task board hand over the team it already knows, so the
    route is the board's real team instead of a guess from the wording.
    """
    if priority not in ('user', 'internal'):
        raise Blocked('업무 우선순위는 user/internal이어야 합니다')
    analysis = analyze_request(text)
    if kind in ('blog', 'youtube', 'investment', 'collaboration', 'production',
                'review', 'report', 'shorts', 'local_app', 'video'):
        analysis = dict(analysis, kind=kind, execute=True,
                        topic=analysis.get('topic') or '')
    store, root = coordinator.store, coordinator.broker.root
    store.check_stop()
    ensure_schema(store)
    if analysis['kind'] in ('status', 'refusal'):
        message = status_report(store) if analysis['kind'] == 'status' else \
            '실행하지 않았습니다. 요청에 실행 금지가 포함되어 있어 기존 상태만 보존했습니다.'
        return {'status': 'CHAT', 'message': message, 'task': None,
                'analysis': analysis}
    topic = analysis['topic']
    if analysis['kind'] in ('blog', 'youtube', 'collaboration', 'production') and not topic:
        return {'status': 'NEEDS_INPUT', 'task': None, 'analysis': analysis,
                'message': '작업할 주제를 함께 알려주세요. 예: "블로그팀이 재택근무 생산성 주제로 글 써줘"'}
    kind = analysis['kind']
    if kind in ('project', 'local_app'):
        staffing.require_execution(store, 'T2', ident, root)
    with store.lock():
        store.check_stop()
        if ident:
            staffing.check_assignment(store, store.task(ident))
        ident = ident or store.create(text)
    # Reserve the run before writing any task state. A duplicate process must
    # fail here, leaving the live runner's steps and artifacts untouched.
    recover_runs(store)
    lease = _claim_run(store, ident, note=kind)
    keeper = _LeaseKeeper(store, lease)
    keeper.__enter__()
    store.write_guard = keeper.check
    lease_lost = False
    assignment = []
    try:
        with store.lock():
            store.check_stop()
            task = store.task(ident)
            previous_attempts = int((task.get('workforce') or {}).get('attempts') or 0)
            prior_steps = {row['id']: row for row in (task.get('workforce') or {}).get('steps', [])}
            reusable = (kind in ('blog', 'youtube')
                        and _reusable(root, task.get(kind) or {}, task.get('result_files'))
                        and all(prior_steps.get(step_id, {}).get('status') == 'COMPLETED'
                                for step_id, *_ in _steps(kind, topic)))
            if not reusable:
                prior_steps = {}
            previous = task.get('workforce') or {}
            replacements = {s['id']: s['owner'] for s in previous.get('steps', [])
                            if s.get('reassigned_from') and s.get('owner')}
            assignment = _assignment(kind, store, task_id=ident, replacements=replacements)
            # 기존 계획 이벤트의 직무 후보와 실제 작업 소유자를 분리한다.
            planned = _assignment(kind)
            owners = {row['step']: row['agent_id'] for row in assignment}
            task.update(workspace=str(root), provider=coordinator.provider,
                        kind='workforce', workforce={
                            'kind': kind, 'topic': topic, 'attempts': previous_attempts,
                            'reassignments': previous.get('reassignments', 0),
                            'priority': priority, 'status': 'RUNNING', 'assignment': assignment,
                            'steps': [prior_steps.get(step_id) or {'id': step_id, 'owner': owners.get(step_id, owner),
                                       'purpose': purpose,
                                       'depends_on': deps, 'status': 'PENDING'}
                                      for step_id, owner, purpose, deps in _steps(kind, topic)],
                        },
                        next_action='조직 업무를 배분하고 있습니다.')
            store.save(task)
        store.event(ident, 'workforce_lease_acquired', {
            'task': ident, 'owner': lease['owner'], 'fence': lease['fence'],
            'lease_seconds': LEASE_SECONDS,
            'heartbeat_seconds': _HEARTBEAT_SECONDS,
            'recovered_from': lease['recovered_from']})
        store.event(ident, 'workforce_plan', {
            'kind': kind, 'topic': topic,
            'steps': task['workforce']['steps'],
            'assignment': planned,
            'execution_assignment': assignment,
            'head': 'HQ-0', 'teams': sorted({row['team_id'] for row in assignment}),
        })
        _activity(store, ident, assignment, 'assigned', '총괄이 업무를 분해하고 팀장이 담당자를 배정했습니다.')
        _save_step(store, task, 'decompose', 'COMPLETED',
                   f"{len(assignment)}명 배정")
        if kind == 'project':
            # Reuse the existing contract/plan engine for code and web requests.
            task = coordinator.run(text, ident=ident, force_project=True)
            task.setdefault('workforce', {})
            task['workforce'].update({'kind': kind, 'topic': topic,
                                      'assignment': assignment,
                                      'steps': _steps_for_engine(task, owners['implement'])})
            task['workforce']['status'] = 'PLAN_REVIEW' if task.get('status') == 'PLAN_REVIEW' else task.get('status')
            store.save(task)
            _activity(store, ident, assignment, 'running',
                      'T2 개발팀이 내부 실행 계약과 계획을 준비했습니다.')
            return {'status': task['status'], 'message': coordinator.describe(task),
                    'task': task, 'analysis': analysis}
        if kind == 'investment':
            from .investing import run_investment_workflow
            _activity(store, ident, assignment, 'running',
                      'T6이 무료 공개 시세 수집과 백테스트를 시작합니다.')
            result = run_investment_workflow(
                store, project_id=ident, task_id=ident,
                request=task.get('original_goal') or text, workspace_root=root)
            report = result['report']
            _save_step(store, task, 'data', 'COMPLETED',
                       f"{report['request']['symbol']} {report['data']['points']}개 "
                       f"({report['data']['provenance']['provider']})")
            _save_step(store, task, 'backtest', 'COMPLETED',
                       f"검증 구간 수익률 {report['test']['total_return_pct']}%, "
                       f"거래 {report['test']['trade_count']}회")
            _save_step(store, task, 'risk', 'COMPLETED',
                       f"T5 {result['verification']['id']} / T4 {result['risk_review']['id']}")
            analysis_files = result['analysis']
            files = {analysis_files[k + '_path']: analysis_files[k + '_sha256']
                     for k in ('json', 'markdown', 'series')}
            if len(files) != 3 or _file_hashes(root, files) != files:
                raise Blocked('검수 후 투자 보고서 또는 시계열이 변경됐습니다')
            task.update(status='REVIEW_REQUIRED', investment={
                'review': result['risk_review']['id'] if result['risk_review']['passed'] else None,
                'symbol': report['request']['symbol'],
                'asset_type': report['request']['asset_type'],
                'provider': report['data']['provenance']['provider'],
                'external_data': report['external_data'],
                'report': result['analysis']['json_path'],
                'markdown': result['analysis']['markdown_path'],
                'series': result['analysis']['series_path'],
                'series_sha256': result['analysis']['series_sha256'],
                'test_return_pct': report['test']['total_return_pct'],
                'benchmark_return_pct': report['test']['benchmark_return_pct'],
                'mdd_pct': report['test']['mdd_pct'],
                'trades': report['test']['trade_count']},
                result_roles={analysis_files['json_path']: 'report-json',
                              analysis_files['markdown_path']: 'report-md',
                              analysis_files['series_path']: 'series'},
                result_files=files, result_hash=digest(files),
                next_action=('T6 공개 시세 수집→백테스트→T5 재계산→T4 위험 검수를 완료했습니다.\n'
                             f"자산: {report['request']['symbol']} "
                             f"({report['data']['points']}개, {report['data']['provenance']['provider']})\n"
                             f"검증 구간 전략 수익률 {report['test']['total_return_pct']}% "
                             f"vs 단순보유 {report['test']['benchmark_return_pct']}%, "
                             f"MDD {report['test']['mdd_pct']}%, 거래 {report['test']['trade_count']}회\n"
                             f"보고서: {result['analysis']['json_path']}\n"
                             '실거래·주문·출금은 수행하지 않았습니다.'))
            task['workforce']['status'] = 'COMPLETED'
            store.save(task)
            _activity(store, ident, assignment, 'completed',
                      '시세 수집·백테스트·T5/T4 검수 완료 (읽기 전용)')
            return {'status': task['status'], 'message': task['next_action'],
                    'task': task, 'analysis': analysis}
        if kind == 'blog':
            existing = task.get('blog') or {}
            if (reusable
                    and existing.get('artifact') and existing.get('draft')):
                # A crash after the review resumes this stored result; it must
                # not research, write or run QA a second time.
                task['workforce']['status'] = 'COMPLETED'
                task['result_hash'] = digest(task['result_files'])
                task.update(status='REVIEW_REQUIRED')
                store.save(task)
                _activity(store, ident, assignment, 'completed',
                          '저장된 원고·T4 검수 결과를 재사용했습니다 (재실행 없음)')
                return {'status': task['status'], 'message': task['next_action'],
                        'task': task, 'analysis': analysis}
            _activity(store, ident, assignment, 'running', 'T3 조사·집필을 시작합니다.')
            result = _blog(store, task, topic, root, progress)
            _save_step(store, task, 'research', 'COMPLETED', '실제 공개 웹 원문 수집',
                       artifacts=_file_hashes(root, [
                           (result.get('dossier_archive') or {}).get('path')]))
            _save_step(store, task, 'write', 'COMPLETED', '로컬 LLM 원고 작성',
                       artifacts=_file_hashes(root, [result['artifact']['path']]))
            _save_step(store, task, 'qa', 'COMPLETED',
                       f"T4 검수 ID {result['qa_review']['id']}",
                       artifacts=_file_hashes(root, [result['artifact']['path']]))
            _save_step(store, task, 'draft', 'COMPLETED', result['publish_draft']['json_path'],
                       artifacts=_file_hashes(root, [result['publish_draft']['json_path'],
                                                     result['publish_draft']['preview_path']]))
            browser = result.get('browser_preflight') or {}
            _save_step(store, task, 'browser', 'COMPLETED',
                       f"브라우저 점검 {browser.get('id') or '생략'}: 게시 버튼 미클릭")
            task['workforce']['status'] = 'COMPLETED'
            # The human reviews and accepts these exact files, so pin them.
            task['result_hash'] = digest(task['result_files'])
            store.save(task)
            _activity(store, ident, assignment, 'completed', '원고·사실검수·게시 초안 완료')
        elif kind == 'youtube':
            existing = task.get('youtube') or {}
            if (reusable
                    and existing.get('video') and existing.get('script')):
                # A crash after the review resumes this stored result; it must
                # not research, render or run QA a second time.
                task['workforce']['status'] = 'COMPLETED'
                task['result_hash'] = digest(task['result_files'])
                task.update(status='REVIEW_REQUIRED')
                store.save(task)
                _activity(store, ident, assignment, 'completed',
                          '저장된 대본·영상·검수 결과를 재사용했습니다 (재실행 없음)')
                return {'status': task['status'], 'message': task['next_action'],
                        'task': task, 'analysis': analysis}
            sources = _sources_for_topic(topic, store=store)
            _save_step(store, task, 'research', 'COMPLETED', f'{len(sources)}개 출처')
            _activity(store, ident, assignment, 'running', 'T1 대본·영상 제작을 시작합니다.')

            result = _youtube(store, task, topic, root, sources, progress)
            _save_step(store, task, 'research', 'COMPLETED', f'{len(sources)}개 출처',
                       artifacts=_file_hashes(root, [
                           (result.get('dossier_archive') or {}).get('path')]))
            _save_step(store, task, 'script', 'COMPLETED', result['script']['title'])
            _save_step(store, task, 'narration', 'COMPLETED',
                       f"{len(result['narration']['tracks'])}트랙,"
                       f" {result['narration']['total_seconds']}초",
                       artifacts=_file_hashes(root, [row['path'] for row in
                                                     result['narration']['tracks']]))
            _save_step(store, task, 'video', 'COMPLETED', result['video']['path'],
                       artifacts=_file_hashes(root, [
                           result['video']['path'], result['video']['subtitles']['path'],
                           result['thumbnail']['path'], result['package']['json_path'],
                           result['package']['markdown_path']]))
            _save_step(store, task, 'verify', 'COMPLETED',
                       f"T5 독립 측정 {result['t5_verification']['id']}")
            content_qa = result.get('content_qa') or {}
            content_failed = bool(content_qa) and content_qa.get('passed') is False
            _save_step(store, task, 'qa',
                       'REVIEW_REQUIRED' if content_failed else 'COMPLETED',
                       f"T4 독립 검수 {result['qa_review']['id']}"
                       + (f" · 콘텐츠 QA {content_qa.get('score_percent')}% 미달"
                          if content_failed else ''))
            task['workforce']['status'] = 'REVIEW_REQUIRED' if content_failed else 'COMPLETED'
            # The human reviews and accepts these exact files, so pin them.
            task['result_hash'] = digest(task['result_files'])
            store.save(task)
            _activity(store, ident, assignment, 'completed',
                      '콘텐츠 QA 미달로 사람 검토·재작업 대기'
                      if content_failed else
                      '대본·TTS 음성·MP4·자막·썸네일·패키지·독립 검수 완료')
        elif kind == 'production':
            from .production import run_production

            def mark(step_id, status, detail, artifacts=None):
                current = store.task(task['id'])
                _save_step(store, current, step_id, status, detail, artifacts=artifacts)
                task.clear()
                task.update(current)

            _activity(store, ident, assignment, 'running',
                      'HQ 기획 → T3 조사·집필 → T1 영상 → T4 독립 QA를 시작합니다.')
            outcome = run_production(
                store, task_id=task['id'],
                request=task.get('original_goal') or text, topic=topic,
                workspace_root=root, progress=progress, on_step=mark)
            task = store.task(task['id'])
            task.update(
                status='REVIEW_REQUIRED', production=outcome['meta'],
                result_files=outcome['files'],
                next_action=(
                    '기획→조사→블로그→인계→로컬 영상→독립 QA를 완료했습니다.\n'
                    f"기획서: {outcome['meta']['brief']['path']}\n"
                    f"블로그 초안: {outcome['meta']['blog']['path']}\n"
                    f"영상: {outcome['meta']['video']['path']}\n"
                    f"QA 보고서: {outcome['meta']['qa']['path']}\n"
                    '실제 게시·업로드는 사람 승인 전까지 하지 않았습니다.'))
            task['workforce']['status'] = 'COMPLETED'
            task['result_hash'] = digest(task['result_files'])
            store.save(task)
            _activity(store, ident, assignment, 'completed',
                      '블로그·영상·독립 QA 산출물을 해시로 고정했습니다.')
        elif kind in ('review', 'report', 'shorts', 'local_app', 'video'):
            # SPRINT 32: more board work kinds, each built from the existing
            # engine, team tools and result-file contract.
            if kind == 'video':
                from .office_ops import run_video as execute
                _activity(store, ident, assignment, 'running',
                          'T1이 검증된 로컬 영상 경로로 16:9 MP4를 만듭니다.')
            elif kind == 'local_app':
                from .office_ops import run_local_app as execute
                _activity(store, ident, assignment, 'running',
                          'T2가 새 격리 폴더에 앱을 만들고 T4가 납품 파일을 재검사합니다.')
            elif kind == 'review':
                from .office_ops import run_review as execute
                _activity(store, ident, assignment, 'running',
                          'T4가 이전 업무의 산출물을 독립 검수합니다.')
            elif kind == 'report':
                from .office_ops import run_report as execute
                _activity(store, ident, assignment, 'running',
                          'HQ가 다른 업무의 결과 파일을 대조해 종합 보고서를 작성합니다.')
            else:
                from .shorts import run_shorts as execute
                _activity(store, ident, assignment, 'running',
                          'T1이 검증된 AutoClip·Whisper·FFmpeg 경로로 세로 쇼츠를 만듭니다.')

            def mark(step_id, status, detail, artifacts=None):
                current = store.task(task['id'])
                _save_step(store, current, step_id, status, detail, artifacts=artifacts)
                task.clear()
                task.update(current)

            outcome = execute(
                store, task_id=task['id'],
                request=task.get('original_goal') or text,
                workspace_root=root, progress=progress, on_step=mark,
                **({'owners': owners} if kind == 'local_app' else {}))
            task = store.task(task['id'])
            meta = outcome['meta']
            heads = {
                'review': ('독립 검수', meta.get('report', {}).get('path')),
                'report': ('종합 보고서', (meta.get('report') or {}).get('path')),
                'shorts': ('세로 쇼츠', meta.get('video')),
                'local_app': ('로컬 앱 개발', meta.get('target')),
                # shorts stores a path string, video stores {path, sha256}.
                'video': ('로컬 영상', meta['video'].get('path')
                          if isinstance(meta.get('video'), dict) else meta.get('video')),
            }
            label, head = heads[kind]
            task.update(
                status='REVIEW_REQUIRED',
                **{kind if kind != 'review' else 'independent_review': meta},
                result_files=outcome['files'],
                next_action=(f'{label} 작업을 완료했습니다.\n'
                             f'대표 결과: {head}\n'
                             '실제 게시·업로드·결제는 사람 승인 전까지 하지 않았습니다.'))
            task['workforce']['status'] = 'COMPLETED'
            task['result_hash'] = digest(task['result_files'])
            store.save(task)
            _activity(store, ident, assignment, 'completed',
                      f'{label} 산출물을 해시로 고정했습니다.')
        elif kind == 'collaboration':
            _activity(store, ident, assignment, 'running', 'T3 블로그 업무를 먼저 실행합니다.')
            blog = _blog(store, task, topic, root, progress)
            from .results import child_revision
            task.pop('result_hash', None)
            pins = _file_hashes(root, task['result_files'])
            if pins == task['result_files']:
                task['blog']['output_revision'] = child_revision(task)
            task['status'] = 'RUNNING'
            _save_step(store, task, 'blog', 'COMPLETED', blog['artifact']['path'],
                       artifacts=pins)
            # The blog workflow marks its own task reviewed; this combined
            # task is still running, so it must not look reviewed yet.
            task['workforce']['status'] = 'RUNNING'
            task.update(status='RUNNING',
                        next_action='T3 원고를 T1 유튜브팀에 인계했습니다.')
            store.save(task)
            handoff = create_handoff(
                store, project_id=ident, task_id=ident, from_team='T3', to_team='T1',
                purpose='검증된 블로그 조사자료를 유튜브 대본 근거로 인계',
                artifact_refs=[blog['artifact']['path'], blog['publish_draft']['json_path']])
            evidence = (f"T3 블로그 조사자료 {len(blog['dossier']['sources'])}개 출처, "
                        f"원고 {blog['artifact']['path']}, T4 검수 {blog['qa_review']['id']}")
            accept_handoff(store, handoff['id'], evidence)
            complete_handoff(store, handoff['id'], evidence)
            _save_step(store, task, 'handoff', 'COMPLETED', handoff['id'])
            sources = [{k: row[k] for k in
                        ('title', 'url', 'snippet', 'content', 'published_at')
                        if k in row} for row in blog['dossier']['sources'][:5]]
            _activity(store, ident, assignment, 'running',
                      'T1이 인계받은 조사자료로 유튜브 업무를 실행합니다.')
            youtube = _youtube(store, task, topic, root, sources, progress)
            _save_step(store, task, 'youtube', 'COMPLETED',
                       youtube['video']['path'])
            task['blog'] = {'topic': topic, 'dossier': blog['dossier']['id'],
                            'manuscript': blog['manuscript']['id'],
                            'review': blog['qa_review']['id'],
                            'draft': blog['publish_draft']['json_path'],
                            'status': blog['status'],
                            'artifact': blog['artifact']['path']}
            task['youtube'] = {'topic': topic, 'video': youtube['video']['path'],
                               'script': youtube['script']['id'],
                               'review': youtube['qa_review']['id'],
                               'handoff': handoff['id']}
            task['result_files'] = {
                blog['artifact']['path']: blog['artifact']['sha256'],
                blog['publish_draft']['json_path']: blog['publish_draft']['json_sha256'],
                youtube['video']['path']: youtube['video']['sha256'],
            }
            task.update(status='REVIEW_REQUIRED')
            task['next_action'] = (
                'T3 블로그 → T1 유튜브 인계와 각 팀의 독립 검수를 완료했습니다.\n'
                f"블로그 원고: {blog['artifact']['path']}\n"
                f"블로그 게시 초안: {blog['publish_draft']['json_path']}\n"
                f"유튜브 영상: {youtube['video']['path']}\n"
                f"팀 인계: {handoff['id']}\n"
                '실제 게시·업로드는 사람 승인 전까지 하지 않았습니다.')
            task['workforce']['status'] = 'COMPLETED'
            # The human reviews and accepts these exact files, so pin them.
            task['result_hash'] = digest(task['result_files'])
            store.save(task)
            _activity(store, ident, assignment, 'completed', '블로그·유튜브 협업 완료')
        return {'status': task['status'], 'message': coordinator.describe(task)
                if task.get('kind') == 'project' else task.get('next_action', ''),
                'task': task, 'analysis': analysis}
    except Blocked as exc:
        lease_lost = bool(keeper.lost) or '실행 소유권' in str(exc)
        store.write_guard = None
        current = store.task(ident)
        if lease_lost:
            # A superseded runner must not write status or artifacts at all.
            return {'status': 'BLOCKED',
                    'message': '실행 소유권 상실: 다른 실행 주체가 인수했습니다. 이 실행은 상태를 기록하지 않았습니다.',
                    'task': current, 'analysis': analysis}
        workforce = current.setdefault('workforce', {})
        workforce.setdefault('steps', [])
        workforce['status'] = 'FAILED'
        workforce['attempts'] = workforce.get('attempts', 0) + 1
        for step in workforce['steps']:
            if (step['status'] == 'PENDING'
                    and step['id'] in _completed_from_evidence(store, ident, kind)):
                step['status'] = 'COMPLETED'
                step['detail'] = '실패 전에 저장된 완료 기록으로 확인'
        stopped = None
        for step in workforce['steps']:
            if step['status'] == 'PENDING':
                step['status'] = 'BLOCKED'
                step['detail'] = str(exc)[:500]
                stopped = step
                break
        # Limited reassignment: a different capable member owns the retry, but
        # the work itself still resumes from the recorded step.
        if stopped is not None and stopped.get('owner') \
                and workforce.get('reassignments', 0) < 2:
            previous = stopped['owner']
            from .staffing import needs_for
            from .organization import profile
            team = profile(previous)['team_id']
            tool = CAPABILITY_BY_STEP.get(stopped['id'], 'code')
            pick = select_agent(store, team, tool, exclude={previous},
                                role_key='design' if stopped['id'] == 'plan' else tool,
                                difficulty=needs_for(stopped['id'])[1])
            replacement = (dict(agent_id=pick, team_id=team, step=stopped['id'],
                                tool=tool, role=profile(pick)['role']) if pick else None)
            if replacement and replacement['agent_id'] != previous:
                stopped['owner'] = replacement['agent_id']
                for row in workforce.get('assignment', []):
                    if row.get('step') == stopped['id']:
                        row.update(replacement)
                stopped['reassigned_from'] = previous
                stopped['status'] = 'PENDING'
                workforce['reassignments'] = workforce.get('reassignments', 0) + 1
                store.event(ident, 'workforce_reassigned', {
                    'step': stopped['id'], 'from': previous,
                    'to': replacement['agent_id'], 'reason': str(exc)[:400]})
                _activity(store, ident, [replacement], 'assigned',
                          f'실패 단계 재배정: {previous} → {replacement["agent_id"]}')
        current.update(status='BLOCKED', next_action='조직 업무 중단: ' + str(exc)[:1200])
        store.save(current)
        _activity(store, ident, assignment, 'failed', str(exc))
        return {'status': 'BLOCKED', 'message': current['next_action'],
                'task': current, 'analysis': analysis}
    except Exception as exc:
        # A programming error must leave its real trace in the evidence instead
        # of only an exception class name at the board boundary.
        import traceback
        trace = traceback.format_exc()
        try:
            store.event(ident, 'workforce_error', {
                'type': type(exc).__name__, 'trace': trace[-4000:]})
        except Exception:
            pass
        raise Blocked('조직 업무 오류: %s: %s' % (type(exc).__name__, str(exc)[:300]))
    finally:
        store.write_guard = None
        keeper.__exit__()
        try:
            current = store.task(ident)
            _release_run(store, ident, 'COMPLETED' if current.get('status') in
                         ('REVIEW_REQUIRED', 'COMPLETED', 'PLAN_REVIEW') else 'FAILED',
                         lease=lease)
        except Blocked as exc:
            # A superseded owner must not overwrite the new owner's reservation.
            if not lease_lost:
                try:
                    store.event(ident, 'workforce_release_rejected', {
                        'owner': lease['owner'], 'fence': lease['fence'],
                        'reason': str(exc)[:300]})
                except Blocked:
                    pass


def _steps_for_engine(task, owner):
    plan = task.get('project_plan') or {}
    steps = []
    for index, step in enumerate(plan.get('steps') or []):
        steps.append({'id': step.get('id', 'step' + str(index + 1)),
                      'owner': owner, 'purpose': step.get('title', ''),
                      'depends_on': [], 'status': 'PENDING'})
    return steps


def _step(task, step_id):
    return next((step for step in (task.get('workforce') or {}).get('steps') or []
                 if step['id'] == step_id), None)


def _archived(root, relative, *, project_id, task_id):
    from .youtube_studio import load_archived_dossier
    if not relative:
        return None
    return load_archived_dossier(root, relative, project_id=project_id, task_id=task_id)


def _blog_dossier(store, task, root):
    """Load the saved research archive only when its recorded hash still matches."""
    from .blog_growth import load_dossier
    relative = (task.get('blog') or {}).get('dossier_archive')
    if not relative:
        return None
    try:
        return load_dossier(root, relative)
    except Blocked:
        return None


def resume(coordinator, task, progress=None):
    """Resume from the first unfinished step; never redo a valid completed step."""
    workforce = task.get('workforce') or {}
    kind = workforce.get('kind')
    if kind not in ('blog', 'youtube', 'collaboration'):
        raise Blocked('자동 재개할 수 있는 조직 업무가 아닙니다')
    store, root = coordinator.store, coordinator.broker.root
    store.check_stop()
    staffing.check_assignment(store, task)
    invalidated = _revalidate_steps(root, task)
    for step in workforce.get('steps', []):
        if step.get('status') != 'COMPLETED' and not staffing.eligible(step.get('owner')):
            raise Blocked('재개 전 담당자 재배정 필요: ' + str(step.get('owner')))
    if invalidated:
        store.event(task['id'], 'workforce_steps_invalidated', {
            'steps': invalidated,
            'reason': '완료 단계의 산출물이 없거나 해시가 바뀌었습니다'})
    task['workforce']['attempts'] = workforce.get('attempts', 0) + 1
    task['workforce']['status'] = 'RUNNING'
    task['status'] = 'RUNNING'
    task['next_action'] = '중단된 단계부터 조직 업무를 재개합니다.'
    store.save(task)
    topic = workforce.get('topic') or task.get('original_goal', '')
    recover_runs(store)
    lease = _claim_run(store, task['id'], note='resume:' + kind)
    store.event(task['id'], 'workforce_lease_acquired', {
        'task': task['id'], 'owner': lease['owner'], 'fence': lease['fence'],
        'lease_seconds': LEASE_SECONDS, 'heartbeat_seconds': _HEARTBEAT_SECONDS,
        'recovered_from': lease['recovered_from'], 'mode': 'resume'})
    keeper = _LeaseKeeper(store, lease)
    keeper.__enter__()
    try:
        if kind == 'collaboration':
            blog_step = _step(task, 'blog')
            blog_meta = task.get('blog') or {}
            if (blog_step and blog_step.get('status') == 'COMPLETED' and _valid_step(root, blog_step)
                    and blog_meta.get('artifact') and blog_meta.get('draft')):
                dossier = _archived(root, blog_meta.get('dossier_archive'),
                                    project_id=task['id'], task_id=task['id'])
                if dossier is None:
                    raise Blocked('블로그 자료집 보관본이 없어 유튜브 단계부터 재개할 수 없습니다')
                _activity(store, task['id'], workforce.get('assignment') or [], 'running',
                          '검증된 블로그 산출물을 재사용하고 유튜브 단계부터 재개합니다.')
                sources = [{k: row[k] for k in
                            ('title', 'url', 'snippet', 'content', 'published_at')
                            if k in row} for row in dossier['sources'][:5]]
                youtube = _youtube(store, task, topic, root, sources, progress, dossier=dossier)
                _save_step(store, task, 'youtube', 'COMPLETED', youtube['video']['path'],
                           artifacts=_file_hashes(root, [
                               youtube['video']['path'], youtube['video']['subtitles']['path'],
                               youtube['thumbnail']['path'], youtube['package']['json_path']]))
                task['youtube'] = {**(task.get('youtube') or {}),
                                   'topic': topic, 'video': youtube['video']['path'],
                                   'script': youtube['script']['id'],
                                   'review': youtube['qa_review']['id'],
                                   'handoff': (task.get('youtube') or {}).get('handoff'),
                                   'status': youtube['status']}
                task['result_files'] = {**(task.get('result_files') or {}),
                                        youtube['video']['path']: youtube['video']['sha256'],
                                        youtube['package']['json_path']: youtube['package']['json_sha256']}
                task['workforce']['status'] = 'COMPLETED'
                task['status'] = 'REVIEW_REQUIRED'
                task['result_hash'] = digest(task['result_files'])
                task['next_action'] = ('블로그 단계는 검증된 산출물을 재사용하고, '
                                       '유튜브 단계부터 재개해 완료했습니다.\n'
                                       f"영상: {youtube['video']['path']}\n"
                                       '실제 게시·업로드는 사람 승인 전까지 하지 않습니다.')
                store.save(task)
                _activity(store, task['id'], workforce.get('assignment') or [], 'completed',
                          '중단점 재개: 유튜브 단계 완료')
                return task
        elif kind == 'blog':
            dossier = _blog_dossier(store, task, root)
            if dossier is not None:
                _activity(store, task['id'], workforce.get('assignment') or [], 'running',
                          '검증된 조사 자료집을 재사용해 원고 단계부터 재개합니다.')
                result = _blog(store, task, topic, root, progress, dossier=dossier)
                _save_step(store, task, 'research', 'COMPLETED', '기존 자료집 재사용',
                           artifacts=_file_hashes(root, [
                               (result.get('dossier_archive') or {}).get('path')]))
                _save_step(store, task, 'write', 'COMPLETED', '로컬 LLM 원고 작성',
                           artifacts=_file_hashes(root, [result['artifact']['path']]))
                _save_step(store, task, 'qa', 'COMPLETED',
                           f"T4 검수 ID {result['qa_review']['id']}",
                           artifacts=_file_hashes(root, [result['artifact']['path']]))
                _save_step(store, task, 'draft', 'COMPLETED',
                           result['publish_draft']['json_path'],
                           artifacts=_file_hashes(root, [result['publish_draft']['json_path'],
                                                         result['publish_draft']['preview_path']]))
                task['workforce']['status'] = 'COMPLETED'
                task['status'] = 'REVIEW_REQUIRED'
                task['result_hash'] = digest(task['result_files'])
                store.save(task)
                _activity(store, task['id'], workforce.get('assignment') or [], 'completed',
                          '중단점 재개: 원고·검수·초안 완료')
                return task
        elif kind == 'youtube':
            dossier = _archived(root, (task.get('youtube') or {}).get('dossier_archive'),
                                project_id=task['id'], task_id=task['id'])
            if dossier is not None:
                _activity(store, task['id'], workforce.get('assignment') or [], 'running',
                          '검증된 조사 자료집을 재사용해 대본 단계부터 재개합니다.')
                youtube = _youtube(store, task, topic, root, None, progress, dossier=dossier)
                for step_id, detail in (('script', youtube['script']['title']),
                                        ('narration', '음성 재사용'),
                                        ('video', youtube['video']['path']),
                                        ('qa', youtube['qa_review']['id'])):
                    _save_step(store, task, step_id, 'COMPLETED', detail)
                task['workforce']['status'] = 'COMPLETED'
                task['status'] = 'REVIEW_REQUIRED'
                task['result_hash'] = digest(task['result_files'])
                store.save(task)
                _activity(store, task['id'], workforce.get('assignment') or [], 'completed',
                          '중단점 재개: 유튜브 단계 완료')
                return task
    except Blocked as exc:
        task = store.task(task['id'])
        task['workforce']['status'] = 'FAILED'
        task['status'] = 'BLOCKED'
        task['next_action'] = '재개 중단: ' + str(exc)[:1000]
        store.save(task)
        _activity(store, task['id'], workforce.get('assignment') or [], 'failed', str(exc))
        return task
    finally:
        keeper.__exit__()
        try:
            current = store.task(task['id'])
            _release_run(store, task['id'], 'COMPLETED' if current.get('status') in
                         ('REVIEW_REQUIRED', 'COMPLETED') else 'FAILED', lease=lease)
        except Blocked as exc:
            store.event(task['id'], 'workforce_release_rejected', {
                'owner': lease['owner'], 'fence': lease['fence'],
                'reason': str(exc)[:300]})
    outcome = run(coordinator, task['original_goal'], progress, ident=task['id'])
    return outcome.get('task') or task
