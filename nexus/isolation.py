"""Per-kind Docker delivery capability. No environment switch, no host fallback.

A kind is unblocked only when the fixed Docker binary, a reachable engine and
the digest-pinned image all really work for that kind. Nothing here reads a
flag, so no single variable can unblock generated-code execution.
"""
import os
import subprocess
import threading
from pathlib import Path

from . import devtools

DOCKER = (Path('C:/Program Files/Docker/Docker/resources/bin/docker.exe')
          if os.name == 'nt' else Path('/usr/bin/docker'))
KINDS = tuple(sorted(devtools.DELIVERY_CHECKERS))
_lock = threading.Lock()
_verified = {}


def _probe(kind):
    if kind not in devtools.DELIVERY_CHECKERS or not DOCKER.is_file():
        return False
    env = devtools._environment()
    probes = ([str(DOCKER), '--host', devtools.DOCKER_ENDPOINT,
               'version', '--format', '{{.Server.Version}}'],
              [str(DOCKER), '--host', devtools.DOCKER_ENDPOINT,
               'image', 'inspect', devtools.PYTHON_IMAGE])
    for command in probes:
        try:
            done = subprocess.run(command, env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=20, shell=False)
        except (OSError, subprocess.SubprocessError):
            return False
        if done.returncode != 0:
            return False
    return True


def available(kind):
    """True only when the fixed binary, engine and pinned image really work."""
    with _lock:
        if kind not in _verified:
            _verified[kind] = _probe(kind)
        return _verified[kind]


def reason(kind=None):
    """Return the refusal text, or '' when this kind has a verified backend."""
    if kind not in devtools.DELIVERY_CHECKERS:
        return ('BLOCKED: verified delivery isolation is not implemented for this '
                'project kind; generated code execution is disabled')
    if not available(kind):
        return ('BLOCKED: Docker delivery isolation is unavailable (fixed binary, '
                'engine or pinned image missing); generated code execution is disabled')
    return ''
