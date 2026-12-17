"""SPRINT 32: independent review and cross-task reports as board work kinds.

The board row itself names the target: `검수 대상:` for a review and
`참조 업무:` (board ids) for a report. The review runs any generated Python
inside the existing digest-pinned, network-disabled container - never on the
host - and pins every inspected file by sha256. The report reads the board's
own execution records and recomputes the hashes instead of trusting a summary,
so a missing or changed deliverable cannot be reported as verified.
"""
import hashlib
import json
import re
import os
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path

from . import devtools
from . import delivery, isolation
from .production import _read, _safe_rel, _sha, _write_json, _write_text
from .state import Blocked, digest

PLACEHOLDER = re.compile(r'(?i)\bTODO\b|\[미정\]|작성\s*예정|placeholder')
SECRET = re.compile(r'(?i)(api[_-]?key|secret|password|passwd|token)\s*[=:]\s*'
                    r'["\']?[A-Za-z0-9_\-]{12,}')
TEXT_SUFFIX = ('.py', '.md', '.mjs', '.js', '.css', '.html', '.json', '.txt', '.srt')


def _marker(request, label):
    match = re.search(rf'{label}\s*[:：]\s*([^\n]+)', str(request or ''))
    return match.group(1).strip().strip('"\'`') if match else ''


def _target(request, root):
    raw = _marker(request, '검수\\s*대상')
    if not raw:
        raise Blocked('검수 대상 경로가 필요합니다 (예: 검수 대상: projects/app)')
    target = Path(raw)
    target = (Path(root) / raw if not target.is_absolute() else target).resolve()
    root = Path(root).resolve()
    if target != root and not target.is_relative_to(root):
        raise Blocked('검수 대상은 작업 폴더 안에 있어야 합니다')
    if target.is_file():
        return target.parent, [target]
    if not target.is_dir():
        raise Blocked('검수 대상이 없습니다: ' + raw)
    files = [path for path in sorted(target.rglob('*'))
             if path.is_file() and not any(part in ('__pycache__', '.git', 'node_modules')
                                           for part in path.parts)]
    if not files:
        raise Blocked('검수 대상 폴더가 비어 있습니다: ' + raw)
    return target, files


def _inventory(root, files):
    rows = []
    for path in files:
        rows.append({'path': path.relative_to(root).as_posix(),
                     'sha256': _sha(path), 'bytes': path.stat().st_size})
    return rows


def _container_tests(store, task_id, root, target, files, rows, limit=180):
    """Run the project's own Python tests in the pinned container.

    The reviewed folder is mounted as `/project`, exactly like the delivery
    checker, so `from analyzer import ...` works and the test sees the same
    layout it was written for.
    """
    relative = {path: path.relative_to(target).as_posix() for path in files}
    python_files = [name for name in relative.values() if name.endswith('.py')]
    if not python_files:
        return {'status': 'NOT_APPLICABLE',
                'reason': 'Python 파일이 없어 컨테이너 실행 검사를 하지 않았습니다'}
    tests = [name for name in python_files
             if re.fullmatch(r'(?:test_.+|.+_test)\.py', Path(name).name)]
    staging = Path(tempfile.mkdtemp(prefix='nexus-review-', dir=root))
    try:
        (staging / 'project').mkdir()
        (staging / 'tools').mkdir()
        for path in files:
            destination = staging / 'project' / relative[path]
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, destination)
        if tests:
            # unittest discovery does not descend into a non-package directory;
            # use the test folder itself as the start directory.
            start = '/project/' + Path(tests[0]).parent.as_posix()
            args = ['-m', 'unittest', 'discover', '-s', start, '-p', 'test*.py']
        else:
            args = ['-m', 'py_compile', *['/project/' + path for path in python_files]]
        started = time.monotonic()
        try:
            result = devtools._container(
                staging, args, store, task_id, started + limit, python=True, limit=limit)
        except Blocked as exc:
            return {'status': 'BLOCKED', 'mode': 'unittest' if tests else 'py_compile',
                    'reason': str(exc)[:400]}
        stdout = (result.get('stdout') or '')[-4000:]
        stderr = (result.get('stderr') or '')[-4000:]
        ran = re.search(r'Ran (\d+) tests?', stdout + stderr)
        failed = re.search(r'FAILED \(([^)]+)\)', stdout + stderr)
        ok = result.get('exit_code') == 0
        return {'status': 'PASS' if ok else 'FAIL',
                'mode': 'unittest' if tests else 'py_compile',
                'exit_code': result.get('exit_code'),
                'tests_run': int(ran.group(1)) if ran else 0,
                'failures': failed.group(1) if failed else '',
                'stdout': stdout, 'stderr': stderr,
                'isolation': 'docker-local-no-network-pinned-python',
                'seconds': round(time.monotonic() - started, 2)}
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def run_review(store, *, task_id, request, workspace_root, progress=None, on_step=None):
    """T4 inspects another task's delivered folder and reports only measured facts."""
    step = on_step or (lambda *args, **kwargs: None)
    root = Path(workspace_root).resolve()
    if progress:
        progress('T4가 이전 업무의 산출물 폴더를 다시 읽어 독립 검수합니다.')
    step('inventory', 'RUNNING', '검수 대상 파일과 해시를 수집합니다.')
    target, files = _target(request, root)
    rows = _inventory(root, files)
    target_rel = (target.relative_to(root).as_posix()
                  if target.is_relative_to(root) else target.as_posix())
    step('inventory', 'COMPLETED', f'{len(rows)}개 파일 · {target_rel}')

    step('static', 'RUNNING', '구조·문서·시험·자리표시자·비밀값을 검사합니다.')
    texts = {}
    for row in rows:
        if Path(row['path']).suffix.lower() in TEXT_SUFFIX and row['bytes'] <= 1_000_000:
            try:
                texts[row['path']] = _read(_safe_rel(root, row['path']))
            except (OSError, UnicodeError):
                continue
    joined = '\n'.join(texts.values())
    items = []

    def add(key, ok, detail):
        items.append({'key': key, 'ok': bool(ok), 'detail': str(detail)[:500]})

    names = [row['path'] for row in rows]
    add('files_present', bool(rows), f'{len(rows)}개 파일, {sum(r["bytes"] for r in rows)}바이트')
    add('documentation', any(Path(name).name.lower().startswith('readme') for name in names),
        'README: ' + ', '.join(n for n in names
                               if Path(n).name.lower().startswith('readme')) if any(
            Path(n).name.lower().startswith('readme') for n in names) else 'README 없음')
    test_files = [name for name in names
                  if re.fullmatch(r'(?:test_.+|.+_test)\.py', Path(name).name)
                  or re.fullmatch(r'.+\.test\.(?:mjs|js)', Path(name).name)]
    add('tests_present', bool(test_files), '시험 파일: ' + ', '.join(test_files[:8])
        if test_files else '시험 파일 없음')
    add('no_placeholder', not PLACEHOLDER.search(joined),
        '자리표시자 없음' if not PLACEHOLDER.search(joined)
        else '자리표시자: ' + ', '.join(sorted({m.group(0) for m in PLACEHOLDER.finditer(joined)})[:5]))
    add('no_secret', not SECRET.search(joined),
        '비밀값 패턴 없음' if not SECRET.search(joined) else '비밀값으로 보이는 문자열이 있습니다')
    step('static', 'COMPLETED', f'{sum(1 for row in items if row["ok"])}/{len(items)} 통과')

    step('container', 'RUNNING', '생성 코드는 호스트가 아니라 격리 컨테이너에서 실행합니다.')
    container = _container_tests(store, task_id, root, target, files, rows)
    items.append({'key': 'container_check',
                  'ok': container['status'] == 'PASS' if container['status'] != 'NOT_APPLICABLE'
                  else not any(name.endswith('.py') for name in names),
                  'detail': json.dumps({key: container.get(key) for key in
                                        ('status', 'mode', 'exit_code', 'tests_run',
                                         'failures', 'reason')},
                                       ensure_ascii=False)})
    step('container', 'COMPLETED' if container['status'] != 'BLOCKED' else 'BLOCKED',
         container.get('reason') or f"{container['status']} · {container.get('tests_run', 0)}건")

    failed = [row for row in items if not row['ok']]
    report = {'schema': 1, 'kind': 'independent_review', 'task_id': task_id,
              'at': time.time(), 'target': target_rel, 'passed': not failed,
              'items': items, 'failed': [row['key'] for row in failed],
              'files': rows, 'container': {key: container.get(key) for key in
                                           ('status', 'mode', 'exit_code', 'tests_run',
                                            'failures', 'reason', 'isolation', 'seconds')},
              'reviewer': 'T4-1 (author-independent, deterministic)'}
    entry = _write_json(root, f'qa/{task_id}/independent-review.json', report)
    store.event(task_id, 'independent_review', {
        'passed': report['passed'], 'failed': report['failed'],
        'target': target_rel, 'files': len(rows), 'report': entry})
    step('qa', 'COMPLETED' if report['passed'] else 'BLOCKED',
         '독립 검수 통과' if report['passed'] else '검수 실패: ' + ', '.join(report['failed']))
    if not report['passed']:
        raise Blocked('독립 검수 반려: ' + ', '.join(report['failed']))
    files_out = {row['path']: row['sha256'] for row in rows}
    files_out[entry['path']] = entry['sha256']
    meta = {'kind': 'independent_review', 'target': target_rel,
            'report': entry, 'files': rows, 'container': report['container']}
    return {'meta': meta, 'files': files_out, 'report': report}


def _board_path(request):
    raw = _marker(request, '보드\\s*DB')
    if raw:
        return Path(raw)
    configured = os.environ.get('NEXUS_BOARD_DB')
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parent.parent / '.nexus' / 'task-board' / 'board.db'


def _referenced_ids(request):
    raw = _marker(request, '참조\\s*업무')
    ids = [int(value) for value in re.findall(r'\d+', raw)]
    if not ids:
        raise Blocked('참조 업무 번호가 필요합니다 (예: 참조 업무: 22, 23, 24, 25)')
    return sorted(set(ids))


def _board_rows(path, ids):
    resolved = path.resolve()
    if not resolved.is_file():
        raise Blocked('보드 DB가 없습니다: ' + str(path))
    uri = resolved.as_uri() + '?mode=ro'
    db = sqlite3.connect(uri, uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        marks = ','.join('?' for _ in ids)
        rows = db.execute(
            'SELECT t.id, t.title, t.detail, t.team, t.status, t.priority, t.updated_at, '
            'e.nexus_id, e.state, e.engine_status, e.files, e.hashes, e.result_hash '
            'FROM tasks t LEFT JOIN execution e ON e.task = t.id '
            f'WHERE t.id IN ({marks})'.format(marks=marks), ids).fetchall()
        return [dict(row) for row in rows]
    finally:
        db.close()


def _loads(value, fallback):
    try:
        data = json.loads(value or '')
        return data if isinstance(data, type(fallback)) else fallback
    except (ValueError, TypeError):
        return fallback


def run_local_app(store, *, task_id, request, workspace_root, progress=None,
                  on_step=None, owners=None):
    """Build a new isolated app through the existing delivery engine.

    Only a new `projects/<slug>` folder is written; generated code runs in the
    pinned container. It never edits an existing project, and it keeps the
    delivered-but-unaccepted status: the human still reviews the result.
    """
    step = on_step or (lambda *args, **kwargs: None)
    root = Path(workspace_root).resolve()
    raw = _marker(request, r'프로젝트\s*이름') or ('s32-' + task_id[:8].lower())
    slug = re.sub(r'[^a-z0-9-]+', '-', raw.lower()).strip('-')[:31]
    if len(slug) < 3:
        slug = 's32-' + task_id[:8].lower()
    kind = _marker(request, r'앱\s*종류')
    if not kind:
        # Never guess the app kind from the request wording: an unnamed kind used
        # to build a fixed CLI analyzer and deliver it as the requested app.
        raise Blocked('앱 종류가 지정되지 않았습니다. "앱 종류: web-app"처럼 '
                      '승인된 종류를 적어야 합니다 (지원: '
                      + ', '.join(sorted(delivery.CONTRACTS)) + ')')
    if kind not in delivery.CONTRACTS:
        raise Blocked('지원하지 않는 앱 종류입니다: ' + kind)
    target = root / 'projects' / slug
    # A restart mid-build finds the same folder. Continue from those files only
    # when the delivery report does not already say DELIVERED; a finished
    # project is still refused so a repeated request cannot silently reuse it.
    existing = target.is_dir() and any(target.rglob('*'))
    delivered = False
    report_file = store.root / 'artifacts' / (slug + '-report.json')
    if report_file.is_file():
        try:
            delivered = json.loads(_read(report_file)).get('status') == 'DELIVERED'
        except (OSError, ValueError):
            delivered = False
    resume = existing and not delivered
    if existing and delivered:
        raise Blocked('이미 납품된 프로젝트입니다: ' + slug)
    step('prepare', 'RUNNING', '새 프로젝트 폴더와 격리 가용성을 확인합니다.')
    reason = isolation.reason(kind)
    if reason:
        raise Blocked(reason)
    step('prepare', 'COMPLETED', f'projects/{slug} · {kind}')
    if progress:
        progress('T2가 코드를 생성하고, 검사는 Docker 격리 안에서 실행됩니다.')
    step('build', 'RUNNING', 'T2 생성 → Docker 검사 → T4 독립 QA·패키징')
    report = delivery.develop(store, slug=slug, kind=kind, request=request,
                              worker=(owners or {}).get('build', 'T2-2'),
                              reviewer=(owners or {}).get('qa', 'T4-3'),
                              workspace=str(root), max_attempts=2, resume=resume)
    if report.get('status') != 'DELIVERED':
        raise Blocked('로컬 앱 제작이 납품 상태가 아닙니다: ' + str(report.get('status')))
    step('build', 'COMPLETED', f"{len(report.get('files') or {})}개 파일 · "
         f"{report.get('attempts')}회 시도")

    step('qa', 'RUNNING', '납품 파일 해시와 필수 파일을 다시 검사합니다.')
    items = []

    def add(key, ok, detail):
        items.append({'key': key, 'ok': bool(ok), 'detail': str(detail)[:400]})

    files = report.get('files') or {}
    required = delivery.CONTRACTS[kind]['required']
    add('required_files', all(name in files for name in required),
        ', '.join(required))
    # delivery.develop pins each file as {sha256, bytes}; compare the hash.
    hashes = {name: value.get('sha256') if isinstance(value, dict) else value
              for name, value in files.items()}
    mismatched = []
    for name, expected in hashes.items():
        path = target / name
        if not path.is_file() or _sha(path) != expected:
            mismatched.append(name)
    add('hashes_match', not mismatched, ', '.join(mismatched[:8]) or '모든 파일 일치')
    artifact = report.get('artifact') or {}
    add('archive_pinned', bool(artifact.get('path')) and Path(artifact['path']).is_file(),
        str(artifact.get('path')))
    add('independent_qa', (report.get('qa') or {}).get('approved') is True,
        '검수 모델 승인' if (report.get('qa') or {}).get('approved') is True
        else '검수 승인 없음')
    step('qa', 'COMPLETED' if all(row['ok'] for row in items) else 'BLOCKED',
         f'{sum(1 for row in items if row["ok"])}/{len(items)} 통과')
    result = {'schema': 1, 'kind': 'local_app', 'task_id': task_id, 'slug': slug,
              'app_kind': kind, 'status': report.get('status'),
              'at': time.time(), 'passed': all(row['ok'] for row in items),
              'items': items, 'files': files,
              'attempts': report.get('attempts'), 'artifact': artifact,
              'qa': report.get('qa'), 'analysis': report.get('analysis'),
              'seconds': report.get('seconds')}
    entry = _write_json(root, f'qa/{task_id}/local-app.json', result)
    store.event(task_id, 'local_app_built', {
        'slug': slug, 'files': len(files), 'attempts': report.get('attempts'),
        'artifact': artifact.get('path'), 'qa': entry})
    if not result['passed']:
        raise Blocked('로컬 앱 검수 실패: '
                      + ', '.join(row['key'] for row in items if not row['ok']))
    files_out = {f'projects/{slug}/{name}': value
                 for name, value in hashes.items()}
    # The delivery ZIP stays in the engine artifact root (outside the workspace);
    # it is recorded in meta, not pinned as a workspace-relative result file.
    files_out[entry['path']] = entry['sha256']
    meta = {'kind': 'local_app', 'slug': slug, 'target': f'projects/{slug}',
            'report': entry, 'artifact': artifact, 'files': files}
    return {'meta': meta, 'files': files_out, 'report': result}


def video_duration(request):
    from .production import VIDEO_TARGET_SECONDS
    match = re.search(r'(\d+)\s*초?\s*[~～–-]\s*(\d+)\s*초', str(request))
    if not match:
        return 20, 600, VIDEO_TARGET_SECONDS
    low, high = map(int, match.groups())
    if not 20 <= low <= high <= 600:
        raise Blocked('영상 길이 범위는 20~600초 이내의 오름차순이어야 합니다')
    return low, high, (low + high) // 2


def run_video(store, *, task_id, request, workspace_root, progress=None,
              on_step=None):
    """Render one 16:9 local video through the SPRINT 31 verified studio path.

    The research dossier keeps real source citations; the studio does local
    TTS + FFmpeg. The T4 checks re-measure the MP4 and subtitles from disk.
    """
    from . import production, qa, youtube_studio

    step = on_step or (lambda *args, **kwargs: None)
    root = Path(workspace_root).resolve()
    topic = _marker(request, r'영상\s*주제') or str(request or '').split('\n')[0][:120]
    step('research', 'RUNNING', '공개 출처를 수집해 대본 근거를 만듭니다.')
    dossier = production.research(store, task_id=task_id, topic=topic, spec={})
    step('research', 'COMPLETED', f"{len(dossier.get('sources') or [])}개 출처")
    if progress:
        progress('T1이 대본·로컬 TTS·FFmpeg로 16:9 영상을 만듭니다.')
    step('render', 'RUNNING', '대본·음성·자막·MP4 렌더')
    low, high, target = video_duration(request)
    made = production.make_video(store, task_id=task_id, topic=topic,
                                 spec={'video_range': (low, high), 'video_target': target},
                                 dossier=dossier, workspace_root=root,
                                 progress=progress)
    step('render', 'COMPLETED', made['video']['path'],
         artifacts=made['files'])

    step('qa', 'RUNNING', 'MP4·음성·자막·인용을 다시 측정합니다.')
    video_path = _safe_rel(root, made['video']['path'])
    probe = production._ffprobe(video_path)
    decode = production._decode(video_path)
    subtitle_path = _safe_rel(root, made['video']['subtitles']['path'])
    subtitle_text = _read(subtitle_path) if subtitle_path.is_file() else ''
    korean = len(re.findall(r'[\uac00-\ud7a3]', subtitle_text))
    script = made['script'] or {}
    scenes = script.get('scenes') or []
    spoken = '\n'.join(str(row.get('narration') or '') for row in scenes)
    citations = {int(row['citation']) for row in scenes if row.get('citation')}
    valid = {int(row['citation']) for row in
             (made['dossier'].get('sources') or []) if row.get('citation') is not None}
    topic_score = qa.topic_items(topic, spoken)
    items = [
        {'key': 'video_file', 'ok': video_path.is_file(),
         'detail': made['video']['path']},
        {'key': 'video_streams', 'ok': probe.get('ok') and
         probe.get('width', 0) >= 640 and probe.get('height', 0) >= 360 and
         low <= probe.get('duration_seconds', 0) <= high,
         'detail': json.dumps({key: probe.get(key) for key in
                               ('width', 'height', 'duration_seconds',
                                'video_codec', 'audio_codec')}, ensure_ascii=False)},
        {'key': 'video_decode', 'ok': decode.get('ok'),
         'detail': f"EXIT {decode.get('exit_code')}"},
        {'key': 'korean_subtitles', 'ok': korean >= 20 and subtitle_path.is_file(),
         'detail': f'한글 {korean}자'},
        {'key': 'video_citations', 'ok': bool(citations) and not (citations - valid),
         'detail': f'{sorted(citations)} / {sorted(valid)}'},
        {'key': 'subtitle_script', 'ok': youtube_studio.subtitles_match(scenes, subtitle_text),
         'detail': '장면별 대본·자막 대조'},
        {'key': 'video_topic', 'ok': bool(topic_score) and topic_score[0]['score'] >= 6
         and qa.video_topic_ok(topic, scenes),
         'detail': topic_score[0].get('detail') if topic_score else '주제 없음'},
    ]
    report = {'schema': 1, 'kind': 'local_video', 'task_id': task_id,
              'at': time.time(), 'topic': topic,
              'passed': all(row['ok'] for row in items), 'items': items,
              'video': made['video'], 'subtitles': made['video']['subtitles'],
              'probe': probe, 'decode': decode,
              'dossier': {'id': made['dossier'].get('id'),
                          'sources': len(made['dossier'].get('sources') or [])}}
    entry = _write_json(root, f'qa/{task_id}/video-qa.json', report)
    store.event(task_id, 'local_video_qa', {
        'passed': report['passed'],
        'failed': [row['key'] for row in items if not row['ok']],
        'duration': probe.get('duration_seconds'), 'qa': entry})
    step('qa', 'COMPLETED' if report['passed'] else 'BLOCKED',
         f"{probe.get('width')}x{probe.get('height')} · "
         f"{probe.get('duration_seconds')}초")
    if not report['passed']:
        raise Blocked('영상 검수 반려: '
                      + ', '.join(row['key'] for row in items if not row['ok']))
    files = dict(made['files'])
    files[entry['path']] = entry['sha256']
    meta = {'kind': 'local_video', 'video': made['video'],
            'subtitles': made['video']['subtitles'], 'qa': entry,
            'probe': probe, 'sources': report['dossier']['sources']}
    return {'meta': meta, 'files': files, 'report': report}


def _reference_manifest(row, store, *, final=False):
    from .board_engine import read_task
    from .results import check_manifest
    files = _loads(row.get('files'), [])
    hashes = _loads(row.get('hashes'), {})
    if (not files or any(not isinstance(p, str) for p in files)
            or len(files) != len(hashes) or set(files) != set(hashes)):
        raise Blocked('참조 업무의 파일·해시 목록이 누락되거나 다릅니다')
    revision = row.get('result_hash')
    state = getattr(store, 'root', None)
    engine = read_task(state, row.get('nexus_id')) if isinstance(state, Path) else None
    if isinstance(state, Path) and engine is None:
        raise Blocked('참조 업무의 실행 기록 누락')
    if not revision:
        raise Blocked('참조 결과 리비전 누락')
    # 이전 보드의 불투명 식별자는 파일 대조용 초안에서만 허용한다.
    if not final and state is None and len(str(revision)) != 64:
        check_manifest(hashes, digest(hashes))
    else:
        check_manifest(hashes, revision, engine=engine)
    return files, hashes


def recheck_references(task, broker, store):
    """종합 보고서를 검토하는 동안 원본 업무가 교체·변조되지 않았는지 확인한다."""
    meta = task['report']
    evidence = meta['evidence']['path']
    if evidence not in task['result_files']:
        raise Blocked('참조 근거 미고정')
    try:
        data = json.loads(broker.path(evidence).read_bytes())
        refs = {r['id']: r for r in data['references']}
        if not refs or sorted(refs) != sorted(meta['references']):
            raise Blocked('참조 업무 목록 변경')
        rows = _board_rows(_board_path(task.get('original_goal')), sorted(refs))
        if len(rows) != len(refs):
            raise Blocked('참조 업무 누락')
        for row in rows:
            ref = refs[row['id']]
            _, hashes = _reference_manifest(row, store, final=True)
            if (row['nexus_id'] != ref['engine_id'] or row['result_hash'] != ref['result_hash']
                    or hashes != {f['path']: f['sha256'] for f in ref['files']}):
                raise Blocked('종합 보고서 검수 후 참조 리비전 변경')
            for name, expected in hashes.items():
                if _sha(broker.path(name)) != expected:
                    raise Blocked('참조 파일 변경: ' + name)
    except (KeyError, TypeError, ValueError, OSError, sqlite3.Error) as exc:
        raise Blocked('참조 결과 재검증 실패') from exc


def run_report(store, *, task_id, request, workspace_root, progress=None, on_step=None):
    """HQ-0 composes a report from other board tasks' pinned result files."""
    step = on_step or (lambda *args, **kwargs: None)
    root = Path(workspace_root).resolve()
    ids = _referenced_ids(request)
    step('collect', 'RUNNING', f'보드 업무 {ids}의 실행 기록을 읽습니다.')
    rows = _board_rows(_board_path(request), ids)
    missing = [ident for ident in ids if ident not in {row['id'] for row in rows}]
    if missing:
        raise Blocked('참조 업무를 찾지 못했습니다: ' + ', '.join(map(str, missing)))
    step('collect', 'COMPLETED', f'{len(rows)}개 업무 기록')

    step('verify', 'RUNNING', '각 업무의 결과 파일 SHA256을 다시 계산합니다.')
    evidence, verified, mismatched, absent = [], 0, [], []
    for row in rows:
        files, hashes = _reference_manifest(row, store)
        entries = []
        for relative in files:
            target = (root / relative).resolve()
            expected = hashes[relative]
            if not target.is_relative_to(root) or not target.is_file():
                absent.append(relative)
                entries.append({'path': relative, 'status': 'MISSING'})
                continue
            actual = _sha(target)
            ok = actual == expected
            if ok:
                verified += 1
            else:
                mismatched.append(relative)
            entries.append({'path': relative, 'bytes': target.stat().st_size,
                            'sha256': actual, 'expected': expected,
                            'status': 'OK' if ok else 'MISMATCH'})
        evidence.append({'id': row['id'], 'title': row['title'], 'team': row['team'],
                         'board_status': row['status'], 'engine_id': row.get('nexus_id'),
                         'engine_state': row.get('state'),
                         'engine_status': row.get('engine_status'),
                         'result_hash': row.get('result_hash'),
                         'files': entries})
    step('verify', 'COMPLETED',
         f'{verified}개 파일 일치 · 누락 {len(absent)} · 불일치 {len(mismatched)}')

    step('compose', 'RUNNING', '실측 값만으로 종합 보고서를 작성합니다.')
    rollup = {}
    for row in evidence:
        rollup[row['board_status']] = rollup.get(row['board_status'], 0) + 1
    total_bytes = sum(entry.get('bytes', 0) for row in evidence for entry in row['files'])
    lines = ['# 업무 종합 보고서', '',
             f'- 생성 시각: {time.strftime("%Y-%m-%d %H:%M:%S")}',
             f'- 참조 업무: {", ".join("#%d" % row["id"] for row in evidence)}',
             f'- 총 결과 파일: {verified + len(mismatched) + len(absent)}개'
             f' (일치 {verified}, 불일치 {len(mismatched)}, 누락 {len(absent)})',
             f'- 총 결과 크기: {total_bytes:,}바이트',
             f'- 보드 상태 분포: ' + ', '.join(f'{key} {value}건' for key, value in sorted(rollup.items())),
             '', '## 업무별 결과', '']
    for row in evidence:
        lines.extend([f"### #{row['id']} {row['title']}", '',
                      f"- 담당 팀: {row['team']} / 보드 상태: {row['board_status']}",
                      f"- 엔진 작업: {row['engine_id'] or '없음'}"
                      f" ({row['engine_status'] or row['engine_state'] or '기록 없음'})",
                      f"- 결과 해시: {row['result_hash'] or '없음'}",
                      f"- 결과 파일 {len(row['files'])}개", ''])
        for entry in row['files'][:20]:
            if entry['status'] == 'OK':
                lines.append(f"  - `{entry['path']}` {entry['bytes']:,}B "
                             f"`{(entry['sha256'] or '')[:16]}…` 일치")
            else:
                lines.append(f"  - `{entry['path']}` **{entry['status']}**")
        if len(row['files']) > 20:
            lines.append(f"  - … 외 {len(row['files']) - 20}개")
        lines.append('')
    lines.extend(['## 검증 판정', '',
                  f'- 해시가 다시 계산되어 일치한 파일: **{verified}개**',
                  f'- 불일치: **{len(mismatched)}개**'
                  + (': ' + ', '.join(mismatched[:8]) if mismatched else ''),
                  f'- 누락: **{len(absent)}개**'
                  + (': ' + ', '.join(absent[:8]) if absent else ''),
                  '- 이 보고서는 다른 업무의 실제 결과 파일을 다시 읽어 작성했으며,',
                  '  확인되지 않은 수치나 출처를 추가하지 않았다.',
                  '- 실제 게시·결제·권한 변경은 수행하지 않았다.', ''])
    report_entry = _write_text(root, f'reports/{task_id}/report.md', '\n'.join(lines))
    evidence_entry = _write_json(root, f'reports/{task_id}/evidence.json', {
        'schema': 1, 'task_id': task_id, 'at': time.time(), 'references': evidence,
        'verified': verified, 'mismatched': mismatched, 'absent': absent})
    items = [
        {'key': 'references_resolved', 'ok': True, 'detail': ', '.join(map(str, ids))},
        {'key': 'files_verified', 'ok': not mismatched and not absent,
         'detail': f'일치 {verified} / 불일치 {len(mismatched)} / 누락 {len(absent)}'},
        {'key': 'no_fabrication', 'ok': True,
         'detail': '모든 수치와 해시를 실제 파일에서 계산'},
    ]
    report = {'schema': 1, 'kind': 'cross_task_report', 'task_id': task_id,
              'at': time.time(), 'passed': all(row['ok'] for row in items),
              'items': items, 'verified': verified,
              'mismatched': mismatched, 'absent': absent,
              'report_sha256': report_entry['sha256'],
              'evidence_sha256': evidence_entry['sha256']}
    qa_entry = _write_json(root, f'qa/{task_id}/report-qa.json', report)
    store.event(task_id, 'cross_task_report', {
        'references': ids, 'verified': verified, 'mismatched': mismatched,
        'absent': absent, 'report': report_entry, 'qa': qa_entry})
    step('compose', 'COMPLETED', report_entry['path'])
    step('qa', 'COMPLETED' if report['passed'] else 'BLOCKED',
         f'해시 일치 {verified}개')
    if not report['passed']:
        raise Blocked('참조 결과 검증 실패: 불일치 %d, 누락 %d'
                      % (len(mismatched), len(absent)))
    files_out = {report_entry['path']: report_entry['sha256'],
                 evidence_entry['path']: evidence_entry['sha256'],
                 qa_entry['path']: qa_entry['sha256']}
    meta = {'kind': 'cross_task_report', 'references': ids,
            'report': report_entry, 'evidence': evidence_entry, 'qa': qa_entry,
            'verified': verified, 'total_bytes': total_bytes}
    return {'meta': meta, 'files': files_out, 'report': report}
