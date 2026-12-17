"""Install only the unified manager files into an existing local NEXUS tree."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import tempfile

BASE = Path(__file__).resolve().parent
FILES = (
    "NEXUS-Manager.ps1", "Start-NEXUS-All.cmd", "Stop-NEXUS-All.cmd", "NEXUS-Status.cmd",
    "manager/Services.ps1", "manager/Windows.ps1", "manager/Lifecycle.ps1",
    "manager/checkpoints.py", "manager/spawn_service.py", "config/manager-services.json",
    "docs/WINDOWS_MANAGER.md",
)
ANCHOR = b"        improvement = coordinator.start_improvements()"
GUARD = b'        if os.environ.get("NEXUS_EXTERNAL_IMPROVEMENT") != "1":'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def install(root, apply):
    root = root.absolute()
    launcher = root / "nexus/launcher.py"
    receipt = root / "manager/installed.json"
    backup = root / "manager/launcher.pre-manager.bak"
    for path in (root, launcher, receipt, backup, *(root / f for f in FILES)):
        if any(p.is_symlink() or p.is_junction() for p in (path, *path.parents)):
            raise ValueError(f"Linked destination: {path.name}")
    if not (root / "config/desktop.example.json").is_file():
        raise ValueError("NEXUS installation required")
    originals = {}
    updates = {}
    previous = json.loads(receipt.read_text(encoding="utf8")) if receipt.is_file() else {}
    for name in FILES:
        dst = root / name
        new = (BASE / name).read_bytes()
        old = dst.read_bytes() if dst.is_file() else None
        if old is not None and old != new and sha(old) != previous.get(name):
            raise ValueError(f"Preserving existing, unrecognized file: {name}")
        originals[dst] = old
        updates[dst] = new
    old = launcher.read_bytes()
    if GUARD not in old and b"start_improvements(" in old:
        if old.count(ANCHOR) != 1 or b"import os" not in old:
            raise ValueError("Unrecognized console startup; manual integration required")
        if backup.exists() and backup.read_bytes() != old:
            raise ValueError("Existing console backup differs")
        newline = b"\r\n" if ANCHOR + b"\r\n" in old else b"\n"
        originals[backup] = backup.read_bytes() if backup.is_file() else None
        updates[backup] = old
        updates[launcher] = old.replace(ANCHOR, GUARD + newline + b"    " + ANCHOR)
        compile(updates[launcher], str(launcher), "exec")
        originals[launcher] = old
    manifest = {name: sha(updates[root / name]) for name in FILES}
    updates[receipt] = (json.dumps(manifest, indent=2) + "\n").encode()
    originals[receipt] = receipt.read_bytes() if receipt.is_file() else None
    changed = [p for p in updates if updates[p] != originals[p]]
    if apply:
        done = []
        try:
            for p in changed:
                if (p.read_bytes() if p.is_file() else None) != originals[p]:
                    raise ValueError(f"Concurrent edit: {p}")
                write(p, updates[p])
                done.append(p)
            if any(p.read_bytes() != updates[p] for p in updates):
                raise ValueError("Installed file verification failed")
        except BaseException:
            for p in reversed(done):
                if p.read_bytes() == updates[p]:
                    if originals[p] is None:
                        p.unlink()
                    else:
                        write(p, originals[p])
            raise
    print(json.dumps({"applied": apply, "changed": [str(p.relative_to(root)) for p in changed],
                      "manager_files": len(FILES)}, ensure_ascii=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    options = parser.parse_args()
    install(options.root, options.apply)
