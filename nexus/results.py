"""Record verified results that were produced outside a board delivery run.

The board only shows what the engine's task really holds. An audited delivery
can finish in an explicit run (or a revision can be written later), leaving the
engine task describing an older attempt; the board would then keep the stale
column. This module re-proves the artifact against its own report and the ZIP
before recording it on the task.

It never marks a task COMPLETED: delivery success and the user's final approval
are different states, and only the existing Coordinator acceptance may complete
a task.
"""
import hashlib
import json
import time
import zipfile
from pathlib import Path

from . import delivery
from .state import Blocked, digest

def child_revision(task):
    return digest({'task': task['id'], 'step': 'blog', 'files': task['result_files']})


def collaboration_preview(ident, execution, engine, workspace):
    """중단된 협업에서 완료된 T3 단계만 읽는다. 승인용 상위 해시는 만들지 않는다."""
    wf = engine.get('workforce') or {}
    blog = engine.get('blog') or {}
    files = execution['hashes']
    steps = [r for r in wf.get('steps', []) if r.get('id') == 'blog']
    if (engine.get('id') != execution.get('nexus_id') or engine.get('board_task') != ident
            or execution.get('engine_status') != engine.get('status')
            or engine.get('status') not in ('BLOCKED', 'FAILED')
            or engine.get('result_hash') is not None or engine.get('superseded_by')
            or files != engine.get('result_files') or wf.get('kind') != 'collaboration'
            or len(steps) != 1 or steps[0].get('status') != 'COMPLETED'):
        raise Blocked('협업 하위 원고 소유 업무 또는 단계 불일치')
    revision = child_revision(engine)
    draft, article = blog.get('draft'), blog.get('artifact')
    if not draft or not article or not draft.endswith('.json') or not blog.get('review'):
        raise Blocked('원고 검수·초안 기록 누락')
    preview = draft[:-5] + '.html'
    if len(files) != 3 or set(files) != {draft, article, preview}:
        raise Blocked('원고 파일 범위 불일치')
    pins = steps[0].get('artifacts')
    # 구버전은 MD와 JSON만 단계에 고정했다. HTML도 엔진과 보드 양쪽에 있어야 한다.
    legacy = {key: files[key] for key in (draft, article)}
    if 'output_revision' in blog:
        if blog['output_revision'] != revision or pins != files:
            raise Blocked('하위 리비전 불일치')
    elif pins != legacy:
        raise Blocked('기존 하위 단계 근거 불일치')
    check_manifest(files, digest(files))
    try:
        for name, expected in files.items():
            path = _workspace_file(workspace, name)
            if not path.is_file() or sha256_file(path) != expected:
                raise Blocked('협업 원고 파일 누락 또는 변경')
        source = _load_json(_workspace_file(workspace, draft))
    except OSError as exc:
        raise Blocked('원고 파일 읽기 실패') from exc
    if (not isinstance(source, dict) or source.get('task_id') != engine['id']
            or source.get('project_id') != engine['id'] or source.get('team') != 'T3'
            or source.get('qa_review_id') != blog['review']):
        raise Blocked('초안의 소유 업무·검수 기록 불일치')
    return {'step': 'blog', 'owner_task': engine['id'], 'revision': revision, 'preview_only': True}


def check_manifest(files, revision, *, engine=None):
    """전문팀 원본 바이트 목록 또는 기존 계획 결합 리비전을 검사한다."""
    if not isinstance(files, dict) or not files or any(
            not isinstance(name, str) or not name or not isinstance(value, str)
            or len(value) != 64 or any(c not in '0123456789abcdef' for c in value)
            for name, value in files.items()):
        raise Blocked('결과 파일 SHA256이 없거나 잘못됐습니다')
    if engine is not None and (files != engine.get('result_files')
                               or revision != engine.get('result_hash')
                               or engine.get('superseded_by')):
        raise Blocked('엔진과 보드의 결과 리비전이 다릅니다')
    expected = digest(files)
    if engine and engine.get('plan_hash') and (
            engine.get('kind') == 'project' or engine.get('result_history')
            or engine.get('delivery_kind')):
        expected = digest({'plan': engine['plan_hash'], 'files': files})
    if revision != expected:
        raise Blocked('결과 파일 목록과 리비전이 다릅니다')


# A revision is only adopted when its own checker passed every check. The
# score is the checker's own percentage, not a model's self-assessment.
MIN_SCORE = 90.0


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise Blocked('보고서를 읽을 수 없습니다: ' + str(path)) from exc


def _workspace_file(workspace, name):
    """Resolve a reported file inside the task workspace, never outside it."""
    root = Path(workspace).resolve()
    target = (root / name).resolve()
    if not target.is_relative_to(root):
        raise Blocked('납품 파일 경로가 작업 폴더를 벗어났습니다: ' + name)
    return target


def _verify_delivery(task, report, archive):
    """Prove the artifact, the report and the source files agree."""
    kind = task.get('delivery_kind')
    if kind not in delivery.CONTRACTS:
        raise Blocked('납품 계약이 없는 작업입니다')
    if report.get('status') != 'DELIVERED':
        raise Blocked('납품 상태가 DELIVERED가 아닙니다: ' + str(report.get('status')))
    if report.get('kind') != kind:
        raise Blocked('보고서의 납품 종류가 작업과 다릅니다')
    qa = report.get('qa') or {}
    if qa.get('approved') is not True:
        raise Blocked('독립 QA 승인 기록이 없습니다')
    acceptance = report.get('qa_acceptance') or {}
    checks = [row for row in acceptance.get('checks') or [] if isinstance(row, dict)]
    if not checks:
        raise Blocked('인수 검사 기록이 없습니다')
    failed = [row.get('name') for row in checks if row.get('ok') is not True]
    if failed:
        raise Blocked('실패한 인수 검사가 남아 있습니다: ' + ', '.join(map(str, failed)))
    declared = report.get('files') or {}
    files = {name: (row.get('sha256') if isinstance(row, dict) else row)
             for name, row in declared.items()}
    if not files or any(not isinstance(sha, str) or len(sha) != 64
                        for sha in files.values()):
        raise Blocked('납품 파일 해시 목록이 올바르지 않습니다')
    if acceptance.get('sha256') != digest(files):
        raise Blocked('검사한 소스 해시와 납품 파일 목록이 다릅니다')
    for name, sha in files.items():
        path = _workspace_file(task['workspace'], name)
        if not path.is_file():
            raise Blocked('납품 파일이 없습니다: ' + name)
        if sha256_file(path) != sha:
            raise Blocked('납품 보고서의 해시와 실제 파일이 다릅니다: ' + name)
    archive = Path(archive)
    if not archive.is_file():
        raise Blocked('납품 ZIP이 없습니다: ' + str(archive))
    artifact_sha = sha256_file(archive)
    artifact = report.get('artifact') or {}
    if artifact.get('sha256') != artifact_sha:
        raise Blocked('ZIP 해시가 납품 보고서와 다릅니다')
    if artifact.get('size') is not None and artifact['size'] != archive.stat().st_size:
        raise Blocked('ZIP 크기가 납품 보고서와 다릅니다')
    audit = {name: sha for name, sha in (report.get('report_files') or {}).items()}
    wanted = ({'manifest.json'} | {'payload/' + name for name in files}
              | {'report/' + name for name in audit})
    with zipfile.ZipFile(archive) as bundle:
        bad = bundle.testzip()
        if bad is not None:
            raise Blocked('ZIP이 손상되었습니다: ' + bad)
        entries = bundle.namelist()
        if len(entries) != len(set(entries)) or set(entries) != wanted:
            raise Blocked('ZIP 파일 목록이 보고서와 다릅니다')
        manifest = json.loads(bundle.read('manifest.json'))
        if manifest.get('files') != declared:
            raise Blocked('ZIP manifest의 해시가 보고서와 다릅니다')
        for name, sha in files.items():
            if hashlib.sha256(bundle.read('payload/' + name)).hexdigest() != sha:
                raise Blocked('ZIP 안의 소스가 보고서 해시와 다릅니다: ' + name)
        for name, sha in audit.items():
            if hashlib.sha256(bundle.read('report/' + name)).hexdigest() != sha:
                raise Blocked('ZIP 검증 보고서 해시가 다릅니다: ' + name)
        if 'report/requirements.json' in audit or 'report/requirements.json' in entries:
            requirements = json.loads(bundle.read('report/requirements.json'))
            if requirements.get('all_ok') is not True:
                raise Blocked('ZIP 요구사항 중 통과하지 않은 항목이 있습니다')
    return {'files': files, 'artifact_sha256': artifact_sha,
            'checks': checks, 'target': report.get('target')}


def adopt_delivery(store, ident, *, report_path, archive_path,
                   expected_sha256=None):
    """Record a fully verified delivery on the existing engine task.

    The task keeps its ID and its accepted plan; only the delivery record,
    result hash and review state change. It stays REVIEW_REQUIRED for a human.
    """
    task = store.task(ident)
    if not task.get('board_task'):
        raise Blocked('업무 보드와 연결되지 않은 엔진 작업입니다')
    if task.get('status') == 'COMPLETED':
        raise Blocked('이미 사용자 승인으로 완료된 작업입니다')
    if task.get('status') not in ('BLOCKED', 'REVIEW_REQUIRED', 'RUNNING', 'FAILED'):
        raise Blocked('납품을 기록할 수 있는 상태가 아닙니다: ' + str(task.get('status')))
    if task.get('accepted_plan') != task.get('plan_hash'):
        raise Blocked('승인된 계획이 없습니다. 계획을 먼저 사람이 승인해야 합니다')
    report = _load_json(report_path)
    verified = _verify_delivery(task, report, archive_path)
    if expected_sha256 and verified['artifact_sha256'] != expected_sha256:
        raise Blocked('ZIP 해시가 기준 SHA256과 다릅니다')
    files = dict(verified['files'])
    files['delivery.zip'] = verified['artifact_sha256']
    result_hash = digest({'plan': task['plan_hash'], 'files': files})
    if (task.get('status') == 'REVIEW_REQUIRED'
            and task.get('result_hash') == result_hash
            and (task.get('delivery') or {}).get('artifact', {}).get('sha256')
            == verified['artifact_sha256']):
        return {'status': 'unchanged', 'task_id': ident, 'result_hash': result_hash}
    workspace = Path(task['workspace'])
    output = _workspace_file(workspace, 'delivery.zip')
    temp = output.with_suffix('.zip.tmp')
    temp.write_bytes(Path(archive_path).read_bytes())
    temp.replace(output)
    evidence = task.setdefault('evidence', {})
    contract = delivery.CONTRACTS[task['delivery_kind']]
    evidence['project_checks'] = [
        {'kind': 'delivery_acceptance',
         'path': delivery._check_file(contract, row.get('name')),
         'name': row.get('name'), 'passed': row.get('ok') is True,
         'detail': row.get('detail')}
        for row in verified['checks']]
    evidence['project_checks'].append(
        {'kind': 'zip_manifest_sha256', 'path': 'delivery.zip', 'passed': True,
         'sha256': verified['artifact_sha256']})
    task['delivery'] = report
    task['result_files'] = files
    task['result_hash'] = result_hash
    workforce = task.get('workforce') or {}
    if workforce:
        workforce['status'] = 'COMPLETED'
        for step in workforce.get('steps') or []:
            step['status'] = 'COMPLETED'
    task['step_cursor'] = len((task.get('project_plan') or {}).get('steps') or [])
    task['status'] = 'REVIEW_REQUIRED'
    task['next_action'] = (
        '납품 ZIP과 인수 검사 %d건을 실제로 재검증해 기록했습니다. '
        'ZIP을 열어 확인한 뒤 사용자가 최종 승인해야 완료됩니다.'
        % len(verified['checks']))
    task.setdefault('delivery_history', []).append({
        'at': time.time(), 'zip': verified['artifact_sha256'],
        'files': verified['files'], 'checks': len(verified['checks']),
        'report': str(report_path), 'source': 'verified out-of-band delivery'})
    store.event(ident, 'delivery_adopted', {
        'zip': verified['artifact_sha256'], 'report': str(report_path),
        'checks': len(verified['checks']), 'files': sorted(files),
        'result_hash': result_hash})
    store.save(task)
    return {'status': 'REVIEW_REQUIRED', 'task_id': ident,
            'result_hash': result_hash, 'files': files,
            'zip_sha256': verified['artifact_sha256'],
            'checks': len(verified['checks'])}


def attach_revision(store, ident, *, files, qa, label='', note=''):
    """Attach a reviewed revision while preserving the earlier version.

    The plan's own files stay in the reviewed set, so the Coordinator's
    acceptance still recomputes them; the new files are recorded as additions.
    """
    task = store.task(ident)
    if not task.get('board_task'):
        raise Blocked('업무 보드와 연결되지 않은 엔진 작업입니다')
    if task.get('status') != 'REVIEW_REQUIRED':
        raise Blocked('검토 대기(REVIEW_REQUIRED) 상태의 작업에만 개정을 붙일 수 있습니다')
    if task.get('accepted_plan') != task.get('plan_hash'):
        raise Blocked('승인된 계획이 없습니다')
    if not isinstance(qa, dict) or qa.get('passed') is not True:
        raise Blocked('콘텐츠 품질 검사를 통과하지 않은 결과는 붙일 수 없습니다')
    checks = [row for row in qa.get('checks') or [] if isinstance(row, dict)]
    if not checks or any(row.get('ok') is not True for row in checks):
        raise Blocked('콘텐츠 품질 검사 항목이 불완전합니다')
    score = qa.get('score')
    if not isinstance(score, (int, float)) or score < MIN_SCORE:
        raise Blocked('콘텐츠 품질 점수가 기준(%.0f%%) 미만입니다: %s'
                      % (MIN_SCORE, score))
    if not files:
        raise Blocked('개정 파일이 없습니다')
    for relative in files.values():
        path = _workspace_file(task['workspace'], relative)
        if not path.is_file():
            raise Blocked('개정 파일이 없습니다: ' + str(relative))
    plan_paths = [p for step in (task.get('project_plan') or {}).get('steps', [])
                  for p in step.get('paths') or []]
    # Acceptance re-reads the reviewed texts, not the raw bytes, so the same
    # reader must produce these hashes or a correct revision would be refused
    # as "changed after review".
    from .broker import Broker
    from .project import hashes, snapshot
    broker = Broker(Path(task['workspace']), store)
    paths = sorted(set(plan_paths) | set(files.values()))
    current = hashes(snapshot(broker, paths=paths))
    missing = [name for name in paths if name not in current]
    if missing:
        raise Blocked('검토할 결과 파일을 읽지 못했습니다: ' + ', '.join(missing))
    new = {name: current[relative] for name, relative in files.items()}
    previous = dict(task.get('result_files') or {})
    base = {name: sha for name, sha in previous.items() if name in plan_paths}
    if not base:
        raise Blocked('계획 결과 파일의 기존 해시가 없습니다')
    additions = dict(task.get('result_additions') or {})
    additions.update(new)
    result_files = {**base, **additions}
    result_hash = digest({'plan': task['plan_hash'], 'files': result_files})
    history = task.setdefault('result_history', [])
    if not history:
        history.append({'version': 1, 'label': '초안',
                        'files': dict(previous),
                        'result_hash': task.get('result_hash'),
                        'qa': None, 'at': task.get('updated_at')})
    history.append({'version': len(history) + 1, 'label': label or '개정',
                    'files': dict(new), 'result_hash': result_hash,
                    'qa': {'score': score, 'passed': True,
                           'checker': qa.get('checker'),
                           'checks': len(checks)},
                    'note': note, 'at': time.time()})
    task['result_additions'] = additions
    task['result_files'] = result_files
    task['result_hash'] = result_hash
    task['content_qa'] = qa
    task.setdefault('evidence', {})['content_checks'] = checks
    task['status'] = 'REVIEW_REQUIRED'
    task['next_action'] = ('%s 개정을 품질 검사 %.1f%%와 함께 기록했습니다. '
                           '이전 판본은 result_history에 보존되어 있습니다. '
                           '사용자 검토와 최종 승인은 아직 없습니다.'
                           % (label or '새', score))
    store.event(ident, 'result_revision_attached', {
        'version': len(history), 'files': files, 'hashes': new,
        'score': score, 'result_hash': result_hash})
    store.save(task)
    return {'status': 'REVIEW_REQUIRED', 'task_id': ident, 'version': len(history),
            'result_hash': result_hash, 'files': result_files,
            'additions': additions, 'score': score}
