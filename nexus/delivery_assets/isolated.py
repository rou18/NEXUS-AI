"""Run one trusted acceptance checker against a writable copy of the project.

The project is mounted read-only at /project. The driver copies it to the
writable /work tmpfs, records the hash of the read-only originals, runs the
checker as a separate process against the copy, and re-hashes the originals.
A checker that edits its input, or a reported hash that differs from what was
really mounted, must be visible to the host instead of passing.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

PREFIX = 'NEXUS_ISOLATION '
SOURCE = Path('/project')
WORK = Path('/work/project')
TOOLS = Path('/tools')
KEEP = ('PATH', 'HOME', 'LANG', 'LC_ALL', 'PYTHONIOENCODING',
        'PYTHONDONTWRITEBYTECODE', 'SYSTEMROOT', 'TEMP', 'TMP')


def manifest(root):
    rows = {}
    for path in sorted(root.rglob('*')):
        if path.is_file():
            rows[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return rows


def digest(rows):
    canonical = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def main():
    kind = os.environ.get('NEXUS_KIND', '')
    name = os.environ.get('NEXUS_CHECKER', '')
    checker = TOOLS / name
    if not kind or not name or not checker.is_file():
        print('NEXUS_ISOLATION_ERROR missing kind or checker')
        return 2
    if not SOURCE.is_dir() or not any(SOURCE.rglob('*')):
        print('NEXUS_ISOLATION_ERROR empty project mount')
        return 2
    before = manifest(SOURCE)
    shutil.copytree(SOURCE, WORK, dirs_exist_ok=True)
    env = {key: value for key, value in os.environ.items() if key.upper() in KEEP}
    env['NEXUS_PROJECT_DIR'] = str(WORK)
    env['PYTHONPATH'] = str(WORK)
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env['PYTHONIOENCODING'] = 'utf-8'
    acceptance, code, output, error = None, -1, '', ''
    try:
        result = subprocess.run([sys.executable, str(checker)], cwd=str(WORK), env=env,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                timeout=240)
        code, output, error = result.returncode, result.stdout or '', result.stderr or ''
        for line in output.splitlines():
            if line.startswith('NEXUS_ACCEPTANCE:'):
                try:
                    acceptance = json.loads(line.split(':', 1)[1])
                except ValueError:
                    acceptance = None
    except subprocess.TimeoutExpired:
        error = 'checker exceeded 240 seconds'
    except (OSError, ValueError) as exc:
        error = type(exc).__name__ + ': ' + str(exc)[:300]
    after = manifest(SOURCE)
    payload = {'kind': kind, 'checker': name, 'source_sha256': digest(before),
               'files': len(before), 'unchanged': before == after,
               'acceptance': acceptance, 'exit_code': code,
               'stdout_tail': output[-1500:], 'stderr_tail': error[-1500:]}
    print(PREFIX + json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
