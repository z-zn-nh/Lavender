"""Read-only, bounded comparison of a registered thread checkout with its Git baseline."""

from __future__ import annotations

from contextlib import suppress
from difflib import unified_diff
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
from threading import Timer
from time import monotonic

from lavender.models.api import ThreadDiffFile, ThreadDiffResponse
from lavender.router.security import find_protected

from .snapshots import _lstat_if_present, safe_task_path, validate_relative_subpath
from .worktree import branch_name, validate_task_id

MAX_FILES = 50
MAX_FILE_BYTES = 64 * 1024
MAX_PATCH_BYTES = 256 * 1024
MAX_METADATA_BYTES = 2 * 1024 * 1024
MAX_SCAN_BYTES = 16 * 1024 * 1024
MAX_SCAN_PATHS = 8192
MAX_LINES = 1500
OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


class DiffUnavailable(ValueError):
    pass


class _Limit(Exception):
    pass


def _git(root: Path, deadline: float, *args: str, limit: int = 4096, missing_ok: bool = False) -> bytes | None:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise _Limit
    # Git only reads metadata and stored blobs; never let config invoke a monitor,
    # pager, filter, diff driver, submodule process, or partial-clone fetch.
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1",
               GIT_NO_REPLACE_OBJECTS="1", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               NoDefaultCurrentDirectoryInExePath="1")
    # Never let Windows resolve a repository-local git.exe through the working directory.
    name = "git.exe" if os.name == "nt" else "git"
    program = next((found for entry in env.get("PATH", "").split(os.pathsep)
                    if Path(entry).is_absolute() and not Path(entry).resolve().is_relative_to(root)
                    and (found := shutil.which(str(Path(entry) / name)))
                    and not Path(found).resolve().is_relative_to(root)), None)
    if not program:
        raise DiffUnavailable("Git executable is unavailable on the host PATH")
    argv = [str(Path(program).resolve()), "--no-pager", "-c", "core.fsmonitor=false",
            "-c", "core.untrackedCache=false", "-c", "protocol.allow=never", *args]
    with subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        def stop() -> None:
            with suppress(OSError):
                proc.kill()

        timer = Timer(remaining, stop)
        timer.daemon = True
        timer.start()
        try:
            assert proc.stdout is not None
            data = proc.stdout.read(limit + 1)
            if len(data) > limit:
                stop()
                raise _Limit
            code = proc.wait()
            if monotonic() >= deadline:
                raise _Limit
            if code:
                if missing_ok:
                    return None
                raise DiffUnavailable("Thread Git metadata is unavailable")
            return data
        finally:
            timer.cancel()
            if proc.poll() is None:
                stop()


def _file_identity(info: os.stat_result) -> tuple:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _read_plain(root: Path, path: Path, limit: int) -> tuple[bytes, int]:
    safe_task_path(root, path, expect_file=True)
    expected = path.lstat()
    if expected.st_size > limit:
        raise _Limit
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        opened = os.fstat(handle.fileno())
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or _file_identity(opened) != _file_identity(expected)):
            raise DiffUnavailable("Thread file changed during inspection")
        data = handle.read(limit + 1)
        safe_task_path(root, path, expect_file=True)
        if _file_identity(path.lstat()) != _file_identity(opened):
            raise DiffUnavailable("Thread file changed during inspection")
    if len(data) > limit:
        raise _Limit
    return data, opened.st_mode


def _metadata_path(parent: Path, raw: bytes) -> Path:
    path = Path(raw.strip().decode("utf-8"))
    return (path if path.is_absolute() else parent / path).resolve()


def _checkout(thread: dict, registered: Path, core: Path, deadline: float, response: ThreadDiffResponse) -> tuple[Path, str] | None:
    git_dir = registered / ".git"
    isolated = response.scope == "worktree"
    if not _lstat_if_present(git_dir):
        if isolated:
            raise DiffUnavailable("Registered Git repository no longer exists")
        response.state, response.reason = "unavailable", "no_git"
        return None
    safe_task_path(registered, git_dir)
    if not git_dir.is_dir():
        raise DiffUnavailable("Registered folder must be a plain Git repository root")
    top = _git(registered, deadline, "rev-parse", "--show-toplevel")
    if top is None or _metadata_path(registered, top) != registered:
        raise DiffUnavailable("Registered folder is not the Git repository root")
    if not isolated:
        head = _git(registered, deadline, "rev-parse", "--verify", "HEAD^{commit}", missing_ok=True)
        if head is None:
            response.state, response.reason = "unavailable", "no_baseline"
            return None
        oid = head.decode("ascii").strip()
        if not OID.fullmatch(oid):
            raise DiffUnavailable("Invalid Git baseline")
        return registered, oid

    base = thread["worktree_base"]
    if not base:  # Legacy auto worktrees did not record their original base.
        response.state, response.reason = "unavailable", "no_baseline"
        return None
    if not OID.fullmatch(base) or Path(thread["worktree_repo"]) != registered:
        raise DiffUnavailable("Worktree binding does not match the registered repository")
    task_id = validate_task_id(thread["task_id"])
    root = core / "tasks" / task_id / "worktree"
    safe_task_path(core, root, allow_missing=True)
    if not root.exists():
        response.state, response.reason = "not_ready", "worktree_missing"
        return None
    marker = root / ".git"
    raw, _ = _read_plain(core, marker, 4096)
    if not raw.startswith(b"gitdir: "):
        raise DiffUnavailable("Invalid thread worktree marker")
    admin = _metadata_path(root, raw.removeprefix(b"gitdir: "))
    if admin.parent != git_dir / "worktrees":
        raise DiffUnavailable("Worktree is not owned by the registered repository")
    safe_task_path(registered, admin)
    backlink, _ = _read_plain(registered, admin / "gitdir", 4096)
    common, _ = _read_plain(registered, admin / "commondir", 4096)
    head, _ = _read_plain(registered, admin / "HEAD", 4096)
    if (_metadata_path(admin, backlink) != marker or _metadata_path(admin, common) != git_dir
            or head.strip() != f"ref: refs/heads/{branch_name(task_id)}".encode("ascii")):
        raise DiffUnavailable("Worktree metadata does not belong to this thread")
    resolved = _git(root, deadline, "rev-parse", "--verify", f"{base}^{{commit}}")
    if resolved is None or resolved.decode("ascii").strip() != base:
        raise DiffUnavailable("Recorded worktree baseline is unavailable")
    return root, base


def _accepted_path(root: Path, raw: bytes, policy: dict) -> tuple[str, Path] | None:
    try:
        rel = raw.decode("utf-8")
        parts = rel.split("/")
        if (len(raw) > 512 or any(ord(char) < 32 or ord(char) == 127 for char in rel)
                or "\\" in rel or any(not part or part.rstrip(" .") != part or part.casefold() == ".git" for part in parts)):
            return None
        path, clean = validate_relative_subpath(root, rel, allow_missing=True, expect_file=False)
        if rel != clean or any(find_protected(policy, "/".join(parts[:i]), str(root.joinpath(*parts[:i])))
                               for i in range(1, len(parts) + 1)):
            return None
        return rel, path
    except (OSError, ValueError):
        return None


def _blob_id(data: bytes, oid: str) -> str:
    digest = hashlib.sha1() if len(oid) == 40 else hashlib.sha256()
    digest.update(f"blob {len(data)}\x00".encode("ascii"))
    digest.update(data)
    return digest.hexdigest()


def _patch(rel: str, before: bytes, after: bytes, *, added: bool, deleted: bool) -> tuple[str, str | None]:
    if b"\0" in before or b"\0" in after:
        return "binary", None
    try:
        old, new = (value.decode("utf-8").replace("\r\n", "\n") for value in (before, after))
    except UnicodeDecodeError:
        return "binary", None
    if old == new:
        return "metadata", None
    a, b = old.splitlines(keepends=True), new.splitlines(keepends=True)
    if len(a) + len(b) > MAX_LINES:
        return "omitted", None
    lines = unified_diff(a, b, fromfile="/dev/null" if added else f"a/{rel}", tofile="/dev/null" if deleted else f"b/{rel}")
    patch = "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines)
    return "text", patch


def _projection(thread: dict, registered: Path) -> ThreadDiffResponse:
    mode = thread["directory_mode"]
    isolated = mode == "worktree" or (mode == "auto" and thread["adapter"] != "claude_agent_sdk"
                                       and _lstat_if_present(registered / ".git") is not None)
    return ThreadDiffResponse(thread_id=thread["id"], scope="worktree" if isolated else "shared")


def read_thread_log(thread: dict, registered: Path, core: Path, limit: int) -> dict:
    response = _projection(thread, registered)
    deadline = monotonic() + 8
    try:
        checkout = _checkout(thread, registered, core, deadline, response)
        if checkout is None:
            return {"scope": response.scope, "state": response.state, "reason": response.reason, "commits": []}
        root, _ = checkout
        raw = _git(root, deadline, "log", f"--max-count={limit}", "--format=%H%x00%ct%x00%s",
                   "-z", "--no-notes", "--no-decorate", "--no-show-signature", "--no-patch",
                   "HEAD", "--", limit=32 * 1024) or b""
        fields = raw.split(b"\0")[:-1]
        commits = [{"commit": oid.decode("ascii"), "timestamp": int(timestamp),
                    "subject": subject.decode("utf-8", errors="replace")[:300]}
                   for oid, timestamp, subject in zip(fields[::3], fields[1::3], fields[2::3], strict=True)]
        return {"scope": response.scope, "state": response.state, "commits": commits}
    except _Limit:
        return {"scope": response.scope, "state": "unavailable", "reason": "inspection_limit", "commits": []}


def read_thread_diff(thread: dict, registered: Path, core: Path, policy: dict) -> ThreadDiffResponse:
    """Compare the on-disk checkout (including tracked edits) with HEAD or a pinned base."""
    response = _projection(thread, registered)
    deadline = monotonic() + 8
    try:
        checkout = _checkout(thread, registered, core, deadline, response)
        if checkout is None:
            return response
        root, base = checkout
        response.base_commit = base
        tree = _git(root, deadline, "ls-tree", "-rlz", base, limit=MAX_METADATA_BYTES) or b""
        index = _git(root, deadline, "ls-files", "--cached", "-z", limit=MAX_METADATA_BYTES) or b""
        untracked = _git(root, deadline, "ls-files", "--others", "--exclude-standard", "-z", limit=MAX_METADATA_BYTES) or b""
        baseline = {}
        for row in tree.split(b"\0")[:-1]:
            info, raw = row.split(b"\t", 1)
            old_mode, kind, oid, size = info.split()
            baseline[raw] = (old_mode, kind, oid.decode("ascii"), int(size) if size != b"-" else 0)
        candidates = set(baseline) | set(index.split(b"\0")[:-1])
        others = set(untracked.split(b"\0")[:-1]) - candidates
        patch_bytes = scan_bytes = 0
        for i, raw in enumerate(sorted(candidates | others)):
            if i >= MAX_SCAN_PATHS or monotonic() >= deadline or scan_bytes >= MAX_SCAN_BYTES:
                raise _Limit
            accepted = _accepted_path(root, raw, policy)
            if accepted is None:
                continue
            rel, path = accepted
            if raw in others:
                item = ThreadDiffFile(path=rel, change="untracked", content="metadata")
            else:
                old_mode, kind, oid, size = baseline.get(raw, (b"", b"blob", "", 0))
                info = _lstat_if_present(path)
                if info is None and not oid:
                    continue
                change = "deleted" if info is None else "modified" if oid else "added"
                if kind != b"blob" or old_mode == b"120000" or (info is not None and not stat.S_ISREG(info.st_mode)):
                    continue
                if info is not None and info.st_nlink != 1:
                    continue
                try:
                    if size > MAX_FILE_BYTES:
                        raise _Limit
                    data, mode_bits = _read_plain(root, path, MAX_FILE_BYTES) if info is not None else (b"", 0)
                    scan_bytes += len(data)
                    mode_changed = bool(oid and info is not None and os.name != "nt"
                                        and (old_mode == b"100755") != bool(mode_bits & stat.S_IXUSR))
                    if info is not None and oid and _blob_id(data, oid) == oid and not mode_changed:
                        continue
                    if oid and not OID.fullmatch(oid):
                        raise DiffUnavailable("Invalid blob object ID")
                    before = (_git(root, deadline, "cat-file", "blob", oid, limit=MAX_FILE_BYTES) or b"") if oid else b""
                    scan_bytes += len(before)
                    content, patch = _patch(rel, before, data, added=not oid, deleted=info is None)
                    if content == "metadata" and change == "modified" and not mode_changed:
                        continue
                except _Limit:
                    content, patch = "omitted", None
                except (OSError, ValueError):
                    response.truncated = True
                    continue
                if patch:
                    size = len(patch.encode("utf-8"))
                    if patch_bytes + size > MAX_PATCH_BYTES:
                        content, patch = "omitted", None
                    else:
                        patch_bytes += size
                response.truncated |= content == "omitted"
                item = ThreadDiffFile(path=rel, change=change, content=content, patch=patch)
            if len(response.files) >= MAX_FILES:
                raise _Limit
            response.files.append(item)
    except _Limit:
        if response.base_commit is None:
            raise DiffUnavailable("Thread diff could not verify its Git checkout within the limits") from None
        response.truncated = True
    return response
