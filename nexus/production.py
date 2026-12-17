"""SPRINT 31: one content-production flow owned by the existing engine.

The flow is deliberately made of existing capabilities, not a second scheduler:

    plan (HQ-0)      request/spec + real implementation inventory
    research (T3-2)  public web originals via blog_live.research_blog_topic
    blog (T3-3)      local-LLM draft grounded in the sources and the inventory
    handoff (T3-L)   the same validated dossier goes to T1
    youtube (T1-2)   local TTS + FFmpeg video through youtube_studio.run_workflow
    qa (T4-3)        independent checks: topic, facts, stack, links, MP4, browser

Every step writes a hash-pinned artifact under the workspace, so deleting the
temporary QA folder cannot delete the formal deliverable. A checkpoint skips
already finished steps when the board re-delivers the task after a restart.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from . import blog_growth, blog_live, content_qa, local_ai, qa, web_research, youtube_studio
from .organization import accept_handoff, complete_handoff, create_handoff
from .state import Blocked

ROOT = Path(__file__).resolve().parent.parent
PLACEHOLDER = re.compile(r'(?i)\bTODO\b|\[미정\]|작성\s*예정|placeholder')
URL = re.compile(r'https?://[^\s)\]>"\']+')
STACK_FORBIDDEN = ('Flask', 'Django', 'FastAPI', 'React', 'Vue', 'Node.js',
                   'Express', 'PostgreSQL', 'MongoDB', 'MySQL')
MANUSCRIPT_SCHEMA = {
    'type': 'object',
    'properties': {
        'title': {'type': 'string'},
        'meta_description': {'type': 'string'},
        'body': {'type': 'string'},
    },
    'required': ['title', 'meta_description', 'body'],
    'additionalProperties': False,
}
QA_MIN_CHARS = 700
VIDEO_MIN_SECONDS = 20.0
VIDEO_TARGET_SECONDS = 45


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _write_atomic(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    temp.write_bytes(data)
    os.replace(temp, path)


def _write_text(root, relative, text):
    target = _safe_rel(root, relative)
    data = str(text).encode('utf-8')
    _write_atomic(target, data)
    return {'path': Path(relative).as_posix(),
            'sha256': hashlib.sha256(data).hexdigest()}


def _write_json(root, relative, value):
    return _write_text(root, relative,
                       json.dumps(value, ensure_ascii=False, indent=2))


def _safe_rel(root, value):
    root = Path(root).resolve()
    target = (root / str(value)).resolve()
    if target != root and not target.is_relative_to(root):
        raise Blocked('작업 폴더 밖의 경로는 사용할 수 없습니다: ' + str(value))
    return target


def _read(path):
    return Path(path).read_text(encoding='utf-8')


def _file_ok(root, entry):
    if not isinstance(entry, dict) or not entry.get('path') or not entry.get('sha256'):
        return False
    target = _safe_rel(root, entry['path'])
    return target.is_file() and _sha(target) == entry['sha256']


def implementation_root(request, workspace_root):
    """Read the `구현 자료:` path the board request names, never invent one."""
    match = re.search(r'구현\s*자료\s*[:：]\s*([^\n]+)', str(request or ''))
    if not match:
        raise Blocked('기획에는 실제 구현 자료 경로가 필요합니다 (예: 구현 자료: projects/app)')
    raw = match.group(1).strip().strip('"\'`')
    if not raw:
        raise Blocked('구현 자료 경로가 비어 있습니다')
    root = Path(workspace_root).resolve()
    target = Path(raw)
    if not target.is_absolute():
        target = root / raw
    target = target.resolve()
    if target != root and not target.is_relative_to(root):
        raise Blocked('구현 자료는 작업 폴더 안에 있어야 합니다')
    if not target.is_dir():
        raise Blocked('구현 자료 폴더가 없습니다: ' + raw)
    return target


def inventory_app(app_root):
    """Deterministic facts from the delivered source, not a model's guess."""
    files = sorted(path for path in Path(app_root).rglob('*.py')
                   if '__pycache__' not in path.parts)
    if not files:
        raise Blocked('구현 자료 폴더에 Python 원본이 없습니다: ' + str(app_root))
    text = '\n'.join(path.read_text(encoding='utf-8', errors='replace')
                     for path in files)
    imports = sorted(set(re.findall(
        r'(?m)^\s*(?:from|import)\s+([A-Za-z_][\w.]*)', text)))
    routes = sorted({value for value in re.findall(
        r'["\'](/[^"\'\s]{1,60})["\']', text)
        if value != '/' and '.' not in Path(value).name})
    stack = ['Python']
    if 'sqlite3' in text:
        stack.append('SQLite')
    if 'http.server' in text:
        stack.append('표준 라이브러리 HTTP 서버')
    tests = sorted(path.relative_to(app_root).as_posix()
                   for path in Path(app_root).rglob('test*.py'))
    features = []
    if any('summary' in route for route in routes):
        features.append('월별·카테고리 합계')
    if any('search' in route for route in routes):
        features.append('날짜·카테고리 검색')
    if any('/expenses' in route for route in routes):
        features.append('지출 등록·조회·수정·삭제')
    forbidden = [term for term in STACK_FORBIDDEN
                 if term.casefold() not in text.casefold()]
    return {
        'app_root': Path(app_root).as_posix(),
        'files': [path.relative_to(app_root).as_posix() for path in files],
        'imports': imports,
        'routes': routes,
        'features': features or ['지출 관리 기능'],
        'stack': stack,
        'required_terms': [term for term in stack[:2]],
        'forbidden_terms': forbidden,
        'tests': tests,
        'external_frameworks': sorted({name for name in imports
                                       if name.split('.')[0].casefold() in {
                                           'flask', 'django', 'fastapi', 'react',
                                           'express', 'pymongo', 'psycopg2'}}),
    }


def planning(store, *, task_id, request, topic, workspace_root):
    """HQ-0 writes the brief and the acceptance spec the other teams receive."""
    app_root = implementation_root(request, workspace_root)
    app = inventory_app(app_root)
    relative_app = Path(app_root).resolve().relative_to(
        Path(workspace_root).resolve()).as_posix()
    spec = {
        'schema': 1,
        'task_id': task_id,
        'request': str(request),
        'topic': topic,
        # Marketing words in the board title are not search terms. '지출 관리 앱'
        # finds real app comparisons; '로컬 AI 지출 관리 앱 소개' returns noise.
        'research_topic': ' '.join(word for word in str(topic).split()
                                   if word not in ('로컬', 'AI', '소개', '콘텐츠', '제작'))
                          or str(topic),
        'audience': '로컬 AI 도구와 개인 지출 관리를 함께 살펴보는 사용자',
        'app': dict(app, app_root=relative_app),
        'deliverables': [
            {'id': 'blog', 'format': 'markdown', 'min_chars': QA_MIN_CHARS,
             'requirements': ['소제목 3개 이상', '출처 인용 2개 이상',
                              'Python·SQLite 구현 사실 포함']},
            {'id': 'video', 'format': 'mp4', 'aspect': '16:9',
             'min_seconds': VIDEO_MIN_SECONDS,
             'requirements': ['로컬 TTS 음성', '한국어 자막', '실제 재생 검증']},
        ],
        'qa_checklist': ['topic', 'facts', 'stack', 'links', 'video', 'browser'],
    }
    brief = '\n'.join([
        '# 제작 기획서', '',
        f'- 요청: {request}', f'- 주제: {topic}',
        f"- 실제 구현 자료: {relative_app}",
        f"- 확인된 스택: {', '.join(app['stack'])}",
        f"- 확인된 기능: {', '.join(app['features'])}",
        f"- 구현 경로: {', '.join(app['routes']) or '없음'}",
        f"- 단위 시험 파일: {', '.join(app['tests']) or '없음'}", '',
        '## 결과물 규격',
        f"- 블로그: 마크다운, 본문 {QA_MIN_CHARS}자 이상, 소제목 4개 이상, 출처 인용 2개 이상",
        f"- 영상: MP4, 16:9, {VIDEO_MIN_SECONDS:.0f}초 이상, 로컬 TTS·한국어 자막",
        '- 실제 게시·업로드는 사람 승인 전까지 하지 않는다.', '',
        '## QA 기준',
        '- 주제 일치, 수치·날짜·링크의 출처 일치, 실제 스택과 다른 기술 주장 없음,',
        '- MP4 스트림·재생·길이 검증, 실제 브라우저에서 앱 동작 검증.',
    ]) + '\n'
    folder = f'production/{task_id}'
    spec_entry = _write_json(workspace_root, folder + '/spec.json', spec)
    brief_entry = _write_text(workspace_root, folder + '/brief.md', brief)
    spec['spec_file'] = spec_entry
    spec['brief_file'] = brief_entry
    store.event(task_id, 'production_planned', {
        'app_root': relative_app, 'stack': app['stack'],
        'features': app['features'], 'routes': app['routes'],
        'spec': spec_entry, 'brief': brief_entry})
    return {'spec': spec, 'spec_file': spec_entry, 'brief_file': brief_entry,
            'app_root': app_root}


def research(store, *, task_id, topic, spec=None):
    """T3-2 collects real public originals; no source means no draft."""
    spec = spec or {}
    subject = str(spec.get('research_topic') or topic)
    # Consumer app queries ('가계부 앱') retrieve real comparisons; the same
    # words as the board title retrieve corporate AI press releases instead.
    # Other subjects use their own words so the flow is not tied to one topic.
    if '지출' in subject or '가계부' in subject:
        queries = ['가계부 앱 추천', '가계부 앱 비교', '가계부 앱 기능',
                   '가계부 앱 개인정보']
    else:
        queries = [f'{subject} 추천', f'{subject} 비교',
                   f'{subject} 기능', f'{subject} 개인정보']
    dossier = blog_live.research_blog_topic(
        store, project_id=task_id, task_id=task_id, topic=subject,
        queries=queries, max_sources=3)
    if (not isinstance(dossier, dict) or dossier.get('status') != 'RESEARCH_VERIFIED'
            or dossier.get('origin') != 'live_web'
            or len(dossier.get('sources') or []) < 2):
        raise Blocked('검증된 공개 출처 2개 이상을 확보하지 못했습니다')
    return dossier


def _source_block(sources, budget=1400):
    rows = []
    for row in sources:
        rows.append('[%s] %s (%s) %s\n%s' % (
            row.get('citation'), row.get('title'), row.get('published_at') or '날짜 없음',
            row.get('url'), str(row.get('content') or '')[:budget]))
    return '\n\n'.join(rows)


WRITER_SYSTEM = '''너는 NEXUS T3 블로그팀의 작가다.
- 제공된 공개 출처 발췌와 구현 자료만 근거로 한국어 소개 글을 쓴다.
- 외부 사실과 모든 수치 문장 끝에 제공된 출처 번호 [n]을 붙인다. 없는 번호를 만들지 않는다.
- 구현 자료에 적힌 기술과 기능만 설명하고, 자료에 없는 기술(예: React, Flask, Node.js)을 주장하지 않는다.
- '## ' 소제목을 4개 이상 쓰고 본문은 공백 제외 700자 이상으로 쓴다.
- 각 소제목 아래에 문단을 2개 이상 쓰고, 문단마다 문장을 2개 이상 쓴다.
- 자리표시자(TODO, [미정], 작성 예정)를 남기지 않는다.
- JSON만 반환한다: {"title": "...", "meta_description": "...", "body": "..."}'''


def _blog_failures(text, *, sources, required, forbidden):
    failures = []
    body = str(text or '')
    compact = re.sub(r'\s+', '', body)
    if len(compact) < QA_MIN_CHARS:
        failures.append(f'본문 분량 부족 ({len(compact)}/{QA_MIN_CHARS}자)')
    if len([line for line in body.splitlines() if line.lstrip().startswith('##')]) < 4:
        failures.append('소제목이 4개 미만입니다')
    if PLACEHOLDER.search(body):
        failures.append('미완성 자리표시자가 남아 있습니다')
    citations = {int(number) for number in re.findall(r'\[(\d+)\]', body)}
    valid = {int(row['citation']) for row in sources if row.get('citation') is not None}
    if len(citations) < 2:
        failures.append('인용한 출처가 2개 미만입니다')
    if citations - valid:
        failures.append('존재하지 않는 출처 인용: '
                        + ', '.join(map(str, sorted(citations - valid))))
    folded = body.casefold()
    missing = [term for term in required if term.casefold() not in folded]
    if missing:
        failures.append('필수 구현 사실 누락: ' + ', '.join(missing))
    used_forbidden = [term for term in forbidden if term.casefold() in folded]
    if used_forbidden:
        failures.append('구현과 다른 기술 주장: ' + ', '.join(used_forbidden))
    return failures


def _review_failures(review):
    """Every item is a gate. `claims_cited` now masks identifiers, versions,
    dates and file names, so a real quantity must still cite its source."""
    return [row for row in (review.get('items') or [])
            if int(row.get('score') or 0) < int(row.get('max') or 10)]


def _advisory_failures(review):
    """No item is advisory any more; kept for the stored report shape."""
    return []


def _blog_markdown(manuscript, sources, request):
    cited = {int(number) for number in re.findall(r'\[(\d+)\]', manuscript['body'])}
    lines = [f"# {manuscript['title']}", '', f"> {manuscript['meta_description']}", '',
             manuscript['body'].strip(), '', '## 참고 자료', '']
    for row in sources:
        if int(row['citation']) in cited:
            date = f" ({row['published_at']})" if row.get('published_at') else ''
            lines.append(f"[{row['citation']}] {row['title']}{date} — {row['url']}")
    return '\n'.join(lines)


def write_blog(store, *, task_id, topic, spec, dossier, workspace_root, feedback=''):
    """T3-3 writes, validates and scores the draft; one bounded retry on defects."""
    from .organization import profile

    agent = profile('T3-3')
    if (agent.get('team_id') != 'T3'
            or not {'write', 'seo'}.issubset(set(agent.get('allowed_tools') or ()))):
        raise Blocked('T3 집필 권한이 없습니다')
    sources = dossier.get('sources') or []
    required = tuple(spec['app'].get('required_terms') or ())
    forbidden = tuple(spec['app'].get('forbidden_terms') or ())
    app = spec['app']
    facts = '\n'.join([
        f"- 구현 위치: {app['app_root']}",
        f"- 스택: {', '.join(app['stack'])}",
        f"- 기능: {', '.join(app['features'])}",
        f"- 경로: {', '.join(app['routes']) or '없음'}",
        f"- 사용 모듈: {', '.join(app['imports'][:20])}",
        f"- 단위 시험: {', '.join(app['tests']) or '없음'}",
    ])
    base_user = ('주제: %s\n\n[구현 자료 — 실제 소스에서 확인된 사실]\n%s\n\n'
                 '[공개 출처 원문 발췌]\n%s\n\n'
                 '위 두 자료만 근거로 소개 글을 쓰고 JSON으로 반환하세요. '
                 '본문은 공백 제외 %d자 이상, 소제목 4개 이상, 문단 6개 이상이어야 합니다.'
                 % (topic, facts, _source_block(sources), QA_MIN_CHARS))
    failures = []
    manuscript = None
    for attempt in range(1, 4):
        store.check_stop()
        user = base_user
        if feedback:
            user += '\n\n[이전 초안의 문제]\n' + feedback[:1200]
        result = local_ai.chat_json(
            store, task_id=task_id, model=local_ai.MODEL,
            system=WRITER_SYSTEM, user=user, schema=MANUSCRIPT_SCHEMA,
            max_tokens=3000, temperature=0.55, role='production_writer')
        manuscript = {
            'title': str(result.get('title') or '').strip(),
            'meta_description': str(result.get('meta_description') or '').strip(),
            'body': str(result.get('body') or '').strip(),
        }
        failures = _blog_failures(manuscript['body'], sources=sources,
                                  required=required, forbidden=forbidden)
        if not manuscript['title'] or len(manuscript['title']) < 5:
            failures.append('제목이 없거나 너무 짧습니다')
        text = _blog_markdown(manuscript, sources, spec['request'])
        # The reference list contains dates and URLs; scoring the body keeps
        # them from being mistaken for unsourced claims.
        feature_terms = []
        for value in app.get('features') or []:
            feature_terms.extend(token for token in re.split(r'[·,\s/]+', str(value))
                                 if len(token) >= 2)
        feature_terms.extend(route.strip('/').split('/')[0]
                             for route in app.get('routes') or []
                             if route.strip('/'))
        review = content_qa.review(
            f"# {manuscript['title']}\n\n{manuscript['body']}", kind='blog',
            request=topic, topic=topic, sources=sources,
            facts={'feature_terms': sorted(set(feature_terms))},
            min_chars=QA_MIN_CHARS)
        gate = _review_failures(review)
        review['gate_failures'] = [row['key'] for row in gate]
        review['advisory_failures'] = [row['key'] for row in _advisory_failures(review)]
        review['passed'] = not failures and not gate
        review['id'] = 'content-qa-' + hashlib.sha256(
            json.dumps(review, sort_keys=True, ensure_ascii=False).encode('utf-8')
        ).hexdigest()[:12]
        if review['passed']:
            break
        feedback = '; '.join(failures + [row.get('fix') or row['label']
                                         for row in gate])[:1200]
        store.event(task_id, 'production_blog_rejected', {
            'attempt': attempt, 'reasons': feedback})
        if attempt == 3:
            raise Blocked('블로그 초안이 기준을 통과하지 못했습니다: ' + feedback[:800])
    entry = _write_text(workspace_root, f'production/{task_id}/blog.md', text)
    store.event(task_id, 'production_blog_written', {
        'artifact': entry, 'title': manuscript['title'],
        'words': len(text.split()), 'sources': len(sources),
        'qa': {'id': review.get('id'), 'passed': review.get('passed'),
               'percent': review.get('score')}})
    return {'manuscript': manuscript, 'artifact': entry, 'text': text,
            'review': review, 'sources': sources}


def make_video(store, *, task_id, topic, spec, dossier, workspace_root, progress=None):
    """T1 renders a real local MP4 from the handed-over sources."""
    if progress:
        progress('T1 유튜브팀이 인계받은 자료로 대본과 로컬 영상을 제작합니다.')
    sources = []
    for row in (dossier.get('sources') or [])[:5]:
        sources.append({key: row[key] for key in
                        ('title', 'url', 'snippet', 'content', 'published_at')
                        if key in row})
    # The script gate checks the request topic verbatim in the title/intro;
    # appending implementation facts to the topic made it fail that check.
    result = youtube_studio.run_workflow(
        store, project_id=task_id, task_id=task_id, topic=topic[:200],
        workspace_root=workspace_root, sources=sources,
        target_seconds=spec.get('video_target', VIDEO_TARGET_SECONDS), aspect='16:9', content=False,
        duration_range=spec.get('video_range'))
    video = result['video']
    files = {
        video['path']: video['sha256'],
        video['subtitles']['path']: video['subtitles']['sha256'],
        result['thumbnail']['path']: result['thumbnail']['sha256'],
        result['package']['json_path']: result['package']['json_sha256'],
        result['package']['markdown_path']: result['package']['markdown_sha256'],
    }
    store.event(task_id, 'production_video_rendered', {
        'video': video['path'], 'sha256': video['sha256'],
        'duration_seconds': result['qa_review'].get('duration_seconds'),
        'subtitles': video['subtitles']['path'],
        'audio_tracks': len((result.get('narration') or {}).get('tracks') or [])})
    return {'result': result, 'video': video, 'files': files,
            'script': result.get('script') or {},
            'dossier': result.get('dossier') or {}}


def _ffprobe(path):
    binary = shutil.which('ffprobe')
    if not binary:
        return {'ok': False, 'reason': 'ffprobe를 찾지 못했습니다'}
    try:
        done = subprocess.run(
            [binary, '-v', 'error', '-print_format', 'json',
             '-show_format', '-show_streams', str(path)],
            capture_output=True, text=True, encoding='utf-8', errors='replace',
            timeout=60)
    except subprocess.TimeoutExpired:
        return {'ok': False, 'reason': 'ffprobe 시간 초과'}
    if done.returncode != 0:
        return {'ok': False, 'reason': (done.stderr or '')[:400]}
    try:
        data = json.loads(done.stdout or '{}')
    except ValueError:
        return {'ok': False, 'reason': 'ffprobe JSON 오류'}
    streams = data.get('streams') or []
    video = next((row for row in streams if row.get('codec_type') == 'video'), None)
    audio = next((row for row in streams if row.get('codec_type') == 'audio'), None)
    duration = float((data.get('format') or {}).get('duration') or 0)
    return {'ok': bool(video and audio),
            'duration_seconds': round(duration, 2),
            'width': int(video.get('width') or 0) if video else 0,
            'height': int(video.get('height') or 0) if video else 0,
            'video_codec': (video or {}).get('codec_name'),
            'audio_codec': (audio or {}).get('codec_name'),
            'streams': len(streams)}


def _decode(path):
    binary = shutil.which('ffmpeg')
    if not binary:
        return {'ok': False, 'reason': 'ffmpeg를 찾지 못했습니다'}
    try:
        done = subprocess.run(
            [binary, '-v', 'error', '-i', str(path), '-f', 'null', '-'],
            capture_output=True, text=True, encoding='utf-8', errors='replace',
            timeout=240)
    except subprocess.TimeoutExpired:
        return {'ok': False, 'reason': 'ffmpeg 디코딩 시간 초과'}
    return {'ok': done.returncode == 0 and not (done.stderr or '').strip(),
            'exit_code': done.returncode,
            'stderr': (done.stderr or '').strip()[:500]}


def browser_qa(store, *, task_id, workspace_root, progress=None):
    """T5 runs the pinned Chrome DevTools MCP against the running local app."""
    from .organization import profile

    agent = profile('T5-2')
    if (agent.get('team_id') != 'T5'
            or 'execute' not in (agent.get('allowed_tools') or ())):
        raise Blocked('T5 브라우저 실행 권한이 없습니다')
    mcp = os.environ.get('NEXUS_BROWSER_QA_MCP')
    base = os.environ.get('NEXUS_BROWSER_QA_URL', 'http://127.0.0.1:8899')
    if not mcp:
        return {'status': 'NOT_RUN',
                'reason': 'NEXUS_BROWSER_QA_MCP가 설정되지 않아 브라우저 QA를 실행하지 못했습니다'}
    driver = ROOT / 'tools' / 'browser_qa' / 'run.py'
    if not driver.is_file():
        return {'status': 'NOT_RUN', 'reason': '브라우저 QA 드라이버가 없습니다'}
    try:
        with urllib.request.urlopen(base, timeout=5) as response:
            if response.status >= 400:
                return {'status': 'FAIL', 'reason': f'앱 응답 {response.status}'}
    except OSError as exc:
        return {'status': 'FAIL', 'reason': '앱에 연결하지 못했습니다: ' + str(exc)[:200]}
    evidence = _safe_rel(workspace_root, f'qa/{task_id}/browser')
    evidence.mkdir(parents=True, exist_ok=True)
    if progress:
        progress('T5가 실제 Chrome에서 지출 관리 앱 동작을 검증합니다.')
    command = [sys.executable, str(driver), '--base', base,
               '--name', 'production-' + task_id[:8], '--interact',
               '--allowed', base.rstrip('/') + '/*', '--mcp-bin', mcp,
               '--evidence', str(evidence)]
    try:
        done = subprocess.run(command, capture_output=True, text=True,
                              encoding='utf-8', errors='replace', timeout=420,
                              cwd=str(ROOT))
    except subprocess.TimeoutExpired:
        return {'status': 'FAIL', 'reason': '브라우저 QA 420초 시간 초과'}
    payload = None
    for line in reversed((done.stdout or '').splitlines()):
        line = line.strip()
        if line.startswith('{') and '"passed"' in line:
            try:
                payload = json.loads(line)
                break
            except ValueError:
                continue
    report = evidence / ('mcp-production-%s.json' % task_id[:8])
    report_rel = report.relative_to(Path(workspace_root).resolve()).as_posix() \
        if report.is_relative_to(Path(workspace_root).resolve()) else report.as_posix()
    result = {'status': 'PASS' if payload and payload.get('passed') else 'FAIL',
              'exit_code': done.returncode, 'report': report_rel,
              'stdout': (done.stdout or '')[-1500:],
              'stderr': (done.stderr or '')[-1500:],
              'payload': payload}
    if report.is_file():
        result['report_sha256'] = _sha(report)
        try:
            stored = json.loads(_read(report))
            shot = stored.get('result', {}).get('screenshot_path')
            if shot:
                shot_path = Path(str(shot)).resolve()
                if shot_path.is_relative_to(Path(workspace_root).resolve()):
                    shot = shot_path.relative_to(
                        Path(workspace_root).resolve()).as_posix()
            result['screenshot'] = shot
            result['screenshot_bytes'] = stored.get('result', {}).get('screenshot_bytes')
        except (ValueError, OSError):
            pass
    store.event(task_id, 'production_browser_qa', {
        'status': result['status'], 'exit_code': done.returncode,
        'report': report.as_posix(),
        'checks': (payload or {}).get('checks')})
    return result


def _term_present(term, text):
    folded = str(text).casefold()
    aliases = {'python': ('python', '파이썬'), 'sqlite': ('sqlite', '에스큐엘라이트')}
    return any(value in folded for value in aliases.get(str(term).casefold(),
                                                        (str(term).casefold(),)))


def _qa_items(*, root, blog, video, script, yt_dossier, dossier, browser, spec):
    items = []

    def add(key, ok, detail, owner):
        items.append({'key': key, 'ok': bool(ok), 'detail': str(detail)[:500],
                      'owner': owner})

    blog_path = _safe_rel(root, blog['artifact']['path'])
    add('blog_file', blog_path.is_file() and _sha(blog_path) == blog['artifact']['sha256'],
        blog['artifact'], 'blog')
    review = blog.get('review') or {}
    add('blog_content_qa', review.get('passed') is True,
        '점수 %s%%, 게이트 실패 %s, 참고 %s' % (
            review.get('score'), review.get('gate_failures'),
            review.get('advisory_failures')), 'blog')
    body = _read(blog_path) if blog_path.is_file() else ''
    known = {str(row.get('url')).rstrip('/') for row in dossier.get('sources') or []
             if row.get('url')}
    unknown = []
    for url in URL.findall(body):
        try:
            web_research.validate_public_url(url)
        except Blocked:
            unknown.append(url)
            continue
        if url.rstrip('/') not in known:
            unknown.append(url)
    add('blog_links', not unknown, '확인되지 않은 링크: ' + ', '.join(unknown[:5])
        if unknown else '모든 링크가 확인된 출처입니다', 'blog')
    app = spec.get('app') or {}
    required = app.get('required_terms') or []
    forbidden = app.get('forbidden_terms') or []
    missing = [term for term in required if not _term_present(term, body)]
    wrong = [term for term in forbidden if _term_present(term, body)]
    add('blog_stack', not missing and not wrong,
        ('누락: ' + ', '.join(missing) if missing else '')
        + (' / 다른 기술: ' + ', '.join(wrong) if wrong else '')
        or '구현 스택과 일치합니다', 'blog')

    video_path = _safe_rel(root, video['video']['path'])
    add('video_file', video_path.is_file()
        and _sha(video_path) == video['video']['sha256'], video['video'], 'youtube')
    probe = _ffprobe(video_path) if video_path.is_file() else {'ok': False, 'reason': '파일 없음'}
    add('video_streams', probe.get('ok') and probe.get('width', 0) >= 640
        and probe.get('height', 0) >= 360
        and probe.get('duration_seconds', 0) >= VIDEO_MIN_SECONDS, probe, 'youtube')
    decode = _decode(video_path) if video_path.is_file() else {'ok': False, 'reason': '파일 없음'}
    add('video_decode', decode.get('ok'), decode, 'youtube')

    scenes = script.get('scenes') or []
    spoken = '\n'.join(str(row.get('narration') or '') for row in scenes)
    script_citations = {int(number) for number in script.get('citations') or []}
    script_citations |= {int(row['citation']) for row in scenes if row.get('citation')}
    yt_sources = yt_dossier.get('sources') or []
    valid = {int(row['citation']) for row in yt_sources
             if row.get('citation') is not None}
    valid = valid or set(range(1, len(yt_sources) + 1))
    add('video_citations', bool(script_citations) and not (script_citations - valid),
        '대본 인용 %s / 자료집 %s' % (sorted(script_citations), sorted(valid)), 'youtube')
    topic_score = qa.topic_items(dossier.get('keyword') or dossier.get('topic') or '',
                                 spoken)
    add('video_topic', bool(topic_score) and topic_score[0]['score'] >= 6,
        (topic_score[0].get('detail') or
         '주제 점수 %s/10' % topic_score[0].get('score')) if topic_score
        else '주제 단어 없음', 'youtube')

    add('browser_qa', browser.get('status') == 'PASS',
        browser.get('reason') or browser.get('status'), 'qa')
    return items


def independent_qa(store, *, task_id, workspace_root, spec, dossier, blog, video,
                   browser):
    """T4 proves the deliverable from files and measurements, not from author claims."""
    from .organization import profile

    agent = profile('T4-3')
    if (agent.get('team_id') != 'T4'
            or 'review' not in (agent.get('allowed_tools') or ())):
        raise Blocked('T4 독립 검수 권한이 없습니다')
    script = video.get('script') or {}
    yt_dossier = video.get('dossier') or dossier
    items = _qa_items(root=workspace_root, blog=blog, video=video, script=script,
                      yt_dossier=yt_dossier, dossier=dossier, browser=browser,
                      spec=spec)
    failed = [row for row in items if not row['ok']]
    report = {'schema': 1, 'kind': 'production_acceptance', 'task_id': task_id,
              'at': time.time(), 'passed': not failed,
              'items': items, 'failed': [row['key'] for row in failed],
              'owners': sorted({row['owner'] for row in failed}),
              'spec_sha256': spec.get('spec_file', {}).get('sha256'),
              'blog_sha256': blog['artifact']['sha256'],
              'video_sha256': video['video']['sha256'],
              'browser_status': browser.get('status')}
    entry = _write_json(workspace_root, f'qa/{task_id}/production-qa.json', report)
    report['report'] = entry
    store.event(task_id, 'production_qa', {
        'passed': report['passed'], 'failed': report['failed'],
        'owners': report['owners'], 'report': entry})
    return report


def _load_state(workspace_root, task_id):
    path = _safe_rel(workspace_root, f'production/{task_id}/state.json')
    if not path.is_file():
        return {}
    try:
        value = json.loads(_read(path))
    except ValueError:
        return {}
    if not isinstance(value, dict) or value.get('task_id') not in (None, task_id):
        return {}
    return value


def run_production(store, *, task_id, request, topic, workspace_root,
                   progress=None, on_step=None):
    """Run or resume the six steps; every heavy step is skipped when its hash matches."""
    root = Path(workspace_root).resolve()
    state = _load_state(root, task_id)
    step = on_step or (lambda *args, **kwargs: None)

    def save_state():
        state['schema'] = 1
        state['task_id'] = task_id
        state['updated_at'] = time.time()
        _write_json(root, f'production/{task_id}/state.json', state)

    # 1) 기획
    if _file_ok(root, state.get('plan', {}).get('spec_file')) \
            and _file_ok(root, state.get('plan', {}).get('brief_file')):
        plan = state['plan']
        step('brief', 'COMPLETED', '기존 기획서 재사용', artifacts={
            row['path']: row['sha256'] for row in
            (plan['spec_file'], plan['brief_file'])})
        store.event(task_id, 'production_resumed', {'step': 'brief'})
    else:
        step('brief', 'RUNNING', '기획 담당이 요청과 결과물 규격을 정리합니다.')
        plan = planning(store, task_id=task_id, request=request,
                        topic=topic, workspace_root=root)
        state['plan'] = {'spec_file': plan['spec_file'],
                         'brief_file': plan['brief_file']}
        save_state()
        step('brief', 'COMPLETED', '기획서와 구현 자료 확인',
             artifacts={plan['spec_file']['path']: plan['spec_file']['sha256'],
                        plan['brief_file']['path']: plan['brief_file']['sha256']})
    spec = plan['spec'] if 'spec' in plan else json.loads(
        _read(_safe_rel(root, state['plan']['spec_file']['path'])))
    # The spec file is written before its own hash exists; the checkpoint is
    # the authority for the two file entries on a resume.
    spec.setdefault('spec_file', state['plan']['spec_file'])
    spec.setdefault('brief_file', state['plan']['brief_file'])

    # 2) 조사
    dossier = None
    if state.get('research', {}).get('archive') \
            and _file_ok(root, state['research']['archive']):
        try:
            dossier = blog_growth.load_dossier(root, state['research']['archive']['path'])
        except Exception:
            dossier = None
    if dossier is not None:
        step('research', 'COMPLETED', '검증된 자료집 재사용',
             artifacts={state['research']['archive']['path']:
                        state['research']['archive']['sha256']})
        store.event(task_id, 'production_resumed', {'step': 'research'})
    else:
        step('research', 'RUNNING', 'T3-2가 실제 구현 자료와 공개 출처를 조사합니다.')
        dossier = research(store, task_id=task_id, topic=topic, spec=spec)
        archive = blog_live._store_dossier(root, dossier)
        if not archive:
            raise Blocked('자료집을 작업 폴더에 보관하지 못했습니다')
        state['research'] = {'archive': archive, 'dossier': dossier['id'],
                             'sources': len(dossier.get('sources') or [])}
        save_state()
        step('research', 'COMPLETED', f"{len(dossier.get('sources') or [])}개 출처",
             artifacts={archive['path']: archive['sha256']})

    # 3) 블로그
    blog = None
    if _file_ok(root, state.get('blog', {}).get('artifact')):
        blog = {'artifact': state['blog']['artifact'],
                'manuscript': state['blog'].get('manuscript') or {},
                'review': state['blog'].get('review') or {},
                'sources': dossier.get('sources') or []}
        step('blog', 'COMPLETED', '검증된 원고 재사용',
             artifacts={blog['artifact']['path']: blog['artifact']['sha256']})
        store.event(task_id, 'production_resumed', {'step': 'blog'})
    else:
        step('blog', 'RUNNING', 'T3-3가 근거 기반 초안을 작성합니다.')
        blog = write_blog(store, task_id=task_id, topic=topic, spec=spec,
                          dossier=dossier, workspace_root=root)
        state['blog'] = {'artifact': blog['artifact'],
                         'manuscript': {'title': blog['manuscript']['title']},
                         'review': {'id': blog['review'].get('id'),
                                    'passed': blog['review'].get('passed'),
                                    'score': blog['review'].get('score')}}
        save_state()
        step('blog', 'COMPLETED', blog['artifact']['path'],
             artifacts={blog['artifact']['path']: blog['artifact']['sha256']})

    # 4) 인계
    handoff_id = state.get('handoff')
    existing = None
    if handoff_id:
        existing = store.db.execute(
            'SELECT status FROM org_handoffs WHERE id=?', (handoff_id,)).fetchone()
    if existing:
        step('handoff', 'COMPLETED', f'기존 인계 {handoff_id}',
             artifacts={})
        store.event(task_id, 'production_resumed', {'step': 'handoff'})
    else:
        step('handoff', 'RUNNING', 'T3-L이 검증된 자료를 T1에 인계합니다.')
        handoff = create_handoff(
            store, project_id=task_id, task_id=task_id, from_team='T3', to_team='T1',
            purpose='검증된 구현 자료와 공개 출처를 유튜브 대본 근거로 인계',
            artifact_refs=[blog['artifact']['path'],
                           (state.get('research') or {}).get('archive', {}).get('path')]
            if (state.get('research') or {}).get('archive') else [blog['artifact']['path']])
        evidence = (f"T3 원고 {blog['artifact']['path']}, "
                    f"출처 {len(dossier.get('sources') or [])}개, "
                    f"T4 검수 {blog['review'].get('id')}")
        accept_handoff(store, handoff['id'], evidence)
        complete_handoff(store, handoff['id'], evidence)
        state['handoff'] = handoff['id']
        save_state()
        step('handoff', 'COMPLETED', handoff['id'], artifacts={})

    # 5) 유튜브
    video = None
    yt = state.get('youtube') or {}
    if yt.get('video') and all(_file_ok(root, yt.get(key)) for key in
                               ('video', 'subtitles', 'thumbnail', 'package', 'package_md')):
        video = {'video': yt['video'], 'files': {
                    yt[key]['path']: yt[key]['sha256']
                    for key in ('video', 'subtitles', 'thumbnail', 'package', 'package_md')},
                 'script': yt.get('script') or {},
                 'dossier': {'sources': yt.get('sources') or []}}
        step('youtube', 'COMPLETED', '검증된 영상 재사용',
             artifacts=video['files'])
        store.event(task_id, 'production_resumed', {'step': 'youtube'})
    else:
        step('youtube', 'RUNNING', 'T1-2가 대본과 로컬 영상을 제작합니다.')
        made = make_video(store, task_id=task_id, topic=topic, spec=spec,
                          dossier=dossier, workspace_root=root, progress=progress)
        result = made['result']
        video = {'video': made['video'], 'files': made['files'],
                 'script': made['script'], 'dossier': made['dossier']}
        yt = {'video': {'path': result['video']['path'],
                        'sha256': result['video']['sha256']},
              'subtitles': {'path': result['video']['subtitles']['path'],
                            'sha256': result['video']['subtitles']['sha256']},
              'thumbnail': {'path': result['thumbnail']['path'],
                            'sha256': result['thumbnail']['sha256']},
              'package': {'path': result['package']['json_path'],
                          'sha256': result['package']['json_sha256']},
              'package_md': {'path': result['package']['markdown_path'],
                             'sha256': result['package']['markdown_sha256']},
              'script': made['script'],
              'sources': [{key: row[key] for key in ('citation', 'url') if key in row}
                          for row in (made['dossier'].get('sources') or [])]}
        state['youtube'] = yt
        save_state()
        step('youtube', 'COMPLETED', result['video']['path'],
             artifacts=made['files'])

    # 6) 독립 QA + 결함 반환
    step('qa', 'RUNNING', 'T4-3가 주제·사실·기술·링크·영상·브라우저를 독립 검수합니다.')
    browser = state.get('browser') or {}
    if browser.get('status') == 'PASS' and browser.get('report') \
            and _safe_rel(root, browser['report']).is_file():
        store.event(task_id, 'production_browser_reused',
                    {'report': browser['report']})
        browser = dict(browser, status='PASS')
    else:
        browser = browser_qa(store, task_id=task_id, workspace_root=root,
                             progress=progress)
        state['browser'] = {key: browser.get(key) for key in
                            ('status', 'report', 'report_sha256', 'screenshot',
                             'screenshot_bytes')}
        save_state()
    report = independent_qa(store, task_id=task_id, workspace_root=root,
                            spec=spec, dossier=dossier, blog=blog, video=video,
                            browser=browser)
    if not report['passed'] and report['owners'] == ['blog']:
        store.event(task_id, 'production_qa_rework_requested', {
            'owners': report['owners'], 'failed': report['failed']})
        feedback = '; '.join(row['detail'] for row in report['items']
                             if not row['ok'])[:1200]
        blog = write_blog(store, task_id=task_id, topic=topic, spec=spec,
                          dossier=dossier, workspace_root=root, feedback=feedback)
        state['blog'] = {'artifact': blog['artifact'],
                         'manuscript': {'title': blog['manuscript']['title']},
                         'review': {'id': blog['review'].get('id'),
                                    'passed': blog['review'].get('passed'),
                                    'score': blog['review'].get('score')}}
        save_state()
        step('blog', 'COMPLETED', 'QA 반려 후 재작성: ' + blog['artifact']['path'],
             artifacts={blog['artifact']['path']: blog['artifact']['sha256']})
        report = independent_qa(store, task_id=task_id, workspace_root=root,
                                spec=spec, dossier=dossier, blog=blog, video=video,
                                browser=browser)
    if not report['passed']:
        store.event(task_id, 'production_qa_blocked', {
            'failed': report['failed'], 'owners': report['owners'],
            'report': report['report']})
        raise Blocked('독립 QA 반려: ' + ', '.join(report['failed']))
    state['qa'] = {'report': report['report'], 'passed': True}
    save_state()
    step('qa', 'COMPLETED', 'production-qa 통과',
         artifacts={report['report']['path']: report['report']['sha256']})

    files = {}
    for entry in (spec.get('spec_file'), spec.get('brief_file'),
                  blog['artifact'], report['report']):
        if isinstance(entry, dict) and entry.get('path') and entry.get('sha256'):
            files[entry['path']] = entry['sha256']
    files.update(video['files'])
    if browser.get('report') and _safe_rel(root, browser['report']).is_file():
        files[browser['report']] = _sha(_safe_rel(root, browser['report']))
    if browser.get('screenshot'):
        shot = _safe_rel(root, browser['screenshot'])
        if shot.is_file():
            files[shot.relative_to(root).as_posix()] = _sha(shot)
    meta = {
        'kind': 'production', 'topic': topic, 'spec': spec['spec_file'],
        'brief': spec['brief_file'], 'blog': blog['artifact'],
        'video': yt['video'], 'subtitles': yt['subtitles'],
        'thumbnail': yt['thumbnail'], 'package': yt['package'],
        'qa': report['report'], 'browser': state.get('browser'),
        'handoff': state.get('handoff'), 'files': files,
        'sources': len(dossier.get('sources') or []),
    }
    return {'meta': meta, 'files': files, 'qa': report,
            'blog': blog['artifact'], 'video': yt['video']}
