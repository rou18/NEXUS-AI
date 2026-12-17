"""Small, administrator-owned project context; never load workspace instructions.

``root`` is a trusted constructor dependency for isolated tests/installations,
not a parameter to expose to a model, CLI command text, or HTTP request.
"""
import hashlib
import json
from pathlib import Path, PureWindowsPath
import re

from .installation import ROOT
from .state import Blocked, digest, redact


CHAPTERS = {
    'CH01': ('CH01_NVIDIA_AI_코어.md', 'AI 실행 코어',
             '자연어 계획·실행·독립 검증·안전한 재개가 가능한 AI 코어.'),
    'CH02': ('CH02_AI_Office_OS.md', 'AI Office OS',
             'CH01 AI로 실제 엔진과 연결된 인터랙티브 픽셀 사무실 개발.'),
    'CH03': ('CH03_실전운영과_자가성장.md', '실전 운영과 자가 성장',
             '검증된 코어와 사무실을 실제 업무에 적용하고 측정으로 개선.'),
}
BASE_SOURCES = ('MAIN_전체계획.md', 'COMMON_절대규칙과기술기준.md', 'CH01_NVIDIA_AI_코어.md')
# Independently curated acceptance scope, not worker-authored requirements.
REQUIREMENTS = {
    None: (
        '한국어 기본; 코어→사무실→실전 운영 순서; 단계별 사용자 확인.',
        '로컬 Qwen 기본·NVIDIA 선택 보조·Codex 기본 제외; 신규 결제·유료 폴백 금지.',
        '독립 권한 브로커·승인·긴급 중단·로그·복구; 실제 근거 없이 완료 선언 금지.',
    ),
    'CH01': (
        '로컬 기본·선택 NVIDIA 연결, 호출/토큰/재시도 상한; 유료 폴백 금지.',
        '목표 분할·Worker·결정적 Validator·독립 Critic·Quality Gate 연결.',
        '승인된 파일/명령만 브로커 실행; 위험 작업 건별 승인·중단·감사·복구.',
        'SQLite 기억 출처·기한 및 스킬 권한·격리 시험·등록/롤백.',
        '재시작 재개, 거부·한도·장애 검사; 실제 개발 실행·검증 증거와 API/이벤트 인계.',
    ),
    'CH02': (
        'CH01 AI로 개발; 실제 개발 증거·검증 로그와 API 인수 확인.',
        'KPI·팀/에이전트/프로젝트/대기열·상세 패널·실제 이벤트 타임라인.',
        '2D 픽셀 사무실·부서·책상·가구·역할별 캐릭터/애니메이션; PixiJS/Phaser 비교.',
        '와이어프레임·데이터 바인딩·스타일 가이드; 반응형·접근성·복수 모니터.',
        '실제 엔진 ID/API/이벤트 일치; 실시간 수신·재연결·누락 복구; 미확인은 확인 불가.',
        '클릭/호버 상세·업무/도구/모델; 생성·우선순위·일시정지/재개·재할당을 API에 반영.',
        '승인 영향/변경/복구/로그 표시; 백엔드 권한·Kill Switch 강제, UI 우회/토큰 노출 금지.',
        '사용량·무료 한도/0원 정책·오류/승인 이력; CPU/프레임/백엔드 성능 측정; 가짜 진행 금지.',
    ),
    'CH03': (
        'CH01/CH02 인수 증거 확인 후 실제 개발·테스트·검수·복구.',
        '무료 출처의 금융 분석·모의투자; 기간외 검증·비용·리스크; 주문/이체 건별 승인.',
        '일정 읽기·충돌/마감 알림; 외부 초대·취소·발송 승인 정책.',
        '허용 폴더/앱 PC 작업·감사; 계정·결제·삭제 보호와 사용자 입력 우선.',
        '성과·호출·지연·피드백 기록; 스킬 격리 시험·독립 비교·권한 검사·승인/롤백.',
        '무료 한도 소진 시 무과금 저장·중단/재개; 실측 없는 성장·수익 보장 금지.',
    ),
}


def detect_stage(goal):
    """Recognize a direct chapter reference, never treat it as execution approval."""
    if not isinstance(goal, str) or len(goal) > 8000:
        return None
    # Quoted documents, fenced code and reported instructions are data.
    text = re.sub(r'```[\s\S]*?```|~~~[\s\S]*?~~~', ' ', goal)
    text = re.sub(r'(?m)^\s*>.*$', ' ', text)
    text = re.sub(r'"[^"\n]*"|\'[^\'\n]*\'|`[^`\n]*`|“[^”]*”|‘[^’]*’', ' ', text).strip()
    if re.search(r'파일\s*내용|문서에|적혀|인용|시작하지|진행하지|설명|요약|읽어|하지\s*마|하지마', text):
        return None
    # File names and paths cannot become chapter commands.
    text = re.sub(r'\S*(?:[/\\]|\.md\b)\S*', ' ', text)
    number = r'(?:0?[123]|일|이|삼|한|두|세|첫|첫\s*번째|두\s*번째|세\s*번째)'
    pattern = (rf'(?<![\w])(?:ch(?:apter)?|phase|part|파트|챕터|단계)\s*({number})(?![\dA-Za-z_])'
               rf'|(?<![\w])(?:제\s*)?({number})\s*(?:단계|파트|장)(?![\dA-Za-z_])')
    direct = re.sub(r'^(?:(?:이제|그럼|좋아|NEXUS(?: AI)?|넥서스)[,\s]+)*', '', text, flags=re.I)
    if not re.match(pattern, direct, re.I):
        return None
    found = set()
    numbers = {'일': 1, '한': 1, '첫': 1, '첫번째': 1, '이': 2, '두': 2, '두번째': 2,
               '삼': 3, '세': 3, '세번째': 3}
    for match in re.finditer(pattern, text, re.I):
        token = re.sub(r'\s', '', match.group(1) or match.group(2))
        found.add(int(token) if token.isdigit() else numbers[token])
    return 'CH0' + str(found.pop()) if len(found) == 1 else None


def _clip(text, size):
    return text.encode('utf-8')[:size].decode('utf-8', 'ignore')


def _safe_text(value, size):
    text = redact(value) if isinstance(value, str) else ''
    text = re.sub(r'(?i)\b(?:password|secret|token|api[_-]?key)\s*[:=]\s*[^\s,;]+', '[REDACTED]', text)
    text = re.sub(r'(?i)(?:[a-z]:[/\\]|\\\\)[^\s"<>]+|(?<!\w)/(?:[^\s"<>/]+/)*[^\s"<>]*', '[PATH]', text)
    return _clip(text, size)


def _unlinked(path):
    for part in (path, *path.parents):
        if part.is_symlink() or part.is_junction():
            raise Blocked('프로젝트 원본 링크/정션 금지')


def _source_bytes(path, trusted):
    _unlinked(path)
    try:
        if not path.resolve().is_relative_to(trusted) or not path.is_file():
            raise Blocked('프로젝트 원본 경로 오류')
        if path.stat().st_nlink != 1 or path.stat().st_size > 65536:
            raise Blocked('프로젝트 원본 하드링크/크기 제한')
        raw = path.read_bytes()
        if len(raw) > 65536:
            raise Blocked('프로젝트 원본 크기 제한')
        return raw
    except OSError as exc:
        raise Blocked('프로젝트 원본을 확인할 수 없습니다') from exc


def matches_archived_master(fingerprint, active, root=ROOT):
    """Match an approved revision using the exact archived master and active companion sources."""
    hashes = {s['path']: s['sha256'] for s in active['sources']}
    master = BASE_SOURCES[0]
    if hashes.get(master) not in {
            '60d1cdb8db8e69620ad97e33cabd77cf8e72e9ef5b85ad325d6cc6feec45e884',
            '31d439fe1282b302669ec89456b277781af1d0bfc3a358518733841062384abb'}:
        return False
    trusted = Path(root).absolute()
    for filename, lf_hash, crlf_hash in (
            ('MAIN_v1.md', '6f06b77eff575d1e93ec916c430b3d2181deef0c76816bb3ea6f0a5253fcf935',
             'e4ac039c8a3fd0d9d9f2082e853544762375731e9f9fd070b0bed2ebf7d276b9'),
            ('MAIN_v2.md', 'd464c7d496bf8a7f4cf101a327cc605dec0d92008407531615b49def77ff50c7',
             '932b6e84850762eea4bc5ab9d5f1b5af21ca5008e9968baae12a9ca037b91084')):
        # The original fingerprint depended on raw Git or Windows line endings.
        if not any(digest({**hashes, master: old}) == fingerprint for old in (lf_hash, crlf_hash)):
            continue
        archived = _source_bytes(trusted / 'docs/revisions' / filename, trusted.resolve())
        if hashlib.sha256(archived.replace(b'\r\n', b'\n')).hexdigest() != lf_hash:
            raise Blocked('보존된 계획서가 변경됐습니다')
        return True
    return False


def load_project(stage=None, root=ROOT):
    """Return <=5000 UTF-8 bytes of source-bound, read-only project context."""
    if stage is not None and stage not in CHAPTERS:
        raise Blocked('허용되지 않은 프로젝트 챕터')
    raw = Path(root).absolute()
    _unlinked(raw)
    trusted = raw.resolve()
    if trusted.is_relative_to(ROOT / 'sandbox') or any(
            p.lower() in ('.git', '.ssh', '.nexus', 'config') for p in trusted.parts):
        raise Blocked('작업/비공개 폴더는 프로젝트 원본이 아닙니다')
    names = list(BASE_SOURCES)
    if stage and CHAPTERS[stage][0] not in names:
        names.append(CHAPTERS[stage][0])
    if stage == 'CH02':
        names.append('docs/CH02_HANDOFF.md')
    sources = []
    requirements = list(REQUIREMENTS[stage])
    for name in names:
        path = trusted / name
        raw_source = _source_bytes(path, trusted)
        try:
            source = raw_source.decode('utf-8-sig')
        except UnicodeError as exc:
            raise Blocked('프로젝트 원본을 확인할 수 없습니다') from exc
        if name == BASE_SOURCES[0] and stage != 'CH03':
            prefix = f'- **{stage or "COMMON"}** '
            criterion = [line[len(prefix):].strip() for line in source.splitlines() if line.startswith(prefix)]
            if len(criterion) != 1 or not 1 <= len(criterion[0]) <= 250:
                raise Blocked('전체 계획서의 협업 인수 기준을 확인할 수 없습니다')
            requirements[0] += ' ' + criterion[0]
        # Header excerpts do not turn dated completion claims into current facts.
        header = next((line for line in source.splitlines() if line.startswith('# ')), source)
        excerpt = _safe_text(header, 110)
        if stage and name == CHAPTERS[stage][0]:
            goal = re.search(r'^## 1\.[^\n]*\n+([\s\S]*?)(?=\n## |\Z)', source, re.M)
            if not goal:
                raise Blocked('프로젝트 원본 목표 절이 없습니다')
            excerpt = _safe_text(header + '\n' + goal.group(1).strip(), 450)
        sources.append({'path': name, 'sha256': hashlib.sha256(raw_source).hexdigest(),
                        'excerpt': excerpt})
    title, purpose = CHAPTERS[stage][1:] if stage else (
        'NEXUS AI 전체 계획', '안전한 실행 코어·실제 상태의 픽셀 사무실·검증 기반 업무 개선.')
    packet = {'project_id': 'nexus-ai', 'name': 'NEXUS AI', 'chapter': stage,
              'title': title, 'purpose': purpose,
              'requirements': [{'id': f'{stage or "COMMON"}-{i:02d}', 'text': text}
                               for i, text in enumerate(requirements, 1)],
              'sources': sources,
              'source_fingerprint': digest({s['path']: s['sha256'] for s in sources})}
    if len(json.dumps(packet, ensure_ascii=False).encode('utf-8')) > 5000:
        raise Blocked('프로젝트 문맥 크기 제한')
    return packet


def _safe_file(name):
    if not isinstance(name, str) or len(name.encode()) > 100 or '\\' in name or ':' in name:
        return False
    return bool(name) and not PureWindowsPath(name).is_absolute() and not name.startswith('/') and all(
        part and part not in ('.', '..') and not part.startswith('.') and
        part.lower() not in ('config', 'nexus', '__pycache__') and not re.search(r'[\x00-\x1f]', part)
        for part in name.split('/'))


def project_history(store, workspace, limit=3):
    """Return bounded real tasks and checkpointed writes for this exact workspace."""
    if type(limit) is not int or not 0 <= limit <= 3:
        raise Blocked('프로젝트 이력은 최대 3개')
    raw = Path(workspace).absolute()
    _unlinked(raw)
    workspace = str(raw.resolve())
    rows = store.db.execute(
        "SELECT data FROM tasks WHERE json_extract(data,'$.workspace')=? "
        "ORDER BY CAST(json_extract(data,'$.created_at') AS REAL) DESC, rowid DESC LIMIT ?",
        (workspace, limit))
    result = []
    for row in rows:
        task = json.loads(row[0])
        files = [r[0] for r in store.db.execute('SELECT path FROM checkpoints WHERE task=? ORDER BY path',
                                               (task['id'],)) if _safe_file(r[0])][:4]
        result.append({'id': _safe_text(task['id'], 40),
                       'goal': _safe_text(task.get('original_goal', task.get('goal', '')), 180),
                       'status': _safe_text(task.get('status', ''), 40),
                       'next_action': _safe_text(task.get('next_action', ''), 120),
                       'files': [redact(name) for name in files]})
    return result
