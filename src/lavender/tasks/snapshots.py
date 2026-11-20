"""Plain-file snapshots for a Task working directory."""

from __future__ import annotations

from pathlib import Path
import shutil
import stat

from lavender.artifacts import internal_path
from .runtime_state import cleanup_cli_state


PI_SESSION_DIR = ".lavender/pi-session"


def IGNORE(directory, names):
    return {name for name in names if internal_path(name)}


def _ignore(root: Path, *, pi_session: bool):
    def ignored(directory, names):
        prefix = Path(directory).relative_to(root)
        return {name for name in names if internal_path(name) or
                (pi_session and (prefix / name).as_posix().casefold() == PI_SESSION_DIR)}
    return ignored


def snapshot_directory(source: Path, target: Path, *, pi_session: bool = False) -> None:
    source.mkdir(parents=True, exist_ok=True)
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target, ignore=_ignore(source, pi_session=pi_session))


def rollback_directory(source: Path, snapshot: Path, failed: Path, *, pi_session: bool = False) -> bool:
    """Move the dirty tree aside, then restore the snapshot in place."""
    try:
        source.mkdir(parents=True, exist_ok=True)
        if not snapshot.is_dir() or not cleanup_cli_state(source):
            return False
        # Walk only the trusted snapshot. Inspect dirty counterparts without
        # recursively traversing them, and fail before moving any changed types.
        for entry in snapshot.rglob("*"):
            relative = entry.relative_to(snapshot)
            if pi_session and (relative.as_posix().casefold() == PI_SESSION_DIR or
                               relative.as_posix().casefold().startswith(PI_SESSION_DIR + "/")):
                continue
            try:
                current = (source / relative).lstat()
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
                shutil.copytree(entry, destination, ignore=_ignore(snapshot, pi_session=pi_session))
            else:
                shutil.copy2(entry, destination)
    except (OSError, shutil.Error):
        return False
    return True
