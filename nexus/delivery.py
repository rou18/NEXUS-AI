"""Project production whose build and trusted acceptance run in one container.

The analysis, repair, review and packaging workflow is retained. Generated
code is never executed on the host: the checker receives a writable copy in a
digest-pinned, network-disabled, non-root container, and its result must be
bound to the hash of the generated source or it is refused as forged. A kind
without a verified backend (Paper needs a second pinned toolchain) and an
unavailable Docker engine stay BLOCKED before any model call. Unit tests mock
this boundary, so their results are orchestration evidence, not acceptance.
"""
import hashlib
import json
import re
import tempfile
import time
import zipfile
from pathlib import Path

from . import ai_dev, devtools, isolation
from .local import MODEL
from .state import Blocked, digest

SLUG = re.compile(r'^[a-z][a-z0-9-]{2,30}$')
AGENT = re.compile(r'^[A-Za-z0-9_-]{1,40}$')
FORBIDDEN_ROOT = {'.env', 'credentials', 'id_rsa', '.git', 'config.json', 'state.db'}
SKIP_PARTS = {'__pycache__', '.pytest_cache', '.mypy_cache'}
SKIP_TARGET = ('target/classes', 'target/generated-sources', 'target/maven-',
               'target/surefire-reports', 'target/test-classes')

CONTRACTS = {
    'web-app': {
        'build': 'python',
        'acceptance': 'check_task_board.py',
        'features': [
            '업무를 등록하고 목록으로 조회할 수 있다',
            '업무의 진행 상태(done)를 수정할 수 있다',
            '업무를 삭제할 수 있고 없는 업무는 404로 거절한다',
            '빈 제목과 잘못된 상태 값은 400으로 거절한다',
            '데이터는 SQLite에 저장되어 서버 재시작 후에도 유지된다',
            '기본 사용자 화면(/)과 REST API를 제공한다',
            '기능별 unittest와 실행 방법 문서를 제공한다',
        ],
        'files': {
            'app.py': (
                'One self-contained Python file using ONLY the standard library.\n'
                'Start the file with an import line for EVERY module the code uses. '
                'Reading NEXUS_PORT needs import os at the top; a NameError at '
                'startup fails acceptance.\n'
                'Storage:\n'
                '- Create a sqlite3 database at Path(__file__).with_name("tasks.db").\n'
                '- Define class TaskStore(db_path) that creates its connection in '
                '__init__ and closes it in close(). Never call an attribute that '
                'sqlite3 does not document (a connection has no .closed).\n'
                '- list() -> list of dicts {"id": int, "title": str, "done": '
                'bool}; done must be a Python bool read from the SQLite integer.\n'
                '- create(title) -> dict; raise ValueError unless title is a '
                'non-empty string after strip.\n'
                '- update(task_id, done) -> dict; raise ValueError when done is not '
                'a bool, LookupError when the id is unknown.\n'
                '- delete(task_id) -> None; raise LookupError when the id is '
                'unknown, checked with cursor.rowcount == 0.\n'
                '- Use parameterized SQL only. Never open a database or start a '
                'server during module import.\n'
                '- Open one TaskStore per request and close it in a finally block. '
                'A connection left open after a SELECT keeps a shared lock and '
                'blocks every later write until the client times out.\n'
                'Server:\n'
                '- Serve with ThreadingHTTPServer (not the single-thread '
                'HTTPServer) bound to 127.0.0.1, port from env NEXUS_PORT or '
                '8000. JSON replies use application/json.\n'
                '- At the bottom use if __name__ == "__main__": and call '
                'serve_forever() on the MAIN thread. Never start the server in a '
                'threading.Thread and never let the main thread return while '
                'serving.\n'
                '- Create the tables on startup and commit every write. Never put '
                'non-ASCII text inside a bytes literal: build the HTML as a str and '
                'encode it with UTF-8 before writing the body.\n'
                'Routes:\n'
                '- GET / -> 200 text/html page containing "NEXUS 업무" and a <form> '
                'or <button>.\n'
                '- GET /api/tasks -> 200 list.\n'
                '- POST /api/tasks JSON {"title": str} -> 201 object.\n'
                '- PUT /api/tasks/<id> JSON {"done": bool} -> 200 object.\n'
                '- DELETE /api/tasks/<id> -> 204 with an empty body.\n'
                '- Other GET paths -> 404; other methods -> 405.\n'
                'Page behavior (a plain form cannot post to this JSON API):\n'
                '- <form method="POST"> sends application/x-www-form-urlencoded, so a '
                'json.loads of the body fails and the browser shows 400. Register '
                'with fetch instead: preventDefault, POST application/json, then '
                'refresh the list from GET /api/tasks.\n'
                '- The page must render the current tasks with 완료/완료 취소 and 삭제 '
                'buttons wired to PUT and DELETE; otherwise the page is unusable '
                'without a separate REST client.\n'
                '- Insert every title and error message with textContent, never '
                'innerHTML: a stored "<script>" title must appear as text and must '
                'never execute.\n'
                'Path parsing and error replies (a repeated real failure):\n'
                '- Read the id from the LAST path segment: '
                'urlparse(self.path).path.rstrip("/").split("/")[-1]. Never '
                'require the whole path to split into exactly three parts; '
                '"/api/tasks/7" splits into four.\n'
                '- BaseHTTPRequestHandler.send_error(code, dict) raises TypeError '
                'because its second argument is an HTML explanation string. Send '
                'JSON errors with self.send_response(code), a '
                'Content-Type: application/json; charset=utf-8 header, '
                'self.end_headers() and a json.dumps({"error": msg}) body. An '
                'unhandled exception drops the connection and the client sees no '
                'response.\n'
                '- Use these two helpers verbatim as the shape of the requirement:\n'
                '  def _task_id(self):\n'
                '      return urlparse(self.path).path.rstrip("/").split("/")[-1]\n'
                '  def _json(self, code, payload):\n'
                '      body = json.dumps(payload, ensure_ascii=False).encode("utf-8")\n'
                '      self.send_response(code)\n'
                '      self.send_header("Content-Type", "application/json; charset=utf-8")\n'
                '      self.send_header("Content-Length", str(len(body)))\n'
                '      self.end_headers()\n'
                '      self.wfile.write(body)\n'
                '  The storage, validation, routing and page behaviour are still '
                'yours to implement.\n'
                'Rejections, each with JSON {"error": str}:\n'
                '- POST 400: invalid JSON, a body that is valid JSON but not an '
                'object (an array), or an empty/missing title.\n'
                '- Read Content-Length with int(self.headers.get("Content-Length") '
                'or 0). A missing Content-Length, an empty body or a missing title '
                'must still answer 400 JSON: a KeyError or AttributeError raised '
                'before the try block drops the connection and the checker records '
                'status=0.\n'
                '- PUT 400: invalid done, invalid JSON, a non-object body, or a path '
                'id that is not an integer. PUT 404: unknown id.\n'
                '- DELETE 400: a path id that is not an integer. DELETE 404: unknown '
                'id.\n'
                'Error mapping, exactly:\n'
                '- A ValueError from your own validation -> 400. A LookupError from '
                'TaskStore -> 404. Never answer 400 for an unknown id and never '
                'answer 404 for invalid input.\n'
                '- Write the status number into each route yourself (404 in the '
                'unknown-id branch, 400 in the invalid-input branch). Never pass an '
                'exception to the status argument: e.args[0] is the message text, '
                'not a number, so self._json(e.args[0], ...) raises and the client '
                'receives no response.\n'
                '- Handle every other exception too: an unhandled one drops the '
                'connection and no response reaches the client.'),
            'tests/test_app.py': (
                'unittest tests for TaskStore only, using a temporary database file. '
                'Call only the real interface: create(title), list(), '
                'update(task_id, done), delete(task_id). An invalid done value is '
                'tested through update, never through create, and create never '
                'takes a done value: store.create("업무") and '
                'store.update(task_id, True) are the exact calls. '
                'Cover create/list/update/delete, empty title ValueError, invalid '
                'done ValueError, unknown id LookupError and persistence after '
                'reopening the same database file. Register self.addCleanup(store.close) '
                'immediately for EVERY TaskStore created, including new_store in '
                'the persistence test. All connections must close before deleting '
                'the temporary directory; register directory cleanup first. '
                'Never start a server, never '
                'bind a port and finish in a few seconds. Import the real app '
                'module.'),
            'README.md': (
                'README with the exact run command (python app.py), the NEXUS_PORT '
                'variable, the API routes and how to run the tests. Never name '
                'Flask, Django, FastAPI or any framework the code does not '
                'import; a README that mentions Flask is rejected by the checker.'),
        },
        'required': ('app.py', 'tests/test_app.py', 'README.md'),
        'min_bytes': {'app.py': 1500, 'tests/test_app.py': 80, 'README.md': 80},
    },
    'cli-app': {
        'build': 'python',
        'acceptance': 'check_file_report.py',
        'mapping': {'R1':['json_exit_and_schema','json_total'],
                    'R2':['json_extension_counts','json_total_bytes','json_largest','json_sizes'],
                    'R3':['csv_exit','csv_extension_counts','csv_header','csv_sizes'],
                    'R4':['invalid_path','invalid_format'],
                    'R5':['input_unchanged','no_output_in_input','log_file','skip_links','refuse_input_log','relative_log','sibling_log'],
                    'R6':['readme_commands','unittest_suite']},
        'features': [
            '명령어로 지정 폴더를 재귀 분석한다',
            '확장자별 파일 수와 용량 통계를 낸다',
            'JSON과 CSV 보고서를 표준 출력으로 낸다',
            '잘못된 경로는 오류 메시지와 함께 0이 아닌 코드로 종료한다',
            '원본 파일을 수정·생성·삭제하지 않는 읽기 전용 도구다',
            '기능별 unittest와 사용 설명서를 제공한다',
        ],
        'files': {
            'analyzer.py': (
                'CLI: python analyzer.py PATH [--format json|csv] [--log FILE]. '
                'Use argparse. PATH must be an existing directory; on a missing or '
                'invalid path print an error to stderr and exit 2; an unsupported '
                'format exits 2 (argparse choices).\n'
                'Scan recursively with os.walk(followlinks=False). Never follow '
                'symlinks (explicitly skip symlink files before stat) and never modify, '
                'create or delete anything inside PATH. Resolve paths and reject --log '
                'under PATH with exit status 2 before writing. Compare resolved pathlib paths using is_relative_to, not string prefix. Preserve function names.\n'
                'JSON report on stdout: {"root": str, "total_files": int, '
                '"total_bytes": int, "by_extension": {"<ext with dot>": {"count": '
                'int, "bytes": int}}, "largest": {"path": str, "bytes": int} or '
                'null for an empty folder}. Extensions are the lowercased suffix '
                'such as ".py"; files without a suffix use "".\n'
                'CSV report with --format csv: header "extension,count,bytes" and '
                'one aggregated row per extension sorted by extension. Use csv.writer '
                'for escaping and avoid nested quotes in f-strings.\n'
                '--log FILE is optional; when given append one plain line per run '
                '(time, root, file count). Exit 0 on success. Define '
                '`def main(argv=None)` and parse the optional list so tests can '
                'pass an argument list.'),
            'tests/test_analyzer.py': (
                'unittest tests for the extension aggregation and invalid path '
                'handling, using tempfile.TemporaryDirectory only and no network. '
                'Import os, unittest, tempfile, analyzer and any other modules you use. '
                'Preserve passing tests. Use self.assertRaises(SystemExit) when main exits. '
                'Create any subdirectory before '
                'writing a file into it. Write two tests: one that builds a folder '
                'with one .py and one .txt file, calls the real stats function and '
                'asserts total_files == 2 and the .py/.txt counts; one that calls '
                'the real entry point with a missing path and expects exit code 2 '
                'or SystemExit(2).'),
            'README.md': (
                'README: python analyzer.py PATH --format json, --format csv, --log outside PATH, '
                'JSON keys root/total_files/total_bytes/by_extension/largest, CSV extension,count,bytes, '
                'success 0, invalid input 2, python -m unittest discover -s tests. No license claims.'),
        },
        'required': ('analyzer.py', 'tests/test_analyzer.py', 'README.md'),
        'min_bytes': {'analyzer.py': 900, 'tests/test_analyzer.py': 80,
                      'README.md': 80},
    },
    'paper-plugin': {
        'build': 'maven',
        'acceptance': 'check_paper_plugin.py',
        'features': [
            'Paper 1.21 계열 API로 컴파일되는 Maven 플러그인이다',
            '/nexus 명령어를 제공하고 nexus.use 권한을 검사한다',
            '플레이어 접속 이벤트를 처리한다',
            'config.yml 기본 설정을 읽는다',
            '명령어 오류와 예외를 로그로 남긴다',
            'plugin.yml과 README, 재현 가능한 Maven 빌드를 제공한다',
        ],
        'files': {
            'pom.xml': (
                'Exact Maven project: groupId com.nexus, artifactId nexus-plugin, '
                'version 1.0.0, packaging jar, maven.compiler.release 21, '
                'project.build.sourceEncoding UTF-8. Repository papermc with url '
                'https://repo.papermc.io/repository/maven-public/. Dependency '
                'io.papermc.paper:paper-api:1.21.11-R0.1-SNAPSHOT with scope '
                'provided. build finalName nexus-plugin and '
                'maven-compiler-plugin 3.13.0 with release 21. No other plugins.'),
            'src/main/java/com/nexus/plugin/NexusPlugin.java': (
                'package com.nexus.plugin; public final class NexusPlugin extends '
                'JavaPlugin implements CommandExecutor, Listener. onEnable: call '
                'saveDefaultConfig(), register the "nexus" command executor and '
                'register this listener inside try/catch that logs the failure. '
                'onDisable: log a message. onCommand: if the sender lacks '
                'permission "nexus.use" send a denial and return true; with no args '
                'send usage; otherwise reply "NEXUS: <first argument>". Return true. '
                'onPlayerJoin (PlayerJoinEvent): send a short join message. Use the '
                'Paper/Bukkit API only and no deprecated methods.'),
            'src/main/resources/plugin.yml': (
                'name NexusPlugin, version 1.0.0, main '
                'com.nexus.plugin.NexusPlugin, api-version 1.21, command nexus '
                'with description/usage, permission nexus.use default true.'),
            'src/main/resources/config.yml': 'prefix: "NEXUS"',
            'README.md': (
                'README with Maven build command, produced JAR path, install steps, '
                '/nexus command, permission, config file and the note that a Paper '
                'server run was not verified on this machine.'),
        },
        'required': ('pom.xml', 'src/main/java/com/nexus/plugin/NexusPlugin.java',
                     'src/main/resources/plugin.yml', 'README.md'),
        'min_bytes': {'pom.xml': 700,
                      'src/main/java/com/nexus/plugin/NexusPlugin.java': 900,
                      'src/main/resources/plugin.yml': 80,
                      'src/main/resources/config.yml': 3, 'README.md': 80},
    },
}


# S20-C: these features were requested but absent from the old acceptance contract.
CONTRACTS['web-app']['features'].extend([
    '업무 제목을 수정하고 제목 검색으로 일치하는 업무만 조회한다',
    '우선순위 1~5를 변경하며 잘못된 값은 400으로 거부한다',
])
CONTRACTS['web-app']['files']['app.py'] += (
    '\nAdditional mandatory task-board contract:\n'
    '- Keep TaskStore.create(title), list(), update(task_id, done), delete(task_id), close() compatible. '
    'Every row also has integer priority (default 3). Add edit(task_id,title), set_priority(task_id,priority), '
    'search(query). edit rejects blank/non-string title; priority must be type int (not bool) in 1..5 '
    'and done must be type bool. Never coerce with int() or bool(): check type(value) is int / '
    'type(value) is bool first, so "yes", "high", True as a priority and 1 as done are refused with 400 '
    'instead of being converted. '
    'Unknown IDs raise LookupError. list/search return id,title,done,priority. SQLite persists all fields.\n'
    '- GET /api/tasks?q=<query> filters by title substring; use urlparse and parse_qs, parameterized SQL. '
    'GET /api/tasks without q still lists all rows. PUT accepts any nonempty subset of title,done,priority; '
    'validate ALL supplied fields before writing anything. Empty or unknown fields return 400. '
    'Retain existing done-only update behavior. Never serve source, SQLite files or arbitrary paths.\n'
    '- Branch per supplied field in PUT: call store.update(task_id, data["done"]) only when '
    '"done" is in the body, store.edit(task_id, data["title"]) only when "title" is in the body, '
    'and store.set_priority(task_id, data["priority"]) only when "priority" is in the body. '
    'Never pass data.get("done") or data.get("title") for a field the client did not send: the '
    'absent value is None, so update() answers 500 "Done must be a boolean" and edit() raises '
    'AttributeError on None.strip(). A done-only PUT must leave title unchanged, and a '
    'title+priority PUT must not require done.\n'
    '- Functional HTML controls: creation input id="title"; search input id="search" filters the visible list '
    'on input using q. Each task is a row with data-task-id set to its numeric ID, a span with title textContent, '
    'an editable input data-field="title", a 수정 button saving the input title via PUT, '
    'and select data-field="priority" with options 1..5 saving priority on change. '
    'Retain 완료 and 삭제 buttons. No prompt/alert/confirm dialogs. Do not use first-child indexes. '
    'After every write refresh the list. Preserve XSS input literally with textContent/value.\n')
CONTRACTS['web-app']['files']['tests/test_app.py'] += (
    '\nAlso test edit, search, set_priority, priority validation and persistence using the real methods. '
    'Do not add HTTP server tests; the trusted checker owns HTTP and browser testing.')

# S35R: the delivered app answered 500 to every /api/tasks request and the
# report only carried the access log. These two rules are the measured causes.
CONTRACTS['web-app']['files']['app.py'] += (
    '\nS35R mandatory import and handler rules (a real delivered app failed with 500):\n'
    '- Import Path explicitly at the top: `from pathlib import Path`. The database '
    'path is Path(__file__).with_name("tasks.db"). Using Path without that import '
    'raises NameError in every route handler, so the client only sees an empty 500.\n'
    '- Set `store = None` before try in EVERY do_* handler and `return` immediately '
    'after every error reply. A finally block that reads an unbound store raises '
    'UnboundLocalError, and a handler that keeps running after a 400 writes a '
    'second response.\n'
    '- Never call self.send_error with a dict (its second argument is an HTML '
    'string, so it raises TypeError). Every error including 500 goes through '
    '_json with an integer status and {"error": str(exc)}.\n'
    '- Never pass an exception message as the status: write '
    '_json(400, {"error": str(exc)}), never _json(e.args[0], ...).\n'
    '- Validate with exact types: `type(value) is bool` for done and '
    '`type(value) is int` for priority, so True is not accepted as a priority.\n')


# S28 P0-01: the personal expense tracker. Same delivery path, own contract and
# own trusted checker; the feature list is the ten approved requirements in the
# same order, so requirement D<n> is always feature <n>.
CONTRACTS['expense-app'] = {
    'build': 'python',
    'acceptance': 'check_expense_app.py',
    'features': [
        '지출을 날짜·카테고리·금액·메모로 등록할 수 있다',
        '등록한 지출의 금액과 메모를 수정할 수 있다',
        '지출을 삭제할 수 있고 없는 지출은 404로 거절한다',
        '지출 목록을 조회할 수 있다',
        '날짜와 카테고리로 일치하는 지출만 검색한다',
        '월별 지출 합계와 카테고리별 합계를 계산한다',
        '데이터는 SQLite에 저장된다',
        '잘못된 입력은 400으로 거절한다',
        '서버를 재시작해도 데이터가 유지된다',
        '기존 웹 앱 UI 규약(HTML 폼, data-field, data-expense-id)을 재사용한다',
    ],
    'files': {
        'app.py': (
            'One self-contained Python file using ONLY the standard library.\n'
            'Storage:\n'
            '- Create a sqlite3 database at Path(__file__).with_name("expenses.db") with '
            'table expenses(id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT NOT NULL, '
            'category TEXT NOT NULL, amount INTEGER NOT NULL, memo TEXT NOT NULL DEFAULT \'\'). '
            'Create the table on startup, commit every write and use parameterized SQL only. '
            'Never open a database or start a server during module import.\n'
            '- class ExpenseStore(db_path): open the connection in __init__, close it in close().\n'
            '  * add(date, category, amount, memo="") -> dict {id, date, category, amount, memo}; '
            'amount must be a Python int in the returned dict.\n'
            '  * list(date=None, category=None, query=None) -> list of those dicts ordered by '
            'date DESC then id DESC. Filters run in SQL: date = ? when date is given, '
            'category = ? when category is given, and query matches memo OR category with '
            'LIKE \'%\' || ? || \'%\' when query is given.\n'
            '  * update(expense_id, fields) -> dict. fields holds any subset of '
            'date/category/amount/memo. Validate EVERY supplied value before writing, build '
            'the UPDATE from the supplied keys only, and raise LookupError when the id is unknown. '
            'A supplied field that is present but invalid raises ValueError and writes nothing.\n'
            '  * delete(expense_id) -> None; raise LookupError when unknown, checked with '
            'cursor.rowcount == 0.\n'
            '  * monthly_total(month) -> {"month": month, "total": int, "by_category": {name: int}} '
            'counting only rows whose date starts with "YYYY-MM" for that month.\n'
            '  * Validation shared by add and update (never coerce, always check the type first):\n'
            '      date: str, parsed with datetime.date.fromisoformat, otherwise ValueError.\n'
            '      category: str, strip() non-empty and len <= 30, otherwise ValueError.\n'
            '      amount: type(value) is int (True, "1000" and 1000.0 are invalid) and '
            '1 <= value <= 100000000, otherwise ValueError.\n'
            '      memo: str (may be "") and len <= 200, otherwise ValueError.\n'
            'Server:\n'
            '- Serve with ThreadingHTTPServer bound to 127.0.0.1, port from env NEXUS_PORT or 8000.\n'
            '- At the bottom use if __name__ == "__main__": and call serve_forever() on the MAIN '
            'thread. Never serve from a started thread and never return from main while serving.\n'
            '- Read the id from the LAST path segment: '
            'urlparse(self.path).path.rstrip("/").split("/")[-1]. '
            'Read the body length with int(self.headers.get("Content-Length") or 0); a missing '
            'header or empty body must still answer 400 JSON instead of raising.\n'
            '- JSON helper:\n'
            '  def _json(self, code, payload):\n'
            '      body = json.dumps(payload, ensure_ascii=False).encode("utf-8")\n'
            '      self.send_response(code)\n'
            '      self.send_header("Content-Type", "application/json; charset=utf-8")\n'
            '      self.send_header("Content-Length", str(len(body)))\n'
            '      self.end_headers()\n'
            '      self.wfile.write(body)\n'
            '  Never call self.send_error(code, dict): its second argument is an HTML string, so '
            'it raises TypeError and the client receives no response. Write the status number '
            'yourself (400 in the invalid branch, 404 in the unknown-id branch); never pass an '
            'exception to the status argument.\n'
            '  Open one ExpenseStore per request and close it in a finally block: a connection '
            'left open after a SELECT keeps a shared lock and blocks later writes.\n'
            'Routes (all JSON errors are {"error": str}):\n'
            '- Match the request path exactly. Use `path = urlparse(self.path).path` and '
            'treat `path == "/"` (or the empty string) as the home page. Never rstrip("/") '
            'the whole path and then compare it to "/": "/" becomes "" and the home page '
            'returns 404 while the API still works. rstrip("/") may only be applied to the '
            'trailing id segment.\n'
            '- GET / -> 200 text/html containing "NEXUS 지출", a <form and a <button. The query '
            'string may carry date=, category= and q=; pass them to store.list() so the page shows '
            'the filtered rows. Render each expense as <tr data-expense-id="<id>"> holding the '
            'date, category and memo as text, the amount as text, an '
            '<input data-field="amount" type="number" value="<amount>">, a <button>수정</button> '
            'and a <button>삭제</button>.\n'
            '  The page must also contain: <input id="date" type="date" value="<today YYYY-MM-DD>">, '
            '<input id="amount" type="number" min="1">, <select id="category"> with the options '
            '식비/교통/주거/쇼핑/기타, <input id="memo">, <button id="create">등록</button>, a '
            '<form method="GET"> filter with <input name="date" type="date"> and '
            '<select name="category"> plus a submit button, and <input id="month" type="month" '
            'value="<current YYYY-MM>"> next to <strong id="monthly-total">.\n'
            '  The inline script must: create on #create click with fetch POST /api/expenses '
            '{"date": #date value, "category": #category value, "amount": Number(#amount value), '
            '"memo": #memo value} and location.reload() on 201; save a row with fetch PUT '
            '/api/expenses/<id> {"amount": Number(its input value)} and reload on the 수정 button; '
            'delete a row with fetch DELETE /api/expenses/<id> and reload on the 삭제 button; load '
            'GET /api/summary?month=<#month value> on page load and set #monthly-total '
            'textContent to String(total). Insert every value and error with textContent, never '
            'innerHTML, and use no alert/prompt/confirm.\n'
            '- GET /api/expenses -> 200 list; honour optional date=, category= and q= query params '
            '(parse the query with urlparse and parse_qs).\n'
            '- POST /api/expenses JSON {"date": str, "category": str, "amount": int, '
            '"memo": str} -> 201 the created object. 400 for invalid JSON, a body that is valid '
            'JSON but not an object, or a ValueError. Read the fields with data.get(...) and '
            'validate them yourself before storing: a payload with a missing key must answer '
            '400 JSON, never raise TypeError (store.add(**data) with a missing key drops the '
            'connection and the client sees status 0). Check `isinstance(data, dict)` '
            'immediately after json.loads and answer 400 when it is not: a JSON list has no '
            '.keys(), so calling data.keys() or data.get() on it raises AttributeError, the '
            'connection drops and the client sees status 0. Apply the same object check in PUT.\n'
            '- PUT /api/expenses/<id> JSON with any subset of date/category/amount/memo -> 200 the '
            'updated row. 400 for a non-integer path id, invalid JSON, a non-object body or a '
            'ValueError. 404 for an unknown id.\n'
            '- DELETE /api/expenses/<id> -> 204 with an empty body; 400 for a non-integer id; '
            '404 for an unknown id.\n'
            '- GET /api/summary?month=YYYY-MM -> 200 {"month", "total", "by_category"}. 400 when '
            'month is missing, not YYYY-MM, or not a real month (check with '
            'datetime.datetime.strptime(month, "%Y-%m")).\n'
            '- Every other GET path -> 404; other methods -> 405. Never serve source, the SQLite '
            'file or an arbitrary path.'),
        'tests/test_app.py': (
            'unittest tests for ExpenseStore only, using a temporary database file and no '
            'network. Call only the real interface: add(date, category, amount, memo), '
            'list(...), update(expense_id, fields), delete(expense_id), monthly_total(month) '
            'and close(). Cover add/list, update amount and memo, delete, empty category '
            'ValueError, invalid amount (0, "1000", True) ValueError, invalid date ValueError, '
            'unknown id LookupError for update and delete, monthly_total totals and '
            'by_category, and persistence after reopening the same database file. Write at '
            'least eight test methods. Register self.addCleanup(store.close) immediately for '
            'EVERY store created, register the temporary-directory cleanup first, import the '
            'real app module and never start a server.'),
        'README.md': (
            'README with the exact run command (python app.py), the NEXUS_PORT variable, every '
            'API route with its status codes, the SQLite file name and how to initialise it, and '
            'the unittest command. Never name Flask, Django, FastAPI or any framework the code '
            'does not import.'),
    },
        'required': ('app.py', 'tests/test_app.py', 'README.md'),
    'min_bytes': {'app.py': 2500, 'tests/test_app.py': 800, 'README.md': 200},
    # Requirement id -> trusted check names. The delivery engine writes this
    # mapping into the ZIP itself so a reader never has to trust the model's
    # word for which requirement a check covers.
    'mapping': {
        'R1': ['create_expense', 'create_second', 'list_fields'],
        'R2': ['update_amount', 'update_persisted', 'update_memo',
               'reject_update_string', 'reject_update_zero', 'reject_update_bool',
               'reject_update_array', 'reject_update_id'],
        'R3': ['delete_expense', 'delete_persisted', 'delete_unknown',
               'reject_delete_id'],
        'R4': ['list_initial', 'list_all', 'list_newest_first', 'list_fields'],
        'R5': ['search_by_date', 'search_by_category', 'search_by_text',
               'search_no_match'],
        'R6': ['monthly_total', 'monthly_by_category', 'summary_after_restart',
               'reject_month_missing', 'reject_month_shape', 'reject_month_text',
               'reject_month_impossible'],
        'R7': ['create_before_restart', 'persistence_after_restart'],
        'R8': ['reject_missing_fields', 'reject_missing_amount',
               'reject_zero_amount', 'reject_string_amount', 'reject_bool_amount',
               'reject_float_amount', 'reject_bad_date', 'reject_korean_date',
               'reject_empty_category', 'reject_array_body',
               'reject_invalid_json', 'update_unknown',
               'reject_path_/../etc/passwd', 'reject_path_/app.py',
               'reject_path_/expenses.db'],
        # 'restart' only exists when the restart itself fails, so it can never
        # be a passing requirement check; persistence_after_restart proves it.
        'R9': ['create_before_restart', 'persistence_after_restart'],
        'R10': ['home_page', 'home_element_date', 'home_element_amount',
                'home_element_category', 'home_element_memo',
                'home_element_create', 'home_element_month',
                'home_element_monthly-total', 'home_row_attribute',
                'browser_interaction'],
    },
}


def _workspace(workspace):
    if not isinstance(workspace, str) or not workspace.strip():
        raise Blocked('프로젝트를 만들 작업 폴더가 필요합니다')
    try:
        root = Path(workspace).resolve()
    except OSError as exc:
        raise Blocked('유효하지 않은 작업 폴더입니다') from exc
    if not root.is_dir():
        raise Blocked('작업 폴더가 존재하지 않습니다: ' + str(root))
    if any(part.lower() in FORBIDDEN_ROOT for part in root.parts):
        raise Blocked('민감한 경로에는 프로젝트를 만들 수 없습니다')
    return root


TEXT_SUFFIXES = ('.py', '.md', '.html', '.css', '.js', '.mjs', '.cjs',
                 '.json', '.yml', '.yaml', '.txt', '.svg')
MAX_TEXT_BYTES = 2 * 1024 * 1024


def _require_isolation(kind=None):
    # Only a kind whose build and trusted acceptance both run inside one
    # digest-pinned container has a backend. Nothing here can be enabled by an
    # environment variable, and the host is never used as a fallback.
    refusal = isolation.reason(kind)
    if refusal:
        raise Blocked(refusal)


def _kind(contract):
    for name, value in CONTRACTS.items():
        if value is contract:
            return name
    raise Blocked('Unknown delivery contract')


def _project_files(target):
    files, size = {}, 0
    for path in sorted(target.rglob('*')):
        if not path.is_file():
            continue
        if any(part in SKIP_PARTS for part in path.parts):
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding='utf-8')
        except (UnicodeError, OSError):
            continue
        files[path.relative_to(target).as_posix()] = text
        size += len(text.encode('utf-8'))
        if size > MAX_TEXT_BYTES:
            raise Blocked('Delivery project exceeds 2 MiB of text')
    return files


def _text_hashes(files):
    return {name: hashlib.sha256(text.encode('utf-8')).hexdigest()
            for name, text in sorted(files.items())}


def require_verified(evidence, revision):
    """내용이 비어 있거나 다른 리비전의 결과로 검수 단계를 넘지 않는다."""
    rows = evidence.get('checks') or []
    if (not isinstance(revision, str) or not re.fullmatch('[a-f0-9]{64}', revision)
            or evidence.get('sha256') != revision):
        raise Blocked('검수 리비전 불일치 또는 SHA256 누락')
    if (evidence.get('passed') is not True or not isinstance(rows, list) or not rows
            or any(not isinstance(row, dict) or not row.get('name')
                   or row.get('ok') is not True for row in rows)):
        raise Blocked('검사 미통과 또는 근거 누락: ' + str(evidence.get('reason') or '')[:300])


def _preflight(target, contract):
    """호스트에서는 구문·테스트 import 구조만 읽는다. 실제 import는 격리 실행에 맡긴다."""
    syntax = ai_dev.compile_python(target)
    files = _project_files(target)
    if not syntax['passed']:
        path = syntax['path']
        return 'syntax', path, syntax['output']
    for path in contract['required']:
        if not path.startswith('tests/') or not path.endswith('.py'):
            continue
        try:
            imported = devtools._python_test_structure(files.get(path, ''), path)
            devtools._python_imports_program(imported, files, path)
        except Blocked as exc:
            return 'import', path, str(exc)
    return None


def _isolated(target, kind, store, task):
    _require_isolation(kind)
    files = _project_files(target)
    if not files:
        raise Blocked('No project files to validate: ' + str(target))
    before = digest(_text_hashes(files))
    evidence = devtools.run_delivery(files, kind, store, task)
    if digest(_text_hashes(_project_files(target))) != before:
        raise Blocked('BLOCKED: generated source changed during isolated acceptance')
    if evidence.get('snapshot_sha256') != before:
        raise Blocked('격리 실행 스냅샷 불일치')
    if evidence.get('passed'):
        require_verified(dict(evidence, sha256=evidence['snapshot_sha256']), before)
        expected = {name for names in CONTRACTS[kind].get('mapping', {}).values() for name in names}
        missing = expected - {row['name'] for row in evidence['checks']}
        if missing:
            raise Blocked('계약 검사 누락: ' + ', '.join(sorted(missing)))
    evidence['source_sha256'] = before
    return evidence


def _build(target, kind, *, store=None, task=None, expected_revision=None):
    _require_isolation(kind)
    if expected_revision is not None and digest(_text_hashes(_project_files(target))) != expected_revision:
        raise Blocked('생성 대상과 검사 폴더의 파일 구성이 다릅니다')
    issue = _preflight(target, CONTRACTS[kind]) if CONTRACTS[kind]['build'] == 'python' else None
    if issue:
        stage, path, detail = issue
        sha = digest(_text_hashes(_project_files(target)))
        row = {'name': stage + ':' + path, 'ok': False, 'stage': stage, 'detail': detail}
        return {'passed': False, 'step': stage, 'output': detail, 'tests': 0, 'sha256': sha,
                'acceptance': {'passed': False, 'checks': [row], 'reason': detail, 'sha256': sha}}
    evidence = _isolated(target, kind, store, task)
    return {'passed': evidence['passed'], 'step': 'container-acceptance',
            'output': evidence['output'],
            'tests': len([row for row in evidence['checks']
                          if isinstance(row, dict) and row.get('ok')]),
            'sha256': evidence['snapshot_sha256'],
            'acceptance': {'passed': evidence['passed'], 'checks': evidence['checks'],
                           'reason': evidence['reason'], 'sha256': evidence['snapshot_sha256']}}


def _acceptance(target, contract, *, store=None, task=None):
    evidence = _isolated(target, _kind(contract), store, task)
    return {'passed': evidence['passed'], 'checks': evidence['checks'],
            'reason': evidence['reason'],
            'sha256': evidence['snapshot_sha256']}


def _check_file(contract, name):
    """The generated file a failed trusted check belongs to.

    The repair loop regenerates only the files named in the failure text, so
    every failed check must name its own file instead of the whole project.
    """
    required = list(contract.get('required') or ())
    if not required:
        return ''
    stage, _, path = name.partition(':')
    if stage in ('syntax', 'import') and path in required:
        return path
    if name.startswith('readme'):
        return next((path for path in required
                     if path.lower().startswith('readme')), required[0])
    if name == 'unittest_suite':
        return next((path for path in required if path.startswith('tests/')),
                    required[0])
    return required[0]


def failure_targets(contract, acceptance):
    """Group failed trusted checks by the file and the requirement they cover."""
    mapping = contract.get('mapping') or {}
    requirements = {}
    for key, names in mapping.items():
        for name in names:
            requirements.setdefault(name, []).append(key)
    groups = {}
    for row in (acceptance or {}).get('checks') or []:
        if not isinstance(row, dict) or row.get('ok'):
            continue
        name = str(row.get('name'))
        from .qa import defect
        path = _check_file(contract, name)
        ids = requirements.get(name, list(mapping))
        detail = str(row.get('detail') or '')[:300]
        features = contract.get('features', ())
        fix = ' / '.join(features[int(k[1:])-1] for k in ids
                         if k[1:].isdigit() and 0 < int(k[1:]) <= len(features))
        groups.setdefault(path, []).append({
            'check': name, 'detail': detail, 'requirements': ids,
            **defect(path, name, ids, detail, fix or name, 'Docker: ' + name + ' + 전체 검사')})
    return groups


# 검사기별 입출력 예시. 승인 계약, 판정식, 수정 가능한 파일 목록에는 관여하지 않는다.
_CHECK_EXAMPLES = {
    'check_expense_app.py': {
        'reject_missing_fields': 'POST /api/expenses {} → 400 JSON, 저장 금지',
        'monthly_total': 'GET /api/summary?month=2026-03 → 200 total=15000 (4월 제외)',
        'monthly_by_category': '2026-03 → by_category 식비 12000, 교통 3000 (월·그룹 바인딩과 NULL 확인)',
        'update_amount': 'PUT /api/expenses/<id> {"amount":15000} → 200',
        'update_persisted': 'GET /api/expenses → 동일 id의 15000, 식비, 점심 유지',
        'update_memo': 'PUT /api/expenses/<id> {"memo":"수정된 메모"} → 200, GET 금액 15000 유지',
        'update_unknown': 'PUT /api/expenses/999999 {"amount":1000} → 404',
        'delete_expense': 'DELETE /api/expenses/<id> → 204 빈 본문',
        'delete_unknown': '삭제한 id 재삭제 → 404',
        'delete_persisted': 'GET /api/expenses → 삭제한 id 제외',
        'summary_after_restart': '재시작 GET /api/summary?month=2026-03 → 200 total=19000 (15000+4000)',
        'unittest_suite': 'unittest 8개 이상, 종료 코드 0',
    }
}


def failure_feedback(contract, acceptance, head=''):
    """Structured repair feedback: file, requirement id, check and reason."""
    groups = failure_targets(contract, acceptance)
    # A failing delivered test suite is a symptom of the implementation
    # defects in the same report. Repairing the test file would hide the
    # defect, so it is not a repair target while an implementation file fails.
    if any(not path.startswith('tests/') and path.lower() != 'readme.md' for path in groups):
        groups = {path: rows for path, rows in groups.items()
                  if not path.startswith('tests/')}
    spec = ai_dev.implementation_contract(contract)
    checks = (acceptance or {}).get('checks') or []
    passing = [str(row['name']) for row in checks if row.get('ok') is True]
    failing = [str(row['name']) for row in checks if row.get('ok') is not True]
    lines = [' '.join(head.split())[:200]] if head else []
    for path in groups:
        lines.append('수정 대상 파일: ' + path)
    lines += ['실패: ' + ', '.join(failing),
              '통과 유지 · 변경 금지: ' + ', '.join(passing)]
    ids = sorted({rid for rows in groups.values() for row in rows for rid in row['requirements']})
    for rid in ids:
        if rid in spec['features']:
            lines.append('기대 ' + rid + ': ' + spec['features'][rid])
    for route, response in spec['routes'].items():
        inputs = spec['inputs'].get(route, '')
        lines.append((route + ' ' + inputs).rstrip() + ' → ' + response)
    # 원본 검사 결과의 오류 위치는 보존하되 테스트 파일을 수정 대상으로 되살리지 않는다.
    examples = _CHECK_EXAMPLES.get(contract.get('acceptance'), {})
    for row in checks:
        name = row['name']
        if row.get('ok') is True or not _check_file(contract, name).startswith('tests/'):
            continue
        detail = str(row.get('detail') or '')
        errors = re.findall(r'(?m)^(?:ERROR|FAIL): [^\n]+', detail)
        lines.append(f"{name} 참고 · {examples.get(name, '')} · 실제 "
                     + (' '.join(errors) or ' '.join(detail.split()))[:240])
    if spec['ui_ids']:
        lines.append('원시 HTML 응답의 필수 id: ' + ', '.join(spec['ui_ids']))
    # 원문이 길어도 마지막 검사까지 실제 결과가 들어가도록 균등 배분한다.
    rows = [row for group in groups.values() for row in group]
    labels = [row['check'] + ' [' + ','.join(row['requirements']) + '] '
              + (examples[row['check']] + ' · ' if row['check'] in examples else '')
              + '실제 ' for row in rows]
    room = (ai_dev.MAX_FEEDBACK_CHARS - len('\n'.join(lines))
            - sum(len(label) + 1 for label in labels))
    per_row = max(0, room // max(1, len(rows)))
    lines.extend(label + ' '.join(row['detail'].split())[:per_row]
                 for label, row in zip(labels, rows))
    return '\n'.join(lines)


def _restore_checked(target, candidate, previous, entry):
    """검증을 끝내지 못했거나 퇴행한 후보만 직전 검사본으로 되돌린다."""
    if previous is None:
        return ''
    try:
        if _project_files(target) != candidate:
            return ' / 외부 변경으로 자동 복구 보류'
        changed = {p: text for p, text in previous.items() if text != candidate.get(p)}
        if changed:
            ai_dev.write_files(target, changed, overwrite=True)
        if _project_files(target) != previous:
            return ' / 복구 후 파일 목록 불일치'
        entry['restored_revision'] = digest(_text_hashes(previous))
    except (Blocked, OSError) as exc:
        return ' / 복구 실패: ' + str(exc)
    return ''


def check_progress(previous, current):
    """동일 이름으로 재확인된 검사만 개선 또는 회귀로 집계한다."""
    def outcomes(result):
        return {r['name']: r.get('ok') is True for r in result.get('checks') or []}
    before, after = outcomes(previous), outcomes(current)
    gained = sorted(k for k in before if not before[k] and after.get(k))
    missing = sorted(before.keys() - after.keys())
    regressed = sorted(k for k in before if before[k] and not after.get(k))
    return {'before': sum(before.values()), 'after': sum(after.values()),
            'gained': gained, 'regressed': regressed, 'missing': missing,
            'progress': bool(gained) and not regressed and not missing}


def failure_key(acceptance):
    """응답 본문의 변동값과 검사 순서를 제외한다. 실제 오류는 원본에 남긴다."""
    return digest(sorted((r['name'], str(r.get('stage') or ''), str(r.get('error_type') or ''))
                         for r in acceptance.get('checks') or [] if r.get('ok') is not True))


def _failure_text(build, acceptance, contract=None):
    if contract and (acceptance or {}).get('checks'):
        return failure_feedback(contract, acceptance,
                                '인수 검사 실패: ' + str(acceptance.get('reason') or ''))
    parts = []
    if build and not build.get('passed'):
        parts.append('빌드/테스트 실패 (%s):\n%s'
                     % (build.get('step'), build.get('output', '')))
    if acceptance and not acceptance.get('passed'):
        failed = [row.get('name') + ': ' + str(row.get('detail'))
                  for row in acceptance.get('checks') or []
                  if isinstance(row, dict) and not row.get('ok')]
        parts.append('인수 검사 실패: ' + str(acceptance.get('reason') or ''))
        if failed:
            parts.append('\n'.join('- ' + row for row in failed))
    text = '\n\n'.join(parts)
    if acceptance and not acceptance.get('passed') and contract:
        text += '\n\n' + failure_feedback(contract, acceptance)
    return text[:4000]


def _artifact_files(target):
    rows = []
    for path in sorted(target.rglob('*')):
        if not path.is_file():
            continue
        relative = path.relative_to(target).as_posix()
        if any(part in SKIP_PARTS for part in path.parts):
            continue
        if any(relative.startswith(prefix) for prefix in SKIP_TARGET):
            continue
        rows.append(relative)
    return rows


def _hashes(target, files):
    result = {}
    for relative in files:
        raw = (target / relative).read_bytes()
        result[relative] = {'sha256': hashlib.sha256(raw).hexdigest(),
                            'bytes': len(raw)}
    return result


def _package(target, archive, files, extra=None, *, reviewed=None):
    archive.parent.mkdir(parents=True, exist_ok=True)
    manifest = _hashes(target, files)
    if reviewed is not None and reviewed != manifest:
        raise Blocked('패키징 직전 파일 변경 감지')
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr('manifest.json', json.dumps(
            {'schema': 1, 'files': manifest}, ensure_ascii=False,
            indent=2, sort_keys=True))
        for relative in files:
            bundle.write(target / relative, 'payload/' + relative)
        for name, text in sorted((extra or {}).items()):
            bundle.writestr('report/' + name, text)
    with zipfile.ZipFile(archive) as bundle:
        if bundle.testzip() is not None or 'manifest.json' not in bundle.namelist():
            raise Blocked('패키지 검증에 실패했습니다')
        for name, expected in manifest.items():
            if hashlib.sha256(bundle.read('payload/' + name)).hexdigest() != expected['sha256']:
                raise Blocked('패키지 작성 중 산출물 변경: ' + name)
    raw = archive.read_bytes()
    return {'path': str(archive), 'sha256': hashlib.sha256(raw).hexdigest(),
            'bytes': len(raw), 'files': len(files)}


def _bound_acceptance(target, contract, revision, store, task):
    """전후 파일 해시와 실행기가 반환한 스냅샷을 별도로 대조한다."""
    def current():
        return digest(_text_hashes(_project_files(target)))
    if current() != revision:
        raise Blocked('독립 검사 직전 소스 변경')
    proof = _acceptance(target, contract, store=store, task=task)
    if current() != revision:
        raise Blocked('독립 검사 중 소스 변경')
    if proof.get('sha256', revision) != revision:
        raise Blocked('독립 검사 리비전 불일치')
    return dict(proof, sha256=revision)


def verified_package(target, archive, contract, reports, files, reviewed_sha, store, task):
    """임시 ZIP에서 읽은 정확한 페이로드로 격리 인수 검사를 다시 수행한다."""
    expected = _text_hashes(files)
    if (digest(expected) != reviewed_sha or set(_artifact_files(target)) != set(files)
            or not set(contract['required']).issubset(files)
            or any(path not in contract['files'] for path in files)):
        raise Blocked('검수 이후 프로젝트 파일이 변경되었습니다')
    hashes = _hashes(target, files)
    if any(hashes[p]['sha256'] != expected[p] for p in files):
        raise Blocked('검수 이후 프로젝트 파일이 변경되었습니다')
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=archive.parent, prefix='verify-') as temp:
        staging = Path(temp)
        candidate = staging / archive.name
        packaged = _package(target, candidate, files, reports, reviewed=hashes)
        with zipfile.ZipFile(candidate) as bundle:
            names = ['manifest.json'] + ['payload/' + p for p in files] + [
                'report/' + p for p in reports]
            if (sorted(bundle.namelist()) != sorted(names)
                    or json.loads(bundle.read('manifest.json'))['files'] != hashes
                    or any(bundle.read('report/' + p) != v.encode() for p, v in reports.items())):
                raise Blocked('최종 ZIP 구성 또는 검사 보고서 불일치')
            payload = {p: bundle.read('payload/' + p).decode('utf8') for p in files}
        if payload != files:
            raise Blocked('최종 ZIP과 검수 소스 불일치')
        copy = staging / 'verify'
        copy.mkdir()
        ai_dev.write_files(copy, payload)
        proof = _bound_acceptance(copy, contract, reviewed_sha, store, task)
        require_verified(proof, reviewed_sha)
        if (hashlib.sha256(candidate.read_bytes()).hexdigest() != packaged['sha256']
                or set(_artifact_files(target)) != set(files) or _hashes(target, files) != hashes):
            raise Blocked('최종 검사 중 ZIP 또는 원본 변경')
        store.check_stop()
        candidate.replace(archive)
        return dict(packaged, path=str(archive)), proof


def _model_stats(store, task_id):
    stats = {'calls': 0, 'cache_hits': 0, 'output_tokens': 0,
             'prompt_tokens': 0, 'models': {}}
    rows = store.db.execute(
        "SELECT kind, data FROM events WHERE task=? AND kind IN "
        "('local_start','local_result','local_cache_hit')", (task_id,)).fetchall()
    for kind, data in rows:
        try:
            payload = json.loads(data)
        except ValueError:
            continue
        if kind == 'local_start':
            stats['calls'] += 1
            model = payload.get('model')
            if model:
                stats['models'][model] = stats['models'].get(model, 0) + 1
        elif kind == 'local_cache_hit':
            stats['cache_hits'] += 1
        elif kind == 'local_result':
            for key in ('output_tokens', 'prompt_tokens'):
                value = payload.get(key)
                if type(value) is int:
                    stats[key] += value
    return stats


def report_bundle(contract, acceptance, live):
    """Engine-owned evidence written into the ZIP: requirement mapping,
    trusted checks and the delivered test output.

    The model never produces these files; they are built from the checker's
    own JSON so a requirement cannot be declared covered without a passing
    check behind it.
    """
    mapping = contract.get('mapping') or {}
    if not mapping:
        return {}
    name = _kind(contract)
    checks = [row for row in (acceptance or {}).get('checks') or []
              if isinstance(row, dict)]
    by_name = {row.get('name'): row for row in checks}
    rows = []
    for index, text in enumerate(contract['features'], start=1):
        key = 'R' + str(index)
        refs = list(mapping.get(key) or ())
        rows.append({'id': key, 'text': text, 'checks': refs,
                     'ok': bool(refs) and all(by_name.get(item, {}).get('ok') is True
                                              for item in refs),
                     'failed': [item for item in refs
                                if by_name.get(item, {}).get('ok') is not True],
                     # A mapped name the checker never emitted is a mapping bug,
                     # not evidence; name it so the report is readable.
                     'missing': [item for item in refs if item not in by_name]})
    requirements = {'schema': 1, 'kind': name, 'all_ok': all(row['ok'] for row in rows),
                    'scope': 'Checked by the trusted acceptance checker inside the pinned container '
                             'and real Chromium where applicable; the model does not author this file.',
                    'requirements': rows}
    unit = by_name.get('unittest_suite') or {}
    test_output = str(unit.get('detail') or '') + '\n'
    bundle = {
        'requirements.json': json.dumps(requirements, ensure_ascii=False,
                                        indent=2, sort_keys=True),
        'checks.json': json.dumps({'schema': 1, 'kind': name,
                                   'acceptance_passed': bool((acceptance or {}).get('passed')),
                                   'reason': str((acceptance or {}).get('reason') or ''),
                                   'checks': checks}, ensure_ascii=False, indent=2,
                                  sort_keys=True),
        'test-results.txt': ('# Delivered unittest output (trusted checker, isolated copy)\n'
                             '실행: python -m unittest discover -s tests\n'
                             '결과: ' + ('PASS' if unit.get('ok') is True else 'FAIL') + '\n\n'
                             + test_output),
    }
    return bundle


def annotate_report(report):
    """Keep unsuccessful verification visible before independent QA exists."""
    contract = CONTRACTS.get(report.get('kind'), {})
    attempts = report.get('attempts') or []
    latest = attempts[-1] if attempts else {}
    acceptance = (report.get('qa_acceptance') or latest.get('qa_acceptance')
                  or latest.get('acceptance') or {})
    checks = acceptance.get('checks') or []
    report['validation'] = {
        'status': ('VERIFIED' if acceptance.get('passed') and checks
                   and all(row.get('ok') is True for row in checks) else 'FAILED') if checks else 'NOT RUN',
        'checks_total': len(checks), 'checks_failed': sum(row.get('ok') is not True for row in checks),
        'checks': checks}
    failures = []
    for entry in attempts:
        evidence = entry.get('qa_acceptance') or entry.get('acceptance') or {}
        for row in evidence.get('checks') or []:
            if row.get('ok') is True:
                continue
            targets = failure_targets(contract, {'checks': [row]})
            failures.append({'task_id': 'deliver:' + report['slug'],
                'requirement_ids': sorted({rid for rows in targets.values() for item in rows for rid in item['requirements']}),
                'stage': row.get('stage') or 'acceptance',
                'error_type': row.get('error_type') or 'AssertionError',
                'message': str(row.get('detail') or evidence.get('reason') or 'Validation failed'),
                'related_files': list(targets), 'retryable': True,
                'attempt': entry.get('attempt'), 'final_block_reason': report.get('reason') or None})
    if report.get('status') != 'DELIVERED':
        reason = str(report.get('reason') or 'Delivery did not complete')
        stage = latest.get('stage') or ('generation' if not attempts else 'repair' if '수리 실패' in reason else 'delivery')
        failures.append({'task_id': 'deliver:' + report['slug'],
            'requirement_ids': list(contract.get('mapping') or {}), 'stage': stage,
            'error_type': latest.get('error_type') or 'Blocked', 'message': reason,
            'related_files': list(contract.get('required') or []), 'retryable': stage not in ('preflight', 'write'),
            'final_block_reason': reason})
    report['failures'] = failures
    return report


def clip_reason(text, limit=600):
    """Keep the first cause AND the last failed check in one message.

    A bounded repair loop raises one long reason: the first line says why the
    loop stopped, the failing checks are listed at the end. Cutting only the
    head hides the line a human needs, so keep both ends and mark the gap.
    """
    body = str(text or '')
    if len(body) <= limit:
        return body
    head = max(limit // 3, 1)
    tail = max(limit - head - 3, 1)
    return body[:head].rstrip() + '\n…\n' + body[-tail:].lstrip()


def _write_report(path, report):
    annotate_report(report)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2,
                               sort_keys=True), encoding='utf-8')
    return path


def _blocked_report(store, slug, kind, reason, started):
    """Record a refusal separately; never overwrite a previous delivery."""
    report = {'schema': 1, 'slug': slug, 'kind': kind, 'status': 'BLOCKED',
              'reason': str(reason), 'attempts': [], 'model_stats': {'calls': 0},
              'started_at': started, 'finished_at': time.time()}
    annotate_report(report)
    report['failures'][0].update(stage='preflight', retryable=False)
    artifacts = store.root / 'artifacts'
    ai_dev._plain_path(artifacts)
    artifacts.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                     prefix=slug + '-blocked-', suffix='.json',
                                     dir=artifacts, delete=False) as output:
        json.dump(report, output, ensure_ascii=False, indent=2, sort_keys=True)
        report_path = Path(output.name)
    store.event('deliver:' + slug, 'delivery_blocked', dict(
        report, report=str(report_path)))
    return report_path


def _isolated_twice(store, task, kind, snapshot):
    if not isinstance(snapshot, str) or not re.fullmatch('[0-9a-f]{64}', snapshot):
        return False
    rows = store.db.execute("SELECT data FROM events WHERE task=? AND kind='delivery_isolation' "
                            "ORDER BY seq DESC LIMIT 100", (task,))
    matches = 0
    for raw, in rows:
        row = json.loads(raw)
        if (row.get('kind') == kind and row.get('passed') is True
                and row.get('sha256') == snapshot and row.get('checks')):
            matches += 1
            if matches == 2:
                return True
    return False


def remember_repairs(store, task, kind, contract, attempts):
    """Only previously failed checks that passed both acceptance runs."""
    from .organization import share_memory
    if len(attempts) < 2:
        return
    last = attempts[-1]
    build, qa = last.get('acceptance') or {}, last.get('qa_acceptance') or {}
    snapshot = qa.get('sha256')
    if ((last.get('qa') or {}).get('approved') is not True
            or not build.get('passed') or not qa.get('passed')
            or build.get('sha256') != snapshot
            or not _isolated_twice(store, task, kind, snapshot)):
        return
    names = {r['name'] for a in attempts[:-1] for r in (a.get('acceptance') or {}).get('checks', [])
             if r.get('ok') is False and r.get('name')}
    for proof in (build, qa):
        names &= {r.get('name') for r in proof['checks'] if r.get('ok') is True}
    if names:
        share_memory(store, scope='team:T2', name='exp-delivery-' + kind + '-' + snapshot[:16],
                     value=dict(task_id=task, verified=True, qa='PASS', source=snapshot,
                                applies_when=[digest(contract)], created_at=time.time(),
                                checks=sorted(names)), source='delivery_isolation')


def repair_lessons(store, kind, contract):
    """Use only trusted check IDs from this exact contract, never memory text."""
    from .organization import search_shared_memory
    allowed = {n for names in contract.get('mapping', {}).values() for n in names}
    result = set()
    for row in search_shared_memory(store, scope='team:T2', prefix='exp-delivery-' + kind + '-',
                                    verified_only=True):
        value = row['value']
        if (value.get('qa') == 'PASS' and value['applies_when'] == [digest(contract)]
                and isinstance(value.get('task_id'), str)
                and isinstance(value.get('checks'), list)
                and _isolated_twice(store, value['task_id'], kind, value.get('source'))):
            result.update(n for n in value['checks'] if isinstance(n, str) and n in allowed)
    return sorted(result)[:8]


def develop(store, *, slug, kind, request, workspace, worker='T2-1',
            reviewer='T4-1', max_attempts=3, model_fn=None, review_fn=None,
            model=None, review_model=None, resume=False):
    """Build one real project through analysis, code, checks, QA and packaging."""
    from .staffing import require_execution
    started = time.time()
    try:
        require_execution(store, 'T2', 'deliver:' + str(slug), workspace)
    except Blocked as exc:
        report_path = _blocked_report(store, slug, kind, exc, started)
        raise Blocked('%s (report %s)' % (exc, report_path)) from exc
    if not isinstance(slug, str) or not SLUG.match(slug):
        raise Blocked('프로젝트 슬러그는 소문자/숫자/- 3~31자여야 합니다')
    if kind not in CONTRACTS:
        raise Blocked('지원하지 않는 프로젝트 종류입니다: ' + str(kind))
    if not isinstance(worker, str) or not AGENT.match(worker):
        raise Blocked('작업자 이름이 올바르지 않습니다')
    if not isinstance(reviewer, str) or not AGENT.match(reviewer):
        raise Blocked('검수자 이름이 올바르지 않습니다')
    if worker == reviewer:
        raise Blocked('작업자와 검수자는 서로 달라야 합니다')
    if type(max_attempts) is not int or not 1 <= max_attempts <= 4:
        raise Blocked('수리 시도 한도는 1~4회여야 합니다')
    request = ai_dev._request(request)
    contract = CONTRACTS[kind]
    implementation = ai_dev.implementation_contract(contract)
    contract_hash = digest({'request': request, 'contract': contract})
    if type(resume) is not bool:
        raise Blocked('재개 여부는 bool이어야 합니다')
    try:
        _require_isolation(kind)
    except Blocked as exc:
        report_path = _blocked_report(store, slug, kind, exc, started)
        raise Blocked('%s (report %s)' % (exc, report_path)) from exc
    target = _workspace(workspace) / 'projects' / slug
    if target.exists() and any(target.rglob('*')) and not resume:
        raise Blocked('같은 이름의 프로젝트가 이미 있습니다: ' + slug)
    if resume and (not target.is_dir() or not any(target.rglob('*'))):
        raise Blocked('재개할 프로젝트 산출물이 없습니다: ' + slug)
    target.mkdir(parents=True, exist_ok=True)

    task_id = 'deliver:' + slug
    artifacts = store.root / 'artifacts'
    report_path = artifacts / (slug + '-report.json')
    store.event(task_id, 'delivery_stage', {
        'stage': 'started', 'slug': slug, 'kind': kind, 'target': str(target),
        'worker': worker, 'reviewer': reviewer})

    try:
        analysis = ai_dev.analyze_requirements(
            store, task_id=task_id, request=request, contract=contract,
            model=model, model_fn=model_fn)
        store.event(task_id, 'delivery_stage', {
            'stage': 'requirements', 'summary': analysis['summary'], 'contract_sha256': contract_hash,
            'functional': len(analysis['functional']),
            'non_functional': len(analysis['non_functional'])})
        if resume:
            # Continue from the files already on disk; the build and the
            # trusted checks still decide whether the repair worked.
            files = {}
            for path in contract['files']:
                source = target / path
                if source.is_file():
                    files[path] = source.read_text(encoding='utf-8')
            missing = [path for path in contract['required']
                       if path not in files]
            if missing:
                raise Blocked('재개에 필요한 파일이 없습니다: ' + ', '.join(missing))
            store.event(task_id, 'delivery_stage', {
                'stage': 'resumed', 'files': sorted(files)})
        else:
            lessons = repair_lessons(store, kind, contract)
            if lessons:
                store.event(task_id, 'delivery_lessons', {'kind': kind, 'checks': lessons})
            files = ai_dev.generate_code(
                store, task_id=task_id, request=request, contract=contract,
                analysis=analysis, model=model, model_fn=model_fn,
                **({'lessons': lessons}
                   if lessons else {}))
            store.event(task_id, 'delivery_stage', {
                'stage': 'generated', 'files': sorted(files)})
    except Blocked as exc:
        report = {'schema': 1, 'slug': slug, 'kind': kind, 'request': request,
                  'status': 'FAILED', 'reason': '코드 생성 실패: ' + str(exc),
                  'attempts': [], 'started_at': started,
                  'finished_at': time.time(), 'seconds': round(
                      time.time() - started, 2),
                  'model_stats': _model_stats(store, task_id)}
        _write_report(report_path, report)
        store.event(task_id, 'delivery_failed', report)
        raise Blocked('프로젝트 제작 실패: %s (보고서 %s)'
                      % (exc, report_path)) from exc

    attempts, accepted, last_reason = [], None, ''
    last_checked_files = None
    last_progress_files = None
    stagnant = 0
    for attempt in range(1, max_attempts + 1):
        store.check_stop()
        files, normalized = ai_dev.normalize_known_defects(files)
        if normalized:
            store.event(task_id, 'engineer_normalized', {'fixes': normalized})
        try:
            if last_checked_files is not None and _project_files(target) != last_checked_files:
                raise Blocked('수리 중 외부 변경 감지. 기존 파일 보존')
            ai_dev.write_files(target, files, overwrite=attempt > 1 or resume)
        except Blocked as exc:
            last_reason = '파일 기록 실패: ' + str(exc)
            attempts.append({'attempt': attempt, 'stage': 'write', 'error_type': type(exc).__name__, 'reason': last_reason})
            break
        try:
            revision = digest(_text_hashes(files))
            if digest({'request': request, 'contract': contract}) != contract_hash:
                raise Blocked('구현 중 계약이 변경되었습니다')
            build = _build(target, kind, store=store, task=task_id, expected_revision=revision)
            acceptance = build.get('acceptance')
            if acceptance is None and not build.get('passed'):
                # 빌드가 먼저 실패했다면 추가 검사로 원래 오류를 가리지 않는다.
                acceptance = {'passed': False, 'checks': [], 'reason': '빌드 실패로 인수 검사 미실행'}
            if acceptance is None:
                acceptance = _bound_acceptance(target, contract, revision, store, task_id)
            if build.get('passed') and acceptance.get('passed'):
                require_verified(acceptance, revision)
                if build.get('sha256', revision) != revision:
                    raise Blocked('빌드와 인수 검사 리비전 불일치')
        except (Blocked, OSError, ValueError) as exc:
            last_reason = '검증 실행 실패: ' + str(exc)
            entry = {'attempt': attempt, 'stage': 'execution', 'error_type': type(exc).__name__}
            last_reason += _restore_checked(target, files, last_checked_files, entry)
            entry['reason'] = last_reason
            attempts.append(entry)
            break
        entry = {'attempt': attempt, 'build': build, 'acceptance': acceptance,
                 'revision': revision, 'failed': failure_targets(contract, acceptance)}
        delta = None
        if attempts:
            previous = attempts[-1]
            delta = check_progress(previous['acceptance'], acceptance)
            entry['comparison'] = delta
            if previous['build'].get('step') == build.get('step'):
                stagnant = 0 if delta['progress'] else stagnant + 1
            else:
                stagnant = 0
        attempts.append(entry)
        previous_files, last_checked_files = last_checked_files, dict(files)
        if not stagnant:
            last_progress_files = last_checked_files
        store.event(task_id, 'delivery_stage', {
            'stage': 'checked', 'attempt': attempt,
            'build_passed': build['passed'],
            'acceptance_passed': acceptance['passed']})
        if delta and delta['regressed']:
            last_reason = ('정상 기능 회귀로 수리 중단: ' + ', '.join(delta['regressed'])
                           + f" (통과 {delta['before']} → {delta['after']})")
            last_reason += _restore_checked(target, files, previous_files, entry)
            break
        if not build['passed'] or not acceptance['passed']:
            last_reason = _failure_text(build, acceptance, contract)
            entry['diagnostics'] = {
                path: ai_dev.repair_diagnostics(contract, files[path], [row['check'] for row in rows])
                for path, rows in entry['failed'].items() if path in files and path.endswith('.py')
                and not path.startswith('tests/')}
            fingerprint = failure_key(acceptance)
            entry['failure_fingerprint'] = fingerprint
            # Stop a repeated cause after two actual repair attempts. No
            # unbounded sampling and no re-running byte-identical sources.
            repeated = [prior for prior in attempts[:-1] if prior.get('failure_fingerprint') == fingerprint]
            if len(repeated) >= 2 or any(prior['build'].get('sha256') == build.get('sha256')
                                       and build.get('sha256') for prior in repeated):
                last_reason = '동일 원인 반복: 수리 후 진전이 없어 차단합니다.\n' + last_reason
                break
            if stagnant >= 2:
                last_reason = '두 차례 수리에도 검사 개선 없음: ' + last_reason
                break
            if attempt == max_attempts:
                break
            try:
                files = ai_dev.generate_code(
                    store, task_id=task_id, request=request, contract=contract,
                    analysis=analysis, prior=files, feedback=last_reason,
                    repair=entry['failed'], model=model, model_fn=model_fn,
                    revision_guard=lambda: _project_files(target) == files)
            except Blocked as exc:
                last_reason = last_reason + '\n수리 실패: ' + str(exc)
                break
            continue
        # Independent QA re-runs the trusted check in a fresh process before
        # the separate reviewer model sees the artifact.
        try:
            qa_acceptance = _bound_acceptance(target, contract, revision, store, task_id)
            if qa_acceptance.get('passed'):
                require_verified(qa_acceptance, revision)
        except (Blocked, OSError, ValueError) as exc:
            last_reason = '독립 QA 실행 실패: ' + str(exc)
            entry.update(stage='qa_execution', error_type=type(exc).__name__)
            break
        entry['qa_acceptance'] = qa_acceptance
        if not qa_acceptance['passed']:
            last_reason = 'QA 재검사 실패: ' + str(qa_acceptance.get('reason'))
            if attempt == max_attempts:
                break
            try:
                files = ai_dev.generate_code(
                    store, task_id=task_id, request=request, contract=contract,
                    analysis=analysis, prior=files,
                    feedback=_failure_text(build, qa_acceptance, contract),
                    repair=failure_targets(contract, qa_acceptance),
                    revision_guard=lambda: _project_files(target) == files,
                    model=model, model_fn=model_fn)
            except Blocked as exc:
                last_reason = last_reason + '\n수리 실패: ' + str(exc)
                break
            continue
        evidence = {'revision': revision, 'primary_checks': len(acceptance['checks']),
                    'independent_checks': len(qa_acceptance['checks']),
                    'build': build, 'acceptance': acceptance['checks'],
                    'qa_acceptance': qa_acceptance['checks']}
        try:
            review = ai_dev.review_code(
                store, task_id=task_id, request=request, contract=contract,
                files=files, evidence=evidence,
                model=review_model or MODEL, model_fn=review_fn)
        except Blocked as exc:
            # 응답 형식·전송 오류는 코드 결함의 근거가 없다. 성공한 소스를 보존한다.
            last_reason = 'QA 검수 실패: ' + str(exc)
            entry.update(stage='qa_response', error_type=type(exc).__name__)
            break
        entry['qa'] = dict(review, reviewed_sha=revision)
        store.event(task_id, 'delivery_stage', {
            'stage': 'reviewed', 'attempt': attempt,
            'approved': review['approved'],
            'findings': len(review['findings'])})
        if review['approved'] is not True:
            last_reason = 'QA 반려: ' + '; '.join(review['rejection_reasons'])
            if attempt == max_attempts:
                break
            try:
                files = ai_dev.generate_code(
                    store, task_id=task_id, request=request, contract=contract,
                    analysis=analysis, prior=files,
                    feedback=last_reason + '\n' + _failure_text(build, acceptance, contract),
                    model=model, model_fn=model_fn)
            except Blocked as exc:
                last_reason = last_reason + '\n수리 실패: ' + str(exc)
                break
            continue
        accepted = entry
        break

    base_report = {
        'schema': 1, 'slug': slug, 'kind': kind, 'request': request,
        'worker': worker, 'reviewer': reviewer, 'target': str(target),
        'analysis': analysis, 'attempts': attempts,
        'implementation_contract': implementation, 'contract_sha256': contract_hash,
        'max_attempts': max_attempts, 'artifacts_root': str(artifacts),
        'model_stats': _model_stats(store, task_id),
        'started_at': started, 'finished_at': time.time(),
        'seconds': round(time.time() - started, 2),
    }
    if accepted is None:
        # 동일 단계에서 진전 없이 끝난 수리본은 다음 재개의 기준으로 쓰지 않는다.
        if (stagnant and attempts and not attempts[-1].get('acceptance', {}).get('passed')
                and attempts[-1].get('comparison') and not attempts[-1]['comparison']['regressed']
                and last_checked_files != last_progress_files):
            last_reason += _restore_checked(target, last_checked_files, last_progress_files, attempts[-1])
        base_report['status'] = 'FAILED'
        base_report['reason'] = last_reason or '프로젝트 검증을 통과하지 못했습니다'
        _write_report(report_path, base_report)
        store.event(task_id, 'delivery_failed', {
            'slug': slug, 'report': str(report_path),
            'reason': base_report['reason'][:1000]})
        raise Blocked('프로젝트 제작 실패: %s (보고서 %s)'
                      % (clip_reason(base_report['reason']), report_path))

    archive = artifacts / (slug + '.zip')
    try:
        reviewed = accepted['qa'].get('reviewed_sha')
        if (accepted['qa'].get('approved') is not True or accepted['revision'] != reviewed
                or digest({'request': request, 'contract': contract}) != contract_hash):
            raise Blocked('승인 리비전 또는 구현 계약이 변경되었습니다')
        require_verified(accepted['acceptance'], reviewed)
        require_verified(accepted['qa_acceptance'], reviewed)
        bundle = report_bundle(contract, accepted['qa_acceptance'], accepted)
        hashes = _hashes(target, files)
        packaged, zip_proof = verified_package(
            target, archive, contract, bundle, files, reviewed, store, task_id)
    except (Blocked, ValueError, KeyError, OSError, zipfile.BadZipFile) as exc:
        accepted.update(stage='zip_verification', error_type=type(exc).__name__)
        reason = '최종 ZIP 독립 검증 실패: ' + str(exc)
        _write_report(report_path, dict(base_report, status='FAILED', reason=reason))
        store.event(task_id, 'delivery_failed', {'slug': slug, 'reason': reason})
        raise Blocked(reason) from exc
    base_report.update(finished_at=time.time(), seconds=round(time.time() - started, 2))
    report = dict(base_report, status='DELIVERED', files=hashes,
                  artifact=packaged, report=str(report_path), zip_acceptance=zip_proof,
                  accepted_attempt=accepted['attempt'],
                  qa_acceptance=accepted.get('qa_acceptance'),
                  qa=accepted.get('qa'),
                  report_files={name: hashlib.sha256(text.encode('utf-8')).hexdigest()
                                for name, text in bundle.items()})
    _write_report(report_path, report)
    store.event(task_id, 'delivery_delivered', {
        'slug': slug, 'zip': packaged['path'], 'report': str(report_path),
        'files': len(hashes), 'attempt': accepted['attempt'],
        'model_calls': report['model_stats']['calls']})
    remember_repairs(store, task_id, kind, contract, attempts)
    return report


# ---------------------------------------------------------------- SPRINT 45
# Delivery reliability: a generated package is only complete when its own
# tests run inside the pinned container, the archive unpacks to the same bytes
# that were reviewed, and every parent stage holds real review evidence.

STAGE_PASS, STAGE_FAIL, STAGE_BLOCKED = 'PASS', 'FAIL', 'BLOCKED'


def _code_symbols(source):
    """Top-level names a module defines, for test and README contracts."""
    import ast
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return set()
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names |= {target.id for target in node.targets
                      if isinstance(target, ast.Name)}
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def test_contract_findings(module_source, test_source, module_name):
    """Names the test imports from the program that the program never defines.

    The SPRINT 44 T2 failure was exactly this: the test was written without
    seeing the module and imported `add_task`, which never existed. The test is
    then the failing file, not the module.
    """
    import ast
    stem = Path(module_name).stem
    defined = _code_symbols(module_source)
    findings = []
    try:
        tree = ast.parse(test_source)
    except SyntaxError as exc:
        return ['테스트 파일 구문 오류: ' + str(exc.msg)]
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or '').split('.')[0] == stem:
            for alias in node.names:
                if alias.name != '*' and alias.name not in defined:
                    findings.append('테스트가 모듈에 없는 이름을 가져옵니다: ' + alias.name)
    return findings


def readme_findings(module_source, *, module_name, test_name, readme):
    """README commands and examples must name real files and real functions."""
    stem = Path(module_name).stem
    test_stem = Path(test_name).stem
    findings = []
    if 'python -m unittest' not in readme:
        findings.append('README에 테스트 실행 명령이 없습니다')
    if test_stem not in readme:
        findings.append('README 테스트 명령이 실제 시험 파일과 다릅니다: ' + test_stem)
    if ('python ' + stem + '.py') not in readme:
        findings.append('README에 프로그램 실행 경로가 없습니다: ' + stem + '.py')
    elif not re.search(r'python\s+' + re.escape(stem) + r'\.py', readme):
        findings.append('README 실행 명령이 실제 경로와 다릅니다')
    defined = _code_symbols(module_source)
    for block in re.findall(r'```[A-Za-z]*\s*(.*?)```', readme, re.S):
        for name in re.findall(r'\b' + re.escape(stem) + r'\.([A-Za-z_][A-Za-z0-9_]*)\s*\(', block):
            if name not in defined:
                findings.append('README 예제가 모듈에 없는 함수를 부릅니다: ' + name)
    return sorted(set(findings))


def package_test_evidence(files, *, test_path, store, task):
    """Run a delivered Python package's own unittest inside the pinned container.

    A failing container run is evidence, not an exception, because the rework
    loop needs the exact failure text. An unavailable Docker engine is BLOCKED;
    it is never a pass and the code is never run on the host.
    """
    if not isinstance(files, dict) or not files or test_path not in files:
        return {'status': STAGE_BLOCKED, 'passed': False, 'test_path': test_path,
                'reason': '검증할 파일이 없습니다: ' + str(test_path)}
    row = {'status': STAGE_BLOCKED, 'passed': False, 'test_path': test_path,
           'files': {name: hashlib.sha256(text.encode('utf-8')).hexdigest()
                     for name, text in sorted(files.items())}}
    row['revision'] = digest(row['files'])
    if not devtools.docker_available():
        row['reason'] = 'Docker 사용 불가: 컨테이너 검증 없이 완료할 수 없습니다'
        return row
    try:
        value = devtools.run_check({'kind': 'python_test', 'path': test_path},
                                   files, store, task)
    except Blocked as exc:
        row.update(status=STAGE_FAIL, reason=clip_reason(str(exc), 900))
        return row
    except Exception as exc:                       # noqa: BLE001
        row.update(status=STAGE_FAIL, reason=clip_reason(
            type(exc).__name__ + ': ' + str(exc), 900))
        return row
    row.update(status=STAGE_PASS if value.get('passed') else STAGE_FAIL,
               passed=bool(value.get('passed')),
               tests=value.get('tests'), image=value.get('image'),
               isolation=value.get('isolation'))
    return row


def verify_package_zip(archive, *, test_path, store, task, expected):
    """Unpack a delivered ZIP into a fresh folder and test the extracted files.

    The archive is hashed before and after, every member is checked for path
    traversal, and the extracted copies must equal the reviewed hashes. Only
    then are those copies run in the container again.
    """
    archive = Path(archive)
    result = {'passed': False, 'archive': archive.name, 'checked': {}}
    if not archive.is_file():
        result['reason'] = 'ZIP 파일이 없습니다: ' + str(archive)
        return result
    before = hashlib.sha256(archive.read_bytes()).hexdigest()
    result['zip_sha256'] = before
    with tempfile.TemporaryDirectory(prefix='nexus-zip-') as temp:
        root = Path(temp)
        try:
            with zipfile.ZipFile(archive) as bundle:
                bad = bundle.testzip()
                if bad is not None:
                    result['reason'] = 'ZIP 손상: ' + str(bad)
                    return result
                for name in bundle.namelist():
                    parts = Path(name).parts
                    if name.startswith('/') or '..' in parts or ':' in name:
                        result['reason'] = 'ZIP 경로가 안전하지 않습니다: ' + name
                        return result
                bundle.extractall(root)
                extracted = {name: (root / name).read_text(encoding='utf-8')
                             for name in bundle.namelist()
                             if (root / name).is_file()}
        except (OSError, zipfile.BadZipFile, UnicodeDecodeError) as exc:
            result['reason'] = 'ZIP 읽기 실패: ' + type(exc).__name__
            return result
        after = hashlib.sha256(archive.read_bytes()).hexdigest()
        if after != before or after != result.get('zip_sha256'):
            result['reason'] = 'ZIP 파일이 검사 중에 변경되었습니다'
            return result
        actual = {name: hashlib.sha256(text.encode('utf-8')).hexdigest()
                  for name, text in sorted(extracted.items())}
        result['checked'] = actual
        wrong = sorted(name for name, value in (expected or {}).items()
                       if actual.get(name) != value)
        if wrong:
            result['reason'] = '압축 해제 파일이 검수본과 다릅니다: ' + ', '.join(wrong)
            return result
        if test_path not in extracted:
            result['reason'] = '시험 파일이 ZIP에 없습니다: ' + test_path
            return result
        evidence = package_test_evidence(extracted, test_path=test_path,
                                         store=store, task=task + ':zip')
    result['container'] = evidence
    result['passed'] = evidence.get('status') == STAGE_PASS
    if not result['passed']:
        result['reason'] = '압축 해제본 컨테이너 검증 실패: ' + str(
            evidence.get('reason') or evidence.get('status'))
    return result


def stage_verdict(stage):
    """One stage's verdict from its own review, hashes and runtime evidence.

    SPRINT 44 marked PROJECT A PASS while the same T2 files failed in Docker:
    the project consumed a model verdict that never included container
    execution. A stage now passes only with a review, matching hashes and any
    runtime validation its kind requires.
    """
    if not isinstance(stage, dict):
        return {'verdict': STAGE_FAIL, 'reasons': ['단계 정보가 없습니다']}
    reasons = []
    if stage.get('review') is not True:
        reasons.append('검수하지 않은 결과물입니다')
    artifact, reviewed = stage.get('artifact_sha'), stage.get('reviewed_sha')
    if not isinstance(artifact, str) or not re.fullmatch('[a-f0-9]{64}', artifact):
        reasons.append('현재 결과물의 SHA256이 없습니다')
    elif artifact != reviewed:
        reasons.append('결과물 해시가 검수 해시와 다릅니다')
    if stage.get('execution_sha') and artifact and stage['execution_sha'] != artifact:
        reasons.append('실행 검증 결과가 이전 리비전에 대한 것입니다')
    if stage.get('execution_required'):
        execution = stage.get('execution')
        if execution is None or execution == STAGE_BLOCKED:
            return {'verdict': STAGE_BLOCKED, 'reasons': reasons + [
                '실행 검증을 할 수 없습니다: '
                + str(stage.get('execution_reason') or 'Docker 사용 불가')]}
        if execution is not True:
            reasons.append('실행 검증이 실패했습니다')
        elif not stage.get('execution_sha'):
            reasons.append('실행 검증 리비전이 없습니다')
    if stage.get('review_status') == 'UNVERIFIED' and not (
            stage.get('execution_required') and stage.get('execution') is not True):
        return {'verdict': STAGE_BLOCKED, 'reasons': ['QA 응답 검토 대기']}
    if reasons:
        return {'verdict': STAGE_FAIL, 'reasons': reasons}
    return {'verdict': STAGE_PASS, 'reasons': []}


def project_verdict(stages):
    """PASS only when every required stage passes: a child failure blocks it.

    A failing child is FAIL even if another child was merely blocked, so a real
    defect is never hidden behind an infrastructure wait.
    """
    rows = [(name, stage_verdict(stage)) for name, stage in (stages or {}).items()]
    if not rows:
        return {'verdict': STAGE_BLOCKED, 'stages': {},
                'reasons': ['프로젝트 단계가 없습니다']}
    if any(row[1]['verdict'] == STAGE_FAIL for row in rows):
        verdict = STAGE_FAIL
    elif any(row[1]['verdict'] == STAGE_BLOCKED for row in rows):
        verdict = STAGE_BLOCKED
    else:
        verdict = STAGE_PASS
    return {'verdict': verdict, 'stages': dict(rows),
            'reasons': [reason for _, row in rows for reason in row['reasons']]}
