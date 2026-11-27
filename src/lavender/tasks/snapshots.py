"""Plain-file snapshots for a Task working directory."""

from __future__ import annotations

import json
import ntpath
import os
from pathlib import Path
from filecmp import cmp
import shutil
import stat

from lavender.artifacts import internal_path
from .runtime_state import cleanup_cli_state


PI_SESSION_DIR = ".lavender/pi-session"
SNAPSHOT_FORMAT_VERSION = 2
_SNAPSHOT_VERSION_FILE = ".lavender-snapshot-version"
_SNAPSHOT_META_SUFFIX = ".snapshot-meta.json"
_LEGACY_SNAPSHOT_IGNORE = frozenset({"attachments"})
REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
NON_DELIVERABLE_DIRS = frozenset({
    ".lavender", "drafts", "shared", "attachments", ".failed_runs", ".lavender-cli-tmp", "snapshots",
})


def IGNORE(directory, names):
    return {name for name in names if internal_path(name)}


def is_link_or_reparse(info: os.stat_result) -> bool:
    return bool(stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & REPARSE_POINT)


def _lstat_if_present(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def snapshot_meta_path(snapshot: Path) -> Path:
    """Return the sibling metadata sidecar path stored outside the snapshot tree."""
    return snapshot.with_name(f"{snapshot.name}{_SNAPSHOT_META_SUFFIX}")


def _snapshot_metadata(snapshot: Path) -> tuple[int, bool]:
    """Return (format_version, has_legacy_in_tree_marker) for a snapshot directory."""
    meta = snapshot_meta_path(snapshot)
    meta_info = _lstat_if_present(meta)
    if meta_info is not None:
        if is_link_or_reparse(meta_info) or not stat.S_ISREG(meta_info.st_mode):
            return 1, False
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 1, False
        if isinstance(data, dict):
            version = data.get("version")
            if isinstance(version, int) and not isinstance(version, bool) and version >= 1:
                return version, False
        return 1, False

    try:
        marker_entry = next((p for p in snapshot.iterdir() if p.name == _SNAPSHOT_VERSION_FILE), None)
    except OSError:
        return 1, False
    if marker_entry is None:
        return 1, False
    marker_info = _lstat_if_present(marker_entry)
    if marker_info is None or is_link_or_reparse(marker_info) or not stat.S_ISREG(marker_info.st_mode):
        return 1, False
    try:
        version = int(marker_entry.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return 1, False
    if version >= SNAPSHOT_FORMAT_VERSION:
        return version, True
    return 1, False


def _snapshot_version(snapshot: Path) -> int:
    return _snapshot_metadata(snapshot)[0]


def _snapshot_has_dir(snapshot: Path, target_name: str) -> bool:
    folded = target_name.casefold()
    try:
        for entry in snapshot.iterdir():
            if entry.name.casefold() == folded:
                info = entry.lstat()
                return stat.S_ISDIR(info.st_mode) and not is_link_or_reparse(info)
    except OSError:
        return False
    return False


def _effective_snapshot_ignore(
    snapshot: Path,
    ignore_names: frozenset[str],
    *,
    version: int | None = None,
) -> frozenset[str]:
    if version is None:
        version = _snapshot_version(snapshot)
    if version < SNAPSHOT_FORMAT_VERSION and not _snapshot_has_dir(snapshot, "attachments"):
        return frozenset(ignore_names) | _LEGACY_SNAPSHOT_IGNORE
    return ignore_names


def set_readonly(path: Path) -> None:
    info = path.lstat()
    if is_link_or_reparse(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"refusing to chmod non-regular or linked file: {path}")
    os.chmod(path, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)


def set_writable(path: Path) -> None:
    info = _lstat_if_present(path)
    if info is None:
        return
    if is_link_or_reparse(info):
        raise ValueError(f"refusing to chmod link/reparse point: {path}")
    if stat.S_ISDIR(info.st_mode):
        os.chmod(path, stat.S_IRWXU)
    elif stat.S_ISREG(info.st_mode):
        if info.st_nlink != 1:
            raise ValueError(f"refusing to chmod hard-linked file: {path}")
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)


def rmtree_writable(path: Path) -> None:
    info = _lstat_if_present(path)
    if info is None:
        return
    if is_link_or_reparse(info):
        if stat.S_ISDIR(info.st_mode):
            path.rmdir()
        else:
            path.unlink()
        return
    if not stat.S_ISDIR(info.st_mode):
        if info.st_nlink == 1:
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        path.unlink()
        return

    def _onexc(func, target, exc):
        tpath = Path(target)
        tinfo = _lstat_if_present(tpath)
        if tinfo is not None and not is_link_or_reparse(tinfo):
            if stat.S_ISDIR(tinfo.st_mode):
                os.chmod(tpath, stat.S_IRWXU)
            else:
                os.chmod(tpath, stat.S_IWRITE | stat.S_IREAD)
        func(target)

    shutil.rmtree(path, onexc=_onexc)


def safe_task_path(root: Path, path: Path, *, allow_missing: bool = False,
                   expect_file: bool = False) -> Path:
    """Reject links/reparse points on every component and enforce the real root boundary."""
    root = root.absolute()
    path = path.absolute()
    if not path.is_relative_to(root):
        raise ValueError("path outside task boundary")
    suffix = path.relative_to(root).parts
    leaf_info: os.stat_result | None = None
    components = [root, *(root.joinpath(*suffix[:i]) for i in range(1, len(suffix) + 1))]
    for index, part in enumerate(components):
        info = _lstat_if_present(part)
        if info is None:
            if not allow_missing:
                raise ValueError(f"missing path in task boundary: {part}")
            continue
        if is_link_or_reparse(info):
            raise ValueError(f"link/reparse point in task: {part}")
        is_last = index == len(components) - 1
        if not is_last and not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"non-directory parent in task: {part}")
        if is_last:
            leaf_info = info
    if expect_file:
        if leaf_info is None:
            raise ValueError(f"missing file in task: {path}")
        if not stat.S_ISREG(leaf_info.st_mode) or leaf_info.st_nlink != 1:
            raise ValueError(f"linked or non-regular file in task: {path}")
    resolved_root = root.resolve()
    resolved_path = path.resolve()
    if not resolved_path.is_relative_to(resolved_root):
        raise ValueError("path outside real task boundary")
    if expect_file and resolved_path == resolved_root:
        raise ValueError("file path cannot equal root boundary")
    return path


def validate_relative_subpath(root: Path, raw: str | Path, *, allow_missing: bool = False,
                              expect_file: bool = True, reject_internal: bool = True) -> tuple[Path, str]:
    """Validate a relative path under root, rejecting traversal, links, reparse points, and internal paths."""
    if not isinstance(raw, (str, Path)):
        raise ValueError("path must be a string or Path")
    text = str(raw)
    if not text or not text.strip() or "\x00" in text:
        raise ValueError("invalid empty or null-byte path")
    drive, tail = ntpath.splitdrive(text)
    if drive or text.startswith(("/", "\\")) or Path(text).is_absolute():
        raise ValueError(f"path must be relative: {text!r}")
    normalized = tail.replace("\\", "/")
    raw_parts = [part for part in normalized.split("/") if part and part != "."]
    if not raw_parts:
        raise ValueError(f"invalid relative path: {text!r}")
    for part in raw_parts:
        if part == "..":
            raise ValueError(f"path traversal refused: {text!r}")
        if ":" in part:
            raise ValueError(f"alternate data stream path refused: {text!r}")
    if reject_internal:
        if internal_path(text):
            raise ValueError(f"internal task path refused: {text!r}")
        if any(part.split(":", 1)[0].rstrip(" .").casefold() in NON_DELIVERABLE_DIRS for part in raw_parts):
            raise ValueError(f"internal task path refused: {text!r}")
    clean_rel = "/".join(raw_parts)
    validated = safe_task_path(
        root, root.absolute() / clean_rel,
        allow_missing=allow_missing, expect_file=expect_file,
    )
    return validated, clean_rel


def walk_plain_tree(
    root: Path, *, ignore: frozenset[str] = frozenset(), include_internal: bool = False,
) -> tuple[dict[str, Path], set[str]]:
    """Return ({posix_rel: path}, {posix_rel_dir}) for plain unlinked files and dirs under root."""
    safe_task_path(root, root)
    resolved_root = root.resolve()
    ignored = {name.casefold() for name in ignore}
    files: dict[str, Path] = {}
    plain_dirs: set[str] = set()
    for directory, dirs, names in os.walk(resolved_root, followlinks=False):
        rel_dir = Path(directory).relative_to(resolved_root)
        kept_dirs: list[str] = []
        for name in dirs:
            if (not include_internal and internal_path(name)) or (rel_dir == Path() and name.casefold() in ignored):
                continue
            dpath = safe_task_path(resolved_root, Path(directory) / name, allow_missing=False, expect_file=False)
            dinfo = dpath.lstat()
            if not stat.S_ISDIR(dinfo.st_mode) or is_link_or_reparse(dinfo):
                raise ValueError(f"non-directory or link in tree: {dpath}")
            plain_dirs.add(dpath.relative_to(resolved_root).as_posix())
            kept_dirs.append(name)
        dirs[:] = kept_dirs
        for name in names:
            if (not include_internal and internal_path(name)) or (rel_dir == Path() and name.casefold() in ignored):
                continue
            path = safe_task_path(resolved_root, Path(directory) / name, expect_file=True)
            files[path.relative_to(resolved_root).as_posix()] = path
    return files, plain_dirs


def walk_plain_files(root: Path, *, ignore: frozenset[str] = frozenset()) -> dict[str, Path]:
    """Return {posix_rel: resolved_path} for plain regular unlinked files under root."""
    return walk_plain_tree(root, ignore=ignore)[0]


def _ignore(root: Path, *, pi_session: bool, ignore_names: frozenset[str] = frozenset()):
    ignored_roots = {name.casefold() for name in ignore_names}

    def ignored(directory, names):
        prefix = Path(directory).relative_to(root)
        at_root = prefix == Path()
        return {
            name for name in names
            if internal_path(name)
            or (at_root and name.casefold() in ignored_roots)
            or (pi_session and (prefix / name).as_posix().casefold() == PI_SESSION_DIR)
        }
    return ignored


def delete_snapshot(snapshot: Path) -> None:
    """Remove a snapshot directory and its sibling metadata sidecar."""
    meta = snapshot_meta_path(snapshot)
    if _lstat_if_present(snapshot) is not None:
        rmtree_writable(snapshot)
    if _lstat_if_present(meta) is not None:
        rmtree_writable(meta)


def snapshot_directory(source: Path, target: Path, *, pi_session: bool = False,
                       ignore_names: frozenset[str] = frozenset()) -> None:
    source.mkdir(parents=True, exist_ok=True)
    meta = snapshot_meta_path(target)
    delete_snapshot(target)
    shutil.copytree(source, target, ignore=_ignore(source, pi_session=pi_session, ignore_names=ignore_names))
    meta.write_text(json.dumps({"version": SNAPSHOT_FORMAT_VERSION}) + "\n", encoding="utf-8")


def draft_matches_snapshot(source: Path, snapshot: Path,
                           *, ignore_names: frozenset[str] = frozenset()) -> bool:
    """Compare draft bytes, never follow task-created links or count Pi runtime files."""
    if not snapshot.is_dir():
        return False
    version, skip_legacy_marker = _snapshot_metadata(snapshot)
    effective_ignore = _effective_snapshot_ignore(snapshot, ignore_names, version=version)
    ignored_roots = {name.casefold() for name in effective_ignore}

    def walk(folder, prefix=Path()):
        at_root = prefix == Path()
        for path in folder.iterdir():
            if at_root and ((skip_legacy_marker and path.name == _SNAPSHOT_VERSION_FILE)
                            or path.name.casefold() in ignored_roots):
                continue
            relative = prefix / path.name
            if internal_path(path.name) or relative.as_posix().casefold() in {
                PI_SESSION_DIR, ".lavender/pi-control.jsonl",
            }:
                continue
            info = path.lstat()
            if is_link_or_reparse(info):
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
    info = _lstat_if_present(path)
    if info is None:
        return False
    if not stat.S_ISDIR(info.st_mode) or is_link_or_reparse(info):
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
                       pi_archive: Path | None = None,
                       ignore_names: frozenset[str] = frozenset()) -> bool:
    """Move the dirty tree aside, then restore the snapshot in place."""
    try:
        source.mkdir(parents=True, exist_ok=True)
        if not snapshot.is_dir() or not cleanup_cli_state(source):
            return False
        version, skip_legacy_marker = _snapshot_metadata(snapshot)
        effective_ignore = _effective_snapshot_ignore(snapshot, ignore_names, version=version)
        ignored_roots = {name.casefold() for name in effective_ignore}
        # Walk only the trusted snapshot. Inspect dirty counterparts without
        # recursively traversing them, and fail before moving any changed types.
        for entry in snapshot.rglob("*"):
            relative = entry.relative_to(snapshot)
            if skip_legacy_marker and relative.parts == (_SNAPSHOT_VERSION_FILE,):
                continue
            if relative.parts and relative.parts[0].casefold() in ignored_roots:
                continue
            if pi_session and (relative.as_posix().casefold() == PI_SESSION_DIR or
                               relative.as_posix().casefold().startswith(PI_SESSION_DIR + "/")):
                continue
            try:
                current = (source / relative).lstat()
            except FileNotFoundError:
                continue
            if (stat.S_IFMT(current.st_mode) != stat.S_IFMT(entry.lstat().st_mode)
                    or is_link_or_reparse(current)):
                return False
        if pi_session:
            if pi_archive is None:
                return False
            archive_pi_sessions(source, pi_archive)
        # TASK-08 rollback: move whole entries, never recurse through dirty paths.
        failed.mkdir(parents=True, exist_ok=True)
        for entry in list(source.iterdir()):
            if entry.name == ".failed_runs" or entry.name.casefold() in ignored_roots:
                continue
            destination = failed / entry.name
            if _lstat_if_present(destination) is not None:
                rmtree_writable(destination)
            shutil.move(str(entry), str(destination))
        for entry in list(snapshot.iterdir()):
            if (skip_legacy_marker and entry.name == _SNAPSHOT_VERSION_FILE) or entry.name.casefold() in ignored_roots:
                continue
            destination = source / entry.name
            # copy2 accepts a directory destination; that would silently restore
            # a file under the wrong name. Any remaining destination is a conflict.
            if destination.exists() or destination.is_symlink():
                return False
            if entry.is_dir():
                shutil.copytree(
                    entry,
                    destination,
                    ignore=_ignore(snapshot, pi_session=pi_session, ignore_names=effective_ignore),
                )
            else:
                shutil.copy2(entry, destination)
    except (OSError, shutil.Error, ValueError):
        return False
    return True
