"""Consistent, checksummed backups with a verified restore path.

The backup is built in a ``.partial`` directory and only becomes visible after
every SHA-256 and SQLite integrity check passes, so a half-written backup can
never be listed as a valid one. SQLite files are copied through SQLite's own
backup API, not by copying the file, which keeps the database consistent while
the board is running.

Restoring writes to a fresh directory by default. It never overwrites the live
state directory unless a human passes ``overwrite=True`` explicitly after
verifying a restore somewhere else.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from . import schema
from .platform_support import (append_jsonl, atomic_write_json, file_lock,
                               load_json, safe_relative)
from .state import Blocked

BACKUP_SCHEMA = 1
DEFAULT_POLICY = {'daily': 7, 'weekly': 4, 'monthly': 3}
DEFAULT_MAX_BYTES = 8 * 1024 ** 3
DEFAULT_RESULTS_LIMIT = 512 * 1024 ** 2
MAX_MANIFEST_BYTES = 8 * 1024 * 1024
SECRET_PARTS = ('token', 'secret', 'password', 'authorization', 'webhook',
                'cookie', 'credential', 'credentials', 'key')


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _is_secret_key(key):
    words = [part for part in re.split(r'[^a-z0-9]+', str(key).lower()) if part]
    if words and words[-1] == 'tokens':
        words = words[:-1]
    if any(word in SECRET_PARTS for word in words):
        return True
    text = str(key).lower()
    return any(part in text for part in ('api_key', 'apikey', 'private_key',
                                         'access_key', 'secret_key'))


def _has_secret(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if _is_secret_key(key):
                return True
            if _has_secret(item):
                return True
    elif isinstance(value, list):
        return any(_has_secret(item) for item in value)
    return False


def _remove(path):
    def onerror(function, name, exc):
        try:
            os.chmod(name, 0o700)
            function(name)
        except OSError:
            pass
    shutil.rmtree(path, onerror=onerror)


def _tree_size(path, *, limit=None):
    total = 0
    for item in Path(path).rglob('*'):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                continue
            if limit is not None and total > limit:
                return total
    return total


def _copy_sqlite(source, target):
    """SQLite backup API: consistent even while another process writes."""
    target.parent.mkdir(parents=True, exist_ok=True)
    uri = Path(source).resolve().as_uri() + '?mode=ro'
    src = sqlite3.connect(uri, uri=True, timeout=15)
    try:
        dst = sqlite3.connect(str(target))
        try:
            src.backup(dst)
            dst.execute('PRAGMA user_version')
        finally:
            dst.close()
    finally:
        src.close()


class Backup:
    def __init__(self, root, *, state=None, board_db=None, workspace=None,
                 clock=time.time, max_bytes=DEFAULT_MAX_BYTES,
                 results_limit=DEFAULT_RESULTS_LIMIT):
        self.root = Path(root).resolve()
        self.root_dir = (Path(state) if state is not None
                         else self.root / '.nexus' / 'backups').resolve()
        self.state_db = self.root / '.nexus' / 'state.db'
        self.board_db = (Path(board_db) if board_db is not None
                         else self.root / '.nexus' / 'task-board' / 'board.db')
        self.workspace = (Path(workspace) if workspace is not None
                          else self.root / 'sandbox').resolve()
        self.index_path = self.root_dir / 'index.json'
        self.failures_path = self.root_dir / 'failures.jsonl'
        self.lock_path = self.root_dir / 'backup.lock'
        self._clock = clock
        self.max_bytes = int(max_bytes)
        self.results_limit = int(results_limit)

    # -- listing ---------------------------------------------------------
    def _records(self):
        rows = load_json(self.index_path, [])
        return rows if isinstance(rows, list) else []

    def _write_records(self, rows):
        atomic_write_json(self.index_path, rows[-200:])

    def list(self):
        """Only complete backups appear here; ``.partial`` is invisible."""
        rows = []
        for record in self._records():
            path = self.root_dir / record.get('name', '')
            if path.is_dir() and (path / 'manifest.json').is_file():
                rows.append(record)
        return sorted(rows, key=lambda row: row.get('created_at') or 0,
                      reverse=True)

    def used_bytes(self):
        if not self.root_dir.is_dir():
            return 0
        return _tree_size(self.root_dir)

    # -- create ----------------------------------------------------------
    def create(self, label='manual', *, include_results=True, now=None,
               protected=False):
        label = ''.join(character for character in str(label)
                        if character.isalnum() or character in ('-', '_'))[:24]
        stamp = datetime.fromtimestamp(now if now is not None else self._clock(),
                                       tz=timezone.utc).strftime('%Y%m%d-%H%M%S')
        base = f'{stamp}-{label or "manual"}'
        final = self.root_dir / base
        if final.exists():
            base += '-' + str(int(time.time() % 1000))
            final = self.root_dir / base
        partial = self.root_dir / (base + '.partial')
        estimated = self._estimate()
        used = self.used_bytes()
        if used + estimated > self.max_bytes:
            reason = (f'백업 디스크 사용량 제한 초과: 사용 {used} + 예상 {estimated} > '
                      f'한도 {self.max_bytes}바이트. 보관 정책을 조정하세요')
            # A growth-limit refusal is a backup failure and is recorded as one;
            # no snapshot directory is created and nothing is listed.
            append_jsonl(self.failures_path, {
                'schema': BACKUP_SCHEMA, 'name': base, 'at': self._clock(),
                'error': reason, 'type': 'Blocked', 'limit': self.max_bytes,
                'used_bytes': used, 'estimated_bytes': estimated})
            raise Blocked(reason)
        self.root_dir.mkdir(parents=True, exist_ok=True)
        with file_lock(self.lock_path, message='다른 백업이 진행 중입니다'):
            if partial.exists():
                _remove(partial)
            partial.mkdir(parents=True)
            skipped = []
            files = []
            databases = {}
            try:
                for name, source, supported in (
                        ('state.db', self.state_db, schema.STATE_SCHEMA),
                        ('board.db', self.board_db, schema.BOARD_SCHEMA)):
                    if not source.is_file():
                        databases[name] = {'status': 'skipped', 'reason': '파일 없음'}
                        continue
                    target = partial / 'db' / name
                    _copy_sqlite(source, target)
                    state, detail = schema.integrity(target)
                    if state != 'ok':
                        raise Blocked(f'백업한 {name} 무결성 검사 실패: {detail}')
                    databases[name] = {
                        'status': 'copied', 'sha256': sha256_file(target),
                        'bytes': target.stat().st_size,
                        'schema': schema.version(target),
                        'supported_schema': supported,
                        'integrity': state}
                    files.append({'path': f'db/{name}',
                                  'sha256': sha256_file(target),
                                  'size': target.stat().st_size})
                for name, data in self._config_files():
                    target = partial / 'config' / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                    files.append({'path': f'config/{name}',
                                  'sha256': sha256_file(target),
                                  'size': len(data)})
                results_bytes = 0
                if include_results:
                    if not self.workspace.is_dir():
                        skipped.append({'path': 'results',
                                        'reason': '작업 폴더 없음'})
                    else:
                        # Copy one file at a time under a byte budget. The
                        # previous version dropped the whole results tree as
                        # soon as its total passed the limit; a large set is
                        # now covered up to the limit, each excluded file is
                        # named, and the backup is marked incomplete.
                        for item in sorted(self.workspace.rglob('*')):
                            relative = item.relative_to(self.workspace)
                            name = relative.as_posix()
                            if item.is_symlink():
                                skipped.append({
                                    'path': 'results/' + name,
                                    'reason': '심볼릭 링크: 백업에서 제외'})
                                continue
                            if not item.is_file():
                                continue
                            try:
                                size = item.stat().st_size
                            except OSError:
                                skipped.append({'path': 'results/' + name,
                                                'reason': '파일 상태를 읽지 못했습니다'})
                                continue
                            if results_bytes + size > self.results_limit:
                                skipped.append({
                                    'path': 'results/' + name,
                                    'reason': (f'결과물 크기 제한: 누적 '
                                               f'{results_bytes} + {size} > '
                                               f'{self.results_limit}바이트')})
                                continue
                            target = partial / 'results' / relative
                            target.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(item, target)
                            files.append({'path': 'results/' + name,
                                          'sha256': sha256_file(target),
                                          'size': target.stat().st_size})
                            results_bytes += size
                elif self.workspace.is_dir():
                    skipped.append({'path': 'results', 'reason': '요청에 따라 제외'})
                manifest = {
                    'schema': BACKUP_SCHEMA, 'name': base, 'label': label or 'manual',
                    'created_at': self._clock(),
                    'created_at_iso': datetime.fromtimestamp(
                        self._clock(), tz=timezone.utc).isoformat(),
                    'files': files,
                    'total_bytes': sum(row['size'] for row in files),
                    'databases': databases,
                    'skipped': skipped,
                    # A backup missing any collected item is partial and says
                    # so; a deliberate include_results=False is not a failure.
                    'complete': not [row for row in skipped
                                     if row.get('reason') != '요청에 따라 제외'],
                    'protected': bool(protected),
                    'results_bytes': results_bytes,
                    'results_limit': self.results_limit,
                    'source': {'root': str(self.root),
                               'state_db': str(self.state_db),
                               'board_db': str(self.board_db),
                               'workspace': str(self.workspace)},
                }
                if len(json.dumps(manifest, ensure_ascii=False)) > MAX_MANIFEST_BYTES:
                    raise Blocked('백업 매니페스트가 너무 큽니다')
                atomic_write_json(partial / 'manifest.json', manifest)
                check = self._verify_dir(partial)
                if not check['ok']:
                    raise Blocked('백업 무결성 검증 실패: '
                                  + json.dumps(check['problems'][:5],
                                               ensure_ascii=False))
            except BaseException as exc:
                if partial.exists():
                    _remove(partial)
                append_jsonl(self.failures_path, {
                    'schema': BACKUP_SCHEMA, 'name': base,
                    'at': self._clock(), 'error': str(exc)[:1000],
                    'type': type(exc).__name__})
                if isinstance(exc, (Blocked, OSError)):
                    raise
                raise Blocked('백업 실패: ' + type(exc).__name__) from exc
            # Only a fully verified directory is renamed into place and listed.
            os.replace(partial, final)
            record = {key: manifest[key] for key in
                      ('schema', 'name', 'label', 'created_at', 'created_at_iso',
                       'total_bytes', 'files', 'complete', 'protected',
                       'results_bytes')}
            record['databases'] = databases
            record['skipped'] = skipped
            record['verified'] = True
            rows = self._records()
            rows.append(record)
            self._write_records(rows)
            return record

    def _estimate(self):
        total = 0
        for path in (self.state_db, self.board_db):
            if path.is_file():
                total += path.stat().st_size
        if self.workspace.is_dir():
            # Only up to the results budget is ever copied, so a huge tree must
            # not be estimated as a huge backup.
            total += min(_tree_size(self.workspace,
                                    limit=self.results_limit + 1),
                         self.results_limit)
        return total

    def _config_files(self):
        """Config files without credentials; a secret-bearing file is skipped."""
        folder = self.root / 'config'
        if not folder.is_dir():
            return []
        rows = []
        for path in sorted(folder.glob('*.json')):
            data = path.read_bytes()
            if len(data) > 256 * 1024:
                continue
            try:
                value = json.loads(data.decode('utf-8-sig'))
            except (UnicodeDecodeError, ValueError):
                continue
            if _has_secret(value):
                continue
            rows.append((path.name, data))
        return rows

    # -- verify / restore ------------------------------------------------
    def _verify_dir(self, path):
        manifest = load_json(Path(path) / 'manifest.json', None)
        if not isinstance(manifest, dict):
            return {'ok': False, 'checked': 0,
                    'problems': [{'path': 'manifest.json', 'problem': 'missing'}]}
        problems, checked = [], 0
        for row in manifest.get('files') or []:
            relative = safe_relative(row.get('path'))
            if relative is None:
                problems.append({'path': str(row.get('path')),
                                 'problem': 'unsafe-path'})
                continue
            target = Path(path) / relative
            if target.is_symlink():
                problems.append({'path': relative, 'problem': 'symlink'})
                continue
            if not target.is_file():
                problems.append({'path': relative, 'problem': 'missing'})
                continue
            if target.stat().st_size != row['size']:
                problems.append({'path': row['path'], 'problem': 'size'})
                continue
            if sha256_file(target) != row['sha256']:
                problems.append({'path': row['path'], 'problem': 'sha256'})
                continue
            checked += 1
        for name in (manifest.get('databases') or {}):
            target = Path(path) / 'db' / name
            if not target.is_file():
                continue
            state, detail = schema.integrity(target)
            if state != 'ok':
                problems.append({'path': f'db/{name}',
                                 'problem': 'sqlite: ' + str(detail)})
        return {'ok': not problems, 'checked': checked, 'problems': problems,
                'manifest': manifest}

    def verify(self, name):
        path = self.root_dir / name
        if not path.is_dir():
            raise Blocked('백업을 찾을 수 없습니다: ' + str(name))
        result = self._verify_dir(path)
        return {'name': name, 'ok': result['ok'], 'checked': result['checked'],
                'problems': result['problems'],
                'total_bytes': (result['manifest'] or {}).get('total_bytes')}

    def restore(self, name, target, *, overwrite=False):
        """Restore into ``target``; the live state is never touched by default."""
        source = self.root_dir / name
        check = self.verify(name)
        if not check['ok']:
            raise Blocked('손상된 백업은 복구할 수 없습니다: '
                          + json.dumps(check['problems'][:5], ensure_ascii=False))
        target = Path(target).resolve()
        if target.exists() and any(target.iterdir()) and not overwrite:
            raise Blocked('복구 대상 폴더가 비어 있지 않습니다: 사람이 확인한 '
                          '임시 경로를 지정하세요')
        target.mkdir(parents=True, exist_ok=True)
        copied = []
        for row in check_files(source):
            destination = target / row
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / row, destination)
            copied.append(row)
        manifest = load_json(source / 'manifest.json', {}) or {}
        problems = []
        for row in manifest.get('files') or []:
            destination = target / row['path']
            if not destination.is_file() or sha256_file(destination) != row['sha256']:
                problems.append(row['path'])
        for name_ in (manifest.get('databases') or {}):
            row = (manifest.get('databases') or {}).get(name_) or {}
            # A database that was absent when the backup was taken is not a
            # corrupt restore: only a database that was really copied is
            # integrity-checked here.
            if row.get('status') != 'copied':
                continue
            state, detail = schema.integrity(target / 'db' / name_)
            if state != 'ok':
                problems.append(f'db/{name_}: {detail}')
        if problems:
            raise Blocked('복구 후 검증 실패: ' + ', '.join(problems[:5]))
        return {'restored': str(target), 'files': len(copied),
                'databases': sorted((manifest.get('databases') or {})),
                'complete': bool(manifest.get('complete', True)),
                'skipped': manifest.get('skipped') or [],
                'verified': True}

    # -- retention -------------------------------------------------------
    def prune(self, policy=None, *, apply=False, confirm=False,
              environment=None):
        """Report (default) or apply the retention policy.

        Deletion is refused outside an explicitly declared test environment,
        because the real backup history belongs to the infrastructure owner.
        """
        policy = {**DEFAULT_POLICY, **(policy or {})}
        records = self.list()
        keep, delete, protected = [], [], []
        seen = {'daily': set(), 'weekly': set(), 'monthly': set()}
        for record in records:  # newest first
            if record.get('protected'):
                # A protected backup is never deleted and does not consume a
                # retention slot, so protecting one cannot evict another.
                keep.append(record['name'])
                protected.append(record['name'])
                continue
            moment = datetime.fromtimestamp(record.get('created_at') or 0,
                                            tz=timezone.utc)
            buckets = {
                'daily': (moment.strftime('%Y-%m-%d'), policy['daily']),
                'weekly': (f'{moment.isocalendar()[0]}-W{moment.isocalendar()[1]:02d}',
                           policy['weekly']),
                'monthly': (moment.strftime('%Y-%m'), policy['monthly']),
            }
            retained = False
            for name, (key, limit) in buckets.items():
                if key not in seen[name] and len(seen[name]) < limit:
                    seen[name].add(key)
                    retained = True
            (keep if retained else delete).append(record['name'])
        plan = {'dry_run': not apply, 'policy': policy, 'keep': keep,
                'delete': delete, 'protected': protected,
                'kept_count': len(keep), 'delete_count': len(delete)}
        if not apply:
            plan['next'] = ('삭제 미리보기입니다. 자동 정리는 테스트 환경에서만 '
                            '실행하세요: --apply --confirm --environment test')
            return plan
        if confirm is not True:
            raise Blocked('삭제는 --confirm 으로 사람이 승인해야 합니다')
        if environment != 'test':
            raise Blocked('운영 백업 자동 삭제는 금지됩니다: 테스트 환경에서만 검증')
        for name in delete:
            path = self.root_dir / name
            if path.is_dir():
                _remove(path)
        rows = [row for row in self._records() if row.get('name') in keep]
        self._write_records(rows)
        append_jsonl(self.failures_path.with_name('prune.jsonl'),
                     {'schema': BACKUP_SCHEMA, 'at': self._clock(),
                      'deleted': delete, 'kept': len(keep)})
        return {**plan, 'dry_run': False, 'deleted': delete}


def check_files(path):
    """Every regular file under a backup, relative POSIX paths, manifest last."""
    rows = []
    for item in sorted(Path(path).rglob('*')):
        if item.is_file():
            rows.append(item.relative_to(path).as_posix())
    return rows
