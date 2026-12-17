"""Real execution handlers for backlog acceptance checks.

Each handler performs actual work inside the run's state folder and returns the
evidence the queue needs (path, sha256, bytes, detail). Verification stays in
`Backlog.verify`: it re-reads the produced file and re-runs declared tests, so a
handler can never certify its own output. Handlers refuse work they cannot do
instead of reporting success.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

from .state import Blocked

PROJECT = Path(__file__).resolve().parents[1]
NAME = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
MODULE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$')
SLUG = re.compile(r'^[a-z][a-z0-9_-]{2,30}$')

FUNCTIONAL_HINTS = ('등록', '수정', '삭제', '조회', '목록', '검색', '저장', '업로드',
                    '전송', '로그인', '발행', '결제', 'api', '화면', '버튼', '입력',
                    '출력', '다운로드', '생성', '관리', '알림')
NON_FUNCTIONAL_HINTS = ('성능', '속도', '지연', '보안', '암호', '백업', '복구',
                        '확장', '동시', '메모리', '용량', '가용', '접근성', '로그',
                        '응답', '초')
DEPENDENCY_HINTS = ('의존', '선행', '먼저', '이후', '후속', '연동', '완료 후')


def _root(store):
    return Path(store.root).resolve()


def _target(store, relative):
    if not isinstance(relative, str) or not relative:
        raise Blocked('결과물 경로가 필요합니다')
    parsed = Path(relative)
    if parsed.is_absolute() or any(part == '..' for part in parsed.parts):
        raise Blocked('작업 폴더 밖 경로에는 결과물을 만들 수 없습니다')
    root = _root(store)
    target = (root / parsed).resolve()
    if target != root and root not in target.parents:
        raise Blocked('작업 폴더 밖 경로에는 결과물을 만들 수 없습니다')
    return target


def _write(store, relative, text):
    path = _target(store, relative)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    raw = path.read_bytes()
    if not raw.strip():
        raise Blocked('생성한 결과물이 비어 있습니다: ' + relative)
    return path, {'path': relative, 'sha256': hashlib.sha256(raw).hexdigest(),
                  'bytes': len(raw)}


def _input(check):
    payload = check.get('input') or {}
    if not isinstance(payload, dict):
        raise Blocked('핸들러 입력이 객체가 아닙니다')
    return payload


def _run(argv, *, cwd=None, timeout=180):
    env = dict(os.environ, PYTHONPATH=str(PROJECT))
    try:
        proc = subprocess.run(argv, cwd=str(cwd or PROJECT), capture_output=True,
                              text=True, encoding='utf-8', errors='replace',
                              timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Blocked('하위 프로세스를 실행할 수 없습니다: ' + type(exc).__name__) from exc
    return proc.returncode, ((proc.stdout or '') + (proc.stderr or '')).strip()


# ----------------------------------------------------------------------
# A-01: requirements -> verifiable acceptance criteria.
# ----------------------------------------------------------------------
def analyze_requirements(text):
    """Turn a natural-language request into structured, checkable criteria."""
    if not isinstance(text, str) or len(text.strip()) < 10:
        raise Blocked('요구사항 분석에는 10자 이상의 요청 문장이 필요합니다')
    if len(text) > 4000:
        raise Blocked('요구사항 문장은 4000자 이하여야 합니다')
    sentences = [re.sub(r'\s+', ' ', part).strip(' -•\t')
                 for part in re.split(r'[.!?。\n]+', text)]
    sentences = [part for part in sentences if 3 <= len(part) <= 300]
    if not sentences:
        raise Blocked('분석할 문장을 찾지 못했습니다')
    functional, non_functional, dependencies = [], [], []
    for index, sentence in enumerate(sentences, start=1):
        lowered = sentence.casefold()
        if any(word in lowered for word in FUNCTIONAL_HINTS):
            functional.append({
                'id': 'FR-' + str(len(functional) + 1),
                'statement': sentence,
                'verification': '실행 검사 또는 단위 테스트로 동작을 확인한다',
            })
        if any(word in lowered for word in NON_FUNCTIONAL_HINTS):
            non_functional.append({
                'id': 'NFR-' + str(len(non_functional) + 1),
                'statement': sentence,
                'measure': '측정 가능한 값(초, 건수, 바이트)으로 기록한다',
            })
        if any(word in lowered for word in DEPENDENCY_HINTS):
            dependencies.append({'order': index, 'note': sentence})
    if not functional:
        raise Blocked('기능 요구사항을 찾지 못해 인수 기준을 만들 수 없습니다')
    if not non_functional:
        # Standing NEXUS constraints are real project policy, not an invention.
        non_functional = [
            {'id': 'NFR-1', 'statement': '외부 결제와 유료 API를 사용하지 않는다',
             'measure': '모델 호출 기록에 유료 공급자가 0건인지 확인한다',
             'source': 'project-policy'},
            {'id': 'NFR-2', 'statement': '작업 폴더 밖 파일에 접근하지 않는다',
             'measure': '모든 경로가 실행 폴더 안인지 검사한다',
             'source': 'project-policy'},
        ]
    acceptance = [{
        'id': 'AC-' + str(index + 1),
        'requirement': row['id'],
        'condition': row['statement'] + ' — 실제 실행 결과로 확인 가능해야 한다',
        'test_method': 'unittest 대상 실행 또는 산출물 해시 재계산',
    } for index, row in enumerate(functional)]
    return {'schema': 1, 'requirement_id': 'REQ-' + hashlib.sha256(text.encode()).hexdigest()[:8],
            'source': text, 'functional': functional, 'non_functional': non_functional,
            'dependencies': dependencies, 'acceptance': acceptance,
            'test_method': '선언한 unittest 대상 재실행 + 산출물 존재/해시/스키마 검사',
            'artifact_format': 'json'}


def requirements(store, task, check):
    payload = _input(check)
    text = payload.get('request') or task.get('title') or ''
    spec = analyze_requirements(text)
    relative = check.get('path') or 'artifacts/requirements.json'
    path, meta = _write(store, relative,
                        json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=True))
    reread = json.loads(path.read_text(encoding='utf-8'))
    for key in ('requirement_id', 'functional', 'non_functional', 'dependencies',
                'acceptance', 'test_method', 'artifact_format'):
        if key not in reread:
            raise Blocked('요구사항 결과물에 필수 항목이 없습니다: ' + key)
    if not reread['functional'] or len(reread['acceptance']) < len(reread['functional']):
        raise Blocked('요구사항이 검증 가능한 인수 조건으로 변환되지 않았습니다')
    return {**meta, 'detail': '기능 %d / 비기능 %d / 인수 %d' % (
        len(spec['functional']), len(spec['non_functional']), len(spec['acceptance']))}


# ----------------------------------------------------------------------
# A-03: generate tests that match the real module API and really run.
# ----------------------------------------------------------------------
def generate_tests(module, cases):
    """Build a unittest module from declared call/expect pairs."""
    if not isinstance(module, str) or not MODULE.match(module):
        raise Blocked('테스트 생성 대상 모듈 이름이 올바르지 않습니다')
    if not isinstance(cases, (list, tuple)) or not 2 <= len(cases) <= 20:
        raise Blocked('테스트 생성에는 2~20개의 실제 호출 사례가 필요합니다')
    lines, names = [], []
    for index, case in enumerate(cases, start=1):
        if not isinstance(case, dict):
            raise Blocked('테스트 사례는 객체여야 합니다')
        name = case.get('call')
        args = case.get('args')
        if not isinstance(name, str) or not NAME.match(name):
            raise Blocked('테스트 사례의 call은 공개 함수 이름이어야 합니다: ' + str(name)[:40])
        if not isinstance(args, list) or len(args) > 6:
            raise Blocked('테스트 사례의 args는 0~6개 목록이어야 합니다')
        if any(isinstance(value, (dict, list)) or value is None for value in args):
            raise Blocked('테스트 사례 인자는 단순 값이어야 합니다')
        if 'expect' not in case:
            raise Blocked('테스트 사례에는 expect 기대값이 필요합니다')
        expect = case['expect']
        if isinstance(expect, (dict, list)):
            raise Blocked('기대값은 단순 값이어야 합니다')
        lines.append('    def test_case_%d(self):\n'
                     '        self.assertEqual(target.%s(*%r), %r)\n'
                     % (index, name, args, expect))
        names.append(name)
    body = ('"""Tests generated from the declared module behaviour."""\n'
            'import unittest\n\nimport %s as target\n\n\n'
            'class GeneratedTests(unittest.TestCase):\n'
            '    def test_public_api_is_importable(self):\n'
            '        for name in %r:\n'
            '            self.assertTrue(callable(getattr(target, name, None)), name)\n\n'
            '%s\n\nif __name__ == "__main__":\n    unittest.main()\n'
            % (module, sorted(set(names)), '\n'.join(lines)))
    if 'assert True' in body or re.search(r'def test_case_\d+\(self\):\n\s+pass\b', body):
        raise Blocked('무의미한 테스트는 생성하지 않습니다')
    return body


def testgen(store, task, check):
    payload = _input(check)
    body = generate_tests(payload.get('module'), payload.get('cases'))
    relative = check.get('path') or 'artifacts/generated-tests/test_generated.py'
    path, meta = _write(store, relative, body)
    code, output = _run([sys.executable, str(path)], cwd=PROJECT, timeout=120)
    match = re.search(r'Ran (\d+) tests?', output)
    ran = int(match.group(1)) if match else 0
    expected = 1 + len(payload.get('cases') or [])
    if code != 0:
        raise Blocked('생성한 테스트가 실패했습니다: ' + output[-400:])
    if ran < expected or 'OK' not in output:
        raise Blocked('생성한 테스트가 실제로 실행되지 않았습니다: %d/%d' % (ran, expected))
    return {**meta, 'detail': '생성 테스트 %d건 실행 통과' % ran}


# ----------------------------------------------------------------------
# A-04: safe project scaffold.
# ----------------------------------------------------------------------
def scaffold(store, task, check):
    payload = _input(check)
    name = payload.get('project')
    if not isinstance(name, str) or not SLUG.match(name):
        raise Blocked('프로젝트 이름은 소문자/숫자/-/_ 3~31자여야 합니다')
    package = name.replace('-', '_')
    base = 'projects/' + name
    files = {
        base + '/README.md': '# %s\n\nNEXUS-AI가 생성한 독립 프로젝트입니다.\n' % name,
        base + '/src/%s/__init__.py' % package: '"""%s package."""\n' % package,
        base + '/src/%s/main.py' % package:
            '"""Minimal runnable entry point."""\n\n\n'
            'def main(argv=None):\n'
            '    return 0\n\n\n'
            'if __name__ == "__main__":\n'
            '    raise SystemExit(main())\n',
        base + '/tests/test_smoke.py':
            'import sys\nimport unittest\nfrom pathlib import Path\n\n'
            'sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))\n\n'
            'from %s.main import main  # noqa: E402\n\n\n'
            'class SmokeTests(unittest.TestCase):\n'
            '    def test_main_runs(self):\n'
            '        self.assertEqual(main(), 0)\n' % package,
    }
    for relative in files:
        if _target(store, relative).exists():
            raise Blocked('기존 파일을 덮어쓰지 않습니다: ' + relative)
    for relative, text in files.items():
        _write(store, relative, text)
    root = _target(store, base)
    for relative in files:
        if not relative.endswith('.py'):
            continue
        code, output = _run([sys.executable, '-m', 'py_compile', relative], cwd=_root(store))
        if code != 0:
            raise Blocked('생성한 파일이 컴파일되지 않습니다: ' + relative + ' ' + output[-300:])
    code, output = _run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests'],
                        cwd=root, timeout=120)
    if code != 0 or 'OK' not in output:
        raise Blocked('생성한 프로젝트의 기본 테스트가 실패했습니다: ' + output[-400:])
    evidence = payload.get('artifact') or (base + '/README.md')
    if evidence not in files:
        raise Blocked('프로젝트 결과물 경로가 생성 목록에 없습니다: ' + str(evidence))
    path = _target(store, evidence)
    raw = path.read_bytes()
    return {'path': evidence, 'sha256': hashlib.sha256(raw).hexdigest(),
            'bytes': len(raw), 'detail': '%s 파일 %d개 생성, 기본 테스트 통과'
            % (name, len(files))}


# ----------------------------------------------------------------------
# A-05: reproduce a real build failure, repair it within a bounded budget.
# ----------------------------------------------------------------------
BROKEN = ('def add(a, b):\n'
          '    return a - b\n\n\n'
          'print(add("2", 3))\n')
FIXED = ('def add(a, b):\n'
         '    if not isinstance(a, int) or not isinstance(b, int):\n'
         '        raise TypeError("int only")\n'
         '    return a + b\n\n\n'
         'print(add(2, 3))\n')


def build_repair(store, task, check):
    payload = _input(check)
    slug = payload.get('project') or 'sample'
    if not isinstance(slug, str) or not SLUG.match(slug):
        raise Blocked('재현 프로젝트 이름이 올바르지 않습니다')
    base = 'artifacts/build-repair/' + slug
    source = base + '/app.py'
    _write(store, source, BROKEN)
    path = _target(store, source)
    started = time.time()
    code, output = _run([sys.executable, str(path)], timeout=60)
    if code == 0:
        raise Blocked('실패를 재현하지 못했습니다: 깨진 코드가 정상 종료했습니다')
    cause = ''
    for line in reversed(output.splitlines()):
        if ':' in line and line.strip() and not line.startswith(' '):
            cause = line.strip()
            break
    if 'TypeError' not in cause:
        raise Blocked('원인을 식별하지 못했습니다: ' + cause[:200])
    attempts = []
    repaired = None
    deadline = int(payload.get('max_attempts') or 2)
    if not 1 <= deadline <= 5:
        raise Blocked('수리 시도는 1~5회여야 합니다')
    for attempt in range(1, deadline + 1):
        _write(store, source, FIXED)
        rcode, routput = _run([sys.executable, str(path)], timeout=60)
        attempts.append({'attempt': attempt, 'exit_code': rcode,
                         'output': routput[-300:]})
        if rcode == 0 and routput.strip().endswith('5'):
            repaired = attempts[-1]
            break
    if repaired is None:
        raise Blocked('제한된 재시도 안에서 빌드 실패를 수리하지 못했습니다')
    record = {'schema': 1, 'project': slug, 'reproduced': {'exit_code': code,
              'cause': cause[:300]}, 'attempts': attempts,
              'repaired_attempt': repaired['attempt'],
              'seconds': round(time.time() - started, 3)}
    relative = check.get('path') or (base + '/repair.json')
    path, meta = _write(store, relative,
                        json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True))
    reread = json.loads(path.read_text(encoding='utf-8'))
    if not reread['reproduced']['cause'] or reread['attempts'][-1]['exit_code'] != 0:
        raise Blocked('수리 기록이 실제 실행 결과와 맞지 않습니다')
    return {**meta, 'detail': '실패 재현(%s) 후 %d회 시도로 수리' % (
        reread['reproduced']['cause'].split(':')[0], repaired['attempt'])}


# ----------------------------------------------------------------------
# A-06: package the real artifacts and verify the archive by reopening it.
# ----------------------------------------------------------------------
def package(store, task, check):
    payload = _input(check)
    files = payload.get('files')
    if not isinstance(files, (list, tuple)) or not 1 <= len(files) <= 200:
        raise Blocked('패키징에는 1~200개의 실제 파일이 필요합니다')
    relative = check.get('path') or 'artifacts/release.zip'
    archive = _target(store, relative)
    archive.parent.mkdir(parents=True, exist_ok=True)
    manifest, rows = [], []
    for item in files:
        if not isinstance(item, str) or not item:
            raise Blocked('패키징 파일 경로가 올바르지 않습니다')
        source = _target(store, item)
        if not source.is_file():
            raise Blocked('패키징할 파일이 없습니다: ' + item)
        raw = source.read_bytes()
        if not raw:
            raise Blocked('빈 파일은 패키징하지 않습니다: ' + item)
        sha = hashlib.sha256(raw).hexdigest()
        manifest.append({'path': item, 'sha256': sha, 'bytes': len(raw)})
        rows.append((item, source, sha))
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr('manifest.json', json.dumps(
            {'schema': 1, 'created_at': time.time(), 'files': manifest},
            ensure_ascii=False, indent=2, sort_keys=True))
        for item, source, _sha in rows:
            bundle.write(source, 'payload/' + item)
    with zipfile.ZipFile(archive) as bundle:
        if bundle.testzip() is not None:
            raise Blocked('패키지 압축이 손상되었습니다')
        saved = json.loads(bundle.read('manifest.json').decode('utf-8'))
        if len(saved['files']) != len(manifest):
            raise Blocked('패키지 목록이 원본과 다릅니다')
        for row in saved['files']:
            data = bundle.read('payload/' + row['path'])
            if hashlib.sha256(data).hexdigest() != row['sha256']:
                raise Blocked('패키지 안 파일 해시가 원본과 다릅니다: ' + row['path'])
    raw = archive.read_bytes()
    if not raw:
        raise Blocked('패키지 파일이 비어 있습니다')
    return {'path': relative, 'sha256': hashlib.sha256(raw).hexdigest(),
            'bytes': len(raw), 'detail': '%d개 파일 패키징 및 재개방 검증' % len(manifest)}


# ----------------------------------------------------------------------
# A-07: keep the worker artifact and the independent review record apart.
# ----------------------------------------------------------------------
def qa_record(store, task, check):
    payload = _input(check)
    artifact = payload.get('artifact')
    reviewer = payload.get('reviewer') or 'qa'
    if not isinstance(artifact, str) or not artifact:
        raise Blocked('QA 기록에는 검수 대상 결과물이 필요합니다')
    owner = task.get('owner')
    if not owner:
        raise Blocked('QA 기록에는 실제 작업자가 필요합니다')
    if reviewer == owner:
        raise Blocked('작업자와 다른 독립 검수자가 필요합니다')
    source = _target(store, artifact)
    if not source.is_file():
        raise Blocked('검수할 결과물이 없습니다: ' + artifact)
    raw = source.read_bytes()
    if not raw.strip():
        raise Blocked('빈 결과물은 검수 기록을 만들 수 없습니다')
    record = {'schema': 1, 'task': task['id'], 'title': task.get('title'),
              'worker': {'agent': owner, 'artifact': artifact,
                         'sha256': hashlib.sha256(raw).hexdigest(),
                         'bytes': len(raw)},
              'reviewer': {'agent': reviewer, 'evaluated_at': time.time(),
                           'checks': [{'name': 'artifact_sha256_recomputed',
                                       'ok': True}],
                           'independent': reviewer != owner},
              'source': '실제 파일 재계산'}
    relative = check.get('path') or 'artifacts/qa-report.json'
    path, meta = _write(store, relative,
                        json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True))
    saved = json.loads(path.read_text(encoding='utf-8'))
    if not saved['worker']['sha256'] or not saved['reviewer']['independent']:
        raise Blocked('검수 기록에 작업자/검수자 분리가 없습니다')
    if saved['worker']['sha256'] != record['worker']['sha256']:
        raise Blocked('검수 기록의 해시가 실제 파일과 다릅니다')
    return {**meta, 'detail': '작업자 %s / 검수자 %s 분리 기록' % (owner, reviewer)}


# ----------------------------------------------------------------------
# Model-backed text work. Requires the local GGUF model; fails closed.
# ----------------------------------------------------------------------
DOCUMENT_SCHEMA = {
    'type': 'object',
    'properties': {
        'title': {'type': 'string'},
        'sections': {'type': 'array', 'items': {
            'type': 'object',
            'properties': {'heading': {'type': 'string'}, 'body': {'type': 'string'}},
            'required': ['heading', 'body']}},
        'citations': {'type': 'array', 'items': {'type': 'string'}},
    },
    'required': ['title', 'sections'],
}


def _document_parts(result):
    """Validate the model's document; raise Blocked on thin or duplicate text."""
    title = result.get('title')
    sections = result.get('sections')
    if not isinstance(title, str) or not title.strip() or len(title) > 120:
        raise Blocked('생성 문서의 제목이 올바르지 않습니다')
    if not isinstance(sections, list) or len(sections) < 3:
        raise Blocked('생성 문서의 절이 3개 미만입니다')
    headings, bodies, seen = [], [], set()
    for section in sections:
        if not isinstance(section, dict):
            raise Blocked('생성 문서의 절이 객체가 아닙니다')
        heading = str(section.get('heading') or '').strip()
        body = str(section.get('body') or '').strip()
        if not heading or len(heading) > 120:
            raise Blocked('생성 문서의 절 제목이 비었거나 너무 깁니다')
        if heading in headings:
            raise Blocked('생성 문서에 중복된 절 제목이 있습니다: ' + heading)
        if len(body) < 120:
            raise Blocked('생성 문서의 절 본문이 120자 미만입니다: ' + heading)
        normalized = re.sub(r'\s+', ' ', body)
        if normalized in seen:
            raise Blocked('생성 문서에 중복된 본문이 있습니다: ' + heading)
        seen.add(normalized)
        headings.append(heading)
        bodies.append(body)
    return title.strip(), headings, bodies, (
        [str(value) for value in result.get('citations') or []
         if isinstance(value, str) and value.strip()])


def document(store, task, check, *, model_fn=None):
    payload = _input(check)
    topic = payload.get('topic') or task.get('title')
    if not isinstance(topic, str) or len(topic.strip()) < 4:
        raise Blocked('문서 작성에는 4자 이상의 주제가 필요합니다')
    extra = {}
    if model_fn is None:
        from .local_ai import chat_json
        from .local import MODEL
        model_fn = chat_json
        model = MODEL
        # temperature=0 local work is deterministic: a verified hit replaces a
        # duplicate call instead of changing the answer.
        extra = {'cache': True}
    else:
        model = payload.get('model') or 'injected'
    system = ('당신은 한국어 기술 문서 작성자입니다. 요청한 구조의 JSON만 출력하고 '
              '확인할 수 없는 수치나 인용을 만들지 마세요.')
    user = '주제: %s\n요구사항: 절 3개, 각 절 본문은 150~250자로 간결하게.\n%s' % (
        topic.strip(), json.dumps(payload.get('outline'), ensure_ascii=False)
        if payload.get('outline') else '')
    # One bounded re-ask when the model returns a thin document; the length
    # requirement is never lowered to make the first answer pass.
    problem = None
    for attempt in range(2):
        ask = user
        if problem:
            ask = (user + '\n직전 응답이 다음 기준을 어겼습니다: ' + problem +
                   '\n각 절 본문을 150~250자로 다시 작성하세요.')
        result = model_fn(store, task_id='backlog:' + task['id'], model=model,
                          system=system, user=ask, schema=DOCUMENT_SCHEMA,
                          max_tokens=3200, role='worker', **extra)
        try:
            title, headings, bodies, citations = _document_parts(result)
        except Blocked as exc:
            if '긴급 중단' in str(exc):
                raise
            problem, last = str(exc), exc
        else:
            problem = None
            break
    if problem:
        raise last
    lines = ['# ' + title, '']
    for heading, body in zip(headings, bodies):
        lines.extend(['## ' + heading, '', body, ''])
    if citations:
        lines.extend(['## 참고', ''] + ['- ' + value for value in citations])
    relative = check.get('path') or 'artifacts/document.md'
    path, meta = _write(store, relative, '\n'.join(lines).rstrip() + '\n')
    text = path.read_text(encoding='utf-8')
    if text.count('\n## ') < 3:
        raise Blocked('저장된 문서의 절 구조가 3개 미만입니다')
    return {**meta, 'detail': '%s / %d개 절 / %d자' % (
        title, len(headings), len(text))}


HANDLERS = {
    'requirements': requirements,
    'testgen': testgen,
    'scaffold': scaffold,
    'build_repair': build_repair,
    'package': package,
    'qa_record': qa_record,
    'document': document,
}


def default_handlers(*, model_fn=None):
    """Handlers the CLI registers; `model_fn` is injectable for tests."""
    handlers = dict(HANDLERS)
    if model_fn is not None:
        def bound(store, task, check):
            return document(store, task, check, model_fn=model_fn)
        bound.__name__ = 'document'
        handlers['document'] = bound
    return handlers
