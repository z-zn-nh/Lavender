"""Plain-file snapshots for a Task working directory."""

from __future__ import annotations

from pathlib import Path
import shutil

from lavender.artifacts import INTERNAL_DIRS, internal_path

RUNTIME_DIRS = INTERNAL_DIRS


def IGNORE(directory, names):
    return {name for name in names if internal_path(name)}


def snapshot_directory(source: Path, target: Path) -> None:
    source.mkdir(parents=True, exist_ok=True)
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target, ignore=IGNORE)


def rollback_directory(source: Path, snapshot: Path, failed: Path) -> bool:
    """Move the dirty tree aside, then restore the snapshot in place."""
    source.mkdir(parents=True, exist_ok=True)
    if not snapshot.exists():
        return False
    failed.mkdir(parents=True, exist_ok=True)
    for entry in list(source.iterdir()):
        # CLI caches/auth/session state is disposable runtime state, not a task
        # artifact. Moving it can hit locked DBs and Windows path-length limits.
        if internal_path(entry.name):
            continue
        destination = failed / entry.name
        if destination.exists():
            shutil.rmtree(destination) if destination.is_dir() else destination.unlink()
        shutil.move(str(entry), str(destination))
    for entry in list(snapshot.iterdir()):
        if internal_path(entry.name):
            continue
        destination = source / entry.name
        if entry.is_dir():
            shutil.copytree(entry, destination, ignore=IGNORE)
        else:
            shutil.copy2(entry, destination)
    return True
