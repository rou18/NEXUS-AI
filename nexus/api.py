"""Human control API. Never expose this module or its tokens to model tools."""
import argparse
import csv
import hmac
import json
import os
import re
import secrets
import subprocess
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .broker import Broker
from .engine import Engine
from .coordinator import Coordinator
from .models import Router
from .state import Blocked, Store, canonical, digest, redact


TERMINAL = ('COMPLETED', 'FAILED', 'ROLLED_BACK')
# These durable human gates remain valid when only queue bookkeeping is interrupted.
PRESERVE_ON_INTERRUPT = TERMINAL + ('PLAN_REVIEW', 'REVIEW_REQUIRED')
IDENT = re.compile(r'[0-9a-f]{32}\Z')


@contextmanager
def _lease(path):
    """One API service per state root; independent of the engine's runner lock."""
    from .platform_support import file_lock
    with file_lock(path, message='API service already running for this state'):
        yield

def _private_file(path):
    if os.name == 'nt':
        system = Path(os.environ['SystemRoot']) / 'System32'
        flags = subprocess.CREATE_NO_WINDOW
        who = subprocess.run([str(system / 'whoami.exe'), '/user', '/fo', 'csv', '/nh'],
                             check=True, capture_output=True, text=True, creationflags=flags)
        sid = next(csv.reader([who.stdout.strip()]))[1]
        if not re.fullmatch(r'S-1-[0-9-]+', sid):
            raise Blocked('Unable to determine private token owner')
        subprocess.run([str(system / 'icacls.exe'), str(path), '/inheritance:r',
                        '/grant:r', '*' + sid + ':(F)'], check=True, capture_output=True,
                       creationflags=flags)
    else:
        path.chmod(0o600)


def _tokens(root):
    path = root / 'api-tokens.json'
    if path.is_symlink() or path.is_junction() or (path.exists() and path.stat().st_nlink != 1):
        raise Blocked('Token file must be a private regular file')
    if not path.exists():
        # Set access restrictions on an empty file before writing secrets.
        with path.open('x', encoding='utf-8'):
            pass
        _private_file(path)
        value = {'view': secrets.token_urlsafe(32), 'control': secrets.token_urlsafe(32)}
        with path.open('w', encoding='utf-8') as handle:
            handle.write(canonical(value))
            handle.flush()
            os.fsync(handle.fileno())
    else:
        _private_file(path)
        value = json.loads(path.read_text(encoding='utf-8'))
    if (not isinstance(value, dict) or set(value) != {'view', 'control'} or
            any(not isinstance(v, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', v)
                for v in value.values()) or value['view'] == value['control']):
        raise Blocked('Invalid API token file; rotate it from a local human console')
    return value


class ControlService:
    def __init__(self, state_root, workspace_root, config=None):
        self.root = Path(state_root).absolute()
        for path in (self.root, *self.root.parents):
            if path.is_symlink() or path.is_junction():
                raise Blocked('Control directory cannot contain links')
        self.root = self.root.resolve()
        self.workspace = Path(workspace_root).resolve()
        self.config = json.loads(canonical(config or {'mode': 'mock'}))
        if self.config.get('mode') not in ('mock', 'local'):
            raise Blocked('Control API permits only mock or local models')
        self._mutex = threading.RLock()
        self._wake = threading.Event()
        self._closing = threading.Event()
        self._cancelled = threading.Event()
        self._worker = None
        self._lease = None
        store = Store(self.root)
        try:
            Broker(workspace_root, store)  # enforce separate, protected roots
            self._lease = _lease(self.root / 'api-service.lock')
            self._lease.__enter__()
            self.tokens = _tokens(self.root)
            store.db.executescript('''
              CREATE TABLE IF NOT EXISTS api_jobs(
                id INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT NOT NULL,
                operation TEXT NOT NULL, status TEXT NOT NULL,
                created REAL NOT NULL, updated REAL NOT NULL, result TEXT);
              CREATE UNIQUE INDEX IF NOT EXISTS api_one_active_task
                ON api_jobs(task) WHERE status IN ('queued','running');
            ''')
            with store.lock():
                for row in store.db.execute("SELECT * FROM api_jobs WHERE status='running'").fetchall():
                    task = store.task(row['task'])
                    if task['status'] not in PRESERVE_ON_INTERRUPT:
                        task.update(status='BLOCKED', next_action='API interrupted; explicit resume required')
                        store.save(task)
                    with store.db:
                        store.db.execute("UPDATE api_jobs SET status='interrupted',updated=?,result=? WHERE id=?",
                                         (time.time(), 'service_restart', row['id']))
                    store.event(row['task'], 'queue_interrupted', {'job': row['id']})
        except Exception:
            if self._lease is not None:
                self._lease.__exit__(None, None, None)
                self._lease = None
            raise
        finally:
            store.close()

    def check_stop(self):
        if self._cancelled.is_set():
            raise Blocked('Active job cancelled by STOP; explicit resume required')
        if self._closing.is_set():
            raise Blocked('API shutting down; explicit resume required')

    def start(self):
        if self._worker is None:
            self._worker = threading.Thread(target=self._run, name='nexus-api-worker', daemon=True)
            self._worker.start()

    def close(self):
        self._closing.set()
        self._wake.set()
        if self._worker:
            self._worker.join(timeout=10)
            if self._worker.is_alive():
                raise Blocked('Worker still stopping; service lease remains held')
        if self._lease is not None:
            self._lease.__exit__(None, None, None)
            self._lease = None

    def safe(self, value):
        text = canonical(redact(value))
        for token in self.tokens.values():
            text = text.replace(token, '[REDACTED]')
        return text.encode('utf-8')

    def owns_workspace(self, workspace):
        """A project task may write only in projects/<key> inside this workspace."""
        if workspace in (None, str(self.workspace)):
            return True
        try:
            relative = Path(workspace).resolve().relative_to(self.workspace / 'projects')
        except (ValueError, OSError):
            return False
        return len(relative.parts) == 1 and relative.parts[0] not in ('', '.', '..')

    def enqueue(self, store, operation, *, goal=None, ident=None):
        with self._mutex:
            store.check_stop()
            if self._closing.is_set():
                raise Blocked('Service is closing')
            if store.db.execute("SELECT count(*) FROM api_jobs WHERE status IN ('queued','running')").fetchone()[0] >= 100:
                raise Blocked('Queue capacity reached')
            if ident is None:
                ident = store.create(goal)
                task = store.task(ident)
                task['workspace'] = str(self.workspace)
                task['intent_pending'] = True
                store.save(task)
            else:
                task = store.task(ident)
                if operation == 'resume' and task['status'] in TERMINAL:
                    raise Blocked('Terminal tasks cannot resume; create a new task')
                if store.db.execute("SELECT 1 FROM api_jobs WHERE task=? AND status IN ('queued','running')", (ident,)).fetchone():
                    raise Blocked('Task already queued or running')
                if not self.owns_workspace(task.get('workspace')):
                    raise Blocked('Task belongs to another workspace')
            now = time.time()
            with store.db:
                cur = store.db.execute('INSERT INTO api_jobs(task,operation,status,created,updated) VALUES(?,?,?,?,?)',
                                       (ident, operation, 'queued', now, now))
            store.event(ident, 'queued', {'job': cur.lastrowid, 'operation': operation})
            self._wake.set()
            return {'task_id': ident, 'job_id': cur.lastrowid, 'status': 'queued'}

    def stop(self, store):
        with self._mutex:
            self._cancelled.set()
            store.stop()
            rows = store.db.execute("SELECT * FROM api_jobs WHERE status='queued'").fetchall()
            for row in rows:
                task = store.task(row['task'])
                if task['status'] not in PRESERVE_ON_INTERRUPT:
                    task.update(status='BLOCKED', next_action='STOP; explicit resume required')
                    store.save(task)
            with store.db:
                store.db.execute("UPDATE api_jobs SET status='interrupted',updated=?,result='STOP' WHERE status='queued'",
                                 (time.time(),))
        return {'stopped': True}

    def approve(self, store, ident, hashed):
        with self._mutex, store.lock():
            store.check_stop()
            row = store.db.execute('SELECT * FROM approvals WHERE id=? AND hash=? AND used=0', (ident, hashed)).fetchone()
            if not row:
                raise Blocked('Pending approval ID and hash do not match')
            task = store.task(row['task'])
            plan = task.get('plan') or {}
            actions = plan.get('actions', [])
            cursor = task.get('cursor', 0)
            if (task['status'] != 'BLOCKED' or cursor >= len(actions) or
                    digest(actions[cursor]) != hashed or task.get('approved_plan') != digest(plan)):
                raise Blocked('Approval does not match the current reviewed pending action')
            if store.db.execute("SELECT 1 FROM api_jobs WHERE task=? AND status IN ('queued','running')", (row['task'],)).fetchone():
                raise Blocked('Task must be paused for human approval')
            store.approve(ident, ttl=300)
            return {'approved': ident, 'hash': hashed, 'expires_in_seconds': 300,
                    'next_action': 'explicit resume'}

    def _run(self):
        store = Store(self.root, stop_source=self)
        try:
            broker = Broker(self.workspace, store)
            coordinator = Coordinator(store, broker, Router(store, self.config, allow_cloud=False))
            while not self._closing.is_set():
                self._wake.clear()
                job = None
                with self._mutex:
                    if not (self.root / 'STOP').exists() and not self._closing.is_set():
                        job = store.db.execute("SELECT * FROM api_jobs WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
                        if job:
                            self._cancelled.clear()
                            with store.db:
                                store.db.execute("UPDATE api_jobs SET status='running',updated=? WHERE id=?", (time.time(), job['id']))
                if job is None:
                    self._wake.wait(.25)
                    continue
                store.event(job['task'], 'queue_running', {'job': job['id'], 'operation': job['operation']})
                try:
                    store.check_stop()
                    if not self.owns_workspace(store.task(job['task']).get('workspace')):
                        raise Blocked('Queued task workspace mismatch; recreate in the intended workspace')
                    if job['operation'] == 'rollback':
                        with store.lock():
                            store.check_stop()
                            broker.rollback(job['task'])
                        task = store.task(job['task'])
                    else:
                        task = coordinator.resume(job['task'])
                    status, result = 'finished', task['status']
                except Exception as exc:
                    # Persist bounded error category only; no model/body/token content.
                    status, result = 'interrupted', type(exc).__name__
                    try:
                        with store.lock():
                            task = store.task(job['task'])
                            if task['status'] not in PRESERVE_ON_INTERRUPT:
                                task.update(status='BLOCKED', next_action='Job interrupted; inspect workspace and explicitly resume')
                                store.save(task)
                    except Blocked:
                        pass  # Another runner owns this task; only interrupt our queue job.
                with store.db:
                    store.db.execute('UPDATE api_jobs SET status=?,updated=?,result=? WHERE id=?',
                                     (status, time.time(), result, job['id']))
                store.event(job['task'], 'queue_finished', {'job': job['id'], 'status': status, 'result': result})
        finally:
            store.close()


def _read(store, path, query):
    if path == '/v1/status':
        return {'schema': 1, 'stopped': (store.root / 'STOP').exists(),
                'tasks': {r[0]: r[1] for r in store.db.execute("SELECT json_extract(data,'$.status'),count(*) FROM tasks GROUP BY 1")},
                'jobs': [dict(r) for r in store.db.execute('SELECT * FROM api_jobs ORDER BY id DESC LIMIT 100')]}
    if path == '/v1/desktop':
        from .desktop import desktop_status
        return desktop_status()
    if path == '/v1/tasks':
        return {'tasks': [json.loads(r[0]) for r in store.db.execute('SELECT data FROM tasks ORDER BY rowid DESC LIMIT 100')]}
    if path.startswith('/v1/tasks/') and IDENT.fullmatch(path.removeprefix('/v1/tasks/')):
        return store.task(path.removeprefix('/v1/tasks/'))
    if path == '/v1/approvals':
        return {'approvals': [dict(r) | {'action': json.loads(r['action'])} for r in
                             store.db.execute('SELECT * FROM approvals WHERE used=0 ORDER BY rowid DESC LIMIT 100')]}
    if path == '/v1/events':
        if set(query) - {'after', 'limit', 'task'} or any(len(v) != 1 for v in query.values()):
            raise ValueError('Invalid event query')
        after, limit = int(query.get('after', ['0'])[0]), int(query.get('limit', ['100'])[0])
        task = query.get('task', [None])[0]
        if after < 0 or not 1 <= limit <= 200 or (task is not None and not IDENT.fullmatch(task)):
            raise ValueError('Invalid event cursor, limit, or task')
        rows = store.db.execute('SELECT * FROM events WHERE seq>? AND (? IS NULL OR task=?) ORDER BY seq LIMIT ?',
                                (after, task, task, limit+1)).fetchall()
        events = [event_contract(dict(r)) for r in rows[:limit]]
        return {'events': events, 'next_cursor': events[-1]['seq'] if events else after, 'has_more': len(rows) > limit}
    if path == '/v1/agents':
        active = store.db.execute("SELECT task,operation FROM api_jobs WHERE status='running' ORDER BY id LIMIT 1").fetchone()
        task = store.task(active['task']) if active else None
        if task and task.get('kind') == 'project':
            cursor = task.get('step_cursor', 0)
            children = task.get('children', [])
            if cursor < len(children):
                task = store.task(children[cursor])
        agents = [{'id': name, 'role': name, 'status': 'active' if task and name == task.get('next_action') else 'idle',
                   'task_id': task['id'] if task else None} for name in ('worker', 'critic', 'broker', 'validator')]
        from .team_office import read_teams, roster_states
        runs = read_teams(store.root)
        for histories in list(runs.values())[:1]:
            states = roster_states(histories,time.time())
            for agent_id, events in histories.items():
                latest = events[-1]
                agents.append({'id': agent_id, 'role': latest['role'], 'status': states[agent_id],
                               'model': latest.get('model'), 'task_id': latest['task'], 'run_id': latest['run_id'],
                               'assignment': latest.get('assignment'), 'reported_at': latest['at']})
        return {'agents': agents}
    if path == '/v1/organization':
        from .organization import org_snapshot
        return org_snapshot(store)
    if path == '/v1/office':
        from .office_data import snapshot
        return snapshot(store)
    if path == '/v1/autonomous/status':
        from .autonomous import autonomous_status
        return autonomous_status(store)
    if path == '/v1/usage':
        calls = store.db.execute('SELECT count(*),coalesce(sum(reserved),0) FROM calls').fetchone()
        local = {'calls': 0, 'prompt_tokens': 0, 'output_tokens': 0}
        for row in store.db.execute("SELECT data FROM events WHERE kind='local_result'"):
            data = json.loads(row[0])
            local['calls'] += 1
            for key in ('prompt_tokens', 'output_tokens'):
                if type(data.get(key)) is int:
                    local[key] += data[key]
        return {'reserved_calls': calls[0], 'reserved_tokens': calls[1], 'local': local}
    raise LookupError('Route not found')


def event_contract(row):
    data = json.loads(row['data'])
    types = {'task_created': 'TASK_CREATED', 'queued': 'TASK_ASSIGNED', 'queue_running': 'TASK_STARTED',
             'action': 'TOOL_EXECUTED', 'critic': 'REVIEW_RESULT', 'approval_requested': 'APPROVAL_REQUIRED',
             'development_check': 'TEST_RESULT', 'stop': 'SYSTEM_STOPPED', 'clear_stop': 'SYSTEM_READY',
             'revision_requested': 'REWORK_REQUIRED', 'git_checkpoint': 'CHECKPOINT_CREATED'}
    kind = types.get(row['kind'], 'AUDIT_EVENT')
    if row['kind'] == 'state':
        kind = {'COMPLETED': 'TASK_COMPLETED', 'FAILED': 'TASK_FAILED', 'BLOCKED': 'TASK_BLOCKED',
                'ROLLED_BACK': 'TASK_ROLLED_BACK'}.get(data.get('status'), 'TASK_PROGRESS')
    if row['kind'] == 'team_activity':
        kind = 'TEAM_ACTIVITY'
    return {**row, 'schema': 1, 'type': kind, 'agent_id': data.get('agent_id',data.get('next_action')), 'data': data}


class _Handler(BaseHTTPRequestHandler):
    server_version = 'NEXUS'
    sys_version = ''

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, *args):
        pass  # Request paths and Authorization must never reach access logs.

    def _reply(self, code, value):
        body = self.server.service.safe(value)
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Connection', 'close')
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _request(self, write=False):
        service = self.server.service
        host = '127.0.0.1:' + str(self.server.server_port)
        if self.client_address[0] != '127.0.0.1' or self.headers.get_all('Host') != [host]:
            return self._reply(403, {'error': 'Invalid loopback Host'})
        origins = self.headers.get_all('Origin', [])
        if origins and origins != ['http://' + host]:
            return self._reply(403, {'error': 'Cross-origin requests are forbidden'})
        if self.headers.get('Sec-Fetch-Site') not in (None, 'none', 'same-origin'):
            return self._reply(403, {'error': 'Cross-site requests are forbidden'})
        auth = self.headers.get_all('Authorization', [])
        expected = [service.tokens['control']] if write else list(service.tokens.values())
        if len(auth) != 1 or not any(hmac.compare_digest(auth[0], 'Bearer ' + token) for token in expected):
            return self._reply(401, {'error': 'Valid bearer token required'})
        store = None
        try:
            url = urlsplit(self.path)
            if url.scheme or url.netloc or url.fragment or not self.path.startswith('/v1/'):
                raise ValueError('Invalid request target')
            query = parse_qs(url.query, keep_blank_values=True, max_num_fields=8)
            if url.path != '/v1/events' and query:
                raise ValueError('Query parameters are not accepted')
            store = Store(service.root)
            if not write:
                return self._reply(200, _read(store, url.path, query))
            if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1:
                raise ValueError('A single Content-Length is required')
            length = int(self.headers['Content-Length'])
            if not 2 <= length <= 32768:
                raise ValueError('JSON body must be 2..32768 bytes')
            if self.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
                raise ValueError('application/json required')
            raw = self.rfile.read(length)
            if len(raw) != length or any(token.encode() in raw for token in service.tokens.values()):
                raise ValueError('Invalid request body')
            def pairs(items):
                result = {}
                for key, value in items:
                    if key in result:
                        raise ValueError('Duplicate JSON property')
                    result[key] = value
                return result
            data = json.loads(raw, object_pairs_hook=pairs)
            if not isinstance(data, dict):
                raise ValueError('JSON object required')
            route = url.path
            code = 200
            if route == '/v1/tasks':
                if set(data) != {'goal'} or not isinstance(data['goal'], str) or not 1 <= len(data['goal'].strip()) <= 8000 or len(data['goal']) > 8000:
                    raise ValueError('Only goal (1..8000 characters) is accepted')
                result = service.enqueue(store, 'run', goal=data['goal'])
                code = 202
            elif route in ('/v1/stop', '/v1/clear-stop'):
                if data:
                    raise ValueError('Empty JSON object required')
                if route == '/v1/stop':
                    result = service.stop(store)
                else:
                    with service._mutex:
                        store.clear_stop()
                    result = {'stopped': False, 'note': 'Interrupted tasks require explicit resume'}
            elif route == '/v1/desktop/inspect':
                if set(data) != {'hwnd', 'pid'}:
                    raise ValueError('Explicit window and process required')
                from .desktop import inspect_window
                result = inspect_window(data['hwnd'], data['pid'], check_stop=store.check_stop)
                store.event('', 'desktop_inspected', {'hwnd': data['hwnd'], 'pid': data['pid'], 'read_only': True})
            elif re.fullmatch(r'/v1/projects/[0-9a-f]{32}/(accept-plan|accept-result)', route):
                if set(data) != {'hash'} or not isinstance(data['hash'], str) or not re.fullmatch('[0-9a-f]{64}', data['hash']):
                    raise ValueError('Exact displayed plan/result hash required')
                ident, operation = route.split('/')[-2:]
                coordinator = Coordinator(store, Broker(service.workspace, store), Router(store, service.config, allow_cloud=False))
                result = (coordinator.accept_plan if operation == 'accept-plan' else coordinator.accept_result)(ident, data['hash'])
            elif re.fullmatch(r'/v1/tasks/[0-9a-f]{32}/(resume|rollback)', route):
                if data:
                    raise ValueError('Empty JSON object required')
                _, _, _, ident, operation = route.split('/')
                result = service.enqueue(store, operation, ident=ident)
                code = 202
            elif re.fullmatch(r'/v1/approvals/[0-9a-f]{32}', route):
                if set(data) != {'hash'} or not isinstance(data['hash'], str) or not re.fullmatch(r'[0-9a-f]{64}', data['hash']):
                    raise ValueError('Exact pending action hash required')
                result = service.approve(store, route.rsplit('/', 1)[1], data['hash'])
            else:
                raise LookupError('Route not found')
            return self._reply(code, result)
        except Blocked as exc:
            self._reply(409, {'error': str(exc)})
        except (ValueError, TypeError, UnicodeError, RecursionError):
            self._reply(400, {'error': 'Invalid request schema'})
        except LookupError:
            self._reply(404, {'error': 'Route not found'})
        except Exception:
            self._reply(500, {'error': 'Control service error'})
        finally:
            if store is not None:
                store.close()

    def do_GET(self):
        self._request()

    def do_POST(self):
        self._request(write=True)

    def do_OPTIONS(self):
        self._reply(405, {'error': 'CORS is not enabled'})


def make_server(service, port=8765):
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError('Invalid port')
    server = ThreadingHTTPServer(('127.0.0.1', port), _Handler)
    server.daemon_threads = True
    server.service = service
    return server


def main(argv=None):
    from .installation import defaults
    paths = defaults()
    parser = argparse.ArgumentParser(description='NEXUS human-only local control API')
    parser.add_argument('--state', default=paths['state'])
    parser.add_argument('--workspace', default=paths['workspace'])
    parser.add_argument('--config', help='Human-owned local/mock JSON outside workspace')
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args(argv)
    config = {'mode': 'mock'}
    if args.config:
        path = Path(args.config).resolve()
        if path.is_relative_to(Path(args.workspace).resolve()) or path.stat().st_size > 16384:
            raise Blocked('Config must be small and outside generated workspace')
        config = json.loads(path.read_text(encoding='utf-8-sig'))
    service = ControlService(args.state, args.workspace, config)
    server = None
    try:
        server = make_server(service, args.port)
        service.start()
        print('NEXUS control API: http://127.0.0.1:' + str(server.server_port), flush=True)
        print('Read api-tokens.json only in your private local console. Never paste tokens in chat.', flush=True)
        server.serve_forever(poll_interval=.25)
    except KeyboardInterrupt:
        pass
    finally:
        if server:
            server.server_close()
        service.close()


if __name__ == '__main__':
    main()
