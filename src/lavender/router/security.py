"""TASK-22 layered security: policy file, recoverable delete, versions, breaker.

This module is the *first* version of Lavender's security layer. It is a
policy/approval layer on top of the real boundary, which stays the Low-integrity
sandbox around ``run_command`` and the path confinement of the workspace tools.
The command heuristics here are deliberately conservative pattern matches, not a
security boundary: they exist to make the user confirm destructive-looking work,
never to stop a determined command.

Invariants:

* ``read`` is always allowed; ``write``/``overwrite``/``delete``/``execute`` are
  governed by ``<core>/security-policy.json`` (``auto``/``log``/``approve``/
  ``deny``), created with defaults on first use and never overwritten.
* ``ws_delete`` is the only delete path. It moves files into ``.trash`` and can
  be undone; ``run_command`` must not be used to delete.
* Overwrites keep the previous content under ``.versions/<rel>/<ts>`` (10 deep).
* A burst of delete+overwrite trips a breaker that routes later mutating work
  through an approval; one approval resets the window.
* Untrusted input fetched earlier in the same turn escalates later
  delete/execute/send/overwrite to an approval.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
import logging
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import stat
import subprocess
import time
import uuid

from lavender.constants import SNAPSHOT_META_KIND
from lavender.redaction import redact

log = logging.getLogger(__name__)

POLICY_NAME = "security-policy.json"
TRASH_NAME = ".trash"
MANIFEST_NAME = ".manifest"
VERSIONS_NAME = ".versions"
VERSION_KEEP = 10
SNAPSHOT_META_SUFFIX = ".snapshot-meta.json"

CATEGORIES = ("read", "write", "overwrite", "delete", "execute", "send", "spend", "outside")
DECISIONS = ("auto", "log", "approve", "deny")
DECISION_ORDER = {"auto": 0, "log": 1, "approve": 2, "deny": 3}

PATH_TOOLS = {"ws_write", "ws_edit", "ws_delete"}
MUTATION_CATEGORIES = {"write", "overwrite", "delete", "execute"}
TAINT_CATEGORIES = {"delete", "execute", "overwrite", "send"}

DEFAULT_ACTIONS = {
    "read": "auto",
    "write": "log",
    "overwrite": "log",
    "delete": "log",
    "execute": "log",
    "send": "approve",
    "spend": "approve",
    "outside": "deny",
}
DEFAULT_PROTECTED = [
    ".trash/**",
    ".versions/**",
    ".git/**",
    "*.db",
    "core.db",
    "memory/**",
    "SOUL.md*",
    "security-policy.json",
]
DEFAULT_POLICY = {
    "version": 1,
    "actions": dict(DEFAULT_ACTIONS),
    "protected_paths": list(DEFAULT_PROTECTED),
    "bulk_delete_threshold": 5,
    "bulk_delete_bytes": 50 * 1024 * 1024,
    "trash_retention_days": 7,
    "breaker": {"window_seconds": 60, "max_actions": 30},
    # Reserved for the AppContainer follow-up; only low_il is implemented.
    "execute_isolation": "low_il",
}

# Heuristic only. Each entry is (label, compiled pattern) applied to the joined
# argv (case-insensitive). Not a security boundary.
DANGEROUS_PATTERNS = [
    ("rm -rf", re.compile(r"\brm\b(?=[^\n]{0,120}\s-[a-z]*r)(?=[^\n]{0,120}\s-[a-z]*f)", re.I)),
    ("Remove-Item -Recurse", re.compile(r"\bremove-item\b(?=[^\n]{0,200}\s-rec(?:urse)?\b)", re.I)),
    ("del /s", re.compile(r"\bdel\s+/s\b", re.I)),
    ("rd /s", re.compile(r"\brd\s+/s\b", re.I)),
    ("rmdir /s", re.compile(r"\brmdir\s+/s\b", re.I)),
    ("git reset --hard", re.compile(r"\bgit\s+reset\s+--hard\b", re.I)),
    ("git clean", re.compile(r"\bgit\s+clean\b", re.I)),
    ("format", re.compile(r"(?<![\w.])format\b(?!\s*\()", re.I)),
    ("diskpart", re.compile(r"\bdiskpart\b", re.I)),
    ("reg add|delete", re.compile(r"\breg\s+(?:add|delete)\b", re.I)),
    ("schtasks", re.compile(r"\bschtasks\b", re.I)),
    ("Set-ExecutionPolicy", re.compile(r"\bset-executionpolicy\b", re.I)),
    ("shutil.rmtree", re.compile(r"\bshutil\s*\.\s*rmtree\b", re.I)),
    ("os.remove", re.compile(r"\bos\s*\.\s*remove\b", re.I)),
    ("os.unlink", re.compile(r"\bos\s*\.\s*unlink\b", re.I)),
    ("Path.unlink", re.compile(r"\.\s*unlink\s*\(", re.I)),
    ("Stop-Computer", re.compile(r"\bstop-computer\b", re.I)),
    ("Restart-Computer", re.compile(r"\brestart-computer\b", re.I)),
]


def _defaults() -> dict:
    return json.loads(json.dumps(DEFAULT_POLICY))


def policy_path(core_workspace: str | Path) -> Path:
    return Path(core_workspace) / POLICY_NAME


def _merge(data) -> dict:
    """Merge a parsed policy over the defaults; unknown values fail closed."""
    policy = _defaults()
    if not isinstance(data, dict):
        return policy
    actions = data.get("actions")
    if isinstance(actions, dict):
        for name, value in actions.items():
            if name not in CATEGORIES:
                continue
            policy["actions"][name] = value if value in DECISIONS else "approve"
    for key in ("bulk_delete_threshold", "bulk_delete_bytes", "trash_retention_days"):
        value = data.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            policy[key] = value
    protected = data.get("protected_paths")
    if (isinstance(protected, list) and protected
            and all(isinstance(item, str) and item for item in protected)):
        policy["protected_paths"] = list(protected)
    breaker = data.get("breaker")
    if isinstance(breaker, dict):
        for key in ("window_seconds", "max_actions"):
            value = breaker.get(key)
            if (isinstance(value, (int, float)) and not isinstance(value, bool)
                    and value > 0):
                policy["breaker"][key] = value
    if data.get("execute_isolation") in {"low_il", "appcontainer"}:
        policy["execute_isolation"] = data["execute_isolation"]
    return policy


def load_policy(core_workspace: str | Path, *, create: bool = True) -> dict:
    """Load ``<core>/security-policy.json``, writing the defaults only when absent.

    ``create=False`` never touches the filesystem: that is what a Router does,
    so constructing one in a test or library never drops a file into the
    workspace. The core server calls it with the default and owns creating the
    file on first start.
    """
    path = policy_path(core_workspace)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        policy = _defaults()
        if create:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(policy, indent=2, ensure_ascii=False) + "\n",
                                encoding="utf-8")
            except OSError as exc:
                log.warning("could not write the default security policy to %s: %s", path, exc)
        return policy
    except OSError as exc:
        log.warning("could not read %s; using the default security policy: %s", path, exc)
        return _defaults()
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        log.warning("invalid JSON in %s; using the default security policy (fail closed)", path)
        return _defaults()
    return _merge(data)


# --------------------------------------------------------------------------- #
# path helpers

def _norm(value: str) -> str:
    text = os.path.normpath(os.path.abspath(value))
    return text.casefold() if os.name == "nt" else text


def _within(path: str, root: str) -> bool:
    path, root = _norm(path), _norm(root)
    return path == root or path.startswith(root + os.sep)


def safe_rel(value) -> str:
    """Validate a workspace-relative path and return it as a POSIX string."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("path must be a non-empty string")
    if "\x00" in value:
        raise ValueError("path must not contain a null byte")
    pure = PurePosixPath(value.replace("\\", "/"))
    if pure.is_absolute() or any(part == ".." for part in pure.parts):
        raise ValueError("path must stay inside the router workspace")
    parts = [part for part in pure.parts if part not in ("", ".")]
    if not parts:
        raise ValueError("path must name a file")
    return "/".join(parts)


def _join(workspace: Path, rel: str) -> Path:
    return Path(workspace).joinpath(*rel.split("/"))


def _glob_to_re(pattern: str) -> re.Pattern:
    out: list[str] = []
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if pattern.startswith("**", index):
            out.append(".*")
            index += 2
            continue
        if char == "*":
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(char))
        index += 1
    return re.compile("^" + "".join(out) + "$", re.IGNORECASE if os.name == "nt" else 0)


def find_protected(policy: dict, rel: str, absolute: str | None = None) -> str | None:
    """Return the first protected pattern a workspace path matches, if any."""
    rel = rel.replace("\\", "/").lstrip("/")
    name = rel.rsplit("/", 1)[-1]
    absolute = (absolute or "").replace("\\", "/")
    for raw in policy.get("protected_paths") or DEFAULT_PROTECTED:
        pattern = str(raw).replace("\\", "/")
        if os.path.isabs(raw) or re.match(r"^[A-Za-z]:", pattern):
            if absolute and _glob_to_re(pattern).match(absolute):
                return pattern
            continue
        if _glob_to_re(pattern).match(rel) or _glob_to_re(pattern).match(name):
            return pattern
        if pattern.endswith("/**") and _glob_to_re(pattern[:-3]).match(rel):
            return pattern
    return None


def dangerous_matches(text: str) -> list[str]:
    """Labels of every destructive-command heuristic ``text`` matches."""
    return [label for label, pattern in DANGEROUS_PATTERNS if pattern.search(text)]


def measure(path: Path) -> tuple[int, int]:
    """``(file count, total bytes)`` for a file or a directory tree."""
    try:
        if path.is_file():
            return 1, path.stat().st_size
    except OSError:
        return 0, 0
    count, total = 0, 0
    if path.is_dir():
        for child in path.rglob("*"):
            try:
                if child.is_file():
                    count += 1
                    total += child.stat().st_size
            except OSError:
                continue
    return count, total


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")


def _is_readonly_failure(tinfo: os.stat_result, exc: BaseException) -> bool:
    """Return True only when deletion failed due to a read-only attribute/permission."""
    if not isinstance(exc, PermissionError):
        return False
    if os.name == "nt":
        winerror = getattr(exc, "winerror", None)
        if winerror is not None and winerror != 5:  # ERROR_ACCESS_DENIED
            return False
        readonly_flag = getattr(stat, "FILE_ATTRIBUTE_READONLY", 0x1)
        return bool(getattr(tinfo, "st_file_attributes", 0) & readonly_flag) or not bool(
            tinfo.st_mode & stat.S_IWRITE
        )
    return not bool(tinfo.st_mode & stat.S_IWUSR)


def _safe_rmtree(path: Path, root: Path) -> None:
    path, root = Path(path), Path(root)
    resolved, root_resolved = path.resolve(), root.resolve()
    if resolved == root_resolved or not _within(str(resolved), str(root_resolved)):
        raise ValueError("refusing to remove a path outside the trash root")
    if path.is_symlink():
        raise ValueError("refusing to remove a symlink")
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)

    def _onexc(func, target, exc):
        tpath = Path(target)
        try:
            tinfo = tpath.lstat()
        except OSError:
            raise exc
        if stat.S_ISLNK(tinfo.st_mode) or (getattr(tinfo, "st_file_attributes", 0) & reparse_flag):
            raise exc
        if not _is_readonly_failure(tinfo, exc):
            raise exc
        if stat.S_ISDIR(tinfo.st_mode):
            os.chmod(tpath, stat.S_IRWXU)
            func(target)
            return
        if stat.S_ISREG(tinfo.st_mode):
            if tinfo.st_nlink > 1:
                raise exc
            os.chmod(tpath, stat.S_IWRITE | stat.S_IREAD)
            func(target)
            return
        raise exc

    shutil.rmtree(path, onexc=_onexc)


# --------------------------------------------------------------------------- #
# trash

def _trash_root(workspace: Path) -> Path:
    return Path(workspace) / TRASH_NAME


def _manifest_path(workspace: Path, entry_id: str) -> Path:
    return _trash_root(workspace) / MANIFEST_NAME / f"{entry_id}.json"


def _write_manifest(workspace: Path, manifest: dict) -> None:
    path = _manifest_path(workspace, manifest["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def _read_manifest(workspace: Path, entry_id: str) -> dict | None:
    try:
        return json.loads(_manifest_path(workspace, entry_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _valid_entry_id(entry_id) -> str:
    if not isinstance(entry_id, str) or not entry_id or len(entry_id) > 200:
        raise ValueError("invalid trash id")
    if any(char in entry_id for char in "/\\") or entry_id in {".", ".."}:
        raise ValueError("invalid trash id")
    return entry_id


def trash_delete(workspace: str | Path, rels: list[str], *, reason: str,
                 conversation_id: str = "") -> dict:
    """Move workspace paths into a new ``.trash/<ts>-<id>/`` entry (recoverable)."""
    workspace = Path(workspace)
    root = _trash_root(workspace)
    entry_id = f"{_stamp()}-{uuid.uuid4().hex[:8]}"
    entry = root / entry_id
    files: list[dict] = []
    total_bytes = 0
    seen: set[str] = set()
    entry.mkdir(parents=True, exist_ok=True)
    try:
        for value in rels:
            rel = safe_rel(value)
            if rel in seen:
                continue
            seen.add(rel)
            source = _join(workspace, rel)
            if not source.exists() and not source.is_symlink():
                raise ValueError(f"path does not exist: {rel}")
            count, size = measure(source)
            child_count = 0
            if source.is_dir():
                child_count = len([item for item in source.rglob("*") if item.is_file()])
            destination = entry.joinpath(*rel.split("/"))
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(source), str(destination))
            total_bytes += size
            files.append({"path": rel, "type": "dir" if destination.is_dir() else "file",
                          "size": size, "files": count if destination.is_dir() else 1})
    except Exception:
        # Best effort: put anything already moved back before failing this call.
        for item in files:
            source = entry.joinpath(*item["path"].split("/"))
            destination = _join(workspace, item["path"])
            try:
                if source.exists() and not destination.exists():
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(source), str(destination))
            except OSError:
                log.warning("could not roll back trash move of %s", item["path"])
        with _suppress_oserror():
            shutil.rmtree(entry)
        raise
    manifest = {
        "id": entry_id,
        "created_at": datetime.now(UTC).isoformat(),
        "conversation_id": conversation_id,
        "reason": redact(reason) if isinstance(reason, str) else "",
        "total_bytes": total_bytes,
        "files": files,
    }
    _write_manifest(workspace, manifest)
    return manifest


def list_trash(workspace: str | Path) -> list[dict]:
    root = _trash_root(workspace)
    if not root.is_dir():
        return []
    entries = []
    for child in sorted(root.iterdir(), key=lambda item: item.name):
        if child.name == MANIFEST_NAME or not child.is_dir() or child.is_symlink():
            continue
        manifest = _read_manifest(workspace, child.name)
        if manifest is None:
            manifest = {"id": child.name, "created_at": None, "conversation_id": "",
                        "reason": "", "total_bytes": 0, "files": []}
        entries.append(manifest)
    return entries


_GIT_ENV_STRIP_TRASH = frozenset({
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
})


def _restore_worktree_via_git(source: Path, destination: Path, wt_meta: dict) -> bool:
    raw_repo = wt_meta.get("repo_path")
    if not isinstance(raw_repo, str) or not raw_repo.strip():
        return False
    repo_root = Path(raw_repo)
    if not repo_root.is_dir() or repo_root.is_symlink() or not (source / ".git").exists():
        return False
    env = {k: v for k, v in os.environ.items() if k.upper() not in _GIT_ENV_STRIP_TRASH}
    kwargs: dict = {
        "cwd": str(repo_root),
        "env": env,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 30,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "worktree", "move", str(source), str(destination)],
            **kwargs,
        )
        return proc.returncode == 0
    except OSError:
        return False


def _repair_worktree_via_git(destination: Path, wt_meta: dict) -> None:
    raw_repo = wt_meta.get("repo_path")
    if not isinstance(raw_repo, str) or not raw_repo.strip():
        return
    repo_root = Path(raw_repo)
    if not repo_root.is_dir() or repo_root.is_symlink() or not (destination / ".git").exists():
        return
    env = {k: v for k, v in os.environ.items() if k.upper() not in _GIT_ENV_STRIP_TRASH}
    kwargs: dict = {
        "cwd": str(repo_root),
        "env": env,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 30,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with _suppress_oserror():
        subprocess.run(
            ["git", "-C", str(repo_root), "worktree", "repair", str(destination)],
            **kwargs,
        )


def _path_occupied(path: Path) -> bool:
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def _pick_restore_destination(base: Path, stamp: str) -> Path:
    if not _path_occupied(base):
        return base
    candidate = base.with_name(f"{base.name}.restored-{stamp}")
    if not _path_occupied(candidate):
        return candidate
    index = 1
    while True:
        candidate = base.with_name(f"{base.name}.restored-{stamp}-{index}")
        if not _path_occupied(candidate):
            return candidate
        index += 1


def _pick_paired_restore_destinations(snap_base: Path, stamp: str) -> tuple[Path, Path]:
    def _pair(snap_dest: Path) -> tuple[Path, Path]:
        return snap_dest, snap_dest.with_name(f"{snap_dest.name}{SNAPSHOT_META_SUFFIX}")

    snap_dest, meta_dest = _pair(snap_base)
    if not _path_occupied(snap_dest) and not _path_occupied(meta_dest):
        return snap_dest, meta_dest
    snap_dest, meta_dest = _pair(snap_base.with_name(f"{snap_base.name}.restored-{stamp}"))
    if not _path_occupied(snap_dest) and not _path_occupied(meta_dest):
        return snap_dest, meta_dest
    index = 1
    while True:
        snap_dest, meta_dest = _pair(snap_base.with_name(f"{snap_base.name}.restored-{stamp}-{index}"))
        if not _path_occupied(snap_dest) and not _path_occupied(meta_dest):
            return snap_dest, meta_dest
        index += 1


def _snapshot_meta_target_rel(item: dict, rel: str) -> str | None:
    """Return the paired snapshot rel ONLY for entries explicitly marked as snapshot metadata."""
    if item.get("kind") != SNAPSHOT_META_KIND:
        return None
    raw_snap = item.get("snapshot_path")
    if isinstance(raw_snap, str) and raw_snap.strip():
        try:
            snap_rel = safe_rel(raw_snap)
        except ValueError:
            return None
        return snap_rel if rel == f"{snap_rel}{SNAPSHOT_META_SUFFIX}" else None
    if rel.endswith(SNAPSHOT_META_SUFFIX):
        try:
            return safe_rel(rel[:-len(SNAPSHOT_META_SUFFIX)])
        except ValueError:
            return None
    return None


def _move_restored_entry(
    source: Path,
    destination: Path,
    rel: str,
    wt_meta: dict | None,
    wt_trash_rel: str | None,
) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if wt_meta is not None and wt_trash_rel == rel:
        if not _restore_worktree_via_git(source, destination, wt_meta):
            shutil.move(str(source), str(destination))
            _repair_worktree_via_git(destination, wt_meta)
    else:
        shutil.move(str(source), str(destination))


def restore_trash(workspace: str | Path, entry_id: str) -> dict:
    """Restore one trash entry; a colliding target becomes ``name.restored-<ts>``."""
    workspace = Path(workspace)
    entry_id = _valid_entry_id(entry_id)
    root = _trash_root(workspace)
    entry = root / entry_id
    if not entry.is_dir() or entry.is_symlink():
        raise ValueError(f"no such trash entry: {entry_id}")
    if not _within(str(entry.resolve()), str(root.resolve())):
        raise ValueError("trash entry escapes the trash root")
    manifest = _read_manifest(workspace, entry_id) or {"id": entry_id, "files": []}
    wt_meta = manifest.get("worktree") if isinstance(manifest.get("worktree"), dict) else None
    wt_trash_rel: str | None = None
    if wt_meta and isinstance(wt_meta.get("trash_rel"), str) and wt_meta["trash_rel"].strip():
        try:
            wt_trash_rel = safe_rel(wt_meta["trash_rel"])
        except ValueError:
            wt_trash_rel = None
    stamp = _stamp()
    restored: list[str] = []

    present: list[tuple[dict, str, Path]] = []
    for item in manifest.get("files") or []:
        if not isinstance(item, dict):
            continue
        rel = safe_rel(item.get("path"))
        source = entry.joinpath(*rel.split("/"))
        if not _path_occupied(source):
            continue
        present.append((item, rel, source))

    # Build snapshot <-> metadata pairings strictly from entries explicitly marked as snapshot_meta.
    non_meta_rels = {
        rel for item, rel, _ in present
        if item.get("kind") != SNAPSHOT_META_KIND
    }
    paired_meta_by_snap: dict[str, int] = {}
    consumed_meta_indices: set[int] = set()
    for idx, (item, rel, _) in enumerate(present):
        snap_rel = _snapshot_meta_target_rel(item, rel)
        if snap_rel is not None and snap_rel in non_meta_rels and snap_rel not in paired_meta_by_snap:
            paired_meta_by_snap[snap_rel] = idx
            consumed_meta_indices.add(idx)

    for idx, (item, rel, source) in enumerate(present):
        if idx in consumed_meta_indices:
            continue
        meta_idx = paired_meta_by_snap.get(rel)
        if meta_idx is not None:
            _, meta_rel, meta_source = present[meta_idx]
            snap_dest, meta_dest = _pick_paired_restore_destinations(_join(workspace, rel), stamp)
            _move_restored_entry(source, snap_dest, rel, wt_meta, wt_trash_rel)
            _move_restored_entry(meta_source, meta_dest, meta_rel, wt_meta, wt_trash_rel)
            restored.append(snap_dest.relative_to(workspace).as_posix())
            restored.append(meta_dest.relative_to(workspace).as_posix())
            continue
        destination = _pick_restore_destination(_join(workspace, rel), stamp)
        _move_restored_entry(source, destination, rel, wt_meta, wt_trash_rel)
        restored.append(destination.relative_to(workspace).as_posix())

    _safe_rmtree(entry, root)
    with _suppress_oserror():
        _manifest_path(workspace, entry_id).unlink()
    return {"id": entry_id, "restored": restored}


def purge_trash(workspace: str | Path, retention_days: int, *, now: float | None = None) -> list[str]:
    """Remove trash entries older than ``retention_days`` (0 or less keeps all)."""
    if not isinstance(retention_days, int) or retention_days <= 0:
        return []
    root = _trash_root(workspace)
    if not root.is_dir():
        return []
    cutoff = (time.time() if now is None else now) - retention_days * 86400
    removed = []
    for child in sorted(root.iterdir(), key=lambda item: item.name):
        if child.name == MANIFEST_NAME or not child.is_dir() or child.is_symlink():
            continue
        manifest = _read_manifest(workspace, child.name) or {}
        created = manifest.get("created_at")
        timestamp = None
        if isinstance(created, str):
            try:
                timestamp = datetime.fromisoformat(created).timestamp()
            except ValueError:
                timestamp = None
        if timestamp is None:
            try:
                timestamp = child.stat().st_mtime
            except OSError:
                continue
        if timestamp >= cutoff:
            continue
        try:
            _safe_rmtree(child, root)
        except OSError as exc:
            log.warning("could not purge trash entry %s: %s", child.name, exc)
            continue
        with _suppress_oserror():
            _manifest_path(workspace, child.name).unlink()
        removed.append(child.name)
    return removed


class _suppress_oserror:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return exc_type is not None and issubclass(exc_type, OSError)


# --------------------------------------------------------------------------- #
# versions

def _version_folder(workspace: Path, rel: str) -> Path:
    return Path(workspace) / VERSIONS_NAME / Path(*rel.split("/"))


def snapshot_version(workspace: str | Path, rel: str, source: str | Path) -> str:
    """Copy an existing file's current content into ``.versions/<rel>/<ts>``."""
    rel = safe_rel(rel)
    folder = _version_folder(Path(workspace), rel)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = _stamp()
    shutil.copy2(str(source), str(folder / stamp))
    entries = sorted(item for item in folder.iterdir() if item.is_file())
    for stale in entries[:-VERSION_KEEP]:
        with _suppress_oserror():
            stale.unlink()
    return stamp


def list_versions(workspace: str | Path, rel: str) -> list[dict]:
    rel = safe_rel(rel)
    folder = _version_folder(Path(workspace), rel)
    if not folder.is_dir():
        return []
    versions = []
    for item in sorted(folder.iterdir(), key=lambda entry: entry.name):
        if not item.is_file():
            continue
        try:
            info = item.stat()
        except OSError:
            continue
        versions.append({"version": item.name, "size": info.st_size, "mtime": int(info.st_mtime)})
    return versions


def latest_version(workspace: str | Path, rel: str) -> str | None:
    versions = list_versions(workspace, rel)
    return versions[-1]["version"] if versions else None


def read_version(workspace: str | Path, rel: str, version: str) -> bytes:
    rel = safe_rel(rel)
    if not isinstance(version, str) or not version or any(ch in version for ch in "/\\"):
        raise ValueError("invalid version")
    folder = _version_folder(Path(workspace), rel)
    path = folder / version
    if not path.is_file():
        raise ValueError(f"no such version: {version}")
    if not _within(str(path.resolve()), str(folder.resolve())):
        raise ValueError("version escapes the versions root")
    return path.read_bytes()


def restore_version(workspace: str | Path, rel: str, version: str | None = None) -> dict:
    """Write a saved version back, snapshotting the current content first."""
    workspace = Path(workspace)
    rel = safe_rel(rel)
    versions = list_versions(workspace, rel)
    if not versions:
        raise ValueError(f"no versions for {rel}")
    chosen = version or versions[-1]["version"]
    data = read_version(workspace, rel, chosen)
    target = _join(workspace, rel)
    if target.is_file():
        snapshot_version(workspace, rel, target)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return {"path": rel, "version": chosen, "bytes": len(data)}


# --------------------------------------------------------------------------- #
# gate result and guard

@dataclass
class GateResult:
    categories: tuple[str, ...] = ()
    decision: str = "auto"
    reason: str | None = None
    tiers: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()
    matches: tuple[str, ...] = ()
    details: dict = field(default_factory=dict)


def _max_decision(current: str, candidate: str) -> str:
    return candidate if DECISION_ORDER[candidate] > DECISION_ORDER[current] else current


class SecurityGuard:
    """Per-Router policy state: breaker window, taint-aware gate and audit ids."""

    def __init__(self, core_workspace: str | Path, router_workspace: str | Path) -> None:
        self.core_workspace = Path(core_workspace).resolve()
        self.workspace = Path(router_workspace).resolve()
        # Never create the file here; the core server's startup is the writer.
        self.policy = load_policy(self.core_workspace, create=False)
        self._mutations: deque[float] = deque()
        self._breaker = False
        self._clock = time.monotonic
        try:
            self.purge()
        except OSError as exc:
            log.warning("could not purge the trash at startup: %s", exc)

    # -- policy ------------------------------------------------------------ #

    @property
    def actions(self) -> dict:
        return self.policy.get("actions") or dict(DEFAULT_ACTIONS)

    def decision(self, category: str) -> str:
        """Policy decision for one category; unknown categories/values fail closed."""
        value = self.actions.get(category, "approve")
        return value if value in DECISIONS else "approve"

    @property
    def bulk_threshold(self) -> int:
        value = self.policy.get("bulk_delete_threshold", 5)
        return value if isinstance(value, int) and not isinstance(value, bool) else 5

    @property
    def bulk_bytes(self) -> int:
        value = self.policy.get("bulk_delete_bytes", 50 * 1024 * 1024)
        return value if isinstance(value, int) and not isinstance(value, bool) else 50 * 1024 * 1024

    def retention_days(self) -> int:
        value = self.policy.get("trash_retention_days", 7)
        return value if isinstance(value, int) and not isinstance(value, bool) else 7

    def purge(self) -> list[str]:
        return purge_trash(self.workspace, self.retention_days())

    # -- breaker ----------------------------------------------------------- #

    def record_mutation(self) -> None:
        """Count one delete/overwrite in the rolling breaker window."""
        self._mutations.append(self._clock())
        self._prune_mutations()
        if len(self._mutations) > self._breaker_max():
            self._breaker = True

    def breaker_open(self) -> bool:
        self._prune_mutations()
        if len(self._mutations) > self._breaker_max():
            self._breaker = True
        return self._breaker

    def reset_breaker(self) -> None:
        self._mutations.clear()
        self._breaker = False

    def _breaker_max(self) -> int:
        value = (self.policy.get("breaker") or {}).get("max_actions", 30)
        return value if isinstance(value, (int, float)) and value > 0 else 30

    def _breaker_window(self) -> float:
        value = (self.policy.get("breaker") or {}).get("window_seconds", 60)
        return float(value) if isinstance(value, (int, float)) and value > 0 else 60.0

    def _prune_mutations(self) -> None:
        cutoff = self._clock() - self._breaker_window()
        while self._mutations and self._mutations[0] < cutoff:
            self._mutations.popleft()

    # -- inspection -------------------------------------------------------- #

    def inspect(self, context) -> GateResult:
        """Classify one tool call and decide what the gate should do."""
        tool_name = context.tool.name
        state: dict = {"tool": tool_name, "categories": (), "decision": "auto",
                       "reason": None, "paths": (), "matches": (), "batch": None}
        context.security = state
        result = GateResult()
        categories: list[str] = []
        paths: list[str] = []
        rels: list[str] = []

        if tool_name in PATH_TOOLS:
            if tool_name == "ws_delete":
                categories = ["delete"]
            elif tool_name == "ws_edit":
                categories = ["overwrite"]
            else:
                target = self._resolve(context.arguments.get("path"))
                categories = ["overwrite" if target is not None and target[0].is_file() else "write"]
            rels = self._collect_rels(context, tool_name)
            paths = list(rels)
        elif context.tool.approval_preview is not None and tool_name == "browser":
            action = context.arguments.get("action")
            if action in ("click", "submit", "type"):
                categories = ["send"]
            elif action == "logout":
                categories = ["delete"]
        elif tool_name == "run_command":
            categories = ["execute"]
        elif context.tool.network:
            # Base policy does not gate web tools; taint escalation below does.
            categories = []

        decision = "auto"
        for category in categories:
            decision = _max_decision(decision, self.decision(category))
        reason = None
        if (context.tool.approval_preview is not None and tool_name == "browser"
                and context.arguments.get("action") in ("click", "submit") and decision != "deny"):
            decision = _max_decision(decision, "approve")
            reason = "browser_action"
        matches: list[str] = []

        protected = None
        for rel in rels:
            protected = find_protected(self.policy, rel, str(_join(self.workspace, rel)))
            if protected:
                break
        if protected:
            decision = "deny"
            reason = "protected"
            matches = [protected]

        dangerous: list[str] = []
        if tool_name == "run_command":
            text = _command_text(context.arguments)
            dangerous = dangerous_matches(text)
            if dangerous:
                decision = _max_decision(decision, "approve")
                reason = "dangerous"

        batch = None
        if tool_name == "ws_delete" and rels:
            file_count = 0
            total_bytes = 0
            has_dir = False
            for rel in rels:
                target = _join(self.workspace, rel)
                count, size = measure(target)
                file_count += count
                total_bytes += size
                if target.is_dir():
                    has_dir = True
            batch = {"paths": list(rels), "file_count": file_count,
                     "total_bytes": total_bytes, "has_dir": has_dir,
                     "threshold": self.bulk_threshold, "bytes_limit": self.bulk_bytes}
            if (has_dir or file_count > self.bulk_threshold
                    or total_bytes > self.bulk_bytes):
                decision = _max_decision(decision, "approve")
                reason = reason or "bulk"

        if (context.turn is not None and context.turn.tainted
                and (set(categories) & TAINT_CATEGORIES or context.network)):
            if decision != "deny":
                decision = _max_decision(decision, "approve")
                reason = reason or "taint"
            if context.network:
                categories = list(dict.fromkeys([*categories, "send"]))

        if self.breaker_open() and (set(categories) & MUTATION_CATEGORIES):
            if decision != "deny":
                decision = _max_decision(decision, "approve")
                reason = "breaker"

        declared = operation_tiers(tool_name, context.arguments)
        if tool_name in {"ws_write", "ws_edit"} and (target := self._resolve(context.arguments.get("path"))):
            if _running_binary_candidate(target[0]):
                declared.add("replace_running_binary")
        if decision != "deny" and (declared or context.tool.opaque_execution):
            decision = _max_decision(decision, "approve")
            reason = reason or "user_only"

        if dangerous and not matches:
            matches = list(dangerous)

        state.update({"categories": tuple(categories), "decision": decision,
                      "reason": reason, "paths": tuple(paths),
                      "matches": tuple(item for item in (matches or dangerous) if item),
                      "batch": batch})
        result.categories = tuple(categories)
        result.decision = decision
        result.reason = reason
        if decision == "approve":
            # Retain the historical destructive/taint label for generic policy checks.
            result.tiers = tuple(sorted(declared)) or (("send",) if "send" in categories else
                            () if reason == "user_only" and context.tool.opaque_execution else ("delete",))
        result.paths = tuple(paths)
        result.matches = tuple(state["matches"])
        result.details = {"batch": batch}
        return result

    def _resolve(self, value):
        if not isinstance(value, str):
            return None
        from .workspace import relative_path, safe_workspace_path
        try:
            target = safe_workspace_path(self.workspace, value)
        except ValueError:
            return None
        return target, relative_path(self.workspace, target)

    def _collect_rels(self, context, tool_name: str) -> list[str]:
        rels: list[str] = []
        if tool_name == "ws_delete":
            raw = context.arguments.get("paths")
            if isinstance(raw, list):
                for value in raw:
                    found = self._resolve(value)
                    if found is not None:
                        rels.append(found[1])
        else:
            found = self._resolve(context.arguments.get("path"))
            if found is not None:
                rels.append(found[1])
        return rels

    def approval_arguments(self, context, result: GateResult) -> dict:
        """Original arguments plus a serializable explanation of the decision."""
        arguments = dict(context.arguments)
        text = _command_text(context.arguments) if context.tool.name == "run_command" else ""
        security = {
            "categories": list(result.categories),
            "reason": result.reason,
            "paths": list(result.paths),
            "matches": list(result.matches),
        }
        if text:
            security["command"] = redact(text)
        if result.details.get("batch"):
            security["batch"] = result.details["batch"]
        if "browser" in result.details:
            security["browser"] = result.details["browser"]
        arguments["security"] = security
        return arguments

    # -- audit ------------------------------------------------------------- #

    def after(self, context, result) -> dict | None:
        """Update taint/breaker state and append one ``security.action`` event."""
        if context.tool.network or _has_untrusted(result):
            if context.turn is not None:
                context.turn.tainted = True
        state = context.security or {}
        categories = tuple(state.get("categories") or ())
        if categories:
            if "delete" in categories or "overwrite" in categories:
                self.record_mutation()
        ledger_categories = [item for item in categories if item in MUTATION_CATEGORIES]
        if not ledger_categories:
            return None
        undo = undo_payload(categories, result)
        if undo and undo.get("kind") == "version":
            undo["version"] = latest_version(self.workspace, undo["path"])
        payload = self._payload(context, state, decision=state.get("decision", "auto"), undo=undo)
        context.router.repo.append_event(context.conversation_id, "security.action",
                                         payload, "untrusted")
        return payload

    def record_denied(self, context, result: GateResult) -> dict:
        state = context.security or {}
        payload = self._payload(context, state, decision="deny", result=result)
        context.router.repo.append_event(context.conversation_id, "security.action",
                                         payload, "untrusted")
        return payload

    def _payload(self, context, state: dict, *, decision: str, result: GateResult | None = None,
                 undo: dict | None = None) -> dict:
        categories = list(result.categories) if result is not None else list(state.get("categories") or ())
        paths = list(result.paths) if result is not None else list(state.get("paths") or ())
        matches = list(result.matches) if result is not None else list(state.get("matches") or ())
        reason = result.reason if result is not None else state.get("reason")
        payload = {
            "tool": context.tool.name,
            "category": categories[0] if len(categories) == 1 else categories,
            "categories": categories,
            "decision": decision,
            "reason": reason,
            "paths": paths,
            "matches": matches,
            "summary": _summary(context.tool.name, context.arguments, paths),
            "undo": undo,
        }
        if state.get("batch"):
            payload["batch"] = state["batch"]
        return payload


# v5 §4: operations only the user may decide, not a permission grant.
USER_ONLY_TIERS = frozenset({"spend", "delete", "send", "outbound", "write_outside_workspace",
                             "push", "replace_running_binary"})
USER_ONLY_OPERATIONS = USER_ONLY_TIERS | {"git_push", "replace_running_program", "replace_running_executable"}
# Tool names that send something out on the user's behalf, whatever their tier.
OUTBOUND_TOOL_RE = re.compile(r"^(send|post|publish|reply|email|message|notify)(_|$)", re.I)
# Registered-thread proxy eligibility is narrower than the legacy Router path.
THREAD_PROXY_READ_TOOLS = frozenset({"read_file", "list_dir"})
ROUTER_APPROVABLE_TOOLS = frozenset({"ws_write", "ws_edit", "run_command"})
_EXECUTABLE_SUFFIXES = frozenset({
    ".app", ".bat", ".bin", ".cmd", ".com", ".dll", ".dylib", ".exe", ".jar", ".lnk",
    ".msi", ".ps1", ".psm1", ".scr", ".sh", ".so", ".sys", ".vbs", ".wsf",
})


_OPERATION_TIERS = {**{tier: tier for tier in USER_ONLY_TIERS},
                    "ws_delete": "delete", "git_push": "push",
                    "replace_running_program": "replace_running_binary",
                    "replace_running_executable": "replace_running_binary"}


def operation_tiers(name: str, arguments: dict) -> set[str]:
    """Recognize structured operation labels, not executable command text."""
    tiers = set()
    for value in (name, arguments.get("action"), arguments.get("operation")):
        if not isinstance(value, str):
            continue
        operation = re.sub(r"[ .:/-]+", "_", value.strip().casefold())
        if operation in _OPERATION_TIERS:
            tiers.add(_OPERATION_TIERS[operation])
        elif OUTBOUND_TOOL_RE.match(operation):
            tiers.add("send")
    return tiers


def _running_binary_candidate(target: Path) -> bool:
    try:
        info = target.stat()
        if not stat.S_ISREG(info.st_mode):
            return False
        if target.suffix.casefold() in _EXECUTABLE_SUFFIXES or (os.name != "nt" and info.st_mode & 0o111):
            return True
        with target.open("rb") as stream:
            return stream.read(4).startswith((b"MZ", b"\x7fELF", b"#!"))
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _user_only_write(args: dict, workspace: Path | None, policy: dict | None) -> bool:
    value = args.get("path")
    try:
        rel = safe_rel(value)
        parts = rel.split("/")
        if (re.search(r'[\x00-\x1f:<>"|?*]', value)
                or any(part.rstrip(" .") != part or PureWindowsPath(part).is_reserved() for part in parts)
                or any(part.casefold() in {".git", ".versions", ".trash", "memory"} for part in parts)
                or parts[-1].casefold().startswith("soul.md")
                or find_protected(DEFAULT_POLICY, rel.casefold()) is not None
                or Path(rel).suffix.casefold() in _EXECUTABLE_SUFFIXES):
            return True
        if workspace is None:
            return True  # No trusted root against which to verify the destination.
        from .workspace import safe_workspace_path

        target = safe_workspace_path(workspace, value)
        if target == workspace or find_protected(policy or DEFAULT_POLICY, rel, str(target)):
            return True
        try:
            info = target.stat()
        except FileNotFoundError:
            return False  # New file, at a verified in-workspace path.
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1 or (os.name != "nt" and info.st_mode & 0o111):
            return True
        with target.open("rb") as stream:
            return stream.read(4).startswith((b"MZ", b"\x7fELF", b"#!"))
    except (OSError, RuntimeError, ValueError):
        return True


def user_only(approval, *, workspace: Path | None = None, policy: dict | None = None) -> bool:
    """Classify operation names, tiers and actual parameters, never caller-supplied flags."""
    tiers = {str(tier).casefold() for tier in (getattr(approval, "action_tiers", None) or ())}
    name = str(getattr(approval, "tool_name", "") or "").casefold()
    args = getattr(approval, "arguments", None)
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return True
    if tiers & USER_ONLY_TIERS or operation_tiers(name, args):
        return True
    # Historical empty-argument stubs cannot execute an operation. Keep their
    # legacy classification; forwarded thread requests always have Core args.
    if not args and not tiers and name in ROUTER_APPROVABLE_TOOLS:
        return False
    if name == "run_command":
        # argv/command are not proof of confinement: executables, Git helpers
        # and shell indirection can hide writes, deletion or outbound effects.
        return True
    if name in {"ws_write", "ws_edit"}:
        return _user_only_write(args, workspace, policy)
    if name in THREAD_PROXY_READ_TOOLS:
        return bool(tiers)
    return not tiers  # Preserve the legacy classification for other explicitly tiered tools.


def _command_text(arguments: dict) -> str:
    raw = arguments.get("argv")
    if not isinstance(raw, list):
        return ""
    return " ".join(part for part in raw if isinstance(part, str))


def _has_untrusted(result) -> bool:
    try:
        return "[untrusted]" in json.dumps(result, ensure_ascii=False)
    except (TypeError, ValueError):
        return False


def _summary(tool_name: str, arguments: dict, paths: list[str]) -> str:
    if tool_name == "run_command":
        return redact(_command_text(arguments))[:300]
    if paths:
        return ", ".join(paths)[:300]
    value = arguments.get("path")
    return redact(value)[:300] if isinstance(value, str) else ""


def undo_payload(categories, result) -> dict | None:
    """Undo descriptor for a completed action, used by ``POST /security/undo``."""
    categories = list(categories or ())
    if "delete" in categories and isinstance(result, dict) and result.get("id"):
        return {"kind": "trash", "id": result["id"]}
    if "overwrite" in categories and isinstance(result, dict) and result.get("path"):
        return {"kind": "version", "path": result["path"]}
    return None


__all__ = [
    "CATEGORIES", "DECISIONS", "DANGEROUS_PATTERNS", "DEFAULT_ACTIONS",
    "DEFAULT_POLICY", "DEFAULT_PROTECTED", "GateResult", "MANIFEST_NAME",
    "OUTBOUND_TOOL_RE", "POLICY_NAME", "ROUTER_APPROVABLE_TOOLS",
    "SNAPSHOT_META_KIND", "SNAPSHOT_META_SUFFIX", "SecurityGuard",
    "TRASH_NAME", "USER_ONLY_TIERS", "VERSIONS_NAME", "VERSION_KEEP",
    "dangerous_matches", "find_protected", "latest_version", "list_trash",
    "list_versions", "load_policy", "measure", "policy_path", "purge_trash",
    "read_version", "restore_trash", "restore_version", "safe_rel",
    "snapshot_version", "trash_delete", "user_only",
]
