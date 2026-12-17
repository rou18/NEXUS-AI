"""Small capability broker. No shell, eval, exec, arbitrary process or UI access."""
import ast
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path, PureWindowsPath

from .state import Blocked, digest


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Broker:
    def __init__(self, root, store, *, create=True):
        raw = Path(root).absolute()
        for p in [raw, *raw.parents]:
            if p.is_symlink() or p.is_junction():
                raise Blocked('작업 루트에 링크/정션 사용 금지')
        self.root = raw.resolve()
        self.store = store
        if self.root == store.root or self.root in store.root.parents or store.root in self.root.parents:
            raise Blocked('작업 폴더와 제어 폴더를 분리하세요')
        source = Path(__file__).resolve().parent.parent
        if (self.root == source or self.root in source.parents or
            (self.root.is_relative_to(source) and not self.root.is_relative_to(source / 'sandbox'))):
            raise Blocked('소스 루트를 작업 폴더로 사용할 수 없습니다')
        if create:
            self.root.mkdir(parents=True, exist_ok=True)

    def path(self, name):
        if not isinstance(name, str) or not name or len(name) > 200:
            raise Blocked('잘못된 경로')
        if '\\' in name:
            raise Blocked('경로는 / 구분자만 허용합니다')
        parts = name.split('/')
        if PureWindowsPath(name).is_absolute() or ':' in name:
            raise Blocked('절대 경로/드라이브/ADS 금지')
        for part in parts:
            if (part in ('', '.', '..') or part.startswith('.') or part.endswith((' ', '.'))
                    or re.search(r'[<>:"|?*\x00-\x1f]', part)
                    or re.fullmatch(r'(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?', part)
                    or part.lower() in ('nexus', 'config', '__pycache__')):
                raise Blocked('허용되지 않은 경로 구성요소')
        target = self.root.joinpath(*parts)
        for p in [target, *target.parents]:
            if p.is_symlink() or p.is_junction():
                raise Blocked('링크/정션 금지')
            if p.exists() and p.is_file() and p.stat().st_nlink > 1:
                raise Blocked('하드링크 금지')
            if p == self.root:
                break
        if not target.resolve().is_relative_to(self.root):
            raise Blocked('허용 폴더 밖 접근')
        return target

    def validate_action(self, action):
        if not isinstance(action, dict):
            raise Blocked('행동은 객체여야 합니다')
        kind = action.get('kind')
        fields = {'write': {'kind', 'path', 'text', 'risk'}, 'read': {'kind', 'path', 'risk'},
                  'command': {'kind', 'name', 'risk'}}
        if kind not in fields or set(action) - fields[kind]:
            raise Blocked('허용목록에 없는 행동/인자')
        if action.get('risk', 'low') not in ('low', 'high'):
            raise Blocked('잘못된 위험 분류')
        if kind == 'command':
            if action.get('name') not in ('python_version', 'desktop_status'):
                raise Blocked('허용된 고정 명령만 실행할 수 있습니다')
        else:
            self.path(action.get('path'))
        if kind == 'write' and (not isinstance(action.get('text'), str)
                                or len(action['text'].encode()) > 65536):
            raise Blocked('쓰기 내용은 최대 64KiB 텍스트')

    def read(self, name):
        target = self.path(name)
        if target.stat().st_size > 65536:
            raise Blocked('읽기 크기 제한 초과')
        return target.read_text(encoding='utf-8')

    def execute(self, task, action):
        self.store.check_stop()
        try:
            self.validate_action(action)
            if action.get('risk') == 'high':
                self.store.consume_approval(task, action)
            kind = action['kind']
            if kind == 'read':
                result = {'text': self.read(action['path'])}
            elif kind == 'write':
                target = self.path(action['path'])
                data = action['text'].encode('utf-8')
                if target.exists() and target.stat().st_size > 65536:
                    raise Blocked('기존 파일 크기 제한 초과')
                before = target.read_bytes() if target.exists() else None
                previous = self.store.db.execute('SELECT before,after FROM checkpoints WHERE task=? AND path=?',
                                                  (task, action['path'])).fetchone()
                if previous and before is not None and sha(before) not in (previous['after'], sha(previous['before'] or b'')):
                    raise Blocked('재개 중 사용자 변경 충돌')
                with self.store.db:
                    self.store.db.execute('INSERT INTO checkpoints VALUES(?,?,?,?) ON CONFLICT(task,path) '
                                          'DO UPDATE SET after=excluded.after', (task, action['path'], before, sha(data)))
                self.store.event(task, 'write_intent', {'path': action['path'], 'sha256': sha(data)})
                target.parent.mkdir(parents=True, exist_ok=True)
                self.store.check_stop()
                self._atomic(target, data)
                result = {'path': action['path'], 'sha256': sha(data)}
            elif action.get('name') == 'desktop_status':
                from .desktop import desktop_status
                result = desktop_status()
            else:
                # Fixed trusted executable and arguments; untrusted test code is never run.
                proc = subprocess.Popen([sys.executable, '-I', '--version'], cwd=self.store.root,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False,
                                        env={k: v for k, v in os.environ.items() if k.upper() in ('SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP')})
                try:
                    deadline = time.monotonic() + 5
                    while proc.poll() is None:
                        self.store.check_stop()
                        if time.monotonic() >= deadline:
                            raise Blocked('명령 시간 초과')
                        time.sleep(.02)
                    out, err = proc.communicate()
                    if proc.returncode:
                        raise Blocked('허용 명령 실패')
                    result = {'exit_code': proc.returncode, 'stdout': out.decode().strip()}
                finally:
                    if proc.poll() is None:
                        proc.kill()
                    proc.communicate()
            self.store.event(task, 'action', {'kind': kind, 'hash': digest(action), 'result':
                                             {k:v for k,v in result.items() if k != 'text'}})
            return result
        except Blocked as exc:
            self.store.event(task, 'denied', {'kind': action.get('kind'), 'reason': str(exc)})
            raise

    @staticmethod
    def _atomic(target, data):
        fd, name = tempfile.mkstemp(dir=target.parent, prefix='.nexus-')
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(name, target)
        finally:
            Path(name).unlink(missing_ok=True)

    def rollback(self, task):
        saved = self.store.task(task)
        if saved.get('kind') == 'project':
            raise Blocked('프로젝트 전체 롤백은 지원하지 않습니다. 하위 작업을 최신 순서로 확인해 개별 롤백하세요')
        if saved.get('workspace') != str(self.root):
            raise Blocked('원래 작업 폴더에서만 롤백할 수 있습니다')
        rows = self.store.db.execute('SELECT * FROM checkpoints WHERE task=?', (task,)).fetchall()
        for row in rows:
            target = self.path(row['path'])
            current = target.read_bytes() if target.exists() else None
            if current != row['before'] and (current is None or sha(current) != row['after']):
                raise Blocked('롤백 충돌: 사용자가 변경한 파일을 덮어쓰지 않습니다')
        for row in rows:
            target = self.path(row['path'])
            if row['before'] is None:
                target.unlink(missing_ok=True)
            else:
                self._atomic(target, row['before'])
        data = self.store.task(task)
        data.update(status='ROLLED_BACK', next_action='새 작업을 생성하세요')
        self.store.save(data)
        self.store.event(task, 'rollback', {'files': [r['path'] for r in rows]})


def validate_plan(plan, broker):
    if not isinstance(plan, dict) or set(plan) != {'summary', 'actions', 'checks'}:
        raise Blocked('Worker 스키마 오류')
    if not isinstance(plan['summary'], str) or not 1 <= len(plan['summary']) <= 2000:
        raise Blocked('요약 누락')
    actions, checks = plan['actions'], plan['checks']
    if not isinstance(actions, list) or not 1 <= len(actions) <= 12 or not isinstance(checks, list) or not 1 <= len(checks) <= 20:
        raise Blocked('행동/검증 수 제한')
    paths = set()
    for action in actions:
        broker.validate_action(action)
        if action['kind'] == 'write':
            if action['path'].lower() in paths:
                raise Blocked('같은 파일에 중복 쓰기 금지')
            paths.add(action['path'].lower())
    for check in checks:
        if isinstance(check, dict) and check.get('kind') in ('node_syntax', 'node_test', 'web_build', 'browser_text', 'python_test'):
            from .devtools import validate_check
            validate_check(check)
            broker.path(check['path'])
            continue
        if not isinstance(check, dict) or check.get('kind') not in ('text_equals', 'text_nonempty', 'python_syntax', 'arithmetic'):
            raise Blocked('지원하지 않는 검사')
        broker.path(check.get('path'))
        fields = {'text_equals': {'kind', 'path', 'expected'}, 'text_nonempty': {'kind', 'path'},
                  'python_syntax': {'kind', 'path'},
                  'arithmetic': {'kind', 'path', 'function', 'cases'}}
        if set(check) != fields[check['kind']]:
            raise Blocked('검사 스키마 오류')
        if check['kind'] == 'arithmetic':
            if not isinstance(check['cases'], list) or not 1 <= len(check['cases']) <= 20:
                raise Blocked('산술 검증 사례 필요')
            for case in check['cases']:
                if (not isinstance(case, dict) or set(case) != {'args', 'expected'} or
                    not isinstance(case['args'], list) or not 1 <= len(case['args']) <= 8 or
                    any(type(v) not in (int, float) or abs(v) > 1e6 for v in [*case['args'], case['expected']])):
                    raise Blocked('산술 검증 인자 오류')
    checked = {c['path'].lower() for c in checks}
    if paths - checked:
        raise Blocked('모든 변경 파일에 검증 필요')


def run_checks(checks, read):
    results = []
    for check in checks:
        text = read(check['path'])
        kind = check['kind']
        if kind == 'text_equals':
            if text != check['expected']:
                raise Blocked('텍스트 검증 실패')
        elif kind == 'text_nonempty':
            if not text.strip():
                raise Blocked('텍스트 검증 실패: 파일이 비어 있습니다')
        else:
            try:
                tree = ast.parse(text)
                if kind == 'arithmetic':
                    _arithmetic(tree, check)
            except (SyntaxError, ValueError, TypeError, RecursionError) as exc:
                detail = getattr(exc, 'msg', str(exc))
                line = getattr(exc, 'lineno', None)
                raise Blocked('Python 검증 실패: ' + type(exc).__name__ + ': ' + detail
                              + (f' (line {line})' if line else '')) from exc
        results.append({'kind': kind, 'path': check['path'], 'passed': True, 'sha256': sha(text.encode())})
    return results


def _arithmetic(tree, check):
    # A deliberately tiny interpreter: generated Python never reaches eval/exec/import.
    if len(list(ast.walk(tree))) > 200:
        raise Blocked('AST 복잡도 제한')
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.FunctionDef):
        raise Blocked('산술 함수 하나만 허용')
    fn = tree.body[0]
    if (fn.name != check['function'] or fn.decorator_list or len(fn.body) != 1
        or not isinstance(fn.body[0], ast.Return) or fn.args.defaults or fn.args.kw_defaults
        or fn.args.vararg or fn.args.kwarg or fn.args.kwonlyargs or fn.args.posonlyargs):
        raise Blocked('지원하지 않는 함수 구조')
    def value(node, env):
        if isinstance(node, ast.Name) and node.id in env:
            return env[node.id]
        if isinstance(node, ast.Constant) and type(node.value) in (int, float) and abs(node.value) <= 1e6:
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in (ast.Add, ast.Sub, ast.Mult):
            a, b = value(node.left, env), value(node.right, env)
            result = a+b if isinstance(node.op, ast.Add) else a-b if isinstance(node.op, ast.Sub) else a*b
            if abs(result) <= 1e12:
                return result
        raise Blocked('허용되지 않은 산술 표현식')
    for case in check['cases']:
        if len(case['args']) != len(fn.args.args):
            raise Blocked('함수 인자 수 불일치')
        if value(fn.body[0].value, dict(zip([a.arg for a in fn.args.args], case['args']))) != case['expected']:
            raise Blocked('산술 기능 검사 실패')
