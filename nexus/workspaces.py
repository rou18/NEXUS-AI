"""Project-scoped workspaces (SPRINT 18-C2, P0-1).

One shared sandbox used to keep every project's files in the same folder, so the
next request could read or overwrite the previous project's files and its
context. Each project now gets its own folder under the sandbox ``projects/``
folder. Files already at the sandbox root are never moved or deleted: they stay
readable at their old paths, and a new project only writes inside its own
folder.

The folder name is derived from the request itself, so resuming the same request
keeps using the same folder instead of creating a second copy.
"""
import hashlib
import re
from pathlib import Path

from .state import Blocked

FOLDER = 'projects'
_KEY = re.compile(r'[0-9a-z가-힣][0-9a-z가-힣-]{0,63}\Z')


def project_key(goal):
    """Stable short key for one project request (same request, same folder)."""
    text = ' '.join(str(goal or '').split())
    slug = re.sub(r'[^0-9a-z가-힣]+', '-', text.casefold()).strip('-')[:40]
    return (slug or 'project') + '-' + hashlib.sha256(text.encode()).hexdigest()[:8]


class Workspaces:
    """Resolve one validated project folder under a base sandbox workspace."""

    def __init__(self, base):
        self.base = base
        self.root = base.path(FOLDER)

    def folder(self, key):
        """The project folder path; the first file write creates it.

        Plan review must not change the workspace, so the folder is not created
        here. ``Broker.execute`` creates the parent folder of a written file.
        """
        if not isinstance(key, str) or not _KEY.fullmatch(key):
            raise Blocked('프로젝트 작업 폴더 이름 오류')
        return self.base.path(FOLDER + '/' + key)

    def name(self, path):
        """Project key when ``path`` is exactly one project folder, else ''."""
        try:
            relative = Path(path).resolve().relative_to(self.root.resolve())
        except (ValueError, OSError):
            return ''
        parts = relative.parts
        if len(parts) != 1 or not _KEY.fullmatch(parts[0]):
            return ''
        return parts[0]
