"""Bounded project context, reproducible checks and human-owned Git snapshots."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from .state import Blocked, digest, redact

TEXT_TYPES = {'.py', '.js', '.mjs', '.cjs', '.html', '.css', '.json', '.txt', '.svg', '.md'}
# A shared workspace keeps artifacts from earlier tasks. Loading every one of
# them as project text aborted ordinary work with '읽기 크기 제한 초과'
# (user UAT: 개발 웹사이트, 투자 보고 확인, 전체 업무 보고).
LARGE_TEXT_BYTES = 65536


class Snapshot(dict):
    """Project texts plus the paths that were too large to load as context."""

    def __init__(self, *args, skipped=()):
        super().__init__(*args)
        self.skipped = list(skipped)


def scope_paths(task):
    """Files one task may read or write: its contract and plan paths.

    A shared workspace accumulates every earlier task's files, so a step that
    walked the whole folder hit '프로젝트는 최대 100개 텍스트 파일/2MiB'.
    """
    paths = set()
    plan = task.get('project_plan') or task.get('plan') or {}
    for action in plan.get('actions') or []:
        if action.get('kind') in ('read', 'write') and isinstance(action.get('path'), str):
            paths.add(action['path'])
    for step in plan.get('steps') or []:
        paths.update(path for path in step.get('paths') or [] if isinstance(path, str))
    for path in (task.get('contract') or {}).get('paths') or []:
        paths.add(path)
    return sorted(paths)


def snapshot(broker, *, paths=None):
    """Read project texts; a file over the read limit is listed, not loaded.

    With ``paths`` only that task's files are read (bounded workspace);
    without it the whole workspace is read. The read limit itself is
    unchanged. A large stray file no longer stops the whole task; it is
    reported in ``skipped`` and a check that needs its exact text still fails
    honestly instead of being treated as a pass.
    """
    files, skipped, size = {}, [], 0
    if paths is not None:
        for name in dict.fromkeys(paths):
            target = broker.path(name)
            if not target.is_file():
                continue
            if target.stat().st_size > LARGE_TEXT_BYTES:
                skipped.append(name)
                continue
            files[name] = broker.read(name)
        return Snapshot(files, skipped=skipped)
    for directory, dirs, names in os.walk(broker.root, followlinks=False):
        dirs[:] = [name for name in dirs if not name.startswith('.') and name.lower() not in
                   ('node_modules', '__pycache__', 'nexus', 'config')]
        for name in dirs:
            broker.path((Path(directory) / name).relative_to(broker.root).as_posix())
        for name in names:
            path = Path(directory) / name
            if name.startswith('.') or path.suffix.lower() not in TEXT_TYPES:
                continue
            relative = path.relative_to(broker.root).as_posix()
            if path.stat().st_size > LARGE_TEXT_BYTES:
                skipped.append(relative)
                continue
            text = broker.read(relative)
            size += len(text.encode())
            if len(files) >= 100 or size > 2 * 1024 * 1024:
                raise Blocked('프로젝트는 최대 100개 텍스트 파일/2MiB; 별도 작업 폴더로 나누세요')
            files[relative] = text
    return Snapshot(files, skipped=skipped)


def hashes(files):
    return {name: hashlib.sha256(text.encode()).hexdigest() for name, text in files.items()}


def snapshot_hash(broker):
    return digest(hashes(snapshot(broker)))


def workspace_hashes(broker, task):
    """Context hashes and the scope they cover ('workspace' or 'task').

    The full workspace is hashed while it fits the project limit; a shared
    workspace that grew too large is hashed only over this task's own paths,
    and that narrower scope is recorded instead of silently changing meaning.
    """
    try:
        return hashes(snapshot(broker)), 'workspace'
    except Blocked:
        return hashes(snapshot(broker, paths=scope_paths(task))), 'task'


def context(broker, goal, *, paths=None):
    files = snapshot(broker, paths=paths)
    selected, size = {}, 0
    for name in sorted(files, key=lambda n: (n not in goal, n)):
        cost = len(files[name].encode()) + len(name.encode())
        if size + cost <= 3500:
            selected[name] = redact(files[name])
            size += cost
    skipped = list(getattr(files, 'skipped', []))
    return {'files': selected, 'omitted': [n for n in files if n not in selected],
            'skipped_large': skipped, 'snapshot_sha256': digest(hashes(files))}


def check_plan(broker, plan, task, *, preflight=False):
    from .broker import run_checks
    from .devtools import KINDS, run_check
    row=broker.store.db.execute('SELECT data FROM tasks WHERE id=?',(task,)).fetchone()
    recorded=json.loads(row[0]) if row else {}
    contract = recorded.get('contract') or {}
    needed = {a['path'] for a in plan.get('actions') or [] if a.get('kind') in ('read', 'write')}
    needed.update(c['path'] for c in plan.get('checks') or [])
    needed.update(contract.get('paths') or [])
    try:
        files = snapshot(broker)
    except Blocked:
        # Oversized shared workspace: check only this task's own files.
        files = snapshot(broker, paths=sorted(needed))
    if preflight:
        files.update({a['path']: a['text'] for a in plan['actions'] if a['kind'] == 'write'})
    development = {n: t for n, t in files.items() if Path(n).suffix.lower() not in ('.py', '.md')}
    team_modules = []
    checks = plan['checks']
    if broker.store.db.execute("SELECT 1 FROM events WHERE task=? AND kind='team_candidate' LIMIT 1", (task,)).fetchone():
        suites = [c for c in contract['checks'] if c['kind'] == 'node_test']
        test_paths = {c['path'] for c in suites}
        team_modules = [p for p in contract['paths'] if p not in test_paths and p.endswith(('.js', '.mjs', '.cjs'))]
        # At project handoff the coordinator rechecks each child's trusted checks.
        if not checks:
            checks = suites
    results = []
    for check in checks:
        broker.store.check_stop()
        if check['kind'] in KINDS:
            if check['kind'] == 'python_test':
                # Python checks need the implementation modules, not only the browser-oriented subset.
                results.append(run_check(check, files, broker.store, task))
            elif team_modules and check['kind'] == 'node_test':
                results.append(run_check(check, development, broker.store, task, covered_modules=team_modules))
            else:
                results.append(run_check(check, development, broker.store, task))
        else:
            results.extend(run_checks([check], lambda p: files[p] if p in files else broker.read(p)))
    requirements=(recorded.get('contract') or {}).get('requirements',[])
    if recorded.get('step_id')=='office_api' and any(r.get('id')=='CH02-05' for r in requirements):
        target='nexus_api_acceptance.test.mjs'
        if target in development:raise Blocked('Reserved acceptance-test path collision')
        fixture=Path(__file__).with_name('devtools_assets')/'office-api.test.mjs'
        accepted=dict(development,**{target:fixture.read_text(encoding='utf-8')})
        verified=run_check({'kind':'node_test','path':target},accepted,broker.store,task)
        verified['acceptance_scope']='Trusted fixture: relative API routes; valid cursor advance; HTTP failure, first-event gap and in-page gap reject without advancing; reconnect uses last accepted cursor.'
        results.append(verified)
    scene=recorded.get('step_id')=='office_scene' and any(r.get('id')=='CH02-03' for r in requirements)
    metrics=recorded.get('step_id')=='office_verification' and any(r.get('id')=='CH02-08' for r in requirements)
    if scene or metrics:
        target='nexus_scene_acceptance.test.mjs'
        if target in development:raise Blocked('Reserved acceptance-test path collision')
        fixture=Path(__file__).with_name('devtools_assets')/'office-scene.test.mjs'
        accepted=dict(development,**{target:fixture.read_text(encoding='utf-8')})
        verified=run_check({'kind':'node_test','path':target},accepted,broker.store,task)
        verified['acceptance_scope']='Trusted scene fixture: real IDs, empty layout, selection, control routes and unsupported-action rejection; not live connectivity.'
        results.append(verified)
        browser=run_check({'kind':'browser_text','path':'office/index.html','expected':'NEXUS AI'},
                          development,broker.store,task,browser_acceptance='office_metrics' if metrics else 'office_scene')
        browser['acceptance_scope']='Isolated browser fixture: connect, actual ID selection, four POST controls, disabled unsupported controls, 401 disables controls. Not live server acceptance.'
        if metrics:browser['acceptance_scope']+=' Metrics refresh, usage/history display, missing/401 unknown state, and 60 observed timestamps across browser animation frames; sampling stopped during the observation window.'
        results.append(browser)
    if metrics:
        target='nexus_metrics_acceptance.test.mjs'
        if target in development:raise Blocked('Reserved acceptance-test path collision')
        fixture=Path(__file__).with_name('devtools_assets')/'office-metrics.test.mjs'
        accepted=dict(development,**{target:fixture.read_text(encoding='utf-8')})
        verified=run_check({'kind':'node_test','path':target},accepted,broker.store,task)
        verified['acceptance_scope']='Trusted metrics fixture: missing versus zero usage and arithmetic from actual frame timestamps; not live operational performance.'
        results.append(verified)
    return results


def verify_context(broker, task):
    if 'context_hashes' not in task:
        return  # legacy tasks keep their existing per-written-file binding
    actual = hashes(snapshot(broker, paths=scope_paths(task)))
    if task.get('context_scope') != 'task':
        # The recorded scope was the whole workspace; a change anywhere in it
        # still blocks execution, exactly as before.
        actual = hashes(snapshot(broker))
    expected = task['context_hashes']
    for action in task['plan']['actions']:
        if action['kind'] == 'write' and actual.get(action['path']) == hashlib.sha256(action['text'].encode()).hexdigest():
            if action['path'] in expected:
                actual[action['path']] = expected[action['path']]
            else:
                actual.pop(action['path'], None)
    if actual != expected:
        raise Blocked('검수 이후 프로젝트 변경 감지: 새 작업으로 재검수하세요')


def checkpoint(broker, task, stage):
    broker.store.check_stop()
    git = shutil.which('git')
    if not git:
        raise Blocked('Git 체크포인트에 Git 설치가 필요합니다')
    root = broker.store.root / 'git-checkpoints'
    if root.is_symlink() or root.is_junction():
        raise Blocked('체크포인트 링크 금지')
    root.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k.upper() in ('SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP')}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT='0')
    def run(*args):
        broker.store.check_stop()
        command = [git, '-c', 'core.hooksPath=' + str(root / 'no-hooks'), '-c', 'core.autocrlf=false',
                   '-c', 'commit.gpgSign=false', '-c', 'user.name=NEXUS checkpoint',
                   '-c', 'user.email=nexus@localhost.invalid', '-C', str(root), *args]
        result = subprocess.run(command, env=env, capture_output=True, timeout=10, shell=False)
        if result.returncode:
            raise Blocked('Git 체크포인트 실패: ' + result.stderr.decode('utf-8', 'replace')[:500])
        return result.stdout.decode().strip()
    if not (root / 'HEAD').exists():
        run('init', '--bare', '--quiet')
    row = broker.store.db.execute('SELECT data FROM tasks WHERE id=?', (task,)).fetchone()
    recorded = json.loads(row[0]) if row else {}
    try:
        files, scope = snapshot(broker), 'workspace'
    except Blocked:
        paths = scope_paths(recorded)
        if not paths:
            raise
        # A shared workspace that outgrew the project limit: checkpoint and
        # roll back only this task's own files, and record that narrower scope.
        files, scope = snapshot(broker, paths=paths), 'task'
    with tempfile.TemporaryDirectory(prefix='nexus-git-', dir=broker.store.root) as temp:
        work = Path(temp) / 'files'
        work.mkdir()
        for name, text in files.items():
            path = work / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8', newline='')
        env.update(GIT_DIR=str(root), GIT_WORK_TREE=str(work), GIT_INDEX_FILE=str(Path(temp) / 'index'))
        run('add', '--all', '--', '.')
        tree = run('write-tree')
        commit = run('commit-tree', tree, '-m', stage + ' ' + task)
        run('update-ref', 'refs/nexus/' + digest(task + stage), commit)
    broker.store.event(task, 'git_checkpoint', {'stage': stage, 'commit': commit,
                                                'scope': scope})
    return commit
