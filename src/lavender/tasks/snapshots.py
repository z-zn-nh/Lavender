"""Plain-file snapshots for a Task working directory."""

from __future__ import annotations

from pathlib import Path
import shutil
import stat

from lavender.artifacts import internal_path
from .runtime_state import cleanup_cli_state


def IGNORE(directory, names):
    return {name for name in names if internal_path(name)}


def snapshot_directory(source: Path, target: Path) -> None:
    source.mkdir(parents=True, exist_ok=True)
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target, ignore=IGNORE)


def rollback_directory(source: Path, snapshot: Path, failed: Path) -> bool:
    """Move the dirty tree aside, then restore the snapshot in place."""
    try:
        source.mkdir(parents=True, exist_ok=True)
        if not snapshot.is_dir() or not cleanup_cli_state(source):
            return False
        # Walk only the trusted snapshot. Inspect dirty counterparts without
        # recursively traversing them, and fail before moving any changed types.
        for entry in snapshot.rglob("*"):
            try:
                current = (source / entry.relative_to(snapshot)).lstat()
            except FileNotFoundError:
                continue
            if (stat.S_IFMT(current.st_mode) != stat.S_IFMT(entry.lstat().st_mode)
                    or getattr(current, "st_file_attributes", 0) & 0x400):
                return False
        # TASK-08 rollback: move whole entries, never recurse through dirty paths.
        failed.mkdir(parents=True, exist_ok=True)
        for entry in list(source.iterdir()):
            if entry.name == ".failed_runs":
                continue
            destination = failed / entry.name
            if destination.exists():
                shutil.rmtree(destination) if destination.is_dir() else destination.unlink()
            shutil.move(str(entry), str(destination))
        for entry in list(snapshot.iterdir()):
            destination = source / entry.name
            # copy2 accepts a directory destination; that would silently restore
            # a file under the wrong name. Any remaining destination is a conflict.
            if destination.exists() or destination.is_symlink():
                return False
            if entry.is_dir():
                shutil.copytree(entry, destination, ignore=IGNORE)
            else:
                shutil.copy2(entry, destination)
    except (OSError, shutil.Error):
        return False
    return True
