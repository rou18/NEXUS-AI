import hashlib
import json
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from nexus import devtools
from nexus.state import Blocked, Store

# A minimal real server-rendered app that satisfies the web-app contract's page
# behaviour: fetch-based create, 완료/삭제 buttons, textContent insertion.
APP = r'''
import json
import os
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DB = Path(__file__).with_name("tasks.db")


class Store:
    def __init__(self):
        self.db = sqlite3.connect(DB)
        self.db.execute("CREATE TABLE IF NOT EXISTS tasks "
                        "(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, "
                        "done INTEGER NOT NULL DEFAULT 0, priority INTEGER NOT NULL DEFAULT 3)")
        self.db.commit()

    def list(self):
        return [dict(id=row[0], title=row[1], done=bool(row[2]), priority=row[3]) for row in
                self.db.execute("SELECT id, title, done, priority FROM tasks ORDER BY id")]

    def create(self, title):
        title = (title or "").strip()
        if not title:
            raise ValueError("title required")
        cursor = self.db.execute("INSERT INTO tasks(title) VALUES (?)", (title,))
        self.db.commit()
        return dict(id=cursor.lastrowid, title=title, done=False)

    def update(self, task_id, data):
        if 'title' in data or 'priority' in data:
            key = 'title' if 'title' in data else 'priority'
            value = data[key]
            if key == 'title' and (not isinstance(value, str) or not value.strip()):
                raise ValueError('missing title')
            if key == 'priority' and (type(value) is not int or not 1 <= value <= 5):
                raise ValueError('bad priority')
            cursor = self.db.execute(f"UPDATE tasks SET {key}=? WHERE id=?", (value, task_id))
            self.db.commit()
            if not cursor.rowcount:
                raise LookupError("unknown")
            return dict(id=task_id, **{key:value})
        done = data.get('done')
        if not isinstance(done, bool):
            raise ValueError("done must be bool")
        cursor = self.db.execute("UPDATE tasks SET done=? WHERE id=?",
                                 (int(done), task_id))
        self.db.commit()
        if cursor.rowcount == 0:
            raise LookupError("unknown")
        return dict(id=task_id, done=done)

    def delete(self, task_id):
        cursor = self.db.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        self.db.commit()
        if cursor.rowcount == 0:
            raise LookupError("unknown")

    def close(self):
        self.db.close()


PAGE = """<!doctype html><html><head><meta charset="utf-8">
<title>NEXUS \uc5c5\ubb34</title></head><body><h1>NEXUS \uc5c5\ubb34</h1>
<input id="title" placeholder="\uc0c8 \uc5c5\ubb34"><button id="add">\ucd94\uac00</button>
<input id="search" type="search"><ul id="list"></ul><script>
const list=document.getElementById('list');
async function refresh(){const rows=await (await fetch('/api/tasks')).json();list.innerHTML='';
 for(const row of rows){const li=document.createElement('li');const span=document.createElement('span');
  if(!row.title.includes(document.getElementById('search').value))continue;
  span.textContent=row.title;
  li.dataset.taskId=row.id;
  const change=async data=>{await fetch('/api/tasks/'+row.id,{method:'PUT',
    headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});await refresh()};
  const edit=document.createElement('input');edit.dataset.field='title';edit.value=row.title;
  const save=document.createElement('button');save.textContent='수정';save.onclick=()=>change({title:edit.value});
  const priority=document.createElement('select');priority.dataset.field='priority';
  for(let i=1;i<=5;i++)priority.add(new Option(String(i),String(i)));
  priority.value=String(row.priority);priority.onchange=()=>change({priority:Number(priority.value)});
  const done=document.createElement('button');done.textContent=row.done?'\uc644\ub8cc \ucde8\uc18c':'\uc644\ub8cc';
  done.onclick=async()=>{await fetch('/api/tasks/'+row.id,{method:'PUT',
    headers:{'Content-Type':'application/json'},body:JSON.stringify({done:!row.done})});refresh()};
  const del=document.createElement('button');del.textContent='\uc0ad\uc81c';
  del.onclick=async()=>{await fetch('/api/tasks/'+row.id,{method:'DELETE'});refresh()};
  li.append(span,edit,save,priority,done,del);list.append(li)}}
document.getElementById('search').oninput=refresh;
document.getElementById('add').onclick=async()=>{const input=document.getElementById('title');
 const title=input.value;if(!title.trim())return;
 await fetch('/api/tasks',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({title})});input.value='';refresh()};
refresh();
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, payload, ctype="application/json"):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            return
        if self.path == "/api/tasks":
            store = Store()
            try:
                self._send(200, store.list())
            finally:
                store.close()
            return
        self._send(404, {"error": "not found"})

    def do_POST(self):
        store = Store()
        try:
            length = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(data, dict):
                raise ValueError("object required")
            self._send(201, store.create(data.get("title")))
        except ValueError:
            self._send(400, {"error": "invalid"})
        finally:
            store.close()

    def do_PUT(self):
        store = Store()
        try:
            task_id = int(self.path.rsplit("/", 1)[-1])
            length = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(length) or b"{}")
            self._send(200, store.update(task_id, data))
        except (ValueError, TypeError):
            self._send(400, {"error": "invalid"})
        except LookupError:
            self._send(404, {"error": "unknown"})
        finally:
            store.close()

    def do_DELETE(self):
        store = Store()
        try:
            task_id = int(self.path.rsplit("/", 1)[-1])
            store.delete(task_id)
            self._send(204, b"")
        except (ValueError, TypeError):
            self._send(400, {"error": "invalid"})
        except LookupError:
            self._send(404, {"error": "unknown"})
        finally:
            store.close()


server = ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("NEXUS_PORT", "8000"))),
                             Handler)
server.serve_forever()
'''


class BrowserImageTests(unittest.TestCase):
    def test_only_a_pinned_image_is_accepted(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'browser.json'
            with self.assertRaisesRegex(Blocked, 'Setup-Development'):
                devtools._browser_image(path)
            path.write_text('{"image": "nexus-browser:latest"}', encoding='utf-8')
            with self.assertRaisesRegex(Blocked, 'Unpinned browser image'):
                devtools._browser_image(path)
            path.write_text(json.dumps({'image': 'sha256:' + 'a' * 64}), encoding='utf-8')
            self.assertEqual(devtools._browser_image(path), 'sha256:' + 'a' * 64)


class BrowserAppTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(Path(temp.name) / 'state')
        self.addCleanup(self.store.close)

    @staticmethod
    def writer(payload=None, screenshots=('loaded.png', 'created.png', 'completed.png')):
        """Stand in for the pinned container: write the evidence the real one does."""
        def container(staging, args, store, task, deadline, **kwargs):
            out = Path(staging) / 'out'
            out.mkdir(exist_ok=True)
            if payload is not None:
                (out / 'browser-log.json').write_text(json.dumps(payload),
                                                      encoding='utf-8')
            for name in screenshots:
                (out / name).write_bytes(b'PNG-DATA')
            return {'exit_code': 0, 'stdout': '', 'stderr': ''}
        return container

    def run_with(self, payload, container=None):
        done = types.SimpleNamespace(returncode=0, stdout='', stderr='')
        with patch.object(devtools, '_browser_image', return_value='sha256:' + 'b' * 64), \
                patch.object(devtools, 'subprocess') as process, \
                patch.object(devtools, '_container',
                             side_effect=container or self.writer(payload)), \
                patch.object(devtools, '_docker_logs', return_value='server ok'):
            process.run.return_value = done
            return devtools.run_browser_app({'app.py': APP}, self.store, 'browser')

    def test_missing_entry_point_is_refused_before_any_container(self):
        with patch.object(devtools, '_container') as run:
            with self.assertRaisesRegex(Blocked, 'app.py'):
                devtools.run_browser_app({'README.md': '# x\n'}, self.store, 'browser')
        run.assert_not_called()

    def test_logged_interaction_evidence_is_kept_and_hashed(self):
        payload = {'passed': True, 'title': 'NEXUS 업무',
                   'http': [{'path': '/api/tasks', 'status': 200}],
                   'interactions': [
                       {'name': 'create through the form', 'ok': True},
                       {'name': 'complete through the page', 'ok': True},
                       {'name': 'delete through the page', 'ok': True}],
                   'console_errors': [], 'exceptions': [],
                   'screenshots': [{'name': 'loaded'}]}
        evidence = self.run_with(payload)
        self.assertTrue(evidence['passed'])
        self.assertEqual(evidence['page_title'], 'NEXUS 업무')
        self.assertEqual(evidence['http'][0]['status'], 200)
        self.assertIn('loaded.png', evidence['artifacts'])
        self.assertIn('browser-log.json', evidence['artifacts'])
        self.assertEqual(evidence['artifacts']['loaded.png']['sha256'],
                         hashlib.sha256(b'PNG-DATA').hexdigest())
        events = [row[0] for row in self.store.db.execute(
            "SELECT kind FROM events WHERE task='browser'")]
        self.assertIn('browser_app_check', events)

    def test_interaction_failure_is_reported_not_hidden(self):
        payload = {'passed': False, 'reason': 'delete through the page: no-button',
                   'interactions': [{'name': 'delete through the page', 'ok': False}],
                   'console_errors': [], 'exceptions': [], 'http': []}
        evidence = self.run_with(payload)
        self.assertFalse(evidence['passed'])
        self.assertIn('no-button', evidence['reason'])

    def test_a_pass_without_a_browser_log_is_not_accepted(self):
        evidence = self.run_with(None)
        self.assertFalse(evidence['passed'])
        self.assertIn('no interaction log', evidence['reason'])

    def test_a_pass_without_a_screenshot_is_not_accepted(self):
        payload = {'passed': True, 'title': 'NEXUS 업무', 'http': [],
                   'interactions': [{'name': 'create through the form', 'ok': True}],
                   'console_errors': [], 'exceptions': [], 'screenshots': []}
        evidence = self.run_with(payload, container=self.writer(payload, screenshots=()))
        self.assertFalse(evidence['passed'])
        self.assertIn('screenshot', evidence['reason'])


@unittest.skipUnless(os.environ.get('NEXUS_CONTAINER_TESTS') == '1',
                     'explicit local Docker integration')
class BrowserAppLiveTests(unittest.TestCase):
    def test_real_server_is_driven_in_isolated_chromium(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        store = Store(Path(temp.name) / 'state')
        self.addCleanup(store.close)
        evidence = devtools.run_browser_app(
            {'app.py': APP, 'README.md': '# x\n'}, store, 'browser-live')
        self.assertTrue(evidence['passed'], evidence.get('reason'))
        names = {row['name'] for row in evidence['interactions']}
        for required in ('create through the form', 'complete through the page',
                         'delete through the page', 'stored markup stays text',
                         'edit title through the page', 'change priority through the page',
                         'search excludes unmatched tasks', 'search finds matching task'):
            self.assertIn(required, names)
        self.assertEqual(evidence['console_errors'], [])
        self.assertEqual(evidence['exceptions'], [])
        self.assertTrue(any(name.endswith('.png') for name in evidence['artifacts']))


if __name__ == '__main__':
    unittest.main()
