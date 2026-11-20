"""Plain-file snapshots for a Task working directory."""

from __future__ import annotations

from pathlib import Path
from filecmp import cmp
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


def draft_matches_snapshot(source: Path, snapshot: Path) -> bool:
    """Compare draft bytes, never follow task-created links or count Pi runtime files."""
    if not snapshot.is_dir():
        return False

    def walk(folder, prefix=Path()):
        for path in folder.iterdir():
            relative = prefix / path.name
            if internal_path(path.name) or relative.as_posix().casefold() in {
                PI_SESSION_DIR, ".lavender/pi-control.jsonl",
            }:
                continue
            info = path.lstat()
            if getattr(info, "st_file_attributes", 0) & 0x400:
                raise ValueError("draft reparse point")
            if stat.S_ISDIR(info.st_mode):
                if relative.as_posix() != ".lavender":
                    yield relative, None
                yield from walk(path, relative)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                yield relative, path
            else:
                raise ValueError("draft contains a linked or special file")

    try:
        before, after = dict(walk(snapshot)), dict(walk(source))
        return before.keys() == after.keys() and all(
            (path is None and after[key] is None) or
            (path is not None and after[key] is not None and cmp(path, after[key], shallow=False))
            for key, path in before.items())
    except (OSError, ValueError):
        return False


def _plain_directory(path: Path) -> bool:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError("Pi state path is not a plain directory")
    return True


def archive_pi_sessions(source: Path, archive: Path, *, legacy: bool = False) -> None:
    """Move active and known legacy session directories outside the task tree."""
    if archive.resolve() != archive or archive.is_relative_to(source.resolve()):
        raise ValueError("Unsafe Pi session archive")

    def move(path: Path, destination: Path):
        if not _plain_directory(path):
            return
        if destination.resolve() != destination or destination.exists():
            raise ValueError("Unsafe Pi session archive destination")
        destination.parent.mkdir(parents=True, exist_ok=True)
        path.rename(destination)

    if _plain_directory(source / ".lavender"):
        move(source / PI_SESSION_DIR, archive / "active")
    failed = source / ".failed_runs"
    if legacy and _plain_directory(failed):
        for run in failed.iterdir():
            if not _plain_directory(run):
                continue
            destination = archive / "legacy" / run.name
            if _plain_directory(run / ".lavender"):
                move(run / PI_SESSION_DIR, destination / "session")
            move(run / "previous-pi-session", destination / "previous")


def rollback_directory(source: Path, snapshot: Path, failed: Path, *, pi_session: bool = False,
                       pi_archive: Path | None = None) -> bool:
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
        if pi_session:
            if pi_archive is None:
                return False
            archive_pi_sessions(source, pi_archive)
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
    except (OSError, shutil.Error, ValueError):
        return False
    return True
