"""Container-only JavaScript/Python checks and a deterministic static web build.

Target: HTML + CSS + browser-native JS/ES modules; no npm install, arbitrary
package scripts, JSX transpiler, or React bundler. Docker is a trusted local
prerequisite. An operator installs the pinned image once; jobs never pull it.
Generated tests provide behavioral evidence, not a proof of program correctness.
"""
import ast
import hashlib
import io
import json
import os
import posixpath
import re
import shutil
import subprocess
from subprocess import TimeoutExpired
import tempfile
import threading
import time
import uuid
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .state import Blocked, digest, redact

# Trusted administrator-owned constant; never supplied by a model or workspace.
# Official docker-library/repo-info, repos/node/remote/26-alpine.md, 2026-11-09.
NODE_IMAGE = 'node@sha256:8996bb5821d62a8fd9bb27c1cb07462f3fdce6e47d640c6a881ead0b064ce216'
# Official docker-library/repo-info, repos/python/remote/3.12-alpine.md, 2026-11-29.
PYTHON_IMAGE = 'python@sha256:c5ba3deef00c7758561a0f03c26f44f10589263d40e732b8748e0d1f38f6dd89'
TIMEOUT = 60
OUTPUT_LIMIT = 128 * 1024
MAX_BYTES = 2 * 1024 * 1024
MAX_FILES = 100
KINDS = ('node_syntax', 'node_test', 'web_build', 'browser_text', 'python_test')
DOCKER_ENDPOINT = 'npipe:////./pipe/dockerDesktopLinuxEngine' if os.name == 'nt' else 'unix:///var/run/docker.sock'
# Headless Chromium needs more headroom to initialize than the generic Node
# sandbox. The browser image stays digest-pinned; these bounds remain local.
BROWSER_RESOURCES = {'memory': '1g', 'cpus': '2', 'pids': '256',
                     'nofile': '1024', 'tmpfs': '128m'}
# Delivery kinds whose build and trusted acceptance both run inside the same
# pinned Python image. A Paper build needs a second pinned toolchain, so it has
# no verified backend and delivery stays blocked for it.
DELIVERY_CHECKERS = {'cli-app': 'check_file_report.py',
                      'expense-app': 'check_expense_app.py',
                      'web-app': 'check_task_board.py'}
# Every server-rendered delivery kind is driven by a real Chromium inside the
# pinned browser image; a kind without a driver cannot claim browser evidence.
BROWSER_DRIVERS = {'web-app': 'browser_app.mjs',
                   'expense-app': 'browser_expense.mjs'}
BROWSER_SCREENSHOTS = {'web-app': ('loaded.png', 'created.png', 'completed.png'),
                       'expense-app': ('loaded.png', 'created.png', 'edited.png',
                                       'deleted.png')}
DELIVERY_TIMEOUT = 240
# The server-rendered app check starts the app and a real Chromium in one
# shared, network-disabled namespace, so it needs more time than a file check.
BROWSER_APP_TIMEOUT = 300
APP_PORT = 8765


def _environment():
    return {k: v for k, v in os.environ.items()
            if k.upper() in ('SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP',
                             'HOME', 'USERPROFILE')}


def _name(name, allow_python=False):
    if not isinstance(name, str) or not name or len(name) > 200 or '\\' in name:
        raise Blocked('Invalid development file path')
    for part in name.split('/'):
        if (part in ('', '.', '..') or part.startswith('.') or part.endswith((' ', '.'))
                or re.search(r'[<>:"|?*\x00-\x1f]', part)
                or re.fullmatch(r'(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?', part)
                or part.lower() in ('nexus', 'config', 'control', 'private', 'credentials',
                                        'node_modules', '__pycache__')):
            raise Blocked('Private, control, or unsafe path is excluded')
    suffix = Path(name).suffix.lower()
    # README.md is part of every delivery contract; plugin manifests and
    # pom.xml are listed so the accepted set does not depend on the project kind.
    allowed = ('.js', '.mjs', '.cjs', '.html', '.css', '.json', '.txt', '.svg',
               '.md', '.yml', '.yaml', '.xml')
    if suffix not in allowed and not (allow_python and suffix == '.py'):
        raise Blocked('Unsupported development file type')
    return name


def validate_check(check):
    fields = {'kind', 'path', 'expected'} if isinstance(check, dict) and check.get('kind') == 'browser_text' else {'kind', 'path'}
    if not isinstance(check, dict) or set(check) != fields or check['kind'] not in KINDS:
        raise Blocked('Invalid development check schema')
    if check['kind'] == 'python_test':
        _name(check['path'], allow_python=True)
        if not re.fullmatch(r'(?:test_[A-Za-z0-9_]+|[A-Za-z0-9_]+_test)\.py', Path(check['path']).name):
            raise Blocked('Python test file must be named test_*.py or *_test.py')
        return
    _name(check['path'])
    if check['kind'] == 'browser_text' and (not isinstance(check['expected'], str) or not 1 <= len(check['expected']) <= 1000):
        raise Blocked('Browser text must be 1..1000 characters')
    expected = ('.html',) if check['kind'] in ('web_build', 'browser_text') else ('.js', '.mjs', '.cjs')
    if Path(check['path']).suffix.lower() not in expected:
        raise Blocked('Check file type does not match')


def _snapshot(files, allow_python=False):
    if not isinstance(files, dict) or not 1 <= len(files) <= MAX_FILES:
        raise Blocked('Development context must contain 1 to 100 files')
    result, seen, size = {}, set(), 0
    for name, text in files.items():
        _name(name, allow_python=allow_python)
        if name.casefold() in seen or not isinstance(text, str):
            raise Blocked('Duplicate path or non-text development input')
        seen.add(name.casefold())
        try:
            data = text.encode('utf-8')
        except UnicodeError as exc:
            raise Blocked('Invalid UTF-8 development content') from exc
        size += len(data)
        if size > MAX_BYTES:
            raise Blocked('Development context exceeds 2 MiB')
        result[name] = data
    return result


def _docker():
    """The fixed Docker binary; never taken from the environment."""
    docker = (Path('C:/Program Files/Docker/Docker/resources/bin/docker.exe')
              if os.name == 'nt' else Path('/usr/bin/docker'))
    if not docker.is_file():
        raise Blocked('Docker is required; host JavaScript execution is disabled')
    return docker


def docker_available():
    """Read-only local engine probe; never starts, pulls or inspects a container."""
    try:
        docker = _docker()
    except Blocked:
        return False
    parts = urlsplit(DOCKER_ENDPOINT)
    if parts.scheme == 'unix' and not Path(parts.path).exists():
        return False
    try:
        done = subprocess.run(
            [str(docker), '--host', DOCKER_ENDPOINT, 'version',
             '--format', '{{.Server.Version}}'],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, shell=False, timeout=5)
    except (OSError, TimeoutExpired):
        return False
    return done.returncode == 0


def _command(docker, staging, name, args, config, *, image=NODE_IMAGE, entrypoint='node',
             workdir='/project', env=('--env=HOME=/tmp', '--env=NODE_OPTIONS='), memory='256m', pids='64',
             cpus='1', nofile='256', tmpfs='64m', extra=(), network='--network=none', mounts=(),
             remove=True):
    return [str(docker), '--config', str(config), '--host', DOCKER_ENDPOINT,
            'run', *(['--rm'] if remove else []),
            '--name', name, '--label=nexus.owned-check=true', '--pull=never',
            network, '--read-only', '--user=1000:1000', '--cap-drop=ALL',
            '--security-opt=no-new-privileges', '--memory=' + memory,
            '--memory-swap=' + memory,
            '--cpus=' + cpus, '--pids-limit=' + pids, '--ulimit=nofile=' + nofile + ':' + nofile,
            '--log-driver=none',
            '--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=' + tmpfs, *extra,
            '--mount', f'type=bind,source={staging / "project"},target=/project,readonly',
            '--mount', f'type=bind,source={staging / "tools"},target=/tools,readonly',
            *mounts, '--workdir=' + workdir, *env,
            '--entrypoint=' + entrypoint, image, *args]


def _python_command(docker, staging, name, args, config, extra_env=()):
    return _command(docker, staging, name, args, config, image=PYTHON_IMAGE, entrypoint='python',
                    workdir='/work',
                    env=('--env=HOME=/tmp', '--env=PYTHONPATH=/project', '--env=PYTHONDONTWRITEBYTECODE=1',
                         '--env=PYTHONHASHSEED=0', '--env=PYTHONIOENCODING=utf-8', *extra_env),
                    memory='512m', pids='256',
                    # mode=1777: the fixed image runs as 1000:1000, so the
                    # writable work mount must not stay root-owned.
                    extra=('--tmpfs=/work:rw,nosuid,nodev,size=128m,mode=1777',))


def _container(staging, args, store, task, deadline, *, image=NODE_IMAGE, python=False, resources=None,
               extra_env=(), network='--network=none', mounts=(), remove=True, limit=TIMEOUT,
               extra=(), name=None):
    docker = _docker()
    config = staging / 'docker-config'
    config.mkdir(exist_ok=True)
    (config / 'config.json').write_text('{}', encoding='utf-8')
    name = name or ('nexus-check-' + uuid.uuid4().hex)
    if python:
        command = _python_command(docker, staging, name, args, config, extra_env)
    else:
        command = _command(docker, staging, name, args, config, image=image, network=network,
                           mounts=mounts, remove=remove, extra=extra, **(resources or {}))
    env = _environment()
    output = [bytearray(), bytearray()]
    overflow = threading.Event()
    mutex = threading.Lock()
    def drain(pipe, index):
        while True:
            chunk = pipe.read1(4096)
            if not chunk:
                break
            with mutex:
                remaining = OUTPUT_LIMIT - sum(map(len, output))
                output[index].extend(chunk[:max(0, remaining)])
                if len(chunk) > remaining:
                    overflow.set()
    proc = None
    threads = []
    try:
        store.check_stop()
        proc = subprocess.Popen(command, cwd=staging, env=env, shell=False,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for index, pipe in enumerate((proc.stdout, proc.stderr)):
            thread = threading.Thread(target=drain, args=(pipe, index), daemon=True)
            thread.start()
            threads.append(thread)
        while proc.poll() is None:
            store.check_stop()
            if overflow.is_set():
                raise Blocked('Container output exceeds 128 KiB')
            if time.monotonic() >= deadline:
                raise Blocked('Container check exceeded %d seconds' % int(limit))
            time.sleep(.02)
        for thread in threads:
            thread.join(timeout=1)
        store.check_stop()
        if overflow.is_set() or any(t.is_alive() for t in threads):
            raise Blocked('Container output limit or incomplete output')
        return {'exit_code': proc.returncode, 'stdout': output[0].decode('utf-8', 'replace'),
                'stderr': output[1].decode('utf-8', 'replace')}
    except OSError as exc:
        raise Blocked('Local Docker engine unavailable: ' + str(exc)) from exc
    finally:
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
            # Never enumerate, prune, or stop any other container. Fixed owned name only.
            # A kept container is read with `docker cp` and removed by its caller.
            if remove:
                try:
                    cleanup = subprocess.run([str(docker), '--config', str(config), '--host', DOCKER_ENDPOINT,
                                              'rm', '--force', name], env=env, cwd=staging,
                                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL, timeout=10, shell=False)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    store.event(task, 'container_cleanup_failed', {'container': name, 'error': str(exc)})
            for thread in threads:
                thread.join(timeout=1)
            for pipe in (proc.stdout, proc.stderr):
                if pipe:
                    pipe.close()


def _browser_image(path=None):
    """The operator-installed, digest-pinned browser image; a job never pulls it."""
    profile = (Path(path) if path is not None else
               Path(__file__).resolve().parent.parent / 'config/browser.local.json')
    try:
        image = json.loads(profile.read_text(encoding='utf-8'))['image']
    except (OSError, ValueError, KeyError) as exc:
        raise Blocked('Run Setup-Development.cmd first') from exc
    if not isinstance(image, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', image):
        raise Blocked('Unpinned browser image')
    return image


def _app_server_command(docker, staging, name, config):
    """Detached app server: no network, read-only root, writable tmpfs only.

    The browser container joins this container's network namespace, so the
    loopback port is reachable only inside that namespace and no host port is
    published.
    """
    return [str(docker), '--config', str(config), '--host', DOCKER_ENDPOINT,
            'run', '--detach', '--name', name, '--label=nexus.owned-check=true',
            '--pull=never', '--network=none', '--read-only', '--user=1000:1000',
            '--cap-drop=ALL', '--security-opt=no-new-privileges', '--memory=512m',
            '--memory-swap=512m', '--cpus=1', '--pids-limit=256',
            '--ulimit=nofile=256:256',
            '--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m',
            '--tmpfs=/work:rw,nosuid,nodev,size=256m,mode=1777',
            '--mount', f'type=bind,source={staging / "project"},target=/project,readonly',
            '--workdir=/work', '--env=HOME=/tmp', '--env=PYTHONPATH=/work',
            '--env=PYTHONDONTWRITEBYTECODE=1', '--env=PYTHONUNBUFFERED=1',
            '--env=NEXUS_PORT=' + str(APP_PORT), '--entrypoint=/bin/sh', PYTHON_IMAGE,
            '-c', 'cp -a /project/. /work/ && exec python /work/app.py']


def _docker_logs(docker, config, name, env):
    """The app server's own output, read before its container is removed."""
    try:
        done = subprocess.run([str(docker), '--config', str(config), '--host', DOCKER_ENDPOINT,
                               'logs', '--tail', '80', name], env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=20, shell=False)
    except (OSError, subprocess.TimeoutExpired):
        return ''
    return (done.stdout or '') + (done.stderr or '')


def _browser_failure(result, payload):
    if isinstance(payload, dict) and payload.get('reason'):
        return str(payload['reason'])[:1500]
    if result['stderr'].startswith('NEXUS_BROWSER_UNAVAILABLE '):
        return 'Browser environment unavailable: ' + redact(result['stderr'][:500])
    return redact(((result['stderr'] or '') + '\n' + (result['stdout'] or ''))[:1500])


def run_browser_app(files, store, task, *, kind='web-app', full_task_board=None):
    """Drive a server-rendered app with real Chromium inside the pinned image.

    The app server and the browser share one network-disabled namespace, so
    Chromium reaches loopback without publishing a host port. Screenshots, the
    interaction log and the server log are kept as hash-bound evidence. A
    failed interaction is a repairable failed check; a missing image, engine or
    entry point raises Blocked instead of pretending the app was verified.
    """
    started_at = time.monotonic()
    deadline = started_at + BROWSER_APP_TIMEOUT
    timings = {}
    if kind not in BROWSER_DRIVERS:
        raise Blocked('이 프로젝트 종류에는 브라우저 검증기가 없습니다: ' + str(kind))
    if full_task_board is None:
        full_task_board = kind == 'web-app'
    store.check_stop()
    snapshot = _snapshot(files, allow_python=True)
    if 'app.py' not in snapshot:
        raise Blocked('Browser verification needs app.py at the project root')
    image = _browser_image()
    docker = _docker()
    env = _environment()
    evidence = {'kind': 'browser_app', 'image': image,
                'isolation': 'docker-local-no-network', 'passed': False,
                'source_hash': digest(files), 'run_id': uuid.uuid4().hex,
                'scope': 'real Chromium driving the generated app server in one shared network namespace'}
    with tempfile.TemporaryDirectory(prefix='nexus-browser-app-', dir=store.root) as temp:
        staging = Path(temp)
        for folder in ('project', 'tools', 'out'):
            (staging / folder).mkdir()
        for name, data in snapshot.items():
            target = staging / 'project' / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        driver_name = BROWSER_DRIVERS[kind]
        driver = Path(__file__).with_name('devtools_assets') / driver_name
        (staging / 'tools' / driver_name).write_bytes(driver.read_bytes())
        config = staging / 'docker-config'
        config.mkdir(exist_ok=True)
        (config / 'config.json').write_text('{}', encoding='utf-8')
        server = 'nexus-app-' + uuid.uuid4().hex
        browser = 'nexus-browser-app-' + uuid.uuid4().hex
        failure = None
        cleanup_errors = []
        timings['container_preparation'] = time.monotonic() - started_at
        server_output = ''
        result = {'exit_code': 1, 'stdout': '', 'stderr': ''}
        try:
            store.check_stop()
            phase_at = time.monotonic()
            done = subprocess.run(_app_server_command(docker, staging, server, config),
                                  env=env, cwd=staging, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=30, shell=False)
            if done.returncode != 0:
                raise Blocked('App server container did not start: '
                              + redact((done.stderr or done.stdout or '')[-400:]))
            timings['server_start'] = time.monotonic() - phase_at
            phase_at = time.monotonic()
            result = _container(
                staging, ['/tools/' + driver_name, str(APP_PORT), '/out',
                          'full' if full_task_board else 'basic'], store, task,
                deadline, image=image,
                resources=BROWSER_RESOURCES, network='--network=container:' + server,
                remove=False, name=browser,
                mounts=['--mount', f'type=bind,source={staging / "out"},target=/out'],
                limit=BROWSER_APP_TIMEOUT)
            timings['browser_container'] = time.monotonic() - phase_at
        except (Blocked, OSError, TimeoutExpired) as exc:
            failure = exc
            result['stderr'] = str(exc)
        finally:
            phase_at = time.monotonic()
            server_output = _docker_logs(docker, config, server, env)
            timings['server_log_collection'] = time.monotonic() - phase_at
            phase_at = time.monotonic()
            for name in (browser, server):
                try:
                    removed = subprocess.run([str(docker), '--config', str(config), '--host', DOCKER_ENDPOINT,
                                    'rm', '--force', name], env=env, cwd=staging,
                                   stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                   timeout=10, shell=False)
                    if removed.returncode and 'No such container' not in (removed.stderr or ''):
                        cleanup_errors.append(name + ': ' + (removed.stderr or '')[-300:])
                except (OSError, TimeoutExpired) as exc:
                    cleanup_errors.append(name + ': ' + str(exc))
            timings['container_cleanup'] = time.monotonic() - phase_at
        phase_at = time.monotonic()
        payload = {}
        log_path = staging / 'out' / 'browser-log.json'
        if log_path.is_file():
            try:
                payload = json.loads(log_path.read_text(encoding='utf-8'))
            except ValueError:
                payload = {}
        if server_output:
            evidence['server_log_tail'] = redact(server_output[-1200:])
            (staging / 'out' / 'server.log').write_text(server_output, encoding='utf-8')
        passed = (result['exit_code'] == 0 and isinstance(payload, dict)
                  and payload.get('passed') is True)
        evidence.update({
            'passed': passed, 'reason': '',
            'http': payload.get('http') or [] if isinstance(payload, dict) else [],
            'console_errors': payload.get('console_errors') or [] if isinstance(payload, dict) else [],
            'exceptions': payload.get('exceptions') or [] if isinstance(payload, dict) else [],
            'interactions': payload.get('interactions') or [] if isinstance(payload, dict) else [],
            'page_title': (payload.get('title') or '') if isinstance(payload, dict) else '',
        })
        if not passed:
            evidence['reason'] = (_browser_failure(result, payload)
                                  if isinstance(payload, dict) and payload
                                  else 'Browser container produced no interaction log (exit %s)'
                                  % result['exit_code'])
        folder = store.root / 'artifacts' / 'browser' / evidence['run_id']
        folder.mkdir(parents=True, exist_ok=True)
        kept = {}
        for name in ('browser-log.json', 'server.log') + BROWSER_SCREENSHOTS[kind]:
            source = staging / 'out' / name
            if not source.is_file():
                continue
            raw = source.read_bytes()
            target = folder / name
            target.write_bytes(raw)
            kept[name] = {'path': str(target),
                          'sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw)}
        evidence['artifacts'] = kept
        timings['evidence_collection'] = time.monotonic() - phase_at
        timings['total'] = time.monotonic() - started_at
        evidence['timings'] = timings
        evidence['driver_timings'] = payload.get('timings', []) if isinstance(payload, dict) else []
        evidence['cleanup_errors'] = cleanup_errors
        if failure or cleanup_errors:
            evidence['passed'] = False
            evidence['reason'] = str(failure or ('Container cleanup failed: ' + '; '.join(cleanup_errors)))
        (folder / 'evidence.json').write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding='utf-8')
        if passed and not any(name.endswith('.png') for name in kept):
            evidence['passed'] = False
            evidence['reason'] = 'Browser verification saved no screenshot'
        if passed and 'browser-log.json' not in kept:
            evidence['passed'] = False
            evidence['reason'] = 'Browser verification saved no interaction log'
        store.event(task, 'browser_app_check', {
            'passed': evidence['passed'], 'reason': evidence['reason'][:600],
            'timings': timings, 'run_id': evidence['run_id'], 'source_hash': evidence['source_hash'],
            'cleanup_errors': cleanup_errors, 'evidence_path': str(folder / 'evidence.json'),
            'image': image, 'interactions': len(evidence['interactions']),
            'screenshots': sorted(name for name in kept if name.endswith('.png'))})
        if failure:
            raise Blocked(str(failure) + '; evidence: ' + str(folder / 'evidence.json')) from failure
        if cleanup_errors:
            raise Blocked(evidence['reason'])
        return evidence


def _reference(reference, source, files):
    reference = unquote(reference).strip()
    parts = urlsplit(reference)
    if parts.scheme or parts.netloc or reference.startswith('/') or '\\' in reference:
        raise Blocked('Static build references must be local relative files')
    if not parts.path:
        return
    # Deliberately require paths without traversal, including URL-encoded traversal.
    if '..' in parts.path.split('/'):
        raise Blocked('Static reference traversal is forbidden')
    target = posixpath.normpath(posixpath.join(posixpath.dirname(source), parts.path))
    if target not in files:
        raise Blocked('Missing static reference: ' + target)


class _HTML(HTMLParser):
    def __init__(self, source, files):
        super().__init__(convert_charrefs=True)
        self.source, self.files = source, files

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ('base', 'iframe', 'object', 'embed') or 'srcdoc' in attrs:
            raise Blocked('Unsupported embedded document or base URL')
        if any(key.startswith('on') for key in attrs):
            raise Blocked('Use external JavaScript modules instead of inline event handlers')
        if tag == 'script' and not attrs.get('src'):
            raise Blocked('Container development check failed: Static build requires external JavaScript files; remove inline script and use the existing module src. Modules must initialize themselves.')
        if 'srcset' in attrs:
            raise Blocked('Use explicit local src references')
        for key in ('src', 'href', 'poster', 'action'):
            if attrs.get(key):
                _reference(attrs[key], self.source, self.files)


def _validate_web(files):
    for name, data in files.items():
        text = data.decode('utf-8')
        if name.endswith('.html'):
            parser = _HTML(name, files)
            parser.feed(text)
            parser.close()
        if name.endswith('.css'):
            for value in re.findall(r'url\(\s*[\"\']?([^\"\')]+)[\"\']?\s*\)', text, re.I):
                _reference(value, name, files)
            for value in re.findall(r'@import\s+[\"\']([^\"\']+)[\"\']', text, re.I):
                _reference(value, name, files)


def _python_module(path):
    """Map an approved test path to an importable module name inside /project."""
    if not path.endswith('.py'):
        raise Blocked('Python test path must end with .py')
    module = path[:-3].replace('/', '.')
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*', module):
        raise Blocked('Python test path is not importable as a module')
    return module


def _python_test_structure(source, path):
    """Trusted static analysis: the test must be a real unittest that imports the program."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise Blocked('Python test file has a syntax error: ' + str(exc.msg)) from exc
    imports_unittest = False
    imported_modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_modules.add(alias.name)
                if alias.name == 'unittest':
                    imports_unittest = True
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imported_modules.add(node.module)
                if node.module == 'unittest':
                    imports_unittest = True
            for alias in node.names:
                if node.module == 'unittest' and alias.name == 'TestCase':
                    imported_modules.add('unittest.TestCase')
    if not imports_unittest:
        raise Blocked('Python test must import unittest: ' + path)
    cases = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            bases = {base.id for base in node.bases if isinstance(base, ast.Name)}
            bases |= {base.attr for base in node.bases if isinstance(base, ast.Attribute)}
            if 'TestCase' in bases and any(
                    isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith('test')
                    for child in node.body):
                cases += 1
    if not cases:
        raise Blocked('Python test must define a unittest.TestCase subclass with at least one test method: ' + path)
    return imported_modules


def _python_imports_program(imported_modules, snapshot, path):
    """The test must import the program under test, not re-implement it."""
    stems = {Path(name).stem for name in snapshot if name.endswith('.py') and name != path}
    modules = {name.split('.')[0] for name in imported_modules}
    modules |= {name.rsplit('.', 1)[-1] for name in imported_modules if '.' in name}
    if not (modules & stems):
        raise Blocked('Python test must import the program module under test (one of: ' +
                      ', '.join(sorted(stems)) + '): ' + path)
    return sorted(modules & stems)


def _python_failure_detail(*outputs, limit=1700):
    """Keep the unittest traceback/assertion, not the passing-test noise before it."""
    for output in outputs:
        marker = output.rfind('\n======================================================================')
        if marker < 0: marker = output.rfind('\nERROR:')
        if marker < 0: marker = output.rfind('\nFAIL:')
        if marker >= 0:
            return output[marker:][:limit]
    combined = '\n'.join(outputs)
    return combined[:limit]


def run_check(check, files, store, task, *, browser_acceptance=None, covered_modules=()):
    if browser_acceptance not in (None,'office_scene','office_metrics') or (browser_acceptance and check.get('kind')!='browser_text'):
        raise Blocked('Unknown trusted browser acceptance')
    """Return hash-bound evidence, or raise Blocked; never return a false pass."""
    store.check_stop()
    validate_check(check)
    kind, path = check['kind'], check['path']
    snapshot = _snapshot(files, allow_python=(kind == 'python_test'))
    if covered_modules and (kind != 'node_test' or any(
            p == path or p not in snapshot or not p.endswith(('.js', '.mjs', '.cjs')) for p in covered_modules)):
        raise Blocked('Invalid team test coverage targets')
    if path not in snapshot:
        raise Blocked('Check target is missing from the supplied snapshot')
    if kind in ('web_build', 'browser_text'):
        _validate_web(snapshot)
    evidence = {'kind': kind, 'path': path, 'passed': True,
                'sha256': hashlib.sha256(snapshot[path]).hexdigest(),
                'files': {name: hashlib.sha256(data).hexdigest() for name, data in sorted(snapshot.items())},
                'image': NODE_IMAGE if kind != 'python_test' else PYTHON_IMAGE,
                'isolation': 'docker-local-no-network'}
    evidence['snapshot_sha256'] = digest(evidence['files'])
    deadline = time.monotonic() + TIMEOUT
    with tempfile.TemporaryDirectory(prefix='nexus-check-', dir=store.root) as temp:
        staging = Path(temp)
        (staging / 'project').mkdir()
        (staging / 'tools').mkdir()
        for name, data in snapshot.items():
            target = staging / 'project' / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        reporter = Path(__file__).with_name('devtools_assets') / 'reporter.mjs'
        (staging / 'tools' / 'reporter.mjs').write_bytes(reporter.read_bytes())
        if kind == 'python_test':
            module = _python_module(path)
            imported = _python_test_structure(snapshot[path].decode('utf-8'), path)
            tested = _python_imports_program(imported, snapshot, path)
            evidence['test_module'] = module
            evidence['tested_modules'] = tested
            args = ['-m', 'unittest', '-v', module]
        elif kind == 'node_test':
            args = ['--test', '--test-reporter=tap', '--test-reporter=/tools/reporter.mjs',
                    '--test-reporter-destination=stdout', '--test-reporter-destination=stderr', '/project/' + path]
            if covered_modules:
                args.insert(0, '--experimental-test-coverage')
        elif kind == 'node_syntax':
            args = ['--check', '/project/' + path]
        elif kind == 'web_build':
            # Trusted fixed driver, no workspace build scripts or shell expansion.
            driver = "const{spawnSync}=require('node:child_process');for(const p of process.argv.slice(1)){const r=spawnSync(process.execPath,['--check',p],{stdio:'inherit'});if(r.status!==0)process.exit(1)}"
            args = ['-e', driver, *['/project/' + n for n in sorted(snapshot) if n.endswith(('.js', '.mjs', '.cjs'))]]
        else:
            driver = Path(__file__).with_name('devtools_assets') / 'browser.mjs'
            (staging / 'tools/browser.mjs').write_bytes(driver.read_bytes())
            args = ['/tools/browser.mjs', path]
            if browser_acceptance:
                (staging/'tools/office-browser.mjs').write_bytes(driver.with_name('office-browser.mjs').read_bytes())
                args=['/tools/office-browser.mjs',path]
                if browser_acceptance=='office_metrics':args.append('metrics')
        if kind == 'browser_text':
            profile = Path(__file__).resolve().parent.parent / 'config/browser.local.json'
            try: image = json.loads(profile.read_text(encoding='utf-8'))['image']
            except (OSError, ValueError, KeyError) as exc: raise Blocked('Run Setup-Development.cmd first') from exc
            if not isinstance(image, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', image):
                raise Blocked('Unpinned browser image')
            evidence['image'] = image
            result = _container(staging, args, store, task, deadline, image=image,
                                resources=BROWSER_RESOURCES)
        elif kind == 'python_test':
            result = _container(staging, args, store, task, deadline, python=True)
        else:
            result = _container(staging, args, store, task, deadline)
    evidence.update(result)
    if result['exit_code'] != 0:
        if result['stderr'].startswith('NEXUS_BROWSER_UNAVAILABLE '):
            raise Blocked('Browser environment unavailable: '+redact(result['stderr'][:500]))
        failures=[line.removeprefix('NEXUS_TEST_FAILURE ') for line in result['stderr'].splitlines()
                  if line.startswith('NEXUS_TEST_FAILURE ')]
        if kind == 'python_test':
            # unittest writes its traceback to stderr; keep that detail instead of the header.
            message = _python_failure_detail(result['stderr'], result['stdout'])
        else:
            message = ('\n'.join(failures)[:1700] if failures else
                       result['stdout'][:1200] + '\n' + result['stderr'][:500])
            try:generic=bool(failures) and all(isinstance(row,dict) and row.get('message')=='test failed' for row in map(json.loads,failures))
            except (ValueError,TypeError):generic=False
            if generic:
                # File-level import failures have only a generic wrapper in test:fail. TAP contains
                # the underlying loader exception; it is feedback only, never success evidence.
                message=result['stdout'][:1200]+'\n'+message[:500]
        raise Blocked('Container development check failed: ' + redact(message))
    if kind == 'python_test':
        output = result['stdout'] + '\n' + result['stderr']
        ran = re.search(r'Ran (\d+) test', output)
        if not ran:
            raise Blocked('Python test did not report a unittest run summary: ' + path)
        tests = int(ran.group(1))
        if tests <= 0:
            raise Blocked('Python test must execute at least one real non-skipped test: ' + path)
        if re.search(r'^(FAILED|ERROR)', output, re.M) or 'FAILED (' in output or 'errors=' in output:
            raise Blocked('Python test reported failures: ' + path)
        if not re.search(r'^OK', output, re.M):
            raise Blocked('Python test did not finish with OK: ' + path)
        evidence.update(tests=tests, failed=0, runner='unittest',
                        acceptance_scope='unittest cases executed in a network-disabled Linux container against the submitted implementation.')
    if kind == 'browser_text':
        class Text(HTMLParser):
            def __init__(self): super().__init__(); self.parts = []; self.hidden = 0
            def handle_starttag(self, tag, attrs):
                if tag in ('script', 'style', 'template'): self.hidden += 1
            def handle_endtag(self, tag):
                if tag in ('script', 'style', 'template'): self.hidden = max(0, self.hidden-1)
            def handle_data(self, data):
                if not self.hidden: self.parts.append(data)
        parser = Text()
        parser.feed(result['stdout'])
        rendered_text = ' '.join(' '.join(parser.parts).split())
        if check['expected'] not in rendered_text:
            raise Blocked('Browser DOM text assertion failed')
        evidence['dom_sha256'] = hashlib.sha256(result['stdout'].encode()).hexdigest()
        evidence['scope'] = 'rendered DOM text; not a visual pixel/accessibility audit'
    if kind == 'node_test':
        lines = [line[len('NEXUS_TEST_RESULT '):] for line in result['stderr'].splitlines()
                 if line.startswith('NEXUS_TEST_RESULT ')]
        try:
            summary = json.loads(lines[0]) if len(lines) == 1 else {}
        except (ValueError, TypeError):
            summary = {}
        if not isinstance(summary,dict):summary={}
        if type(summary.get('tests')) is int and summary['tests']==0 and type(summary.get('failed')) is int and summary['failed']==0:
            raise Blocked("Container development check failed: No registered node:test cases in " + path +
                          ". Import test from 'node:test' and assert from 'node:assert/strict'; register test(name, fn) "
                          "with assertions on imported application functions. Exporting test functions does not run them. "
                          "Node has no document, jest or expect. Do not remove required behavior or checks.")
        if (type(summary.get('tests')) is not int or summary['tests'] <= 0
                or type(summary.get('failed')) is not int or summary['failed'] != 0):
            raise Blocked('Tests must execute at least one real non-skipped test and have zero failures')
        evidence.update(tests=summary['tests'], failed=summary['failed'])
        if covered_modules:
            coverage = summary.get('coverage')
            counts = {p: coverage.get(p, 0) for p in covered_modules} if isinstance(coverage, dict) else {}
            if not counts or any(type(n) is not int or n < 0 for n in counts.values()) or not any(counts.values()):
                raise Blocked('Container development check failed: No function in the developer submission was '
                              'executed by ' + path + '. Import and call the real implementation from '
                              + ', '.join(covered_modules) + ' and assert its result. Do not copy functions into tests.')
            evidence['executed_functions'] = counts
            evidence['acceptance_scope'] = 'Node/V8 observed calls to functions in the submitted implementation.'
    if kind == 'web_build':
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in sorted(snapshot.items()):
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o100644 << 16
                archive.writestr(info, data)
        blob = output.getvalue()
        hashed = hashlib.sha256(blob).hexdigest()
        directory = store.root / 'artifacts'
        if directory.is_symlink() or directory.is_junction():
            raise Blocked('Artifact directory links are forbidden')
        directory.mkdir(exist_ok=True)
        artifact = directory / (hashed + '.zip')
        if artifact.is_symlink() or (artifact.exists() and artifact.stat().st_nlink > 1):
            raise Blocked('Artifact links are forbidden')
        store.check_stop()
        from .broker import Broker
        Broker._atomic(artifact, blob)
        evidence['artifact'] = {'path': str(artifact), 'sha256': hashed, 'bytes': len(blob),
                                'format': 'static-web-zip', 'entrypoint': path}
    store.event(task, 'development_check', evidence)
    return evidence


def run_delivery(files, kind, store, task):
    """Build and trusted acceptance for one whole project, inside Docker only.

    The checker gets a writable copy, never the read-only originals. The
    container reports the hash of the exact bytes it ran; the host refuses the
    result unless it equals the hash of the generated source it wrote. Ordinary
    acceptance failures come back as feedback for the repair loop; a mismatched
    hash, a mutated original or a missing result raises Blocked.
    """
    if kind not in DELIVERY_CHECKERS:
        raise Blocked('BLOCKED: verified delivery isolation is not implemented for this project kind')
    if not isinstance(files, dict) or not 1 <= len(files) <= MAX_FILES:
        raise Blocked('Delivery context must contain 1 to %d files' % MAX_FILES)
    snapshot = _snapshot(files, allow_python=True)
    if kind in BROWSER_DRIVERS:
        _validate_web(snapshot)
    evidence = {'kind': kind, 'image': PYTHON_IMAGE, 'checker': DELIVERY_CHECKERS[kind],
                'isolation': 'docker-local-no-network',
                'files': {name: hashlib.sha256(data).hexdigest()
                          for name, data in sorted(snapshot.items())}}
    evidence['snapshot_sha256'] = digest(evidence['files'])
    deadline = time.monotonic() + DELIVERY_TIMEOUT
    with tempfile.TemporaryDirectory(prefix='nexus-delivery-', dir=store.root) as temp:
        staging = Path(temp)
        (staging / 'project').mkdir()
        (staging / 'tools').mkdir()
        for name, data in snapshot.items():
            target = staging / 'project' / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        assets = Path(__file__).with_name('delivery_assets')
        (staging / 'tools' / 'isolated.py').write_bytes((assets / 'isolated.py').read_bytes())
        checker = DELIVERY_CHECKERS[kind]
        (staging / 'tools' / checker).write_bytes((assets / checker).read_bytes())
        store.check_stop()
        result = _container(staging, ['/tools/isolated.py'], store, task, deadline, python=True,
                            extra_env=('--env=NEXUS_KIND=' + kind,
                                       '--env=NEXUS_CHECKER=' + checker))
    lines = [line for line in result['stdout'].splitlines()
             if line.startswith('NEXUS_ISOLATION ')]
    payload = None
    if len(lines) == 1:
        try:
            payload = json.loads(lines[0][len('NEXUS_ISOLATION '):])
        except ValueError:
            payload = None
    if result['exit_code'] != 0 or not isinstance(payload, dict):
        raise Blocked('Isolated delivery run produced no signed result: '
                      + redact((result['stderr'] or result['stdout'])[-600:]))
    if payload.get('source_sha256') != evidence['snapshot_sha256']:
        raise Blocked('BLOCKED: isolated result is not bound to the generated '
                      'source hash; forged result rejected')
    if payload.get('unchanged') is not True:
        raise Blocked('BLOCKED: isolated acceptance modified the read-only '
                      'project originals')
    acceptance = payload.get('acceptance')
    if not isinstance(acceptance, dict) or not isinstance(acceptance.get('checks'), list) \
            or not acceptance['checks']:
        raise Blocked('Isolated acceptance returned no checks: '
                      + redact(str(payload.get('stderr_tail') or '')[-500:]))
    evidence['checks'] = acceptance['checks']
    evidence['reason'] = str(acceptance.get('reason') or '')
    evidence['passed'] = bool(acceptance.get('passed'))
    evidence['container_exit'] = payload.get('exit_code')
    evidence['output'] = (evidence['reason'] + '\n'
                          + str(payload.get('stdout_tail') or '')[-1200:])
    if kind in BROWSER_DRIVERS and evidence['passed']:
        # HTTP acceptance alone never proves the page works. A real browser is
        # required for every delivered web app; its failure is repairable
        # feedback, not a silent pass.
        browser = run_browser_app(files, store, task, kind=kind)
        evidence['browser'] = browser
        evidence['checks'] = list(evidence['checks']) + [{
            'name': 'browser_interaction', 'ok': bool(browser.get('passed')),
            'detail': str(browser.get('reason') or '')[:300] or '통과'}]
        if not browser.get('passed'):
            evidence['passed'] = False
            evidence['reason'] = ((evidence['reason'] + '\n') if evidence['reason'] else '') \
                + '브라우저 검증 실패: ' + str(browser.get('reason') or '')[:1200]
            evidence['output'] = (evidence['output'] + '\n' + evidence['reason'])[:4000]
    store.event(task, 'delivery_isolation', {'passed': evidence['passed'],
                                            'sha256': evidence['snapshot_sha256'],
                                            'kind': kind,
                                            'checks': len(evidence['checks'])})
    return evidence
