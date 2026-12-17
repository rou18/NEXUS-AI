"""Trusted acceptance check for the NEXUS task-board web application.

Runs the generated app as a real subprocess, drives its HTTP API, restarts it
and verifies persistence. It never imports the generated code, so a worker
cannot make the check pass by changing the checker.
"""
import ast
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PREFIX = 'NEXUS_ACCEPTANCE:'
PROJECT = Path(os.environ.get('NEXUS_PROJECT_DIR', '')).resolve()
# The last startup probe, so a 500 that never becomes a healthy server is
# reported with its own response body instead of a bare status.
LAST_PROBE = {}


def update_probe(status, body):
    global LAST_PROBE
    LAST_PROBE = {'status': status,
                  'body': body[:600].decode('utf-8', 'replace')}
    return LAST_PROBE


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def call(method, url, payload=None, timeout=5):
    data = None
    if payload is not None:
        data = json.dumps(payload).encode('utf-8')
    request = urllib.request.Request(url, data=data, method=method,
                                     headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, OSError) as exc:
        # Keep the client-side reason: it names the real transport failure
        # (a dropped connection looks identical to a timeout otherwise).
        return 0, (type(exc).__name__ + ': ' + str(exc)).encode('utf-8')


def start(port):
    env = dict(os.environ, NEXUS_PORT=str(port), PYTHONUNBUFFERED='1')
    return subprocess.Popen([sys.executable, 'app.py'], cwd=str(PROJECT),
                            env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True,
                            encoding='utf-8', errors='replace')


def wait(proc, port):
    base = 'http://127.0.0.1:%d' % port
    deadline = time.time() + 30
    while time.time() < deadline:
        if proc.poll() is not None:
            return False
        status, body = call('GET', base + '/api/tasks', timeout=1)
        update_probe(status, body)
        if status == 200:
            return True
        time.sleep(0.2)
    return False


def stop(proc):
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def drain(proc):
    """Read the server output after it stopped, for the repair feedback."""
    if proc is None:
        return ''
    try:
        output, _ = proc.communicate(timeout=3)
    except (subprocess.TimeoutExpired, ValueError, OSError):
        return ''
    return (output or '')[-1500:]


def task_id(body):
    try:
        row = json.loads(body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(row, dict) or 'id' not in row:
        return None
    return str(row['id'])


def suite():
    """Run the project's own unittest suite in the isolated copy.

    The contract promises feature-level unittest files. A passing HTTP check
    alone does not prove they exist or that they still match the delivered
    app, so the tests are executed here; the server is stopped first so a
    test cannot collide with a port the checker already owns.
    """
    env = dict(os.environ, PYTHONPATH=str(PROJECT), PYTHONDONTWRITEBYTECODE='1')
    try:
        done = subprocess.run([sys.executable, '-m', 'unittest', 'discover',
                               '-s', 'tests'], cwd=str(PROJECT), env=env,
                              stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding='utf-8', errors='replace',
                              timeout=120)
    except (subprocess.TimeoutExpired, OSError) as exc:
        return 1, 'tests/test_app.py: ' + type(exc).__name__ + ': ' + str(exc)[:300]
    output = ((done.stdout or '') + (done.stderr or '')).strip()[-2000:]
    return done.returncode, output


def static_checks():
    """Name the app defects that only show up as an empty 500 or a dropped socket.

    A delivered app answered 500 to every /api/tasks request because Path was
    used without its import, and a later one dropped the connection because an
    exception message was passed as the HTTP status. The container log cannot
    show either cause, so the trusted checker reads the source first and fails
    with the exact rule and line.
    """
    path = PROJECT / 'app.py'
    try:
        source = path.read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return [('app_readable', False, 'app.py를 읽을 수 없습니다')]
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [('app_syntax', False, 'app.py 구문 오류: ' + str(exc.msg))]
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.update(f'{node.module}.{alias.name}' for alias in node.names)
    uses_path = any(isinstance(node, ast.Name) and node.id == 'Path'
                    for node in ast.walk(tree))
    checks = [('app_path_import', (not uses_path) or 'pathlib.Path' in imported,
               'Path를 쓰면서 `from pathlib import Path`가 없습니다: 모든 경로가 '
               'NameError로 빈 500을 반환합니다')]
    lines = source.splitlines()
    store_problems, status_problems, send_problems = [], [], []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or not node.name.startswith('do_'):
            continue
        for child in ast.walk(node):
            if isinstance(child, ast.Try):
                assigns = [item for item in child.body if isinstance(item, ast.Assign)
                           and any(isinstance(target, ast.Name) and target.id == 'store'
                                   for target in item.targets)]
                finally_uses = any(isinstance(item, ast.Name) and item.id == 'store'
                                   for stmt in child.finalbody
                                   for item in ast.walk(stmt))
                before = [item for item in node.body if isinstance(item, ast.Assign)
                          and any(isinstance(target, ast.Name) and target.id == 'store'
                                  for target in item.targets)]
                if assigns and finally_uses and not before:
                    store_problems.append(f'{node.name} (line {child.lineno})')
            if not isinstance(child, ast.Call):
                continue
            func = child.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, 'id', '')
            snippet = (lines[child.lineno - 1].strip()
                       if 0 < child.lineno <= len(lines) else '')
            if name == '_json' and child.args:
                first = child.args[0]
                if not (isinstance(first, ast.Constant) and type(first.value) is int):
                    status_problems.append(
                        f'{node.name} line {child.lineno}: {snippet}')
            if (name == 'send_error' and len(child.args) > 1
                    and isinstance(child.args[1], ast.Dict)):
                send_problems.append(f'{node.name} line {child.lineno}: {snippet}')
    checks.append(('app_store_initialized', not store_problems,
                   'do_*의 finally가 try 앞에서 초기화되지 않은 store를 읽습니다: '
                   '오류 경로에서 UnboundLocalError로 연결이 끊깁니다. '
                   '`store = None`을 try 앞에 두세요. ' + '; '.join(store_problems[:4])))
    checks.append(('app_json_status_literal', not status_problems,
                   '_json의 상태 코드가 정수 리터럴이 아닙니다: 예외 메시지를 상태로 '
                   '넘기면 TypeError로 응답 없이 연결이 끊깁니다. '
                   '_json(400, {"error": str(exc)})처럼 정수를 쓰세요. '
                   + '; '.join(status_problems[:4])))
    checks.append(('app_send_error_string', not send_problems,
                   'send_error의 두 번째 인자가 dict입니다: TypeError로 응답이 나가지 '
                   '않습니다. _json(404, {"error": ...})를 쓰세요. '
                   + '; '.join(send_problems[:4])))
    return checks


def readme_checks():
    """Check the documented entrypoint, port and framework truthfully."""
    path = PROJECT / 'README.md'
    try:
        text = path.read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return [('readme_readable', False, 'README.md를 읽을 수 없습니다')]
    lower = text.lower()
    # A passing check must not put another file's path in the recorded
    # evidence: the repair loop reads that JSON and would rewrite app.py
    # because the README text mentions `python app.py`.
    return [('readme_entrypoint', 'python app.py' in lower,
             'README.md에 실행 명령이 없습니다'),
            ('readme_port', 'NEXUS_PORT' in text,
             'README.md에 NEXUS_PORT 변수 설명이 없습니다'),
            ('readme_framework', 'flask' not in lower,
             'README.md에 사용하지 않는 Flask 프레임워크가 적혀 있습니다'),
            ('readme_tests', 'unittest' in lower,
             'README.md에 unittest 실행 방법이 없습니다')]


def main():
    checks = []

    def check(name, ok, detail=''):
        checks.append({'name': name, 'ok': bool(ok), 'detail': str(detail)[:300]})
        return bool(ok)

    def finish(reason=''):
        failed = [row for row in checks if not row['ok']]
        if not reason and failed:
            reason = failed[0]['name'] + ': ' + failed[0]['detail']
        if failed:
            # The generated server's own output is the repair signal: keep its
            # traceback instead of only the name of the failing check.
            stop(proc)
            stop(restarted)
            output = (drain(proc) + drain(restarted)).strip()[-1800:]
            if output:
                reason = reason[:600] + '\n서버 출력:\n' + output
        print(PREFIX + json.dumps({'passed': not failed and bool(checks),
                                   'checks': checks, 'reason': reason},
                                  ensure_ascii=False))
        return 0

    proc = None
    restarted = None
    if not PROJECT.is_dir() or not (PROJECT / 'app.py').is_file():
        check('app_file', False, 'app.py가 없습니다')
        return finish('app.py가 없습니다')
    for name, ok, detail in static_checks():
        check(name, ok, detail)
    if any(not row['ok'] for row in checks):
        return finish()

    try:
        port = free_port()
        base = 'http://127.0.0.1:%d' % port
        proc = start(port)
        if not wait(proc, port):
            stop(proc)
            output = drain(proc)
            proc = None
            probe = json.dumps(LAST_PROBE, ensure_ascii=False)[:700]
            check('server_start', False,
                  '30초 안에 /api/tasks가 응답하지 않았습니다: ' + probe
                  + '\n서버 출력: ' + output)
            return finish('서버가 시작되지 않았습니다: ' + output[-600:])
        check('server_start', True, base)

        status, body = call('GET', base + '/')
        text = body.decode('utf-8', 'replace')
        check('home_page', status == 200 and 'NEXUS' in text
              and ('<form' in text.lower() or '<button' in text.lower()),
              'status=%s' % status)

        status, body = call('GET', base + '/api/tasks')
        try:
            listed = json.loads(body.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            listed = None
        check('list_initial', status == 200 and isinstance(listed, list),
              'status=%s' % status)

        status, body = call('POST', base + '/api/tasks', {'title': '첫 업무'})
        created = task_id(body)
        check('create_task', status == 201 and created is not None,
              'POST /api/tasks status=%s' % status)

        status, _body = call('POST', base + '/api/tasks', {'title': ''})
        check('reject_empty_title', status == 400, 'status=%s' % status)
        status, _body = call('POST', base + '/api/tasks', {})
        check('reject_missing_title', status == 400, 'status=%s' % status)

        status, body = call('GET', base + '/api/tasks')
        try:
            listed = json.loads(body.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            listed = None
        check('list_contains_task', status == 200 and isinstance(listed, list)
              and len(listed) == 1 and listed[0].get('done') is False,
              'status=%s' % status)

        quoted = urllib.parse.quote(created or '', safe='')
        status, body = call('PUT', base + '/api/tasks/' + quoted, {'done': True})
        check('update_done', status == 200,
              'PUT /api/tasks/<id> status=%s %s'
              % (status, body[:200].decode('utf-8', 'replace')))
        status, body = call('GET', base + '/api/tasks')
        try:
            listed = json.loads(body.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            listed = None
        check('update_persisted', status == 200 and isinstance(listed, list)
              and len(listed) == 1 and listed[0].get('done') is True,
              'status=%s' % status)
        status, _body = call('PUT', base + '/api/tasks/999999', {'done': True})
        check('update_unknown', status == 404, 'PUT /api/tasks/999999 status=%s' % status)
        status, _body = call('PUT', base + '/api/tasks/' + quoted, {'done': 'yes'})
        check('reject_invalid_done', status == 400,
              'PUT /api/tasks/<id> status=%s' % status)

        status, body = call('PUT', base + '/api/tasks/' + quoted, {'title': '수정된 업무', 'priority': 5})
        check('edit_title_priority', status == 200,
              'PUT /api/tasks/<id> ' + body[:200].decode('utf-8', 'replace'))
        status, body = call('GET', base + '/api/tasks?q=' + urllib.parse.quote('수정된'))
        try:
            rows = json.loads(body)
        except (ValueError, UnicodeError):
            rows = None
        check('search_matching', status == 200 and isinstance(rows, list) and len(rows) == 1
              and rows[0].get('title') == '수정된 업무' and rows[0].get('priority') == 5, body[:200])
        status, body = call('GET', base + '/api/tasks?q=NEXUS-NO-MATCH-5343')
        check('search_no_match', status == 200 and body.strip() == b'[]', body[:200])
        for value in (0, 6, True, 'high'):
            status, body = call('PUT', base + '/api/tasks/' + quoted, {'priority': value})
            check('reject_priority_' + str(value), status == 400,
                  'PUT /api/tasks/<id> ' + body[:200].decode('utf-8', 'replace'))
        status, body = call('PUT', base + '/api/tasks/' + quoted, {'title': ''})
        check('reject_empty_edit', status == 400,
              'PUT /api/tasks/<id> ' + body[:200].decode('utf-8', 'replace'))
        for path in ('/../etc/passwd', '/%2e%2e/etc/passwd', '/app.py', '/tasks.db'):
            status, body = call('GET', base + path)
            check('reject_path_' + path, status == 404, 'status=%s' % status)

        status, _body = call('GET', base + '/nexus-missing-route')
        check('unknown_route', status == 404, 'status=%s' % status)

        status, body = call('DELETE', base + '/api/tasks/' + quoted)
        check('delete_task', status == 204, 'status=%s %s'
              % (status, body[:150].decode('utf-8', 'replace')))
        status, body = call('DELETE', base + '/api/tasks/' + quoted)
        check('delete_unknown', status == 404, 'status=%s %s'
              % (status, body[:150].decode('utf-8', 'replace')))

        status, body = call('POST', base + '/api/tasks', {'title': '재시작 확인'})
        persisted = task_id(body)
        check('create_before_restart', status == 201, 'status=%s' % status)
        status, body = call('PUT', base + '/api/tasks/' + str(persisted), {'priority': 1})
        check('priority_before_restart', status == 200, body[:200])
        stop(proc)
        proc = None
        port2 = free_port()
        base2 = 'http://127.0.0.1:%d' % port2
        restarted = start(port2)
        if not wait(restarted, port2):
            check('restart', False, '재시작 후 서버가 응답하지 않았습니다')
            return finish('재시작 실패')
        status, body = call('GET', base2 + '/api/tasks')
        try:
            listed = json.loads(body.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            listed = None
        check('persistence_after_restart',
              status == 200 and isinstance(listed, list)
              and any(str(row.get('id')) == persisted
                      and row.get('title') == '재시작 확인' and row.get('priority') == 1 for row in listed),
              'status=%s' % status)
        status, _ = call('POST', base2 + '/api/tasks', [])
        check('reject_array_body', status == 400, 'status=%s' % status)
        status, _ = call('PUT', base2 + '/api/tasks/' + str(persisted), [])
        check('reject_array_update', status == 400, 'status=%s' % status)
        status, _ = call('DELETE', base2 + '/api/tasks/not-an-id')
        check('reject_invalid_delete_id', status == 400, 'status=%s' % status)

        # The contract promises working feature-level unittest files. Stop the
        # server, then run the delivered suite and require at least two real
        # tests; a shipped test file that does not match the app is a defect.
        stop(restarted)
        restarted = None
        code, output = suite()
        ran = re.search(r'Ran (\d+) test', output)
        check('unittest_suite', code == 0 and bool(ran) and int(ran.group(1)) >= 2,
              (output or 'tests/test_app.py: 테스트 출력이 없습니다'))
        for name, ok, detail in readme_checks():
            # No file path in a passing detail: the repair loop reads this JSON
            # and would rewrite any file it can find named there.
            check(name, ok, detail if not ok else '통과')
        return finish()
    finally:
        stop(proc)
        stop(restarted)


if __name__ == '__main__':
    sys.exit(main())
