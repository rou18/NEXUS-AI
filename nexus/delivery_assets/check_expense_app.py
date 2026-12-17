"""Trusted acceptance check for the personal expense-tracker web application.

Runs the generated app as a real subprocess, drives its HTTP API, restarts it
and verifies persistence, then executes the delivered unittest suite. It never
imports the generated code, so a worker cannot make the check pass by changing
the checker.
"""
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


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def raw_call(method, url, data=None, timeout=5):
    request = urllib.request.Request(url, data=data, method=method,
                                     headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, OSError) as exc:
        # Keep the client-side reason: it names the real transport failure.
        return 0, (type(exc).__name__ + ': ' + str(exc)).encode('utf-8')


def call(method, url, payload=None, timeout=5):
    data = None
    if payload is not None:
        data = json.dumps(payload).encode('utf-8')
    return raw_call(method, url, data, timeout=timeout)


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
        status, body = call('GET', base + '/api/expenses', timeout=1)
        proc.startup_response = {'status': status, 'body': body.decode('utf-8', 'replace')[:1000]}
        if status == 200:
            return True
        if status >= 400:
            # The server did start. Preserve the actual API exception instead
            # of polling away its body and reporting a connection timeout.
            return False
        time.sleep(0.2)
    return False


def startup_failure(proc):
    response = getattr(proc, 'startup_response', {})
    status = response.get('status', 0)
    detail = 'GET /api/expenses status=%s: %s' % (status, response.get('body', 'process exited or readiness timed out'))
    return detail, 'HTTPError' if status >= 400 else 'ReadinessError'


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


def rows(body):
    try:
        value = json.loads(body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return None
    return value if isinstance(value, list) else None


def created_id(body):
    try:
        row = json.loads(body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(row, dict) or not isinstance(row.get('id'), int):
        return None
    return row['id']


def find(listed, ident):
    if not isinstance(listed, list):
        return None
    for row in listed:
        if isinstance(row, dict) and str(row.get('id')) == str(ident):
            return row
    return None


def suite():
    """Run the delivered unittest suite in the isolated copy."""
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


def readme_checks():
    """Check the documented entrypoint, port and framework truthfully."""
    path = PROJECT / 'README.md'
    try:
        text = path.read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return [('readme_readable', False, 'README.md를 읽을 수 없습니다')]
    lower = text.lower()
    return [('readme_entrypoint', 'python app.py' in lower,
             'README.md에 실행 명령이 없습니다'),
            ('readme_port', 'NEXUS_PORT' in text,
             'README.md에 NEXUS_PORT 변수 설명이 없습니다'),
            ('readme_framework', not any(name in lower for name in
                                         ('flask', 'django', 'fastapi')),
             'README.md에 사용하지 않는 웹 프레임워크가 적혀 있습니다'),
            ('readme_tests', 'unittest' in lower,
             'README.md에 unittest 실행 방법이 없습니다')]


def main():
    checks = []

    def check(name, ok, detail='', stage='acceptance', error_type='AssertionError'):
        checks.append({'name': name, 'ok': bool(ok), 'detail': str(detail)[:1000],
                       'stage': stage, 'error_type': None if ok else error_type})
        return bool(ok)

    def finish(reason=''):
        failed = [row for row in checks if not row['ok']]
        if not reason and failed:
            reason = failed[0]['name'] + ': ' + failed[0]['detail']
        if failed:
            stop(proc)
            stop(restarted)
            output = (drain(proc) + drain(restarted)).strip()[-1800:]
            if output:
                reason = reason[:600] + '\n서버 출력:\n' + output
        print(PREFIX + json.dumps({'passed': not failed and bool(checks),
                                   'checks': checks, 'reason': reason},
                                  ensure_ascii=False))
        return 0 if checks and not failed and not reason else 1

    proc = None
    restarted = None
    if not PROJECT.is_dir() or not (PROJECT / 'app.py').is_file():
        check('app_file', False, 'app.py가 없습니다', 'preflight', 'FileNotFoundError')
        return finish('app.py가 없습니다')

    try:
        port = free_port()
        base = 'http://127.0.0.1:%d' % port
        proc = start(port)
        if not wait(proc, port):
            detail, error_type = startup_failure(proc)
            stop(proc)
            output = drain(proc)
            proc = None
            check('server_start', False, detail, 'readiness', error_type)
            return finish(detail + '\n서버 출력:\n' + output[-600:])
        check('server_start', True, base)

        status, body = call('GET', base + '/')
        text = body.decode('utf-8', 'replace')
        lowered = text.lower()
        check('home_page', status == 200 and 'NEXUS 지출' in text
              and ('<form' in lowered or '<button' in lowered),
              'status=%s' % status)
        # The approved UI contract: an existing-template form plus the ids the
        # browser driver drives. Missing ids are repairable page defects.
        for element in ('id="date"', 'id="amount"', 'id="category"', 'id="memo"',
                        'id="create"', 'id="month"', 'id="monthly-total"'):
            present = element in text
            check('home_element_' + element.split('"')[1], present,
                  '통과' if present else '페이지에 %s 요소가 없습니다' % element)

        status, body = call('GET', base + '/api/expenses')
        check('list_initial', status == 200 and rows(body) == [],
              'status=%s %s' % (status, body[:200]))

        status, body = call('POST', base + '/api/expenses',
                            {'date': '2026-03-05', 'category': '식비',
                             'amount': 12000, 'memo': '점심'})
        lunch = created_id(body)
        check('create_expense', status == 201 and lunch is not None,
              'status=%s %s' % (status, body[:250].decode('utf-8', 'replace')))
        status, body = call('POST', base + '/api/expenses',
                            {'date': '2026-03-20', 'category': '교통',
                             'amount': 3000, 'memo': '버스'})
        bus = created_id(body)
        check('create_second', status == 201 and bus is not None,
              'status=%s %s' % (status, body[:250].decode('utf-8', 'replace')))
        status, body = call('POST', base + '/api/expenses',
                            {'date': '2026-04-02', 'category': '식비',
                             'amount': 7000, 'memo': '저녁'})
        check('create_other_month', status == 201, 'status=%s' % status)

        # Now that real rows exist, the page must render them with the agreed
        # row attribute and the money the driver edits.
        status, body = call('GET', base + '/')
        rendered = body.decode('utf-8', 'replace')
        check('home_row_attribute', status == 200
              and 'data-expense-id' in rendered,
              'status=%s 페이지에 data-expense-id 행이 없습니다' % status)
        check('home_renders_expense', '점심' in rendered and '12000' in rendered,
              '페이지에 등록한 지출이 보이지 않습니다')

        invalid = [
            ('missing_fields', {}),
            ('missing_amount', {'date': '2026-03-05', 'category': '식비'}),
            ('zero_amount', {'date': '2026-03-05', 'category': '식비', 'amount': 0}),
            ('string_amount', {'date': '2026-03-05', 'category': '식비', 'amount': '1000'}),
            ('bool_amount', {'date': '2026-03-05', 'category': '식비', 'amount': True}),
            ('float_amount', {'date': '2026-03-05', 'category': '식비', 'amount': 1000.5}),
            ('bad_date', {'date': '2026-13-01', 'category': '식비', 'amount': 1000}),
            ('korean_date', {'date': '2026년 3월 5일', 'category': '식비', 'amount': 1000}),
            ('empty_category', {'date': '2026-03-05', 'category': '  ', 'amount': 1000}),
        ]
        for name, payload in invalid:
            status, body = call('POST', base + '/api/expenses', payload)
            check('reject_' + name, status == 400,
                  'status=%s %s' % (status, body[:200].decode('utf-8', 'replace')))
        status, body = call('POST', base + '/api/expenses', [])
        # A dropped connection means the handler raised before answering: the
        # transport error text is the repair signal, so keep it in the detail.
        check('reject_array_body', status == 400,
              'status=%s %s (본문이 JSON 객체가 아니면 400 JSON이어야 합니다)'
              % (status, body[:200].decode('utf-8', 'replace')))
        status, _body = raw_call('POST', base + '/api/expenses', b'not-json')
        check('reject_invalid_json', status == 400, 'status=%s' % status)

        status, body = call('GET', base + '/api/expenses')
        listed = rows(body)
        check('list_all', status == 200 and isinstance(listed, list) and len(listed) == 3,
              'status=%s %s' % (status, body[:250]))
        check('list_newest_first',
              isinstance(listed, list) and len(listed) == 3
              and listed[0].get('date') == '2026-04-02'
              and listed[-1].get('date') == '2026-03-05',
              json.dumps(listed, ensure_ascii=False)[:300] if listed else '')
        first = find(listed, lunch) or {}
        check('list_fields', first.get('date') == '2026-03-05'
              and first.get('category') == '식비' and first.get('amount') == 12000
              and first.get('memo') == '점심',
              json.dumps(first, ensure_ascii=False)[:300])

        status, body = call('GET', base + '/api/expenses?date=2026-03-05')
        found = rows(body)
        check('search_by_date', status == 200 and isinstance(found, list)
              and len(found) == 1 and found[0].get('memo') == '점심',
              'status=%s %s' % (status, body[:250]))

        status, body = call('GET', base + '/api/expenses?category='
                            + urllib.parse.quote('식비'))
        found = rows(body)
        check('search_by_category', status == 200 and isinstance(found, list)
              and len(found) == 2 and all(row.get('category') == '식비' for row in found),
              'status=%s %s' % (status, body[:250]))

        status, body = call('GET', base + '/api/expenses?q='
                            + urllib.parse.quote('버스'))
        found = rows(body)
        check('search_by_text', status == 200 and isinstance(found, list)
              and len(found) == 1 and found[0].get('memo') == '버스',
              'status=%s %s' % (status, body[:250]))

        status, body = call('GET', base + '/api/expenses?category='
                            + urllib.parse.quote('없는분류'))
        check('search_no_match', status == 200 and rows(body) == [],
              'status=%s %s' % (status, body[:200]))

        status, body = call('GET', base + '/api/summary?month=2026-03')
        try:
            summary = json.loads(body.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            summary = None
        check('monthly_total', status == 200 and isinstance(summary, dict)
              and summary.get('total') == 15000,
              'status=%s %s' % (status, body[:250]))
        check('monthly_by_category', isinstance(summary, dict)
              and summary.get('by_category') == {'식비': 12000, '교통': 3000},
              json.dumps(summary, ensure_ascii=False)[:250] if summary else '')
        for name, query in (('missing', ''), ('shape', '?month=2026-3'),
                            ('text', '?month=abc'), ('impossible', '?month=2026-13')):
            status, body = call('GET', base + '/api/summary' + query)
            check('reject_month_' + name, status == 400,
                  'status=%s %s' % (status, body[:200].decode('utf-8', 'replace')))

        status, body = call('PUT', base + '/api/expenses/' + str(lunch),
                            {'amount': 15000})
        check('update_amount', status == 200,
              'status=%s %s' % (status, body[:250].decode('utf-8', 'replace')))
        status, body = call('GET', base + '/api/expenses')
        edited = find(rows(body), lunch) or {}
        check('update_persisted', edited.get('amount') == 15000
              and edited.get('category') == '식비' and edited.get('memo') == '점심',
              json.dumps(edited, ensure_ascii=False)[:250])
        status, body = call('PUT', base + '/api/expenses/' + str(lunch),
                            {'memo': '수정된 메모'})
        status2, body2 = call('GET', base + '/api/expenses')
        edited = find(rows(body2), lunch) or {}
        check('update_memo', status == 200 and edited.get('memo') == '수정된 메모'
              and edited.get('amount') == 15000, 'status=%s' % status)
        status, _body = call('PUT', base + '/api/expenses/999999', {'amount': 1000})
        check('update_unknown', status == 404, 'status=%s' % status)
        for name, value in (('string', '1000'), ('zero', 0), ('bool', True)):
            status, body = call('PUT', base + '/api/expenses/' + str(lunch),
                                {'amount': value})
            check('reject_update_' + name, status == 400,
                  'status=%s %s' % (status, body[:200].decode('utf-8', 'replace')))
        status, _body = call('PUT', base + '/api/expenses/' + str(lunch), [])
        check('reject_update_array', status == 400, 'status=%s' % status)
        status, _body = call('PUT', base + '/api/expenses/not-an-id', {'amount': 1000})
        check('reject_update_id', status == 400, 'status=%s' % status)

        status, body = call('DELETE', base + '/api/expenses/' + str(bus))
        check('delete_expense', status == 204 and body.strip() == b'',
              'status=%s %s' % (status, body[:150]))
        status, _body = call('DELETE', base + '/api/expenses/' + str(bus))
        check('delete_unknown', status == 404, 'status=%s' % status)
        status, _body = call('DELETE', base + '/api/expenses/not-an-id')
        check('reject_delete_id', status == 400, 'status=%s' % status)
        status, body = call('GET', base + '/api/expenses')
        check('delete_persisted', find(rows(body), bus) is None,
              'status=%s %s' % (status, body[:200]))

        for path in ('/../etc/passwd', '/app.py', '/expenses.db', '/nexus-missing-route'):
            status, _body = call('GET', base + path)
            check('reject_path_' + path, status == 404, 'status=%s' % status)

        status, body = call('POST', base + '/api/expenses',
                            {'date': '2026-03-07', 'category': '쇼핑',
                             'amount': 4000, 'memo': '재시작 확인'})
        persisted = created_id(body)
        check('create_before_restart', status == 201, 'status=%s' % status)
        stop(proc)
        proc = None
        port2 = free_port()
        base2 = 'http://127.0.0.1:%d' % port2
        restarted = start(port2)
        if not wait(restarted, port2):
            detail, error_type = startup_failure(restarted)
            check('restart', False, detail, 'restart', error_type)
            return finish(detail)
        status, body = call('GET', base2 + '/api/expenses')
        kept = find(rows(body), persisted)
        check('persistence_after_restart', status == 200
              and kept is not None and kept.get('memo') == '재시작 확인'
              and kept.get('amount') == 4000, 'status=%s' % status)
        status, body = call('GET', base2 + '/api/summary?month=2026-03')
        try:
            summary = json.loads(body.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            summary = None
        check('summary_after_restart', status == 200 and isinstance(summary, dict)
              and summary.get('total') == 19000,
              'status=%s %s' % (status, body[:250]))

        # The contract promises feature-level unittest files. Stop the server,
        # then run the delivered suite and require at least eight real tests.
        stop(restarted)
        restarted = None
        code, output = suite()
        ran = re.search(r'Ran (\d+) test', output)
        check('unittest_suite', code == 0 and bool(ran) and int(ran.group(1)) >= 8,
              (output or 'tests/test_app.py: 테스트 출력이 없습니다'))
        for name, ok, detail in readme_checks():
            check(name, ok, detail if not ok else '통과')
        return finish()
    except Exception as exc:
        check('checker_runtime', False, str(exc), 'execution' if proc else 'preflight', type(exc).__name__)
        return finish(type(exc).__name__ + ': ' + str(exc))
    finally:
        stop(proc)
        stop(restarted)


if __name__ == '__main__':
    sys.exit(main())
