"""One place for every operating-system difference NEXUS depends on.

Windows stays the primary development host and Ubuntu 24.04 is the production
host. Paths, the OS file lock, atomic UTF-8 writes, shutdown signals and the
NEXUS-INFRA report location are implemented once here and reused by the store,
the board API and the infrastructure tooling, so a second copy of any of them
cannot drift and no new scheduler or process manager is invented.

Nothing here claims a measurement it did not take: :func:`environment` reports
what Python and the file system actually answered.
"""
from __future__ import annotations

import contextlib
import json
import os
import platform
import signal
import sqlite3
import sys
import tempfile
from pathlib import Path

from .state import Blocked

# A config or state file carrying one of these keys is never copied into a
# deployment artifact or a backup: the value is a credential, not data.
SECRET_PARTS = ('token', 'secret', 'password', 'authorization', 'webhook',
                'cookie', 'credential', 'credentials', 'key')

MINIMUM_PYTHON = (3, 10)


def family():
    """The measured OS family, not a guess from a path string."""
    if sys.platform.startswith('win'):
        return 'windows'
    if sys.platform.startswith('linux'):
        return 'linux'
    if sys.platform == 'darwin':
        return 'macos'
    return 'other'


def is_windows():
    return family() == 'windows'


# ---------------------------------------------------------------------------
# OS file lock. The store, the control API and the deploy/backup tools all use
# this one implementation; the OS releases it on process exit, so a killed
# process never leaves a stale lock behind.
# ---------------------------------------------------------------------------
@contextlib.contextmanager
def file_lock(path, *, blocking=False, message='다른 실행이 진행 중입니다'):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        handle.seek(0)
        handle.write(b'0')
        handle.flush()
        handle.seek(0)
        try:
            if is_windows():
                import msvcrt
                msvcrt.locking(handle.fileno(),
                               msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(),
                            fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        except OSError as exc:
            raise Blocked(message) from exc
        try:
            yield handle
        finally:
            handle.seek(0)
            try:
                if is_windows():
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Atomic UTF-8 writes. A half-written manifest or journal is worse than no
# file at all, and `os.replace` is atomic on both NTFS and ext4.
# ---------------------------------------------------------------------------
def atomic_write_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=str(path.parent), prefix='.tmp-', suffix='.part')
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def atomic_write_text(path, text):
    atomic_write_bytes(path, str(text).encode('utf-8'))


def atomic_write_json(path, value):
    atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2,
                                       sort_keys=True))


def safe_relative(value):
    """A path stored in a manifest must stay inside its base directory.

    A manifest is data that can be edited by hand or copied from an older
    release, so a path from it is never trusted: an absolute path, a drive
    letter or a `..` segment is refused here instead of being joined onto a
    base and read or written outside it.
    """
    text = str(value or '').replace('\\', '/')
    if not text or text.startswith('/') \
            or (len(text) > 1 and text[1] == ':' and text[0].isalpha()):
        return None
    parts = [part for part in text.split('/') if part]
    if not parts or any(part in ('.', '..') for part in parts):
        return None
    if '/'.join(parts) != text.rstrip('/'):
        return None
    return '/'.join(parts)


def load_json(path, default=None):
    """Read a UTF-8 JSON file; a missing or malformed file is not an error."""
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return default


def append_jsonl(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8', newline='\n') as handle:
        handle.write(json.dumps(value, ensure_ascii=False, sort_keys=True) + '\n')
        handle.flush()
        os.fsync(handle.fileno())


def read_jsonl(path, *, limit=1000):
    rows = []
    try:
        with Path(path).open('r', encoding='utf-8') as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
                if len(rows) >= limit:
                    break
    except OSError:
        return []
    return rows


# ---------------------------------------------------------------------------
# Default locations
# ---------------------------------------------------------------------------
def infra_report_path():
    """The existing NEXUS-INFRA report, read-only.

    The Windows worker writes ``%LOCALAPPDATA%\\NEXUS-INFRA\\latest.json``. The
    Ubuntu host has no equivalent yet, so the home-relative path is a *guess*
    only for Linux and is reported as such by :func:`infra_report_hint`. An
    explicit ``NEXUS_INFRA_REPORT`` always wins.
    """
    override = os.environ.get('NEXUS_INFRA_REPORT')
    if override:
        return Path(override)
    if is_windows():
        base = os.environ.get('LOCALAPPDATA')
        if base:
            return Path(base) / 'NEXUS-INFRA' / 'latest.json'
    return Path.home() / '.local' / 'share' / 'NEXUS-INFRA' / 'latest.json'


def infra_report_hint():
    value = os.environ.get('NEXUS_INFRA_REPORT')
    if value:
        return {'path': str(Path(value)), 'source': 'NEXUS_INFRA_REPORT'}
    if is_windows():
        base = os.environ.get('LOCALAPPDATA')
        if base:
            return {'path': str(Path(base) / 'NEXUS-INFRA' / 'latest.json'),
                    'source': 'LOCALAPPDATA (documented worker location)'}
    return {'path': str(Path.home() / '.local' / 'share' / 'NEXUS-INFRA' / 'latest.json'),
            'source': 'unverified Linux default; set NEXUS_INFRA_REPORT'}


# ---------------------------------------------------------------------------
# Shutdown
# ---------------------------------------------------------------------------
def install_stop_signals(callback):
    """Translate SIGTERM/SIGINT into the existing orderly shutdown path.

    A service manager (systemd, Task Scheduler) stops a process with SIGTERM,
    which by default terminates Python without running a single ``finally``
    block. With this handler the board closes its database and the bridge
    returns its claimed rows instead of leaving a half-written run behind.
    Returns the signal names that were really installed.
    """
    installed = []

    def handler(signum, frame):
        callback(signum)

    for name in ('SIGTERM', 'SIGINT', 'SIGBREAK', 'SIGHUP'):
        value = getattr(signal, name, None)
        if value is None:
            continue
        try:
            signal.signal(value, handler)
        except (OSError, ValueError, RuntimeError):
            continue
        installed.append(name)
    return installed


# ---------------------------------------------------------------------------
# Read-only environment report
# ---------------------------------------------------------------------------
def _probe_paths(root):
    """Write, list and read back a Korean-named file under the state root."""
    try:
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix='넥서스-점검-', dir=str(root)))
        try:
            name = work / '한글-경로-점검.txt'
            name.write_text('한글 경로 확인 ✅\n', encoding='utf-8')
            return {'ok': name.read_text(encoding='utf-8') == '한글 경로 확인 ✅\n',
                    'writable': True, 'error': None}
        finally:
            for child in work.iterdir():
                child.unlink()
            work.rmdir()
    except (OSError, UnicodeError) as exc:
        return {'ok': False, 'writable': False, 'error': type(exc).__name__}


def environment(state_root=None, workspace_root=None):
    """What this host really reports; no capability is assumed."""
    report = {
        'schema': 1,
        'family': family(),
        'platform': platform.platform(),
        'machine': platform.machine(),
        'python': platform.python_version(),
        'python_ok': tuple(sys.version_info[:2]) >= MINIMUM_PYTHON,
        'implementation': platform.python_implementation(),
        'sqlite': sqlite3.sqlite_version,
        'filesystem_encoding': sys.getfilesystemencoding(),
        'default_encoding': sys.getdefaultencoding(),
        'stdout_encoding': getattr(sys.stdout, 'encoding', None),
        'utf8_mode': bool(getattr(sys.flags, 'utf8_mode', 0)),
        'case_insensitive_fs': None,
        'state_root': None if state_root is None else str(Path(state_root)),
        'workspace_root': None if workspace_root is None else str(Path(workspace_root)),
        'korean_path': None,
        'checks': {},
    }
    problems = []
    if not report['python_ok']:
        problems.append('Python 3.10 이상이 필요합니다: ' + report['python'])
    if (report['filesystem_encoding'] or '').lower().replace('-', '') not in (
            'utf8', 'utf8mb4'):
        problems.append('파일 시스템 인코딩이 UTF-8이 아닙니다: '
                        + str(report['filesystem_encoding']))
    if state_root is not None:
        probe = _probe_paths(state_root)
        report['korean_path'] = probe
        report['checks']['state_writable'] = probe['writable']
        if not probe['ok']:
            problems.append('상태 폴더에 한글 이름 파일을 쓸 수 없습니다: '
                            + str(probe['error']))
        # NTFS is normally case-insensitive, ext4 is not. Measure it instead of
        # assuming from the OS name, because a mounted volume can differ.
        try:
            probe_dir = Path(tempfile.mkdtemp(prefix='case-', dir=str(state_root)))
            try:
                (probe_dir / 'a.txt').write_text('x', encoding='utf-8')
                report['case_insensitive_fs'] = (probe_dir / 'A.txt').exists()
            finally:
                for child in probe_dir.iterdir():
                    child.unlink()
                probe_dir.rmdir()
        except OSError:
            report['case_insensitive_fs'] = None
    if workspace_root is not None:
        root = Path(workspace_root)
        report['checks']['workspace_exists'] = root.is_dir()
        if root.exists() and not os.access(root, os.W_OK | os.X_OK):
            problems.append('작업 폴더에 쓸 수 없습니다: ' + str(root))
    report['problems'] = problems
    report['ok'] = not problems
    return report
