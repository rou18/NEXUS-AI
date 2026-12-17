"""Database schema compatibility, read-only.

Two SQLite files carry NEXUS state: the control plane ``state.db`` and the task
board ``board.db``. A deployment must never point an older build at a newer
database, so both files record ``PRAGMA user_version`` and this module is the
single place that reads it.

Legacy files created before the version stamp report ``0`` and are treated as
the oldest compatible schema, never as an error: an existing production
database must keep opening.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .state import Blocked, SCHEMA_VERSION as STATE_SCHEMA

# STATE_SCHEMA is defined in state.py next to the migrations that produce it.
# BOARD_SCHEMA is bumped only when the board's own tables change shape.
BOARD_SCHEMA = 1


def _connect(path):
    path = Path(path)
    if not path.is_file():
        return None
    uri = path.resolve().as_uri() + '?mode=ro'
    db = sqlite3.connect(uri, uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    return db


def version(path):
    """``PRAGMA user_version`` or ``None`` when the file does not exist."""
    db = _connect(path)
    if db is None:
        return None
    try:
        return int(db.execute('PRAGMA user_version').fetchone()[0])
    finally:
        db.close()


def tables(path):
    db = _connect(path)
    if db is None:
        return []
    try:
        rows = db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
        return [row[0] for row in rows]
    finally:
        db.close()


def integrity(path):
    """SQLite's own check; returns ``('ok', None)`` or ``('bad', message)``."""
    db = _connect(path)
    if db is None:
        return 'missing', None
    try:
        row = db.execute('PRAGMA integrity_check').fetchone()
        text = str(row[0]) if row else 'no result'
        return ('ok', None) if text == 'ok' else ('bad', text[:500])
    except sqlite3.Error as exc:
        return 'bad', str(exc)[:500]
    finally:
        db.close()


def describe(path):
    value = {'path': str(path), 'exists': Path(path).is_file(),
             'user_version': version(path), 'tables': tables(path)}
    value['integrity'], detail = integrity(path)
    if detail:
        value['integrity_detail'] = detail
    return value


def compatible(path, supported):
    """May a build that supports ``supported`` open this database?

    A missing file is compatible (it will be created). A legacy file without a
    stamp is compatible. A file stamped *newer* than this build is refused: the
    migration that produced it may be irreversible.
    """
    current = version(path)
    if current is None:
        return True, '아직 없음: 새로 생성'
    if current == 0:
        return True, '버전 표시 없음: 기존 DB로 취급'
    if current > supported:
        return False, (f'DB 스키마 v{current}는 이 빌드가 지원하는 v{supported}보다 '
                       '최신입니다: 이전 빌드로 열면 데이터가 손상될 수 있습니다')
    return True, f'DB 스키마 v{current} 지원'


def require(path, supported):
    ok, reason = compatible(path, supported)
    if not ok:
        raise Blocked(reason)
    return ok, reason
