"""Versioned, reversible deployment of the NEXUS tree — dry-run by default.

The module is deliberately passive: it never restarts a service, never writes
outside its own deploy state directory and never contacts a network. It
produces the things an infrastructure operator needs to perform a deployment
safely on the Ubuntu host:

  * a SHA-256 manifest of exactly which files make up the build,
  * pre-flight checks (Python, config parsing, DB schema compatibility, disk),
  * a staged copy whose every checksum was recomputed from the copy itself,
  * a journal of what happened, and
  * a rollback that restores the previously verified release.

`apply()` refuses without an explicit confirmation token that matches the
version being deployed, so a mistaken command cannot move the release pointer.
An interrupted apply is resolved by `recover()` from the journal, never guessed.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import sys
import time
from pathlib import Path

from . import schema
from .platform_support import (append_jsonl, atomic_write_json, file_lock,
                               load_json, read_jsonl, safe_relative,
                               SECRET_PARTS)
from .state import Blocked, canonical

DEPLOY_SCHEMA = 1
DEFAULT_INCLUDE = ('nexus', 'config')
# Never part of a release: local state, generated evidence, caches and the
# databases themselves (those are backed up and migrated separately).
EXCLUDE_DIRS = {'__pycache__', '.git', '.nexus', 'sandbox', 'node_modules',
                'dist', 'build', '.pytest_cache', '.mypy_cache', 'tests',
                'docs', 'tools', '.venv', 'venv'}
EXCLUDE_SUFFIXES = ('.pyc', '.pyo', '.log', '.db', '.db-wal', '.db-shm',
                    '.sqlite', '.tmp', '.part', '.lock')
MAX_FILE_BYTES = 20 * 1024 * 1024
REQUIRED_FILES = ('nexus/__main__.py', 'config/desktop.example.json')
TERMINAL_EVENTS = ('applied', 'failed', 'rolled_back', 'recovered_applied',
                   'recovered_rolled_back')


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def is_secret_key(key):
    """A credential *word*, not a substring: max_output_tokens is not a key."""
    words = [part for part in re.split(r'[^a-z0-9]+', str(key).lower()) if part]
    if words and words[-1] == 'tokens':
        words = words[:-1]
    if any(word in SECRET_PARTS for word in words):
        return True
    text = str(key).lower()
    return any(part in text for part in ('api_key', 'apikey', 'private_key',
                                         'access_key', 'secret_key'))


def has_secret(value):
    """True when a config mapping carries a credential, at any depth."""
    if isinstance(value, dict):
        for key, item in value.items():
            if is_secret_key(key):
                return True
            if has_secret(item):
                return True
    elif isinstance(value, list):
        return any(has_secret(item) for item in value)
    return False


def _remove(path):
    def onerror(function, name, exc):
        try:
            os.chmod(name, 0o700)
            function(name)
        except OSError:
            pass
    shutil.rmtree(path, onerror=onerror)


class Deploy:
    """One deploy state directory shared by plan, apply, rollback and recover."""

    def __init__(self, root, *, state=None, clock=time.time, disk_free=None):
        self.root = Path(root).resolve()
        self.state = (Path(state) if state is not None
                      else self.root / '.nexus' / 'deploy').resolve()
        self.releases = self.state / 'releases'
        self.stage_dir = self.state / 'stage'
        self.current_path = self.state / 'current.json'
        self.journal_path = self.state / 'history.jsonl'
        self.lock_path = self.state / 'deploy.lock'
        self._clock = clock
        self._disk_free = disk_free

    # -- helpers ---------------------------------------------------------
    def _ensure(self):
        for path in (self.state, self.releases, self.stage_dir):
            path.mkdir(parents=True, exist_ok=True)

    def _journal(self, event, **detail):
        self._ensure()
        append_jsonl(self.journal_path, {'schema': DEPLOY_SCHEMA,
                                         'event': event, 'at': self._clock(),
                                         **detail})

    def _free_bytes(self):
        if self._disk_free is not None:
            return self._disk_free
        try:
            return shutil.disk_usage(self.state).free
        except OSError:
            return None

    def _release_path(self, version):
        return self.releases / ('release-' + str(version))

    # -- manifest --------------------------------------------------------
    def _iter_files(self, include):
        for name in include:
            base = self.root / name
            if base.is_file():
                yield base, name
                continue
            if not base.is_dir():
                continue
            for path in sorted(base.rglob('*')):
                if not path.is_file():
                    continue
                relative = path.relative_to(self.root)
                if any(part in EXCLUDE_DIRS for part in relative.parts[:-1]):
                    continue
                if path.suffix.lower() in EXCLUDE_SUFFIXES:
                    continue
                yield path, relative.as_posix()

    def manifest(self, *, include=None, version=None):
        """The exact file set and checksums of this build."""
        include = tuple(include or DEFAULT_INCLUDE)
        files, excluded = [], []
        for path, relative in self._iter_files(include):
            # A symlink would copy a file from outside the release (or a path
            # that is not part of this build at all) under a release name.
            if path.is_symlink():
                excluded.append({'path': relative,
                                 'reason': '심볼릭 링크: 배포물에서 제외'})
                continue
            try:
                size = path.stat().st_size
            except OSError as exc:
                raise Blocked('배포 파일을 읽을 수 없습니다: ' + relative) from exc
            if relative.startswith('config/') and path.suffix.lower() == '.json':
                if has_secret(load_json(path, {})):
                    excluded.append({'path': relative,
                                     'reason': '자격 증명 포함: 배포물에서 제외'})
                    continue
            if size > MAX_FILE_BYTES:
                raise Blocked(f'배포 파일이 너무 큽니다({size}바이트): ' + relative)
            files.append({'path': relative, 'size': size,
                          'sha256': sha256_file(path)})
        if not files:
            raise Blocked('배포할 파일이 없습니다: ' + ', '.join(include))
        files.sort(key=lambda row: row['path'])
        identity = hashlib.sha256(
            canonical({'include': list(include),
                       'files': [[row['path'], row['sha256']] for row in files]}
                      ).encode()).hexdigest()
        return {
            'schema': DEPLOY_SCHEMA,
            'version': version or identity[:16],
            'identity': identity,
            'include': list(include),
            'created_at': self._clock(),
            'files': files,
            'total_bytes': sum(row['size'] for row in files),
            'excluded': excluded,
            'db_schema': {'state': schema.STATE_SCHEMA, 'board': schema.BOARD_SCHEMA},
            'python': platform.python_version(),
        }

    def verify(self, manifest, base=None, *, limit=None):
        """Recompute every checksum from ``base``; the source of truth."""
        base = Path(base or self.root)
        problems, checked = [], 0
        for row in (manifest.get('files') or [])[:limit]:
            relative = safe_relative(row.get('path'))
            if relative is None:
                problems.append({'path': str(row.get('path')),
                                 'problem': 'unsafe-path'})
                continue
            path = base / relative
            try:
                if path.is_symlink():
                    problems.append({'path': relative, 'problem': 'symlink'})
                    continue
                if not path.is_file():
                    problems.append({'path': row['path'], 'problem': 'missing'})
                    continue
                size = path.stat().st_size
                if size != row['size']:
                    problems.append({'path': row['path'], 'problem': 'size',
                                     'expected': row['size'], 'actual': size})
                    continue
                actual = sha256_file(path)
                if actual != row['sha256']:
                    problems.append({'path': row['path'], 'problem': 'sha256',
                                     'expected': row['sha256'], 'actual': actual})
                    continue
                checked += 1
            except OSError as exc:
                problems.append({'path': row['path'],
                                 'problem': 'unreadable: ' + type(exc).__name__})
        return {'ok': not problems, 'checked': checked, 'problems': problems}

    def preflight(self, manifest, base=None):
        """Everything that must be true before a release may be staged."""
        problems = []
        if tuple(sys.version_info[:2]) < (3, 10):
            problems.append('Python 3.10 이상 필요: ' + platform.python_version())
        for relative in REQUIRED_FILES:
            listed = any(row['path'] == relative for row in manifest['files'])
            if not listed:
                problems.append('필수 파일이 배포 목록에 없습니다: ' + relative)
        verification = self.verify(manifest, base)
        problems.extend(f"{row['path']}: {row['problem']}"
                        for row in verification['problems'])
        problems.extend(self._schema_problems(manifest))
        free = self._free_bytes()
        needed = int(manifest['total_bytes'] * 2.5) + (64 * 1024 * 1024)
        if free is not None and free < needed:
            problems.append(f'디스크 여유 공간 부족: {free}바이트 < 필요 {needed}바이트')
        return {'ok': not problems, 'problems': problems,
                'checked_files': verification['checked'],
                'required_free_bytes': needed, 'free_bytes': free}

    def _schema_problems(self, manifest):
        """A live database newer than the release supports cannot be opened.

        The comparison uses the *manifest's* supported versions, not the
        running build's constants: a release that carries schema v1 must not
        be pointed at a database already migrated to v2 by a newer build.
        """
        problems = []
        supported = manifest.get('db_schema') or {}
        targets = (('state', '.nexus/state.db', schema.STATE_SCHEMA),
                   ('board', '.nexus/task-board/board.db', schema.BOARD_SCHEMA))
        for key, relative, fallback in targets:
            allowed = supported.get(key)
            if type(allowed) is not int:
                allowed = fallback
            ok, reason = schema.compatible(self.root / relative, allowed)
            if not ok:
                problems.append(reason)
        return problems

    # -- apply -----------------------------------------------------------
    def _stage(self, manifest):
        self._ensure()
        dest = self.stage_dir / ('release-' + manifest['version'])
        if dest.exists():
            _remove(dest)
        dest.mkdir(parents=True)
        try:
            for row in manifest['files']:
                relative = safe_relative(row.get('path'))
                if relative is None:
                    raise Blocked('배포 목록에 안전하지 않은 경로가 있습니다: '
                                  + str(row.get('path')))
                source = self.root / relative
                if source.is_symlink():
                    raise Blocked('심볼릭 링크는 배포할 수 없습니다: ' + relative)
                target = dest / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
            result = self.verify(manifest, dest)
            if not result['ok']:
                raise Blocked('스테이징 검증 실패: ' + json.dumps(
                    result['problems'][:5], ensure_ascii=False))
            atomic_write_json(dest / 'deploy-manifest.json', manifest)
        except BaseException:
            if dest.exists():
                _remove(dest)
            raise
        return dest

    def _activate(self, manifest, *, previous):
        """Publish the staged release; the journal already says APPLYING."""
        target = self._release_path(manifest['version'])
        staged = self.stage_dir / ('release-' + manifest['version'])
        if target.exists():
            # Same content is an idempotent re-apply; different content means
            # two different builds claim one version and that must not pass.
            existing = self.verify(manifest, target)
            if not existing['ok']:
                raise Blocked('같은 버전의 배포 폴더가 다른 내용을 담고 있습니다')
            _remove(staged)
        else:
            os.replace(staged, target)
        atomic_write_json(self.current_path, {
            'schema': DEPLOY_SCHEMA,
            'version': manifest['version'],
            'identity': manifest['identity'],
            'release': str(target.relative_to(self.state)),
            'previous': (previous or {}).get('version'),
            'activated_at': self._clock(),
            'files': len(manifest['files']),
            'total_bytes': manifest['total_bytes'],
        })
        check = self.verify(manifest, target)
        if not check['ok']:
            raise Blocked('배포 후 확인 실패: ' + json.dumps(
                check['problems'][:5], ensure_ascii=False))
        return target

    def apply(self, manifest=None, *, confirm=None, include=None):
        """Dry-run unless ``confirm`` equals the version being deployed."""
        manifest = manifest or self.manifest(include=include)
        check = self.preflight(manifest)
        plan = {
            'action': 'deploy', 'version': manifest['version'],
            'identity': manifest['identity'], 'files': len(manifest['files']),
            'total_bytes': manifest['total_bytes'],
            'excluded': manifest['excluded'], 'preflight': check,
            'dry_run': confirm is None,
            'release': str(self._release_path(manifest['version'])),
            'current': (load_json(self.current_path, {}) or {}).get('version'),
        }
        if confirm is None:
            plan['next'] = ('변경 없음(미리보기). 실제 배포는 --confirm '
                            + manifest['version'] + ' 로 사람이 승인합니다.')
            return plan
        if str(confirm) != str(manifest['version']):
            raise Blocked('배포 확인 값이 배포 버전과 다릅니다: --confirm '
                          + manifest['version'])
        if not check['ok']:
            raise Blocked('배포 전 검사 실패: ' + '; '.join(check['problems'][:5]))
        with file_lock(self.lock_path, message='다른 배포가 진행 중입니다'):
            self._ensure()
            current = load_json(self.current_path, {}) or {}
            if current.get('version') == manifest['version']:
                existing = self._release_path(manifest['version'])
                if existing.is_dir() and self.verify(manifest, existing)['ok']:
                    return {**plan, 'dry_run': False, 'applied': False,
                            'reason': '이미 배포된 버전입니다'}
            self._journal('apply_started', version=manifest['version'],
                          identity=manifest['identity'],
                          previous=current.get('version'))
            try:
                self._stage(manifest)
                self._activate(manifest, previous=current)
            except BaseException as exc:
                # Failure is detected here, before the caller sees success.
                restore = self._restore_pointer(current)
                self._journal('failed', version=manifest['version'],
                              error=str(exc)[:1000], restored=restore)
                if isinstance(exc, (Blocked, OSError)):
                    raise
                raise Blocked('배포 실패: ' + type(exc).__name__) from exc
            self._journal('applied', version=manifest['version'],
                          previous=current.get('version'))
        return {**plan, 'dry_run': False, 'applied': True,
                'previous': current.get('version'),
                'status': self.status()}

    def _restore_pointer(self, previous):
        if not previous or not previous.get('version'):
            return False
        release = self._release_path(previous['version'])
        if not release.is_dir():
            return False
        atomic_write_json(self.current_path, previous)
        return True

    # -- rollback / recovery ---------------------------------------------
    def rollback(self, *, confirm=None, version=None):
        current = load_json(self.current_path, {}) or {}
        target = version or current.get('previous')
        plan = {'action': 'rollback', 'from': current.get('version'),
                'to': target, 'dry_run': confirm is None}
        if target is None:
            raise Blocked('되돌릴 이전 배포 버전이 없습니다')
        release = self._release_path(target)
        manifest = load_json(release / 'deploy-manifest.json', None)
        if not release.is_dir() or not manifest:
            raise Blocked('이전 배포본 또는 매니페스트가 없습니다: ' + str(target))
        check = self.verify(manifest, release)
        plan['verified'] = check['ok']
        plan['problems'] = check['problems'][:5]
        # A pointer rollback is only a rollback if the old build can open the
        # database that is on disk now. After a migration it cannot, and the
        # pointer must not be reported as a successful rollback.
        db_problems = self._schema_problems(manifest)
        plan['db_compatible'] = not db_problems
        plan['db_problems'] = db_problems
        if confirm is None:
            plan['next'] = ('변경 없음(미리보기). 실제 롤백은 --confirm '
                            + str(target) + ' 로 사람이 승인합니다.')
            return plan
        if str(confirm) != str(target):
            raise Blocked('롤백 확인 값이 대상 버전과 다릅니다: --confirm ' + str(target))
        if not check['ok']:
            raise Blocked('롤백 대상 배포본이 손상되었습니다: ' + json.dumps(
                check['problems'][:5], ensure_ascii=False))
        if db_problems:
            raise Blocked('롤백 거부: 대상 빌드가 현재 DB 스키마를 읽을 수 '
                          '없습니다(마이그레이션 되돌림 필요): '
                          + '; '.join(db_problems[:3]))
        with file_lock(self.lock_path, message='다른 배포가 진행 중입니다'):
            self._journal('rollback_started', **{'from': current.get('version'),
                                                 'to': target})
            atomic_write_json(self.current_path, {
                'schema': DEPLOY_SCHEMA, 'version': target,
                'identity': manifest['identity'],
                'release': str(release.relative_to(self.state)),
                'previous': current.get('version'),
                'activated_at': self._clock(),
                'files': len(manifest['files']),
                'total_bytes': manifest['total_bytes'],
            })
            self._journal('rolled_back', **{'from': current.get('version'),
                                            'to': target,
                                            'db_compatible': True})
        return {**plan, 'dry_run': False, 'rolled_back': True,
                'status': self.status()}

    def recover(self):
        """Resolve one interrupted apply from the journal, never by guessing."""
        events = read_jsonl(self.journal_path, limit=5000)
        open_apply = None
        for event in events:
            if event.get('event') == 'apply_started':
                open_apply = event
            elif event.get('event') in TERMINAL_EVENTS:
                open_apply = None
        leftover = [path.name for path in self.stage_dir.glob('release-*')] \
            if self.stage_dir.is_dir() else []
        for name in leftover:
            _remove(self.stage_dir / name)
        current = load_json(self.current_path, {}) or {}
        if open_apply is None:
            return {'recovered': False, 'reason': '중단된 배포 기록이 없습니다',
                    'current': current.get('version'),
                    'cleaned_stage': leftover}
        version = open_apply.get('version')
        release = self._release_path(version)
        manifest = load_json(release / 'deploy-manifest.json', None)
        if release.is_dir() and manifest and self.verify(manifest, release)['ok']:
            self._journal('recovered_applied', version=version)
            return {'recovered': True, 'resolution': 'APPLIED',
                    'version': version, 'current': current.get('version')}
        previous = open_apply.get('previous')
        verify_previous = False
        if previous:
            previous_dir = self._release_path(previous)
            previous_manifest = load_json(previous_dir / 'deploy-manifest.json', None)
            verify_previous = bool(
                previous_dir.is_dir() and previous_manifest
                and self.verify(previous_manifest, previous_dir)['ok'])
        if previous and verify_previous:
            atomic_write_json(self.current_path, {
                'schema': DEPLOY_SCHEMA, 'version': previous,
                'release': str(self._release_path(previous).relative_to(self.state)),
                'restored_at': self._clock(),
            })
            self._journal('recovered_rolled_back', version=version,
                          restored=previous)
            return {'recovered': True, 'resolution': 'ROLLED_BACK',
                    'version': version, 'restored': previous,
                    'current': previous}
        self._journal('failed', version=version,
                      error='중단된 배포: 검증 가능한 이전 배포본이 없습니다')
        return {'recovered': False, 'resolution': 'BLOCKED',
                'version': version,
                'reason': '중단된 배포를 자동 복구할 수 없습니다: 이전 배포본 검증 실패'}

    def status(self):
        current = load_json(self.current_path, {}) or {}
        releases = []
        for path in sorted(self.releases.glob('release-*')) if self.releases.is_dir() else []:
            if not path.is_dir():
                continue
            manifest = load_json(path / 'deploy-manifest.json', None)
            row = {'release': path.name, 'verified': False, 'files': None}
            if manifest:
                row['files'] = len(manifest.get('files') or [])
                row['verified'] = self.verify(manifest, path)['ok']
                row['created_at'] = manifest.get('created_at')
            releases.append(row)
        journal = read_jsonl(self.journal_path, limit=20)
        return {'schema': DEPLOY_SCHEMA, 'state': str(self.state),
                'current': current, 'releases': releases,
                'journal': journal[-5:],
                'db_schema': {'state': schema.STATE_SCHEMA,
                              'board': schema.BOARD_SCHEMA,
                              'state_db': schema.version(
                                  self.root / '.nexus' / 'state.db'),
                              'board_db': schema.version(
                                  self.root / '.nexus' / 'task-board' / 'board.db')}}
