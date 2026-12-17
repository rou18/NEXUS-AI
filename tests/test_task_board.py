import http.client
import json
import re
import sqlite3
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from nexus.devtools import _validate_web
from nexus.task_board import (ASSETS, PortInUse, make_server, port_owner_text,
                              probe_port)


class _OldBoard:
    """A build from before /api/health: 404 there, but the task board answers."""

    def __init__(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), self.handler())
        self.port = self.server.server_port
        self.thread = None

    @staticmethod
    def handler():
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                path = urlsplit(self.path).path
                if path == '/api/tasks':
                    body = json.dumps({'schema': 1, 'tasks': [], 'teams': []}).encode('utf-8')
                    code = 200
                else:
                    body = json.dumps({'error': '없는 API 경로입니다'}).encode('utf-8')
                    code = 404
                self.send_response(code)
                self.send_header('Content-Type', 'application/json; charset=utf-8')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return Handler

    def start(self):
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class TaskBoardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / 'board.db'
        self.server = None
        self.start()
        self.addCleanup(self.cleanup)

    def start(self):
        self.server = make_server(self.db, 0, state_dir=Path(self.temp.name) / 'state')
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        if self.server is None:
            return
        self.server.shutdown()
        self.server.server_close()
        self.server.board.close()
        self.server = None

    def cleanup(self):
        self.stop()
        self.temp.cleanup()

    def call(self, method, path, body=None, headers=None, content_type='application/json'):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode('utf-8')
        values = dict(headers or {})
        if data is not None:
            values.setdefault('Content-Type', content_type)
        connection.request(method, path, data, values)
        response = connection.getresponse()
        payload = response.read()
        status = response.status
        connection.close()
        return status, payload

    def as_json(self, method, path, body=None, **kwargs):
        status, payload = self.call(method, path, body, **kwargs)
        return status, json.loads(payload) if payload else None

    def create(self, **overrides):
        payload = {'title': '업무', 'detail': '', 'team': 'dev', 'status': '대기', 'priority': '보통'}
        payload.update(overrides)
        status, data = self.as_json('POST', '/api/tasks', payload)
        self.assertEqual(status, 201, data)
        return data['task']

    def test_create_list_and_summary_are_real(self):
        task = self.create(title='  초안 검수  ', detail='출처 확인', team='blog',
                           status='작업중', priority='높음')
        self.assertEqual(task['title'], '초안 검수')
        self.assertEqual(task['team'], 'blog')
        self.assertGreater(task['created_at'], 0)
        self.assertEqual(task['created_at'], task['updated_at'])

        status, page = self.as_json('GET', '/api/tasks')
        self.assertEqual(status, 200)
        self.assertEqual(page['summary']['total'], 1)
        self.assertEqual(page['summary']['active'], 1)
        self.assertEqual(page['summary']['high'], 1)
        self.assertEqual(page['counts']['작업중'], 1)
        self.assertEqual(page['tasks'][0]['id'], task['id'])
        blog = next(team for team in page['teams'] if team['id'] == 'blog')
        self.assertEqual((blog['total'], blog['active'], blog['state']), (1, 1, '작업중'))
        self.assertEqual(blog['latest'], '초안 검수')
        self.assertEqual(len(page['teams']), 6)

    def test_a_waiting_task_is_queued_for_the_execution_engine(self):
        status, data = self.as_json('POST', '/api/tasks', {
            'title': '실행 대기 업무', 'detail': '', 'team': 'dev',
            'status': '대기', 'priority': '보통'})
        self.assertEqual(status, 201)
        self.assertEqual(data['execution']['state'], 'queued')
        self.assertEqual(data['execution']['outbox']['status'], 'pending')
        self.assertIsNone(data['execution']['nexus_id'])
        status, page = self.as_json('GET', '/api/tasks')
        row = page['tasks'][0]
        self.assertEqual(row['execution']['task'], data['task']['id'])
        self.assertEqual(row['execution']['files'], [])

        status, data = self.as_json('POST', '/api/tasks', {
            'title': '기록만 하는 업무', 'detail': '', 'team': 'dev',
            'status': '작업중', 'priority': '보통'})
        self.assertEqual(status, 201)
        self.assertIsNone(data['execution'])
        status, page = self.as_json('GET', '/api/tasks')
        self.assertEqual(len(page['tasks']), 2)

    def test_a_duplicate_submit_reuses_the_first_registration(self):
        key = 'a' * 32
        body = {'title': '중복 클릭', 'detail': '', 'team': 'dev',
                'status': '대기', 'priority': '보통'}
        status, first = self.as_json('POST', '/api/tasks', body,
                                     headers={'Idempotency-Key': key})
        self.assertEqual((status, first.get('replayed')), (201, None))
        status, again = self.as_json('POST', '/api/tasks', body,
                                     headers={'Idempotency-Key': key})
        self.assertEqual(status, 200)
        self.assertTrue(again['replayed'])
        self.assertEqual(again['task']['id'], first['task']['id'])
        self.assertEqual(again['execution']['task'], first['task']['id'])
        status, page = self.as_json('GET', '/api/tasks')
        self.assertEqual(page['summary']['total'], 1)

        status, other = self.as_json('POST', '/api/tasks', body,
                                     headers={'Idempotency-Key': 'b' * 32})
        self.assertEqual(status, 201)
        self.assertNotEqual(other['task']['id'], first['task']['id'])
        self.assertEqual(self.as_json(
            'POST', '/api/tasks', body,
            headers={'Idempotency-Key': 'short'})[0], 400)

    def test_a_used_key_refuses_a_different_body(self):
        key = 'd' * 32
        first = {'title': '첫 내용', 'detail': '', 'team': 'dev',
                 'status': '대기', 'priority': '보통'}
        status, data = self.as_json('POST', '/api/tasks', first,
                                     headers={'Idempotency-Key': key})
        self.assertEqual(status, 201)
        status, data = self.as_json(
            'POST', '/api/tasks', dict(first, title='다른 내용'),
            headers={'Idempotency-Key': key})
        self.assertEqual(status, 409)
        status, page = self.as_json('GET', '/api/tasks')
        self.assertEqual(page['summary']['total'], 1)

    def test_concurrent_identical_submits_create_one_task(self):
        from nexus.task_board import Board
        board = Board(Path(self.temp.name) / 'concurrent.db')
        self.addCleanup(board.close)
        fields = {'title': '동시 등록', 'detail': '', 'team': 'dev',
                  'status': '대기', 'priority': '보통'}
        results = []

        def register():
            results.append(board.register(fields, 'e' * 32, '{"same":1}'))

        threads = [threading.Thread(target=register) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(results), 4)
        self.assertEqual(len({task['id'] for task, _replayed, _run in results}), 1)
        self.assertEqual(sum(1 for _task, replayed, _run in results if replayed), 3)
        self.assertEqual(len(board.tasks()), 1)
        execution = board.execution(results[0][0]['id'])
        self.assertEqual(execution['outbox']['status'], 'pending')
        self.assertEqual(board.claim(), [results[0][0]['id']])

    def test_registration_is_one_transaction(self):
        from nexus.task_board import Board, Conflict
        board = Board(Path(self.temp.name) / 'atomic.db')
        self.addCleanup(board.close)
        fields = {'title': '원자 등록', 'detail': '', 'team': 'qa',
                  'status': '대기', 'priority': '보통'}
        task, replayed, execution = board.register(fields, 'f' * 32, '{"x":1}')
        self.assertFalse(replayed)
        self.assertEqual(execution['outbox']['status'], 'pending')
        self.assertEqual(board.execution(task['id'])['state'], 'queued')
        again, replayed, execution = board.register(fields, 'f' * 32, '{"x":1}')
        self.assertTrue(replayed)
        self.assertEqual(again['id'], task['id'])
        self.assertEqual(execution['task'], task['id'])
        self.assertEqual(len(board.tasks()), 1)
        with self.assertRaises(Conflict):
            board.register(fields, 'f' * 32, '{"x":2}')
        manual, replayed, execution = board.register(
            dict(fields, status='작업중'), 'g' * 32, '{"y":1}')
        self.assertFalse(replayed)
        self.assertIsNone(execution)
        self.assertIsNone(board.execution(manual['id']))

    def test_edit_status_priority_and_delete(self):
        task = self.create(title='첫 업무')
        status, data = self.as_json('PUT', f"/api/tasks/{task['id']}", {
            'title': '고친 업무', 'detail': '설명', 'team': 'qa',
            'status': '검토중', 'priority': '낮음'})
        self.assertEqual(status, 200)
        self.assertEqual((data['task']['title'], data['task']['team']), ('고친 업무', 'qa'))

        status, data = self.as_json('PATCH', f"/api/tasks/{task['id']}", {'status': '완료'})
        self.assertEqual(status, 200)
        self.assertEqual(data['task']['status'], '완료')
        self.assertEqual(data['task']['priority'], '낮음')
        self.assertEqual(data['task']['title'], '고친 업무')

        status, page = self.as_json('GET', '/api/tasks')
        self.assertEqual(page['summary']['done'], 1)

        status, data = self.as_json('DELETE', f"/api/tasks/{task['id']}")
        self.assertEqual((status, data), (200, {'deleted': task['id']}))
        status, page = self.as_json('GET', '/api/tasks')
        self.assertEqual(page['summary']['total'], 0)
        status, _ = self.as_json('DELETE', f"/api/tasks/{task['id']}")
        self.assertEqual(status, 404)

    def test_invalid_input_is_rejected_and_never_stored(self):
        bad_payloads = [
            {},
            {'title': '   ', 'team': 'dev', 'status': '대기', 'priority': '보통'},
            {'title': 'x' * 121, 'team': 'dev', 'status': '대기', 'priority': '보통'},
            {'title': 'x', 'team': 'nowhere', 'status': '대기', 'priority': '보통'},
            {'title': 'x', 'team': 'dev', 'status': '하는중', 'priority': '보통'},
            {'title': 'x', 'team': 'dev', 'status': '대기', 'priority': '긴급'},
            {'title': 'x', 'team': 'dev', 'status': '대기', 'priority': '보통', 'id': 7},
            {'title': 42, 'team': 'dev', 'status': '대기', 'priority': '보통'},
        ]
        for payload in bad_payloads:
            status, data = self.as_json('POST', '/api/tasks', payload)
            self.assertEqual(status, 400, payload)
            self.assertIn('fields', data)
        status, page = self.as_json('GET', '/api/tasks')
        self.assertEqual(page['summary']['total'], 0)

        self.assertEqual(self.call('POST', '/api/tasks', b'{"title":', {'Content-Type': 'application/json'})[0], 400)
        self.assertEqual(self.call('POST', '/api/tasks', {'title': 'x'}, content_type='text/plain')[0], 400)
        status, _ = self.as_json('PATCH', '/api/tasks/999', {'status': '완료'})
        self.assertEqual(status, 404)

    def test_data_survives_restart(self):
        first = self.create(title='재시작 뒤에도 남는 업무', team='invest', status='계획중', priority='높음')
        second = self.create(title='두 번째 업무', team='youtube')
        self.stop()
        self.start()
        status, page = self.as_json('GET', '/api/tasks')
        self.assertEqual(status, 200)
        self.assertEqual({task['title'] for task in page['tasks']},
                         {'재시작 뒤에도 남는 업무', '두 번째 업무'})
        self.assertEqual(page['summary']['high'], 1)
        self.assertEqual({task['id'] for task in page['tasks']}, {first['id'], second['id']})

    def test_stored_markup_stays_data_and_page_is_static(self):
        hostile = '<script>alert(1)</script>'
        self.create(title=hostile, detail='<img src=x onerror=alert(2)>')
        status, body = self.call('GET', '/')
        html = body.decode('utf-8')
        self.assertEqual(status, 200)
        self.assertNotIn('alert(1)', html)
        self.assertNotIn('<script>alert', html)
        self.assertIn('픽셀 사무실', html)
        status, page = self.as_json('GET', '/api/tasks')
        self.assertEqual(page['tasks'][0]['title'], hostile)

    def test_static_assets_serve_and_existing_web_validator_passes(self):
        for path, kind in (('/', 'text/html'), ('/styles.css', 'text/css'), ('/app.mjs', 'text/javascript'),
                           ('/board.mjs', 'text/javascript'), ('/tower.mjs', 'text/javascript'),
                           ('/scene.mjs', 'text/javascript'), ('/favicon.svg', 'image/svg+xml'),
                           ('/index.html', 'text/html')):
            status, body = self.call('GET', path)
            self.assertEqual(status, 200, path)
            self.assertTrue(body)
        status, _ = self.call('GET', '/nowhere.css')
        self.assertEqual(status, 404)
        for path in ('/../nexus/state.py', '/%2e%2e/nexus/state.py', '/../.env'):
            status, body = self.call('GET', path)
            self.assertIn(status, (400, 404), path)
            self.assertNotIn(b'import ', body, path)
        self.assertEqual(self.call('GET', '/api/missing')[0], 404)

        files = {name: (ASSETS / name).read_bytes()
                 for name in ('index.html', 'styles.css', 'app.mjs', 'board.mjs',
                              'tower.mjs', 'scene.mjs', 'favicon.svg')}
        _validate_web(files)  # reuses the project's static build checks

    def test_loopback_and_same_origin_guards(self):
        self.assertEqual(self.call('POST', '/api/tasks', {'title': 'x'},
                                   {'Origin': 'https://evil.test'})[0], 403)
        self.assertEqual(self.call('GET', '/', headers={'Host': 'evil.test'})[0], 403)
        self.assertEqual(self.call('GET', '/', headers={'Sec-Fetch-Site': 'cross-site'})[0], 403)
        self.assertEqual(self.call('GET', '/', headers={'Origin': 'https://evil.test'})[0], 403)
        origin = f'http://127.0.0.1:{self.server.server_port}'
        status, _ = self.as_json('POST', '/api/tasks',
                                 {'title': '같은 출처', 'team': 'head', 'status': '대기', 'priority': '보통'},
                                 headers={'Origin': origin})
        self.assertEqual(status, 201)

    def test_office_lists_seven_floors_and_thirty_seven_profiles(self):
        status, page = self.as_json('GET', '/api/office')
        self.assertEqual(status, 200)
        self.assertEqual(page['schema'], 1)
        self.assertFalse(page['available'])
        self.assertIsNone(page['live'])
        self.assertEqual(page['code'], 'no-state-db')
        self.assertIn('NEXUS 상태 기록이 없습니다', page['error'])
        self.assertEqual(len(page['profiles']), 37)
        ids = {row['id'] for row in page['profiles']}
        self.assertEqual(len(ids), 37)
        self.assertIn('HQ-0', ids)
        self.assertIn('T5-1', ids)
        teams = {row['id']: row for row in page['teams']}
        self.assertEqual(len(teams), 7)
        self.assertEqual(teams['HQ']['members'], 1)
        self.assertEqual(teams['T5']['members'], 6)
        self.assertEqual(teams['T2']['members'], 6)
        self.assertEqual(sum(row['members'] for row in page['teams']), 37)

    def test_office_reads_live_state_read_only(self):
        state_dir = Path(self.temp.name) / 'state'
        state_dir.mkdir()
        db_path = state_dir / 'state.db'
        fixture = sqlite3.connect(db_path)
        fixture.executescript('''
            CREATE TABLE tasks (data TEXT NOT NULL);
            CREATE TABLE events (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                at REAL NOT NULL, task TEXT, kind TEXT, data TEXT NOT NULL);
        ''')
        fixture.execute('INSERT INTO tasks(data) VALUES(?)', (json.dumps({
            'id': 'task-live-1', 'status': 'RUNNING',
            'workforce': {'status': 'RUNNING', 'steps': [{
                'id': 'step-1', 'owner': 'T2-1', 'status': 'RUNNING',
                'purpose': '코드 작성'}]}}, ensure_ascii=False),))
        fixture.execute('INSERT INTO events(at, task, kind, data) VALUES(?,?,?,?)',
                        (time.time(), 'task-live-1', 'team_activity', json.dumps({
                            'agent_id': 'T2-1', 'status': 'running', 'task': 'task-live-1',
                            'assignment': '코드 작성',
                            'model_actual': 'local_code'}, ensure_ascii=False)))
        fixture.commit()
        fixture.close()
        before = db_path.read_bytes()

        self.stop()
        self.server = make_server(self.db, 0, state_dir=state_dir)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        status, page = self.as_json('GET', '/api/office')
        self.assertEqual(status, 200)
        self.assertTrue(page['available'])
        self.assertEqual(page['code'], 'ok')
        self.assertEqual(page['source'], 'NEXUS state recording (read-only)')
        self.assertEqual(len(page['profiles']), 37)
        agent = next(row for row in page['live']['agents'] if row['id'] == 'T2-1')
        self.assertEqual(agent['state'], 'running')
        self.assertEqual(agent['model_actual'], 'local_code')
        self.assertEqual(agent['current']['purpose'], '코드 작성')
        self.assertEqual(db_path.read_bytes(), before)
        self.assertFalse((state_dir / 'state.db-journal').exists())
        self.assertEqual(self.as_json('POST', '/api/office', {})[0], 404)

    def test_room_badge_uses_most_urgent_status(self):
        self.create(team='dev', status='대기')
        self.create(team='dev', status='차단')
        self.create(team='qa', status='완료')
        status, page = self.as_json('GET', '/api/tasks')
        rooms = {team['id']: team for team in page['teams']}
        self.assertEqual(rooms['dev']['state'], '차단')
        self.assertEqual(rooms['qa']['state'], '완료')
        self.assertEqual(rooms['blog']['state'], '대기')
        self.assertEqual(rooms['blog']['total'], 0)

    def test_health_names_the_board_and_version(self):
        status, page = self.as_json('GET', '/api/health')
        self.assertEqual(status, 200)
        self.assertEqual(page['board'], 'nexus-task-board')
        self.assertEqual(page['version'], 2)
        self.assertGreater(page['pid'], 0)
        self.assertGreater(page['started'], 0)
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=10)
        try:
            connection.request('GET', '/api/health')
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.getheader('X-Nexus-Board'), '2')
            response.read()
        finally:
            connection.close()

    def test_second_server_refuses_the_same_port(self):
        other = Path(self.temp.name) / 'other.db'
        with self.assertRaises(PortInUse) as caught:
            make_server(other, self.server.server_port, state_dir=Path(self.temp.name) / 'state')
        self.assertEqual(caught.exception.port, self.server.server_port)
        self.assertTrue(caught.exception.same_board)
        self.assertFalse(other.exists())

    def test_old_board_without_health_is_named_not_a_stranger(self):
        from nexus.task_board import BOARD_NAME
        holder = _OldBoard()
        holder.start()
        self.addCleanup(holder.stop)
        try:
            owner = probe_port(holder.port)
            self.assertIsNotNone(owner)
            self.assertEqual(owner['board'], BOARD_NAME)
            self.assertIsNone(owner['version'])
            with self.assertRaises(PortInUse) as caught:
                make_server(Path(self.temp.name) / 'old.db', holder.port,
                            state_dir=Path(self.temp.name) / 'state')
            self.assertFalse(caught.exception.same_board)
            self.assertIn('구버전', port_owner_text(caught.exception.info))
        finally:
            holder.stop()

    def test_offline_roster_matches_the_fixed_organization(self):
        from nexus.organization import roster
        text = (ASSETS / 'roster.mjs').read_text(encoding='utf-8')
        rows = re.findall(r"\['([^']+)', '([^']+)', '([^']+)', '([^']+)', '([^']+)'\]", text)
        expected = [(row['id'], row['team_id'], row['kind'], row['role'], row['model_policy'])
                    for row in roster()]
        self.assertEqual(len(rows), 37)
        self.assertEqual(sorted(rows), sorted(expected))


if __name__ == '__main__':
    unittest.main()
