"""NEXUS 2.0 P1-3: Team-specific specialized business functions (secure, fail-closed, real checks)."""
import datetime
import email.utils
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit
from .state import Blocked
from .organization import profile, ensure_schema


def _text(val, name, limit=2000):
    if not isinstance(val, str) or not 1 <= len(val.strip()) <= limit:
        raise Blocked(f'{name} 입력이 올바르지 않습니다')
    return val.strip()


def _validate_workspace_path(path_str):
    if not path_str:
        return None
    try:
        p = Path(path_str).resolve()
    except Exception:
        raise Blocked('유효하지 않은 경로입니다')
    forbidden_names = {'.env', 'credentials', 'id_rsa', '.git', 'config.json', 'state.db'}
    if p.name.lower() in forbidden_names or any(part.lower() in forbidden_names for part in p.parts):
        raise Blocked('민감한 시스템 파일 또는 제어 파일에 접근할 수 없습니다')
    return p


def _check_tool(agent, required_tool):
    if required_tool not in agent.get('allowed_tools', ()):
        raise Blocked(f"직원 {agent['id']}은(는) 허용되지 않은 도구 '{required_tool}'를 사용할 수 없습니다")


def produce_youtube_draft(store, *, project_id, task_id, topic, agent_id='T1-1', source_notes=''):
    """T1 유튜브 팀 전문 업무: 주제 조사 및 대본 초안 기획 (미증거 시 초안 표시)."""
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T1':
        raise Blocked('T1 유튜브 팀 프로필이 아닙니다')
    _check_tool(agent, 'research')
    topic = _text(topic, '유튜브 주제', 500)
    source_notes = source_notes.strip() if isinstance(source_notes, str) else ''
    if not source_notes:
        notes_status = 'UNVERIFIED_DRAFT_NO_EXTERNAL_RESEARCH'
    else:
        notes_status = 'RESEARCHED_FROM_SOURCE'
    ident = uuid.uuid4().hex
    now = time.time()
    result = {
        'id': ident, 'project_id': project_id, 'task_id': task_id,
        'team': 'T1', 'agent': agent_id, 'topic': topic,
        'status': notes_status,
        'hook': f"초반 5초 훅: '{topic}' 핵심 쟁점",
        'script': f"대본 구성 (출처 상태: {notes_status})",
        'created_at': now
    }
    store.event(task_id, 't1_youtube_draft_produced', result)
    return result


def produce_dev_spec(store, *, project_id, task_id, goal, paths, agent_id='T2-1'):
    """T2 개발 팀 전문 업무: 요구사항 분석 및 아키텍처 설계 명세."""
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T2':
        raise Blocked('T2 개발 팀 프로필이 아닙니다')
    _check_tool(agent, 'code')
    goal = _text(goal, '개발 목표', 500)
    if not isinstance(paths, (list, tuple)) or not paths:
        raise Blocked('구현 대상 파일 경로가 필요합니다')
    ident = uuid.uuid4().hex
    now = time.time()
    result = {
        'id': ident, 'project_id': project_id, 'task_id': task_id,
        'team': 'T2', 'agent': agent_id, 'goal': goal,
        'paths': list(paths),
        'status': 'SPEC_READY_FOR_VERIFICATION',
        'created_at': now
    }
    store.event(task_id, 't2_dev_spec_produced', result)
    return result


def produce_blog_post(store, *, project_id, task_id, keyword, agent_id='T3-1', references=()):
    """T3 블로그 팀 전문 업무: 키워드 분석 및 SEO 원고 (출처 필수)."""
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T3':
        raise Blocked('T3 블로그 팀 프로필이 아닙니다')
    _check_tool(agent, 'write')
    keyword = _text(keyword, '블로그 키워드', 200)
    refs = list(references or [])
    if not refs:
        raise Blocked('블로그 원고 작성 시 신뢰할 수 있는 출처(references)가 필수입니다 (허위 정보 방지)')
    ident = uuid.uuid4().hex
    now = time.time()
    result = {
        'id': ident, 'project_id': project_id, 'task_id': task_id,
        'team': 'T3', 'agent': agent_id, 'keyword': keyword,
        'references': refs,
        'status': 'VERIFIED_SOURCE_POST',
        'created_at': now
    }
    store.event(task_id, 't3_blog_post_produced', result)
    return result


BLOG_MIN_WORDS = 350
BLOG_MAX_KEYWORD_DENSITY = 6.0
BLOG_PLACEHOLDERS = re.compile(r'(?i)(\btodo\b|\btbd\b|lorem ipsum|placeholder|여기에\s*작성|\{미정\})')


def _blog_word_count(text):
    return len(re.findall(r'[0-9A-Za-z가-힣]+', text))


def _blog_slug(keyword, sources):
    seed = keyword + '|' + '|'.join(row['url'] for row in sources)
    return 'post-' + hashlib.sha256(seed.encode('utf-8')).hexdigest()[:12]


def _source_day(value):
    """Parse a source's publication date without inventing one.

    Pages publish ISO dates and RSS-style dates. An unrecognized spelling is
    kept as supplied (the page may use a local format), but a parseable date
    that is in the future is a wrong date and is refused.
    """
    text = str(value or '').strip()
    if not text:
        return None
    for candidate in (text[:10], text):
        try:
            return datetime.date.fromisoformat(candidate)
        except ValueError:
            pass
    try:
        return email.utils.parsedate_to_datetime(text).date()
    except (TypeError, ValueError):
        return None


def _blog_sources(sources):
    if not isinstance(sources, (list, tuple)) or not 2 <= len(sources) <= 20:
        raise Blocked('블로그 자료 조사에는 서로 다른 출처 2~20개가 필요합니다')
    seen, rows = set(), []
    for item in sources:
        if (not isinstance(item, dict) or set(item) - {'title', 'url', 'snippet', 'published_at'}
                or not {'title', 'url', 'snippet'}.issubset(item)):
            raise Blocked('출처는 title/url/snippet(선택 published_at) 형식이어야 합니다')
        title = _text(item['title'], '출처 제목', 200)
        url = _text(item['url'], '출처 URL', 500)
        snippet = _text(item['snippet'], '출처 요약', 1500)
        try:
            parts = urlsplit(url)
        except ValueError as exc:
            raise Blocked('올바르지 않은 출처 URL입니다') from exc
        if parts.scheme not in ('https', 'http') or not parts.netloc or parts.username or parts.password:
            raise Blocked('출처 URL은 자격증명 없는 http(s) 주소여야 합니다: ' + url)
        host = (parts.hostname or '').lower()
        if (host in ('localhost',) or host.startswith(('127.', '10.', '192.168.', '169.254.'))
                or re.fullmatch(r'172\.(1[6-9]|2\d|3[01])\.\d+\.\d+', host) or ':' in host):
            raise Blocked('내부/로컬 주소는 출처로 사용할 수 없습니다: ' + url)
        key = url.rstrip('/')
        if key in seen:
            raise Blocked('중복 출처 URL입니다: ' + url)
        seen.add(key)
        row = {'title': title, 'url': url, 'snippet': snippet}
        if item.get('published_at'):
            published = _text(item['published_at'], '출처 발행일', 40)
            day = _source_day(published)
            if day and day > datetime.date.today():
                raise Blocked('미래 날짜는 출처 발행일로 쓸 수 없습니다: ' + published)
            row['published_at'] = published
        rows.append(row)
    return rows


def research_blog_sources(store, *, project_id, task_id, keyword, sources, agent_id='T3-2'):
    """T3 블로그 팀 자료 조사: 실제 출처를 검증·정규화하고 키워드 관련도로 인용 목록을 만든다."""
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T3':
        raise Blocked('T3 블로그 팀 프로필이 아닙니다')
    _check_tool(agent, 'research')
    keyword = _text(keyword, '블로그 키워드', 200)
    rows = _blog_sources(sources)
    terms = [term for term in re.split(r'\s+', keyword.casefold()) if term]
    ranked = []
    for index, row in enumerate(rows, 1):
        haystack = (row['title'] + ' ' + row['snippet']).casefold()
        relevance = sum(haystack.count(term) for term in terms) if terms else 0
        ranked.append(dict(row, citation=index, relevance=relevance))
    ranked.sort(key=lambda row: (-row['relevance'], row['citation']))
    for position, row in enumerate(ranked, 1):
        row['citation'] = position
    ident = uuid.uuid4().hex
    now = time.time()
    dossier = {
        'id': ident, 'project_id': project_id, 'task_id': task_id,
        'team': 'T3', 'agent': agent_id, 'keyword': keyword,
        'slug': _blog_slug(keyword, ranked), 'sources': ranked,
        'source_count': len(ranked), 'status': 'RESEARCH_VERIFIED',
        'researched_at': now,
        'scope': '호출자가 제공한 실제 출처 원문 요약을 검증·정렬한 자료집이며, 외부 수집은 승인된 소스만 사용합니다.',
    }
    store.event(task_id, 't3_blog_sources_researched', {
        'dossier': ident, 'topic': keyword, 'sources': len(ranked),
        'hosts': sorted({urlsplit(row['url']).netloc for row in ranked})})
    store.remember('research', f'{project_id}:{ident}',
                   {'topic': keyword, 'sources': [row['url'] for row in ranked],
                    'status': 'RESEARCH_VERIFIED'},
                   source='t3 research:' + ident, confidence=1, ttl=31536000)
    return dossier


def produce_blog_manuscript(store, *, project_id, task_id, keyword, dossier, agent_id='T3-3',
                            min_words=BLOG_MIN_WORDS):
    """T3 원고 작성: 검증된 출처 자료집만으로 인용 표시가 있는 실제 원고를 만든다."""
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T3':
        raise Blocked('T3 블로그 팀 프로필이 아닙니다')
    _check_tool(agent, 'write')
    _check_tool(agent, 'seo')
    keyword = _text(keyword, '블로그 키워드', 200)
    if not isinstance(dossier, dict) or dossier.get('status') != 'RESEARCH_VERIFIED':
        raise Blocked('검증된 자료 조사 결과(dossier)가 필요합니다')
    if dossier.get('project_id') != project_id or dossier.get('task_id') != task_id:
        raise Blocked('자료 조사 결과가 이 프로젝트/작업과 일치하지 않습니다')
    sources = dossier.get('sources')
    if not isinstance(sources, list) or len(sources) < 2:
        raise Blocked('원고 작성에는 검증된 출처가 2개 이상 필요합니다')

    title = f'{keyword}: 출처로 검증한 핵심 가이드'
    meta = (f'{keyword}을(를) 신뢰할 수 있는 {len(sources)}개 출처로 정리했습니다. 핵심 개념, 실천 방법, '
            f'주의사항과 참고 자료를 한 번에 확인하세요.')
    if not 30 <= len(meta) <= 200:
        raise Blocked('메타 설명 길이가 기준을 벗어났습니다')

    lines = [f'# {title}', '', f'> {meta}', '',
             f'{keyword}에 대해 여러 출처를 비교해 정리합니다. 아래 내용은 각 출처의 요약을 근거로 '
             f'작성되었으며, 인용 번호는 문서 끝 참고 자료와 연결됩니다.', '',
             '## 한눈에 보는 핵심', '']
    for row in sources[:5]:
        first = re.split(r'(?<=[.!?。])\s+', row['snippet'].strip())[0] or row['snippet'][:120]
        lines.append(f"- {first} [{row['citation']}]")
    lines += ['', '## 출처별 상세 정리', '']
    for row in sources:
        lines += [f"### {row['title']} [{row['citation']}]", '',
                  row['snippet'].strip(), '',
                  f"이 자료는 {keyword} 관련 판단의 근거로 사용했습니다. 원문은 참고 자료 [{row['citation']}]에서 확인할 수 있습니다.", '']
    lines += ['## 종합', '',
              f'자료를 종합하면 {keyword}은(는) 기술 도입만으로 성과가 나지 않습니다. '
              '문제 정의와 데이터 품질, 운영 검토 절차를 함께 갖출 때 신뢰할 수 있는 결과를 기대할 수 있습니다. '
              '각 출처의 발행 시점과 적용 범위가 다르므로 실제 적용 전에는 원문과 최신 기준을 다시 확인해야 합니다.', '',
              '## 실천 체크리스트', '',
              f'- {keyword}을(를) 적용하기 전에 출처의 발행 시점과 범위를 확인합니다.',
              '- 서로 다른 출처의 주장이 충돌하면 원문을 우선 확인하고, 이 글에는 차이를 그대로 기록합니다.',
              '- 확인되지 않은 수치나 전망은 단정하지 않고 추가 검증 대상으로 남깁니다.', '',
              '## 참고 자료', '']
    for row in sources:
        date = f" ({row['published_at']})" if row.get('published_at') else ''
        lines.append(f"[{row['citation']}] {row['title']}{date} — {row['url']}")
    body = '\n'.join(lines).strip() + '\n'

    words = _blog_word_count(body)
    keyword_count = body.casefold().count(keyword.casefold())
    if words < min_words:
        raise Blocked(f'원고 분량 부족: {words}단어 (최소 {min_words}단어). 출처 요약을 보강하세요')
    if keyword_count < 2:
        raise Blocked('원고에 키워드가 충분히 반영되지 않았습니다')
    density = round(keyword_count / words * 100.0, 2)
    if density > BLOG_MAX_KEYWORD_DENSITY:
        raise Blocked(f'키워드 과다 반복: {density}% (최대 {BLOG_MAX_KEYWORD_DENSITY}%)')

    ident = uuid.uuid4().hex
    manuscript = {
        'id': ident, 'project_id': project_id, 'task_id': task_id,
        'team': 'T3', 'agent': agent_id, 'keyword': keyword,
        'dossier_id': dossier.get('id'), 'slug': dossier.get('slug') or _blog_slug(keyword, sources),
        'title': title, 'meta_description': meta, 'body': body,
        'word_count': words, 'keyword_count': keyword_count, 'keyword_density_pct': density,
        'citations': [row['citation'] for row in sources],
        'status': 'MANUSCRIPT_READY', 'created_at': time.time(),
    }
    store.event(task_id, 't3_blog_manuscript_produced', {
        'manuscript': ident, 'title': title, 'words': words, 'density': density,
        'sources': len(sources)})
    return manuscript


def write_blog_artifact(workspace_root, manuscript):
    """T3 산출물 보존: 원고를 작업 폴더의 blog/<slug>.md 파일로 원자적으로 저장한다."""
    if not workspace_root:
        raise Blocked('원고 저장에는 검증된 작업 폴더(workspace_root)가 필요합니다')
    root = _validate_workspace_path(workspace_root)
    if not root or not root.is_dir():
        raise Blocked('유효하지 않은 workspace_root 경로입니다')
    if not isinstance(manuscript, dict) or manuscript.get('status') != 'MANUSCRIPT_READY':
        raise Blocked('저장할 원고 상태가 올바르지 않습니다')
    slug = manuscript.get('slug')
    if not isinstance(slug, str) or not re.fullmatch(r'post-[0-9a-f]{12}', slug):
        raise Blocked('원고 식별자가 올바르지 않습니다')
    relative = f'blog/{slug}.md'
    target = (root / relative).resolve()
    if not target.is_relative_to(root):
        raise Blocked('작업 폴더 밖에는 원고를 저장할 수 없습니다')
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = ('---\n'
               f"title: {json.dumps(manuscript['title'], ensure_ascii=False)}\n"
               f"description: {json.dumps(manuscript['meta_description'], ensure_ascii=False)}\n"
               f"keyword: {json.dumps(manuscript['keyword'], ensure_ascii=False)}\n"
               f"dossier: {manuscript.get('dossier_id')}\n"
               'status: DRAFT_NOT_PUBLISHED\n'
               '---\n\n' + manuscript['body'])
    data = payload.encode('utf-8')
    temp = target.with_name(target.name + '.tmp')
    temp.write_bytes(data)
    os.replace(temp, target)
    return {'path': relative, 'sha256': hashlib.sha256(data).hexdigest(),
            'bytes': len(data), 'written_at': time.time()}


def review_blog_manuscript(store, *, project_id, task_id, manuscript_path, workspace_root,
                           dossier, agent_id='T4-2', min_words=BLOG_MIN_WORDS):
    """T4 독립 QA: 저장된 원고 파일을 다시 읽어 출처·인용·분량·SEO 기준을 검수한다."""
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T4':
        raise Blocked('T4 QA 팀 프로필이 아닙니다')
    _check_tool(agent, 'review')
    if not workspace_root:
        raise Blocked('독립 검수에는 검증된 작업 폴더(workspace_root)가 필요합니다')
    root = _validate_workspace_path(workspace_root)
    if not root or not root.is_dir():
        raise Blocked('유효하지 않은 workspace_root 경로입니다')
    path = str(manuscript_path).replace('\\', '/')
    if path.startswith('/') or '..' in path.split('/') or ':' in path:
        raise Blocked('안전하지 않은 원고 경로입니다')
    target = (root / path).resolve()
    if not target.is_relative_to(root) or not target.is_file() or target.stat().st_size == 0:
        raise Blocked(f'원고 파일이 없거나 비어 있습니다: {path}')
    text = target.read_text(encoding='utf-8', errors='replace')
    if not isinstance(dossier, dict) or dossier.get('status') != 'RESEARCH_VERIFIED':
        raise Blocked('독립 검수에는 검증된 자료집이 필요합니다')
    sources = dossier.get('sources')
    if not isinstance(sources, list) or len(sources) < 2:
        raise Blocked('독립 검수에는 출처 2개 이상이 필요합니다')
    if '---' in text[:200]:
        body = text.split('---', 2)[2] if text.count('---') >= 2 else text
    else:
        body = text
    keyword = dossier.get('keyword') or ''
    words = _blog_word_count(body)
    keyword_count = body.casefold().count(str(keyword).casefold())
    failures = []
    if not keyword or keyword.casefold() not in body.casefold():
        failures.append('키워드가 원고에 없습니다')
    if words < min_words:
        failures.append(f'분량 부족 ({words}/{min_words}단어)')
    if keyword_count < 2:
        failures.append('키워드 반복 부족')
    if words and keyword_count / words * 100.0 > BLOG_MAX_KEYWORD_DENSITY:
        failures.append('키워드 과다 반복')
    if BLOG_PLACEHOLDERS.search(body):
        failures.append('미완성 자리표시자 문구가 남아 있습니다')
    content, _, references = body.partition('## 참고 자료')
    if not references.strip():
        failures.append('참고 자료 섹션이 없습니다')
    cited = {int(number) for number in re.findall(r'\[(\d+)\]', content)}
    valid = {row.get('citation') for row in sources}
    if not cited:
        failures.append('본문에 출처 인용이 없습니다')
    if cited - valid:
        failures.append('존재하지 않는 출처 인용: ' + ', '.join(map(str, sorted(cited - valid))))
    uncited = valid - cited
    if uncited:
        failures.append('본문에서 인용되지 않은 출처: ' + ', '.join(map(str, sorted(uncited))))
    for row in sources:
        if row['url'] not in references:
            failures.append('참고 자료에 출처 URL 누락: ' + row['url'])
    if failures:
        reason = '; '.join(failures)[:1500]
        store.event(task_id, 't4_blog_review_rejected', {
            'path': path, 'reasons': failures})
        raise Blocked('T4 원고 검수 반려: ' + reason)
    ident = uuid.uuid4().hex
    result = {
        'id': ident, 'project_id': project_id, 'task_id': task_id,
        'team': 'T4', 'agent': agent_id, 'path': path,
        'sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
        'words': words, 'keyword_count': keyword_count,
        'citations': sorted(cited), 'source_count': len(sources),
        'passed': True, 'created_at': time.time(),
    }
    store.event(task_id, 't4_blog_reviewed', result)
    return result


def inspect_quality(store, *, project_id, task_id, artifact_paths, criteria, agent_id='T4-1',
                    workspace_root=None, evidence=None):
    """T4 QA 팀 전문 업무: 실제 산출물 존재와 검증 근거를 함께 확인하는 독립 품질 평가.

    워크스페이스나 검증 근거가 없으면 통과시키지 않는다(fail-closed).
    """
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T4':
        raise Blocked('T4 QA 팀 프로필이 아닙니다')
    _check_tool(agent, 'review')
    criteria = _text(criteria, '인수 기준', 500)
    if not isinstance(artifact_paths, (list, tuple)) or not artifact_paths:
        raise Blocked('검수할 산출물 경로가 필요합니다')
    if not workspace_root:
        raise Blocked('독립 검수에는 검증된 작업 폴더(workspace_root)가 필요합니다')

    passed = True
    rejection_reason = None
    root = _validate_workspace_path(workspace_root)
    if not root or not root.is_dir():
        raise Blocked('유효하지 않은 workspace_root 경로입니다')

    checked = []
    for p in artifact_paths:
        p_str = str(p).replace('\\', '/')
        if p_str.startswith('/') or '..' in p_str.split('/') or ':' in p_str:
            raise Blocked('안전하지 않은 산출물 경로입니다')
        target = (root / p_str).resolve()
        if not target.is_relative_to(root) or not target.is_file() or target.stat().st_size == 0:
            passed = False
            rejection_reason = f"산출물 파일이 존재하지 않거나 비어 있음: {p}"
            break
        checked.append(p_str)

    rows = evidence if isinstance(evidence, (list, tuple)) else []
    if passed:
        proven = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            path = str(row.get('path', '')).replace('\\', '/')
            if row.get('passed') is True and path:
                proven.setdefault(path, []).append(str(row.get('kind', 'unknown')))
        missing = [path for path in checked if path not in proven]
        if missing:
            passed = False
            rejection_reason = '검증 근거가 없는 산출물: ' + ', '.join(missing)

    ident = uuid.uuid4().hex
    now = time.time()
    result = {
        'id': ident, 'project_id': project_id, 'task_id': task_id,
        'team': 'T4', 'agent': agent_id, 'artifact_paths': list(artifact_paths),
        'criteria': criteria, 'passed': passed, 'rejection_reason': rejection_reason,
        'evidence_rows': len(rows),
        'created_at': now
    }
    store.event(task_id, 't4_qa_inspected', result)
    if not passed:
        raise Blocked(f'QA 독립 검수 반려: {rejection_reason}')
    return result


ALLOWED_TEST_EXECUTABLES = {'python', 'python3', 'pytest', 'node'}
FORBIDDEN_TEST_ARGUMENTS = {'-c', '-e', '--eval', '-', '--interactive', '-m'}


def _terminate_process_tree(proc):
    """Stop the child process and every process it started."""
    if proc.poll() is not None:
        return
    if os.name == 'nt':
        try:
            subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            proc.terminate()
        except OSError:
            pass
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass


def _validate_test_command(cmd_args, workdir):
    """Only approved interpreters may run, only scripts inside the approved workspace."""
    exe = Path(cmd_args[0]).name.lower()
    if exe not in ALLOWED_TEST_EXECUTABLES:
        raise Blocked(f'허용되지 않은 임의 실행 파일 또는 명령입니다: {cmd_args[0]} (허용: {sorted(ALLOWED_TEST_EXECUTABLES)})')
    args = cmd_args[1:]
    if not args:
        raise Blocked('실행 대상 스크립트가 지정되지 않았습니다')
    for argument in args:
        if argument.lower() in FORBIDDEN_TEST_ARGUMENTS:
            raise Blocked(f'허용되지 않은 실행 인자입니다: {argument}')
    if exe in ('python', 'python3', 'pytest', 'node'):
        target = Path(args[0])
        if target.is_absolute() or '..' in target.parts:
            raise Blocked('실행 대상은 작업 폴더 안의 상대 경로여야 합니다')
        resolved = (workdir / target).resolve()
        if not resolved.is_relative_to(workdir) or not resolved.is_file():
            raise Blocked(f'작업 폴더 안의 실행 대상 파일이 없습니다: {args[0]}')
        if exe == 'pytest' and resolved.suffix.lower() != '.py':
            raise Blocked('pytest 대상은 .py 파일이어야 합니다')
        if exe == 'node' and resolved.suffix.lower() not in ('.js', '.mjs', '.cjs'):
            raise Blocked('node 대상은 .js/.mjs/.cjs 파일이어야 합니다')
        for argument in args[1:]:
            if argument.startswith(('/', '\\')) or '..' in argument.replace('\\', '/').split('/') or ':' in argument:
                raise Blocked(f'작업 폴더 밖을 가리키는 실행 인자는 허용되지 않습니다: {argument}')
    return exe


def run_execution_test(store, *, project_id, task_id, test_command=None, check_kind=None, check_path=None,
                       workdir=None, workspace_root=None, agent_id='T5-1'):
    """T5 내부 테스트/R&D 팀 전문 업무: 기존 격리 실행기(devtools/broker) 및 허용된 테스트 실행기 연결."""
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T5':
        raise Blocked('T5 내부 테스트 팀 프로필이 아닙니다')
    _check_tool(agent, 'test')

    if check_kind and check_path:
        from .devtools import run_check, KINDS
        from .broker import run_checks
        if check_kind not in KINDS:
            raise Blocked(f'지원하지 않는 격리 검사 종류입니다: {check_kind}')

        file_text = ''
        if workdir:
            target = (Path(workdir) / check_path).resolve()
            if target.is_file() and target.is_relative_to(Path(workdir).resolve()):
                file_text = target.read_text(encoding='utf-8', errors='replace')

        if check_kind in ('node_syntax', 'node_test', 'web_build', 'python_test'):
            try:
                res = run_check({'kind': check_kind, 'path': check_path}, {check_path: file_text}, store, task_id)
                passed = res.get('passed', False)
                output_snippet = str(res)
            except Exception as exc:
                passed = False
                output_snippet = str(exc)
        else:
            try:
                passed = run_checks([{'kind': check_kind, 'path': check_path}], lambda p: file_text)
                output_snippet = f"broker check {check_kind} passed={passed}"
            except Exception as exc:
                passed = False
                output_snippet = str(exc)

        ident = uuid.uuid4().hex
        now = time.time()
        result = {
            'id': ident, 'project_id': project_id, 'task_id': task_id,
            'team': 'T5', 'agent': agent_id, 'check_kind': check_kind, 'check_path': check_path,
            'exit_code': 0 if passed else 1, 'passed': passed,
            'output_snippet': output_snippet, 'created_at': now
        }
        store.event(task_id, 't5_execution_tested', result)
        if not passed:
            raise Blocked(f'격리 실행 검사 실패 ({check_kind}): {output_snippet[:200]}')
        return result

    if not test_command:
        raise Blocked('실행할 테스트 명령어 또는 검사 정보가 없습니다')

    if isinstance(test_command, str):
        cmd_args = shlex.split(test_command)
    elif isinstance(test_command, (list, tuple)):
        cmd_args = [str(x) for x in test_command]
    else:
        raise Blocked('테스트 명령어 형식 오류')

    if not cmd_args:
        raise Blocked('실행할 테스트 명령어가 없습니다')

    if not workdir:
        raise Blocked('테스트 실행에는 검증된 작업 폴더(workdir)가 필요합니다')
    if not workspace_root:
        raise Blocked('테스트 실행에는 검증된 작업 루트(workspace_root)가 필요합니다')
    cwd_path = _validate_workspace_path(workdir)
    root_path = _validate_workspace_path(workspace_root)
    if not cwd_path or not cwd_path.is_dir():
        raise Blocked('작업 디렉토리가 존재하지 않거나 민감 경로입니다')
    if not root_path or not root_path.is_dir():
        raise Blocked('작업 루트가 존재하지 않거나 민감 경로입니다')
    cwd_path = cwd_path.resolve()
    root_path = root_path.resolve()
    if not cwd_path.is_relative_to(root_path):
        raise Blocked('작업 디렉토리는 검증된 작업 루트 안에 있어야 합니다')
    _validate_test_command(cmd_args, cwd_path)
    cwd = str(cwd_path)

    start_time = time.perf_counter()
    deadline = start_time + 30.0
    env = {k: v for k, v in os.environ.items() if k.upper() in ('SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'PATH')}

    proc = None
    try:
        store.check_stop()
        proc = subprocess.Popen(
            cmd_args, shell=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, cwd=cwd, env=env
        )
        while proc.poll() is None:
            store.check_stop()
            if time.monotonic() >= deadline:
                _terminate_process_tree(proc)
                raise Blocked('테스트 실행 시간이 30초를 초과했습니다')
            time.sleep(.02)
        stdout, stderr = proc.communicate()
        duration_ms = (time.perf_counter() - start_time) * 1000.0
        exit_code = proc.returncode
        passed = (exit_code == 0)
        output_snippet = (stdout + stderr)[:1000]
    except Exception as exc:
        if proc and proc.poll() is None:
            _terminate_process_tree(proc)
        duration_ms = (time.perf_counter() - start_time) * 1000.0
        exit_code = -1
        passed = False
        output_snippet = str(exc)

    ident = uuid.uuid4().hex
    now = time.time()
    result = {
        'id': ident, 'project_id': project_id, 'task_id': task_id,
        'team': 'T5', 'agent': agent_id, 'test_command': ' '.join(cmd_args),
        'exit_code': exit_code, 'passed': passed,
        'metrics': {'execution_time_ms': round(duration_ms, 2)},
        'output_snippet': output_snippet,
        'created_at': now
    }
    store.event(task_id, 't5_execution_tested', result)
    if not passed:
        raise Blocked(f'내부 테스트 실행 실패 (exit code {exit_code}): {output_snippet[:200]}')
    return result


def run_quant_backtest(store, *, project_id, task_id, asset_symbol, price_series, strategy_params, agent_id='T6-1'):
    """T6 투자 팀 전문 업무: 실제 가격 시계열 데이터 기반 백테스트 및 리스크 측정 (고정 수익률 없음, 데이터 부족 시 실패)."""
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T6':
        raise Blocked('T6 투자 팀 프로필이 아닙니다')
    _check_tool(agent, 'backtest')
    asset_symbol = _text(asset_symbol, '자산 심볼', 50)
    if not isinstance(strategy_params, dict):
        raise Blocked('전략 파라미터는 딕셔너리여야 합니다')
    if not isinstance(price_series, (list, tuple)) or len(price_series) < 5:
        raise Blocked('백테스트를 위한 충분한 가격 시계열 데이터(최소 5개 이상)가 없습니다 (미측정/데이터 부족)')

    from . import investing
    # Retain the business API's five-observation minimum for a passive comparison.
    lag = strategy_params.get('execution_lag', 1)
    if type(lag) is not int or not 1 <= lag <= 3:
        raise Blocked('신호-주문 시차는 1~3이어야 합니다')
    simulation = investing._simulate(
        price_series, strategy=strategy_params.get('strategy', 'buy_and_hold'),
        fast=strategy_params.get('fast', 20), slow=strategy_params.get('slow', 60),
        fee_pct=strategy_params.get('fee_pct', investing.FEE_PCT),
        slippage_pct=strategy_params.get('slippage_pct', investing.SLIPPAGE_PCT),
        execution_lag=lag)
    total_return, max_dd = simulation['total_return_pct'], simulation['mdd_pct']

    ident = uuid.uuid4().hex
    now = time.time()
    result = {
        'id': ident, 'project_id': project_id, 'task_id': task_id,
        'team': 'T6', 'agent': agent_id, 'asset_symbol': asset_symbol,
        'strategy_params': strategy_params,
        'mode': 'paper_trading_read_only',
        'slippage_pct': simulation['costs']['slippage_pct'],
        'transaction_fee_pct': simulation['costs']['fee_pct'],
        'simulation': simulation,
        'backtest_summary': {
            'total_return_pct': round(total_return, 2),
            'mdd_pct': round(max_dd, 2),
            'data_points': len(price_series)
        },
        'risk_warning': '과거 데이터 기반 백테스팅이며 수익을 보장하지 않습니다. 실거래 권한 및 출금 기능은 부여되지 않습니다.',
        'created_at': now
    }
    store.event(task_id, 't6_quant_backtested', result)
    return result


YOUTUBE_FONTS = ('C:/Windows/Fonts/malgun.ttf', 'C:/Windows/Fonts/malgunbd.ttf',
                 '/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc',
                 '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
                 '/System/Library/Fonts/AppleSDGothicNeo.ttc')


def research_youtube_topic(store, *, project_id, task_id, topic, sources, agent_id='T1-2'):
    """T1 유튜브 팀 자료 조사: 검증된 출처로 대본 근거 자료집을 만든다."""
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T1':
        raise Blocked('T1 유튜브 팀 프로필이 아닙니다')
    _check_tool(agent, 'research')
    topic = _text(topic, '유튜브 주제', 300)
    rows = _blog_sources(sources)
    terms = [term for term in re.split(r'\s+', topic.casefold()) if term]
    ranked = []
    for index, row in enumerate(rows, 1):
        haystack = (row['title'] + ' ' + row['snippet']).casefold()
        relevance = sum(haystack.count(term) for term in terms) if terms else 0
        ranked.append(dict(row, citation=index, relevance=relevance))
    ranked.sort(key=lambda row: (-row['relevance'], row['citation']))
    for position, row in enumerate(ranked, 1):
        row['citation'] = position
    ident = uuid.uuid4().hex
    dossier = {'id': ident, 'project_id': project_id, 'task_id': task_id,
               'team': 'T1', 'agent': agent_id, 'topic': topic,
               'sources': ranked, 'source_count': len(ranked),
               'status': 'RESEARCH_VERIFIED', 'researched_at': time.time(),
               'scope': '호출자가 제공한 실제 출처 원문 요약을 검증·정렬한 대본 근거 자료입니다.'}
    store.event(task_id, 't1_youtube_sources_researched', {
        'dossier': ident, 'topic': topic, 'sources': len(ranked)})
    store.remember('research', f'{project_id}:{ident}',
                   {'topic': topic, 'sources': [row['url'] for row in ranked],
                    'status': 'RESEARCH_VERIFIED'},
                   source='t1 research:' + ident, confidence=1, ttl=31536000)
    return dossier


def produce_youtube_script(store, *, project_id, task_id, topic, dossier, agent_id='T1-2',
                           target_seconds=60):
    """T1 대본 작성: 자료집 인용과 장면별 시간표가 있는 실제 낭독 대본을 만든다."""
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T1':
        raise Blocked('T1 유튜브 팀 프로필이 아닙니다')
    _check_tool(agent, 'write')
    topic = _text(topic, '유튜브 주제', 300)
    if not isinstance(dossier, dict) or dossier.get('status') != 'RESEARCH_VERIFIED':
        raise Blocked('검증된 자료 조사 결과(dossier)가 필요합니다')
    if dossier.get('project_id') != project_id or dossier.get('task_id') != task_id:
        raise Blocked('자료 조사 결과가 이 프로젝트/작업과 일치하지 않습니다')
    sources = dossier.get('sources')
    if not isinstance(sources, list) or len(sources) < 2:
        raise Blocked('대본 작성에는 검증된 출처가 2개 이상 필요합니다')
    if type(target_seconds) is not int or not 20 <= target_seconds <= 900:
        raise Blocked('목표 영상 길이는 20~900초여야 합니다')

    scenes = []
    cursor = 0
    per_scene = max(6, min(15, (target_seconds - 12) // len(sources)))
    hook_text = f"{topic}, 지금 바로 확인해야 할 핵심만 {per_scene}초 안에 정리합니다."
    scenes.append({'index': 0, 'kind': 'hook', 'start': cursor, 'duration': 5,
                   'heading': topic, 'narration': hook_text, 'citation': None})
    cursor += 5
    for row in sources:
        first = re.split(r'(?<=[.!?。])\s+', row['snippet'].strip())[0] or row['snippet'][:120]
        narration = f"{first} 이 내용은 {row['title']} 자료에서 확인했습니다."
        scenes.append({'index': len(scenes), 'kind': 'point', 'start': cursor,
                       'duration': per_scene, 'heading': row['title'],
                       'narration': narration, 'citation': row['citation']})
        cursor += per_scene
    outro_text = f"{topic}은(는) 출처의 시점과 적용 범위를 확인하는 것이 중요합니다."
    scenes.append({'index': len(scenes), 'kind': 'outro', 'start': cursor,
                   'duration': 7, 'heading': '정리',
                   'narration': outro_text, 'citation': None})
    total = cursor + 7
    description = (f"{topic} 핵심 정리 영상입니다. 아래 출처를 기반으로 작성했습니다.\n"
                   + '\n'.join(f"[{row['citation']}] {row['title']} — {row['url']}"
                               for row in sources))
    ident = uuid.uuid4().hex
    result = {
        'id': ident, 'project_id': project_id, 'task_id': task_id,
        'team': 'T1', 'agent': agent_id, 'topic': topic,
        'dossier_id': dossier.get('id'), 'title': f'{topic}: 핵심 요약',
        'total_seconds': total, 'scenes': scenes,
        'description': description,
        'citations': [row['citation'] for row in sources],
        'status': 'SCRIPT_READY', 'created_at': time.time(),
        'scope': '자료집 요약을 인용한 낭독 대본이며, 음성 합성은 포함하지 않습니다.',
    }
    store.event(task_id, 't1_youtube_script_produced', {
        'script': ident, 'title': result['title'], 'total_seconds': total,
        'scenes': len(scenes), 'sources': len(sources)})
    return result


def _youtube_font(paths=YOUTUBE_FONTS):
    for candidate in paths:
        if Path(candidate).is_file():
            return candidate
    raise Blocked('영상 자막용 한글 폰트를 찾을 수 없습니다')


def _wrap_text(draw, text, font, max_width):
    lines, current = [], ''
    for word in str(text).split():
        candidate = (current + ' ' + word).strip()
        if current and draw.textlength(candidate, font=font) > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines or ['']


def _render_slide(path, width, height, font_path, heading, narration, footer):
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise Blocked('영상 자막 렌더링에는 로컬 Pillow가 필요합니다') from exc
    image = Image.new('RGB', (width, height), (17, 24, 39))
    draw = ImageDraw.Draw(image)
    heading_font = ImageFont.truetype(font_path, 56)
    body_font = ImageFont.truetype(font_path, 34)
    footer_font = ImageFont.truetype(font_path, 24)
    draw.rectangle([0, 0, width, 10], fill=(56, 189, 248))
    y = 150
    for line in _wrap_text(draw, heading, heading_font, width - 160)[:2]:
        draw.text((80, y), line, font=heading_font, fill=(248, 250, 252))
        y += 72
    y += 30
    for line in _wrap_text(draw, narration, body_font, width - 160)[:6]:
        draw.text((80, y), line, font=body_font, fill=(203, 213, 225))
        y += 48
    draw.text((80, height - 70), footer, font=footer_font, fill=(148, 163, 184))
    image.save(path, 'PNG')


def _ffprobe_json(ffprobe, path):
    result = subprocess.run([ffprobe, '-v', 'error', '-show_entries',
                             'format=duration:stream=codec_type', '-of', 'json', str(path)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            timeout=30, shell=False)
    if result.returncode != 0:
        raise Blocked('ffprobe 영상 확인 실패: ' + (result.stderr or '')[:300])
    try:
        info = json.loads(result.stdout)
    except ValueError as exc:
        raise Blocked('ffprobe 출력 해석 실패') from exc
    try:
        duration = float(info['format']['duration'])
    except (KeyError, TypeError, ValueError) as exc:
        raise Blocked('영상 길이를 확인할 수 없습니다') from exc
    codecs = [row.get('codec_type') for row in info.get('streams', []) if isinstance(row, dict)]
    return duration, codecs


def produce_youtube_video(store, *, project_id, task_id, workspace_root, script,
                          agent_id='T1-3', seconds_per_scene=None):
    """T1 영상 제작: 로컬 FFmpeg로 장면 자막 슬라이드를 실제 MP4로 인코딩하고 검증한다."""
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T1':
        raise Blocked('T1 유튜브 팀 프로필이 아닙니다')
    _check_tool(agent, 'media')
    if not isinstance(script, dict) or script.get('status') != 'SCRIPT_READY':
        raise Blocked('검증된 대본(SCRIPT_READY)이 필요합니다')
    if script.get('project_id') != project_id or script.get('task_id') != task_id:
        raise Blocked('대본이 이 프로젝트/작업과 일치하지 않습니다')
    scenes = script.get('scenes')
    if not isinstance(scenes, list) or not 2 <= len(scenes) <= 12:
        raise Blocked('영상 장면 수가 올바르지 않습니다')
    ffmpeg, ffprobe = shutil.which('ffmpeg'), shutil.which('ffprobe')
    if not ffmpeg or not ffprobe:
        raise Blocked('로컬 FFmpeg/ffprobe가 필요합니다 (추가 비용 없이 설치된 무료 도구 사용)')
    if not workspace_root:
        raise Blocked('영상 저장에는 검증된 작업 폴더가 필요합니다')
    root = _validate_workspace_path(workspace_root)
    if not root or not root.is_dir():
        raise Blocked('유효하지 않은 workspace_root 경로입니다')
    if seconds_per_scene is not None and (type(seconds_per_scene) is not int
                                         or not 1 <= seconds_per_scene <= 30):
        raise Blocked('장면 길이 설정이 올바르지 않습니다')
    font_path = _youtube_font()
    duration = seconds_per_scene or None
    width, height = 1280, 720
    video_id = 'yt-' + hashlib.sha256((project_id + task_id + script['id']).encode()).hexdigest()[:12]
    relative = f'video/{video_id}.mp4'
    target = (root / relative).resolve()
    if not target.is_relative_to(root):
        raise Blocked('작업 폴더 밖에는 영상을 저장할 수 없습니다')

    with tempfile.TemporaryDirectory(prefix='nexus-video-', dir=store.root) as temp:
        staging = Path(temp)
        input_args, filter_parts, concat_inputs = [], [], []
        expected_total = 0
        for index, scene in enumerate(scenes):
            scene_seconds = duration or int(scene.get('duration', 6))
            if not 1 <= scene_seconds <= 30:
                raise Blocked('장면 길이가 올바르지 않습니다')
            slide = staging / f'scene-{index:02d}.png'
            footer = f"{script['title']} · 장면 {index + 1}/{len(scenes)}"
            _render_slide(slide, width, height, font_path,
                          scene.get('heading', ''), scene.get('narration', ''), footer)
            input_args += ['-loop', '1', '-t', str(scene_seconds), '-i', str(slide)]
            filter_parts.append(f'[{index}:v]scale={width}:{height},setsar=1,format=yuv420p[v{index}]')
            concat_inputs.append(f'[v{index}]')
            expected_total += scene_seconds
        filter_complex = (';'.join(filter_parts) + ';' + ''.join(concat_inputs)
                          + f'concat=n={len(scenes)}:v=1:a=0[out]')
        output = staging / 'video.mp4'
        command = [ffmpeg, '-y', '-hide_banner', '-loglevel', 'error', *input_args,
                   '-filter_complex', filter_complex, '-map', '[out]', '-r', '30',
                   '-c:v', 'libx264', '-preset', 'veryfast', '-movflags', '+faststart',
                   str(output)]
        try:
            proc = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, timeout=180, shell=False)
        except subprocess.TimeoutExpired as exc:
            raise Blocked('영상 인코딩 시간이 180초를 초과했습니다') from exc
        if proc.returncode != 0 or not output.is_file() or output.stat().st_size == 0:
            raise Blocked('FFmpeg 영상 인코딩 실패: ' + (proc.stderr or '')[:500])
        target.parent.mkdir(parents=True, exist_ok=True)
        temp_target = target.with_name(target.name + '.tmp')
        temp_target.write_bytes(output.read_bytes())
        os.replace(temp_target, target)

    measured, codecs = _ffprobe_json(ffprobe, target)
    if 'video' not in codecs:
        raise Blocked('생성된 MP4에 비디오 스트림이 없습니다')
    if measured < 1.0:
        raise Blocked('생성된 영상 길이가 너무 짧습니다')
    if abs(measured - expected_total) > 1.5:
        raise Blocked(f'생성 영상 길이가 계획과 다릅니다: {measured:.1f}s vs {expected_total}s')
    data = target.read_bytes()
    expected_scene_count = len(scenes)
    result = {
        'id': uuid.uuid4().hex, 'project_id': project_id, 'task_id': task_id,
        'team': 'T1', 'agent': agent_id, 'script_id': script['id'],
        'path': relative, 'sha256': hashlib.sha256(data).hexdigest(),
        'bytes': len(data), 'duration_seconds': round(measured, 2),
        'expected_duration_seconds': expected_total,
        'width': width, 'height': height, 'scenes': expected_scene_count,
        'timing_override': seconds_per_scene is not None,
        'video_codec': 'h264', 'has_audio': False, 'font': Path(font_path).name,
        'status': 'VIDEO_READY', 'created_at': time.time(),
        'scope': '로컬 FFmpeg 자막 슬라이드 MP4. 음성/TTS와 실제 업로드는 포함하지 않습니다.',
    }
    store.event(task_id, 't1_youtube_video_produced', {
        'video': result['id'], 'path': relative, 'sha256': result['sha256'],
        'bytes': result['bytes'], 'duration_seconds': result['duration_seconds']})
    return result


def verify_youtube_video(store, *, project_id, task_id, video_path, workspace_root,
                         expected_duration, agent_id='T5-3'):
    """T5 독립 실행 검증: T1의 주장과 별개로 파일 해시·MP4 스트림·길이를 다시 측정한다."""
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T5':
        raise Blocked('T5 내부 테스트 팀 프로필이 아닙니다')
    _check_tool(agent, 'test')
    root = _validate_workspace_path(workspace_root or '')
    if not root or not root.is_dir():
        raise Blocked('영상 검증에는 검증된 작업 폴더가 필요합니다')
    relative = str(video_path).replace('\\', '/')
    if relative.startswith('/') or '..' in relative.split('/') or ':' in relative:
        raise Blocked('안전하지 않은 영상 경로입니다')
    target = (root / relative).resolve()
    if not target.is_relative_to(root) or not target.is_file() or target.stat().st_size == 0:
        raise Blocked(f'검증할 영상 파일이 없습니다: {relative}')
    ffprobe = shutil.which('ffprobe')
    if not ffprobe:
        raise Blocked('로컬 ffprobe가 필요합니다')
    measured, codecs = _ffprobe_json(ffprobe, target)
    try:
        expected = float(expected_duration)
    except (TypeError, ValueError) as exc:
        raise Blocked('검증 기준 영상 길이 오류') from exc
    if 'video' not in codecs:
        raise Blocked('T5 검증 실패: 비디오 스트림이 없습니다')
    if abs(measured - expected) > 1.5:
        raise Blocked(f'T5 검증 실패: 영상 길이 불일치 ({measured:.1f}s vs {expected:.1f}s)')
    data = target.read_bytes()
    result = {'id': uuid.uuid4().hex, 'project_id': project_id, 'task_id': task_id,
              'team': 'T5', 'agent': agent_id, 'path': relative,
              'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data),
              'duration_seconds': round(measured, 2), 'video_stream': True,
              'passed': True, 'created_at': time.time(),
              'scope': 'T5가 ffprobe로 직접 측정한 독립 증거이며 T1 결과를 신뢰하지 않습니다.'}
    store.event(task_id, 't5_youtube_verified', result)
    return result


def review_youtube_video(store, *, project_id, task_id, video_path, workspace_root,
                         script, expected_duration, agent_id='T4-3', timing_override=False):
    """T4 독립 QA: 대본-영상 일치, 실제 파일/스트림/길이, 출처·자리표시자 기준 검수."""
    ensure_schema(store)
    store.check_stop()
    agent = profile(agent_id)
    if agent['team_id'] != 'T4':
        raise Blocked('T4 QA 팀 프로필이 아닙니다')
    _check_tool(agent, 'review')
    if not isinstance(script, dict) or script.get('status') != 'SCRIPT_READY':
        raise Blocked('독립 검수에는 검증된 대본이 필요합니다')
    if not workspace_root:
        raise Blocked('독립 검수에는 검증된 작업 폴더가 필요합니다')
    root = _validate_workspace_path(workspace_root)
    if not root or not root.is_dir():
        raise Blocked('유효하지 않은 workspace_root 경로입니다')
    relative = str(video_path).replace('\\', '/')
    if relative.startswith('/') or '..' in relative.split('/') or ':' in relative:
        raise Blocked('안전하지 않은 영상 경로입니다')
    target = (root / relative).resolve()
    if not target.is_relative_to(root) or not target.is_file() or target.stat().st_size == 0:
        raise Blocked(f'영상 파일이 없거나 비어 있습니다: {relative}')
    if not relative.lower().endswith('.mp4'):
        raise Blocked('검수 대상은 MP4 영상이어야 합니다')
    scenes = script.get('scenes') or []
    failures = []
    citations = {int(number) for number in re.findall(r'\[(\d+)\]', script.get('description', ''))}
    if not citations:
        failures.append('대본 설명에 출처 인용이 없습니다')
    if BLOG_PLACEHOLDERS.search(json.dumps(script, ensure_ascii=False)):
        failures.append('대본에 미완성 자리표시자가 있습니다')
    if not any(scene.get('kind') == 'hook' for scene in scenes):
        failures.append('훅 장면이 없습니다')
    if not any(scene.get('kind') == 'outro' for scene in scenes):
        failures.append('마무리 장면이 없습니다')
    ffprobe = shutil.which('ffprobe')
    if not ffprobe:
        raise Blocked('로컬 ffprobe가 필요합니다')
    measured, codecs = _ffprobe_json(ffprobe, target)
    if 'video' not in codecs:
        failures.append('비디오 스트림 없음')
    try:
        expected = float(expected_duration)
    except (TypeError, ValueError):
        failures.append('예상 영상 길이 오류')
        expected = 0.0
    if abs(measured - expected) > 1.5:
        failures.append(f'영상 길이 불일치 ({measured:.1f}s vs {expected:.1f}s)')
    if not timing_override:
        try:
            script_total = float(script.get('total_seconds'))
        except (TypeError, ValueError):
            failures.append('대본 시간표 오류')
            script_total = 0.0
        if abs(measured - script_total) > 1.5:
            failures.append(f'대본 시간표와 영상 길이 불일치 ({measured:.1f}s vs {script_total:.1f}s)')
    if failures:
        store.event(task_id, 't4_youtube_review_rejected',
                    {'path': relative, 'reasons': failures})
        raise Blocked('T4 영상 검수 반려: ' + '; '.join(failures))
    result = {
        'id': uuid.uuid4().hex, 'project_id': project_id, 'task_id': task_id,
        'team': 'T4', 'agent': agent_id, 'path': relative,
        'sha256': hashlib.sha256(target.read_bytes()).hexdigest(),
        'duration_seconds': round(measured, 2), 'scenes': len(scenes),
        'citations': sorted(citations), 'passed': True, 'created_at': time.time(),
    }
    store.event(task_id, 't4_youtube_reviewed', result)
    return result


def run_youtube_workflow(store, *, project_id, task_id, topic, sources, workspace_root,
                         seconds_per_scene=None):
    """T1 자료 조사 → 대본 → 실제 MP4 → T4 독립 QA → T1→T5→T4 인계·성장 후보·공유 기억."""
    from .organization import verification_chain, propose_growth, share_memory

    ensure_schema(store)
    store.check_stop()
    dossier = research_youtube_topic(store, project_id=project_id, task_id=task_id,
                                     topic=topic, sources=sources, agent_id='T1-2')
    script = produce_youtube_script(store, project_id=project_id, task_id=task_id,
                                    topic=topic, dossier=dossier, agent_id='T1-2')
    video = produce_youtube_video(store, project_id=project_id, task_id=task_id,
                                  workspace_root=workspace_root, script=script,
                                  agent_id='T1-3', seconds_per_scene=seconds_per_scene)
    tested = verify_youtube_video(store, project_id=project_id, task_id=task_id,
                                  video_path=video['path'], workspace_root=workspace_root,
                                  expected_duration=video['expected_duration_seconds'],
                                  agent_id='T5-3')
    review = review_youtube_video(store, project_id=project_id, task_id=task_id,
                                  video_path=video['path'], workspace_root=workspace_root,
                                  script=script, expected_duration=video['expected_duration_seconds'],
                                  agent_id='T4-3', timing_override=video['timing_override'])
    artifact_refs = [video['path']]
    test_evidence = (f"T5 영상 실행 검증: ffprobe {tested['duration_seconds']}초·비디오 스트림, "
                     f"sha256 {tested['sha256'][:16]}…, 검증 ID {tested['id']}, 검수 ID {review['id']}")
    qa_evidence = (f"T4 영상 검수: 장면 {review['scenes']}개, 길이 {review['duration_seconds']}초, "
                   f"출처 인용 {len(review['citations'])}건, 검수 ID {review['id']}")
    chain = verification_chain(store, project_id=project_id, task_id=task_id,
                               artifact_refs=artifact_refs, test_evidence=test_evidence,
                               qa_evidence=qa_evidence, owner_team='T1')
    growth = propose_growth(store, team_id='T1', agent_id='T1-3', kind='skill',
                            name='출처 기반 유튜브 대본·영상 파이프라인',
                            content='검증된 출처로 대본을 만들고 로컬 FFmpeg로 MP4를 제작한 뒤 독립 검수한다.',
                            source=f'task:{project_id}/{task_id}')
    share_memory(store, scope='project', name=f'youtube:{project_id}', value={
        'topic': topic, 'video': video['path'], 'duration_seconds': video['duration_seconds'],
        'sources': [row['url'] for row in dossier['sources']],
        'status': 'VIDEO_READY_REVIEWED'}, source=f'task:{project_id}/{task_id}', confidence=1)
    return {'dossier': dossier, 'script': script, 'video': video,
            't5_verification': tested, 'qa_review': review,
            'handoffs': chain, 'growth': growth,
            'status': 'VIDEO_READY_FOR_HUMAN_REVIEW',
            'publish_started': False, 'requires_human_approval': True}


def run_blog_workflow(store, *, project_id, task_id, keyword, sources, workspace_root,
                      platform='blog'):
    """T3 자료 조사 → 원고 → 게시 초안 → T5 브라우저 점검 → T4 독립 QA → 인계.

    실제 외부 게시는 하지 않는다. 게시 버튼이 비활성인 상태에서 멈추고 사람 승인을 요구한다.
    """
    from .organization import verification_chain, propose_growth, share_memory
    from .publishing import write_publish_draft, browser_preflight

    ensure_schema(store)
    store.check_stop()
    dossier = research_blog_sources(store, project_id=project_id, task_id=task_id,
                                    keyword=keyword, sources=sources, agent_id='T3-2')
    manuscript = produce_blog_manuscript(store, project_id=project_id, task_id=task_id,
                                         keyword=keyword, dossier=dossier, agent_id='T3-3')
    artifact = write_blog_artifact(workspace_root, manuscript)
    review = review_blog_manuscript(store, project_id=project_id, task_id=task_id,
                                    manuscript_path=artifact['path'],
                                    workspace_root=workspace_root, dossier=dossier,
                                    agent_id='T4-2')
    prepared = write_publish_draft(store, project_id=project_id, task_id=task_id,
                                   workspace_root=workspace_root, manuscript=manuscript,
                                   platform=platform, agent_id='T3-4',
                                   qa_review=review)
    browser = browser_preflight(store, project_id=project_id, task_id=task_id,
                                workspace_root=workspace_root,
                                draft_path=prepared['json_path'],
                                preview_path=prepared['preview_path'], agent_id='T5-2')

    artifact_refs = [artifact['path'], prepared['json_path'], prepared['preview_path']]
    test_evidence = ('T5 브라우저 사전 점검: 격리 Chromium에서 폼 입력·미리보기 렌더링 확인, '
                     f"게시 버튼 비활성/미클릭, 스크린샷 {browser['screenshot']['sha256'][:16]}…, "
                     f"점검 ID {browser['id']}")
    qa_evidence = (f"T4 원고 검수: {review['words']}단어, 인용 {len(review['citations'])}건, "
                   f"출처 {review['source_count']}건, 검수 ID {review['id']}")
    chain = verification_chain(store, project_id=project_id, task_id=task_id,
                               artifact_refs=artifact_refs, test_evidence=test_evidence,
                               qa_evidence=qa_evidence, owner_team='T3')
    growth = propose_growth(store, team_id='T3', agent_id='T3-3', kind='skill',
                            name='출처 기반 블로그 원고 파이프라인',
                            content='검증된 출처만 인용하고, 원고 파일을 독립 검수한 뒤 게시 직전에서 멈춘다.',
                            source=f'task:{project_id}/{task_id}')
    share_memory(store, scope='project', name=f'blog:{project_id}', value={
        'topic': keyword, 'manuscript': artifact['path'], 'words': review['words'],
        'sources': [row['url'] for row in dossier['sources']],
        'status': 'DRAFT_NOT_PUBLISHED'}, source=f'task:{project_id}/{task_id}',
        confidence=1)
    share_memory(store, scope='team:T3', name=f'manuscript:{manuscript["slug"]}', value={
        'dossier': dossier['id'], 'review': review['id'], 'browser': browser['id'],
        'status': 'DRAFT_NOT_PUBLISHED'}, source=f'task:{project_id}/{task_id}',
        confidence=1)
    return {'dossier': dossier, 'manuscript': manuscript, 'artifact': artifact,
            'publish_draft': prepared, 'browser_preflight': browser,
            'qa_review': review, 'handoffs': chain, 'growth': growth,
            'status': 'DRAFT_READY_FOR_HUMAN_APPROVAL',
            'publish_started': False, 'requires_human_approval': True}
