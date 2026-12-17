"""Cooperative cancellation for local child processes.

STOP is a human control, so it must stop work that is already running, not just
work at the next checkpoint. This module keeps a registry of the real child
processes a Store started (FFmpeg, PowerShell/TTS, node, ...), watches the STOP
file while they run, and terminates the whole process tree before reporting the
cancellation. It never kills processes it did not start.
"""
import os
import signal
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace


class Cancelled(RuntimeError):
    """The human STOP signal interrupted a running child process."""


_LOCK = threading.Lock()
_RUNNING = {}


def _key(root):
    return str(Path(root).resolve())


def _kill_tree(proc):
    if proc.poll() is not None:
        return
    try:
        if os.name == 'nt':
            # /T includes grandchildren (ffmpeg spawned by a shell, etc.).
            subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=10, shell=False)
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except (OSError, subprocess.SubprocessError):
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass


def register(root, proc, label='child'):
    with _LOCK:
        _RUNNING.setdefault(_key(root), {})[proc.pid] = (proc, label)


def unregister(root, proc):
    with _LOCK:
        _RUNNING.get(_key(root), {}).pop(proc.pid, None)


def active(root):
    with _LOCK:
        return [{'pid': pid, 'label': label}
                for pid, (_proc, label) in _RUNNING.get(_key(root), {}).items()]


def terminate_all(root, *, reason='STOP'):
    """Terminate every live child registered for this state directory."""
    with _LOCK:
        rows = list(_RUNNING.get(_key(root), {}).items())
    killed = []
    for pid, (proc, label) in rows:
        if proc.poll() is None:
            _kill_tree(proc)
            killed.append({'pid': pid, 'label': label})
    return killed


def stopped(root):
    return (Path(root) / 'STOP').exists()


def run(root, cmd, *, timeout=300, label='명령', cwd=None, env=None,
        check_stop=None):
    """Run one child process, cancel its tree on STOP, enforce a deadline.

    ``check_stop`` is optional so callers without a Store (tests, tooling) can
    still use the tracked runner; the STOP file is always honoured.
    """
    if not isinstance(cmd, (list, tuple)) or not cmd:
        raise ValueError('cmd must be a non-empty argument list')
    kwargs = {'stdout': subprocess.PIPE, 'stderr': subprocess.PIPE,
              'text': True, 'shell': False, 'cwd': cwd, 'env': env}
    if os.name != 'nt':
        kwargs['start_new_session'] = True
    proc = subprocess.Popen(list(cmd), **kwargs)
    register(root, proc, label)
    deadline = time.monotonic() + timeout
    try:
        while True:
            if stopped(root):
                _kill_tree(proc)
                raise Cancelled(f'{label}: 사람이 STOP을 눌러 하위 프로세스를 종료했습니다')
            if check_stop is not None:
                try:
                    check_stop()
                except BaseException:
                    # Any control failure (including STOP) stops the child too.
                    _kill_tree(proc)
                    raise
            try:
                out, err = proc.communicate(timeout=0.2)
                return SimpleNamespace(stdout=out, stderr=err,
                                       returncode=proc.returncode)
            except subprocess.TimeoutExpired:
                if time.monotonic() > deadline:
                    _kill_tree(proc)
                    raise TimeoutError(f'{label} 시간 초과({timeout}초)')
    finally:
        unregister(root, proc)
