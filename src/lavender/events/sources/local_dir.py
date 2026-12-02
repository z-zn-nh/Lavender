"""Opt-in local directory metadata snapshots, published through the external event pipeline."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta
import errno
from fnmatch import fnmatchcase
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import stat
from typing import TYPE_CHECKING

from lavender.model.budget import BudgetBlocked
from lavender.model.rate_limit import ProviderWaitCancelled, TaskUsagePaused
from lavender.models.common import utcnow

from ..judge import Judge
from ..models import LocalDirPollState, SourceEvent, SourceEventRecord
from ..pipeline import ingest

if TYPE_CHECKING:
    from lavender.db import Repository

LOG = logging.getLogger(__name__)
WATCH_ENV = "LAVENDER_LOCAL_DIR_WATCH"
INTERVAL_ENV = "LAVENDER_LOCAL_DIR_INTERVAL_S"
IGNORE_ENV = "LAVENDER_LOCAL_DIR_IGNORE"
MIN_INTERVAL = 10
MAX_WATCHES = 32
MAX_ENTRIES_PER_DIR = 2_000
MAX_ENTRIES_PER_SCAN = 10_000
MAX_DEPTH = 8
DEFAULT_IGNORES = (
    ".git", "node_modules", "__pycache__", ".lavender", ".lavender-cli-tmp", ".lavender-worktrees",
    ".failed_runs", "~$*", "*.tmp", "*.temp", "*.crdownload", "*.part", "*.partial", "*.lock",
    "*.lck", "*.swp", "*.swo", "*~",
)


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _normalized(raw: str) -> Path:
    path = Path(raw)
    if not path.is_absolute() or "\x00" in raw:
        raise ValueError("expected an absolute local directory")
    if os.name == "nt" and (not re.fullmatch(r"[A-Za-z]:", path.drive) or any(
            (part not in {".", ".."} and part.endswith((".", " "))) or ":" in part
            for part in path.parts[1:])):
        raise ValueError("expected an ordinary drive path")
    return Path(os.path.normpath(path))


_EXTENDED = "\\\\?\\"
_EXTENDED_UNC = _EXTENDED + "UNC\\"


def _fs_path(path: Path) -> Path:
    if os.name != "nt":
        return path
    value = str(path)
    if value.startswith((_EXTENDED, "\\\\.\\")):
        return path
    if value.startswith("\\\\"):
        return Path(_EXTENDED_UNC + value[2:])
    return Path(_EXTENDED + value)


def _ordinary_path(path: Path) -> Path:
    if os.name == "nt":
        value = str(path)
        if value[:len(_EXTENDED_UNC)].upper() == _EXTENDED_UNC:
            return Path("\\\\" + value[len(_EXTENDED_UNC):])
        if value.startswith(_EXTENDED) and re.match(r"[A-Za-z]:\\", value[len(_EXTENDED):]):
            return Path(value[len(_EXTENDED):])
    return path


def _forms(path: Path) -> set[Path]:
    path = _ordinary_path(Path(os.path.abspath(path)))
    paths = {path}
    try:
        paths.add(_ordinary_path(_fs_path(path).resolve()))
    except (OSError, RuntimeError, ValueError):
        pass
    return paths


class _PathPolicy:
    def __init__(self, db_path: Path, data_dirs: tuple[Path, ...], env: Mapping[str, str]) -> None:
        self.exact = _forms(Path.home())
        self.no_ancestors = _forms(Path(os.path.abspath(db_path)).parent)
        # Protect the physical DB parent too, even when the DB itself is a symlink.
        self.no_ancestors.update(path.parent for path in _forms(db_path))
        self.trees = {form for path in data_dirs for form in _forms(path)}
        self.windows_names = {"windows", "program files", "program files (x86)", "programdata",
                              "system volume information", "$recycle.bin", "recovery", "windows.old"}
        if os.name == "nt":
            windows_env = {key.casefold(): value for key, value in env.items()}
            for key in ("systemroot", "windir", "programfiles", "programfiles(x86)", "programw6432", "programdata"):
                if value := windows_env.get(key):
                    self.trees.update(_forms(Path(value)))
        else:
            for system in ("/etc", "/usr", "/var", "/bin", "/sbin", "/lib", "/lib64", "/proc", "/sys",
                           "/dev", "/boot", "/run", "/System", "/Library", "/private/etc"):
                self.trees.update(_forms(Path(system)))

    def check(self, root: Path) -> None:
        if (root == root.parent or root in self.exact or
                any(path.is_relative_to(root) for path in self.no_ancestors) or
                any(root.is_relative_to(path) or path.is_relative_to(root) for path in self.trees) or
                any(part.casefold() in {".lavender", ".lavender-cli-tmp", ".lavender-worktrees", ".failed_runs"}
                    for part in root.parts[1:]) or
                (os.name == "nt" and root.parts[1].casefold() in self.windows_names)):
            raise ValueError("protected directory")


if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _win = ctypes.WinDLL("kernel32", use_last_error=True)
    _win.GetDriveTypeW.argtypes = (wintypes.LPCWSTR,)
    _win.GetDriveTypeW.restype = wintypes.UINT
    _win.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    _win.CreateFileW.restype = wintypes.HANDLE
    _win.GetFileInformationByHandleEx.argtypes = (wintypes.HANDLE, ctypes.c_int,
                                                 wintypes.LPVOID, wintypes.DWORD)
    _win.GetFileInformationByHandleEx.restype = wintypes.BOOL
    _win.CloseHandle.argtypes = (wintypes.HANDLE,)
    _win.CloseHandle.restype = wintypes.BOOL


@contextmanager
def _open_dir(path: Path, *, parent: int | Path | None = None,
              stay_on_device: bool = False) -> Iterator[int | Path]:
    """Pin a plain directory without following links, relative to an already pinned parent."""
    if os.name == "nt":
        # Without write/delete sharing the checked component cannot be renamed or
        # turned into a junction while scandir accesses it by name.
        extended = _fs_path(path)
        handle = _win.CreateFileW(str(extended), 0x80, 1, None, 3, 0x02200000, None)
        if handle == ctypes.c_void_p(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            attrs = (wintypes.DWORD * 2)()  # FILE_ATTRIBUTE_TAG_INFO
            if not _win.GetFileInformationByHandleEx(handle, 9, ctypes.byref(attrs), ctypes.sizeof(attrs)):
                raise ctypes.WinError(ctypes.get_last_error())
            if attrs[0] & stat.FILE_ATTRIBUTE_REPARSE_POINT or not attrs[0] & stat.FILE_ATTRIBUTE_DIRECTORY:
                raise NotADirectoryError("not a plain directory")
            yield extended
        finally:
            _win.CloseHandle(handle)
    else:
        fd = os.open(path.name if parent is not None else path,
                     os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            if stay_on_device and os.fstat(fd).st_dev != os.fstat(parent).st_dev:
                raise NotADirectoryError("mount boundary")
            yield fd
        finally:
            os.close(fd)


def _ignored(name: str, relative: str, patterns: tuple[str, ...]) -> bool:
    if os.name == "nt":
        name, relative = name.casefold(), relative.casefold()
    return any(fnmatchcase(relative if "/" in p else name, p) for p in patterns)


_Metadata = tuple[int, int]


def _confirmed_missing(child: Path, parent: int | Path, error: OSError) -> bool:
    if not isinstance(error, FileNotFoundError):
        return False
    # An error from opening or enumerating is not proof that the entry vanished.
    # Recheck its name without following a replacement link or junction.
    try:
        if isinstance(parent, int):
            os.stat(child.name, dir_fd=parent, follow_symlinks=False)
        else:
            os.stat(_fs_path(child), follow_symlinks=False)
    except OSError as probe:
        if os.name == "nt":
            return getattr(probe, "winerror", None) in {2, 3}  # FILE/PATH_NOT_FOUND
        return probe.errno == errno.ENOENT
    return False


def _scan(root: Path, policy: _PathPolicy, patterns: tuple[str, ...]
          ) -> tuple[dict[str, _Metadata], list[str], list[str]]:
    files: dict[str, _Metadata] = {}
    incomplete: list[str] = []
    unreadable: list[str] = []
    budget = MAX_ENTRIES_PER_SCAN

    def mark_error(child: Path, parent: int | Path, relative: str, error: OSError) -> None:
        if not _confirmed_missing(child, parent, error):
            incomplete.append(relative)
            unreadable.append(relative)

    def walk(path: Path, pinned: int | Path, prefix: str, depth: int) -> None:
        nonlocal budget
        # Bound enumeration as well as retained files, even if all entries are ignored.
        with os.scandir(pinned) as entries:
            batch = []
            for entry in entries:
                if len(batch) >= MAX_ENTRIES_PER_DIR or budget == 0:
                    incomplete.append(prefix)
                    break
                budget -= 1
                batch.append(entry)
            for entry in sorted(batch, key=lambda item: item.name):
                relative = prefix + "/" + entry.name if prefix else entry.name
                if _ignored(entry.name, relative, patterns):
                    continue
                child = path / entry.name
                try:
                    relative.encode("utf-8")
                    metadata = entry.stat(follow_symlinks=False)
                except UnicodeError:
                    continue
                except OSError as error:
                    mark_error(child, pinned, relative, error)
                    continue
                if getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    continue
                if stat.S_ISREG(metadata.st_mode):
                    files[relative] = (metadata.st_size, metadata.st_mtime_ns)
                elif stat.S_ISDIR(metadata.st_mode):
                    if depth >= MAX_DEPTH or budget == 0:
                        incomplete.append(relative)
                        continue
                    try:
                        with _open_dir(child, parent=pinned, stay_on_device=True) as child_pin:
                            walk(child, child_pin, relative, depth + 1)
                    except OSError as error:
                        mark_error(child, pinned, relative, error)

    policy.check(root)
    with ExitStack() as stack:
        path = Path(root.anchor)
        if os.name == "nt" and _win.GetDriveTypeW(str(_fs_path(path))) not in {2, 3, 6}:
            raise ValueError("not a local drive")
        pinned = stack.enter_context(_open_dir(path))
        for name in root.parts[1:]:
            path /= name
            pinned = stack.enter_context(_open_dir(path, parent=pinned))
        # Windows aliases such as 8.3 names must pass the same policy as long names.
        resolved = _ordinary_path(_fs_path(root).resolve(strict=True))
        policy.check(_normalized(str(resolved)))
        walk(root, pinned, "", 0)
        if isinstance(pinned, int) and not os.fstat(pinned).st_nlink:
            raise FileNotFoundError("directory removed during scan")
    return files, incomplete, unreadable


def _covered(path: str, incomplete: set[str]) -> bool:
    if os.name == "nt":
        path = path.casefold()
    while True:
        if path in incomplete:
            return False
        if not path:
            return True
        path = path.rpartition("/")[0]


def _transition(state: LocalDirPollState, files: dict[str, _Metadata], incomplete: list[str], *,
                alias: str, key: str, now: datetime) -> LocalDirPollState:
    generation = state.generation + 1
    if state.seen is None:
        return LocalDirPollState(generation=generation, seen=files, stable=files, incomplete=incomplete)
    stable, pending = {}, []

    def emit(kind: str, path: str, metadata: _Metadata, old_path: str | None = None) -> None:
        data = {"directory_alias": alias, "relative_path": path, "event_type": kind,
                "size": metadata[0], "mtime_ns": metadata[1]}
        if old_path is not None:
            data["old_relative_path"] = old_path
        pending.append(SourceEvent(source="local_dir", external_id=_digest([key, generation, data]),
                                   title=f"{alias}: {kind} {json.dumps(path, ensure_ascii=False)}",
                                   body=json.dumps(data, ensure_ascii=False), received_at=now))

    new_paths = defaultdict(list)
    deleted_paths = defaultdict(list)

    def coverage(prefixes: list[str]) -> set[str]:
        return {path.casefold() for path in prefixes} if os.name == "nt" else set(prefixes)

    previous_incomplete, current_incomplete = coverage(state.incomplete), coverage(incomplete)
    for path, metadata in files.items():
        previous = state.stable.get(path, state.held.get(path))
        if previous is not None:
            stable[path] = previous
            if metadata != previous and state.seen.get(path) == metadata:
                stable[path] = metadata
                emit("modified", path, metadata)
        elif path not in state.seen and not _covered(path, previous_incomplete):
            stable[path] = metadata  # Newly visible, not known to be newly created.
        else:
            new_paths[metadata].append(path)
    held = {}
    for path, metadata in (state.stable | state.held).items():
        if path in files:
            continue
        if _covered(path, current_incomplete):
            deleted_paths[metadata].append(path)
        elif path in state.held:
            held[path] = metadata
        else:
            stable[path] = metadata  # Keep the last confirmed version until coverage returns.

    for metadata in sorted(new_paths.keys() | deleted_paths.keys()):
        added, removed = new_paths.get(metadata, []), deleted_paths.get(metadata, [])
        if len(added) == len(removed) == 1:
            path, old_path = added[0], removed[0]
            if state.seen.get(path) == metadata:
                stable[path] = metadata
                emit("renamed", path, metadata, old_path)
                continue
            if old_path not in state.held:
                held[old_path] = metadata  # Allow exactly one successful sample for rename debounce.
                continue
        for path in removed:
            emit("deleted", path, metadata)
        for path in added:
            if state.seen.get(path) == metadata:
                stable[path] = metadata
                emit("created", path, metadata)
    return LocalDirPollState(generation=generation, seen=files, stable=stable, held=held,
                             incomplete=incomplete, pending=pending)


class LocalDirectoryWatch:
    name = "local_dir"

    def __init__(self, alias: str, root: Path, policy: _PathPolicy, interval: int,
                 patterns: tuple[str, ...], *, watch_id: str | None = None, generation: int = 0,
                 check_root: Callable[[str], str] | None = None) -> None:
        self.alias = alias
        self._root = root
        self._policy = policy
        self._patterns = patterns
        self._interval = max(MIN_INTERVAL, interval)
        self.watch_id = watch_id
        self.generation = generation
        self._key = (f"managed:{watch_id}:{generation}" if watch_id is not None
                     else _digest([alias, os.path.normcase(str(root)), patterns]))
        self._check_root = check_root
        self._next_at: datetime | None = None
        self._failures = 0
        self._warned_truncated = False
        self._warned_unreadable = False
        self._polling = False

    @classmethod
    def from_env(cls, db_path: Path, data_dirs: tuple[Path, ...], env: Mapping[str, str] | None = None
                 ) -> list[LocalDirectoryWatch]:
        values = os.environ if env is None else env
        raw = values.get(WATCH_ENV, "").strip()
        if not raw:
            return []
        try:
            roots = json.loads(raw)
            if not isinstance(roots, dict) or len(roots) > MAX_WATCHES:
                raise ValueError("invalid watches")
            if not roots:
                return []
            interval = min(86_400, max(MIN_INTERVAL, int(values.get(INTERVAL_ENV, "").strip() or "30")))
            extra = json.loads(values.get(IGNORE_ENV, "").strip() or "[]")
            if not isinstance(extra, list) or len(extra) > 64 or any(
                    not isinstance(p, str) or not 0 < len(p) <= 256 for p in extra):
                raise ValueError("invalid ignore patterns")
        except (ValueError, RecursionError):
            LOG.warning("Local directory watcher configuration ignored")
            return []
        patterns = tuple(sorted({p.casefold() if os.name == "nt" else p
                                  for p in (*DEFAULT_IGNORES, *extra)}))
        policy = _PathPolicy(db_path, data_dirs, values)
        watches = []
        for alias, raw_path in roots.items():
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", alias) or not isinstance(raw_path, str):
                LOG.warning("Invalid local directory watch entry")
                continue
            try:
                root = _normalized(raw_path)
                policy.check(root)
            except (ValueError, OSError):
                LOG.warning("Local directory watch rejected: %s", alias)
                continue
            watches.append(cls(alias, root, policy, interval, patterns))
        return watches

    @classmethod
    def validate_registered(cls, root_path: str, db_path: Path, data_dirs: tuple[Path, ...],
                            env: Mapping[str, str] | None = None) -> Path:
        values = os.environ if env is None else env
        root = _normalized(root_path)
        _PathPolicy(db_path, data_dirs, values).check(root)
        if not root.is_dir():
            raise ValueError("registered directory is unavailable")
        return root

    @classmethod
    def from_registered(cls, watches: list[dict], db_path: Path, data_dirs: tuple[Path, ...], *,
                        check_root: Callable[[str], str]) -> list[LocalDirectoryWatch]:
        policy = _PathPolicy(db_path, data_dirs, os.environ)
        patterns = tuple(sorted({p.casefold() if os.name == "nt" else p for p in DEFAULT_IGNORES}))
        result = []
        for item in watches:
            if not item["enabled"]:
                continue
            try:
                root = _normalized(item["root_path"])
                policy.check(root)
                result.append(cls(item["alias"], root, policy, item["interval_seconds"], patterns,
                                  watch_id=item["id"], generation=item["generation"], check_root=check_root))
            except (OSError, ValueError):
                LOG.warning("Registered local directory watch is unavailable: %s", item["alias"])
        return result

    @property
    def scheduling_key(self) -> str:
        return f"managed:{self.watch_id}" if self.watch_id is not None else self.alias

    def describes(self, root: str, alias: str) -> bool:
        return self.alias == alias or self._root == Path(root)

    @property
    def interval_seconds(self) -> int:
        return self._interval

    def _verify_managed_root(self) -> None:
        if self._check_root is not None and Path(self._check_root(str(self._root))) != self._root:
            raise ValueError("Registered directory changed")

    def due(self, now: datetime) -> bool:
        return not self._polling and (self._next_at is None or now >= self._next_at)

    async def poll(self, repo: Repository, *, judge: Judge | None = None, main_judge: Judge | None = None,
                   now: datetime | None = None, should_continue: Callable[[], bool] = lambda: True
                   ) -> list[SourceEventRecord]:
        now = now or utcnow()
        if not should_continue() or not self.due(now):
            return []
        self._polling = True
        self._next_at = now + timedelta(seconds=self._interval)
        records = []

        async def drain(state: LocalDirPollState) -> bool:
            if not state.pending:
                return True
            for event in state.pending:
                if not should_continue():
                    return False
                try:
                    record = await ingest(repo, event, judge=judge, main_judge=main_judge, now=event.received_at,
                                          _delivery_allowed=should_continue if self.watch_id is not None else None)
                except (BudgetBlocked, ProviderWaitCancelled, TaskUsagePaused):
                    continue  # The pipeline has persisted the explicit retry.
                if not should_continue():
                    return False
                if record.stage != "dropped":
                    records.append(record)
            state.pending.clear()
            repo.save_local_dir_poll_state(self._key, state)
            return True

        try:
            self._verify_managed_root()
            state = repo.local_dir_poll_state(self._key)
            if not await drain(state) or not should_continue():
                return records
            files, incomplete, unreadable = await asyncio.to_thread(_scan, self._root, self._policy, self._patterns)
            if not should_continue():
                return records
            self._verify_managed_root()
            if unreadable and not self._warned_unreadable:
                LOG.warning("Local directory snapshot skipped unreadable entries: %s", self.alias)
                self._warned_unreadable = True
            if len(incomplete) > len(unreadable) and not self._warned_truncated:
                LOG.warning("Local directory snapshot truncated: %s", self.alias)
                self._warned_truncated = True
            state = _transition(state, files, incomplete, alias=self.alias, key=self._key, now=now)
            repo.save_local_dir_poll_state(self._key, state)
            if not await drain(state):
                return records
            self._failures = 0
        except Exception:
            if should_continue():
                if not self._failures:
                    LOG.warning("Local directory watch failed; retrying with backoff: %s", self.alias)
                self._failures += 1
                delay = max(self._interval, min(3600, MIN_INTERVAL * 2 ** min(self._failures, 9)))
                self._next_at = now + timedelta(seconds=delay)
        finally:
            self._polling = False
        return records
