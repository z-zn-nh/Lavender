"""Git worktree preparation and lock-serialized merge for coding dossiers (W4h)."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
import hashlib
import ntpath
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
from typing import TYPE_CHECKING

from lavender.constants import VERIFY_TIMEOUT_S
from lavender.db import Repository
from lavender.models import Brief, Task

from .dossier import dossier_block_reason
from .processes import kill_process_tree, spawn_process
from .snapshots import (
    _lstat_if_present, is_link_or_reparse, safe_task_path, validate_relative_subpath,
)

if TYPE_CHECKING:
    from lavender.router.handles import HandleManager, ResourceLocks

BRANCH_PREFIX = "lavender/"
WORKTREES_DIRNAME = ".lavender-worktrees"

_SAFE_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,200}$")
_GIT_ENV_STRIP = frozenset({
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
})
_WIN_CREATIONFLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class WorktreeError(ValueError):
    """Raised when coding worktree setup, validation, or git invariants fail."""


@dataclass(frozen=True)
class WorktreeInfo:
    task_id: str
    repo_path: Path
    path: Path
    branch: str
    base_branch: str | None
    resource_key: str

    def __fspath__(self) -> str:
        return str(self.path)

    def __truediv__(self, other: str | Path) -> Path:
        return self.path / other


@dataclass(frozen=True)
class MergeResult:
    merged: bool
    task_id: str
    repo_path: Path
    worktree_path: Path | None
    branch: str
    target_branch: str
    resource_key: str
    commit_sha: str | None = None
    already_merged: bool = False
    verify_passed: bool = True
    conflict: bool = False
    blocked: bool = False
    conflicts: tuple[str, ...] = ()
    question: str | None = None
    reason: str | None = None


def validate_task_id(task: Task | str) -> str:
    task_id = task.id if isinstance(task, Task) else task
    if not isinstance(task_id, str) or not task_id:
        raise WorktreeError("task_id must be a non-empty string")
    if (
        "\x00" in task_id
        or "/" in task_id
        or "\\" in task_id
        or ".." in task_id
        or ":" in task_id
        or "@{" in task_id
        or task_id.endswith((".", ".lock"))
        or not _SAFE_TASK_ID_RE.match(task_id)
    ):
        raise WorktreeError(f"unsafe coding task_id: {task_id!r}")
    return task_id


def branch_name(task: Task | str) -> str:
    return f"{BRANCH_PREFIX}{validate_task_id(task)}"


def _validate_branch_ref(branch: str) -> str:
    if (
        not isinstance(branch, str)
        or not branch
        or "\x00" in branch
        or branch.startswith(("-", "/"))
        or branch.endswith(("/", ".", ".lock"))
        or ".." in branch
        or "//" in branch
        or "@{" in branch
        or "\\" in branch
        or any(ch in branch for ch in ("~", "^", ":", "?", "*", "[", " "))
        or not _SAFE_BRANCH_RE.match(branch)
    ):
        raise WorktreeError(f"unsafe git branch name: {branch!r}")
    return branch


def coding_config(brief: Brief | None) -> dict | None:
    if brief is None or not isinstance(brief.context, dict):
        return None
    coding = brief.context.get("coding")
    raw_repo = brief.context.get("repo_path")
    if isinstance(coding, dict):
        cfg = dict(coding)
        if not isinstance(cfg.get("repo_path"), str) or not cfg["repo_path"].strip():
            if isinstance(raw_repo, str) and raw_repo.strip():
                cfg["repo_path"] = raw_repo
            else:
                return None
        return cfg
    if isinstance(raw_repo, str) and raw_repo.strip():
        cfg = {"repo_path": raw_repo}
        for key in ("target_branch", "base_branch", "worktree_dir", "auto_merge"):
            if key in brief.context:
                cfg[key] = brief.context[key]
        return cfg
    return None


def coding_repo_path(brief: Brief | None) -> Path | None:
    cfg = coding_config(brief)
    if cfg is None:
        return None
    raw = cfg.get("repo_path")
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise WorktreeError("invalid coding repo_path")
    return Path(raw)


def coding_worktree_dir(brief: Brief | None) -> str | None:
    cfg = coding_config(brief)
    if cfg is None:
        return None
    value = cfg.get("worktree_dir")
    return value if isinstance(value, str) and value.strip() else None


def coding_base_branch(brief: Brief | None) -> str | None:
    cfg = coding_config(brief)
    if cfg is None:
        return None
    for key in ("base_branch", "target_branch"):
        value = cfg.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def repo_resource_key(repo_path: str | Path, *, workspace: str | Path | None = None) -> str:
    from lavender.router.tools import resource_key

    ws = Path(workspace).resolve() if workspace is not None else Path.cwd().resolve()
    raw = Path(repo_path)
    if not raw.is_absolute() and workspace is not None:
        raw = ws / raw
    return resource_key(f"repo:{raw}", ws)


def _clean_git_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k.upper() not in _GIT_ENV_STRIP}


def _run_git_sync(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    kwargs: dict = {
        "cwd": str(repo),
        "env": _clean_git_env(),
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 30,
    }
    if os.name == "nt":
        kwargs["creationflags"] = _WIN_CREATIONFLAGS
    proc = subprocess.run(["git", "-C", str(repo), *args], **kwargs)
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise WorktreeError(f"git {' '.join(args)} failed ({proc.returncode}): {detail}")
    return proc


async def _run_git_async(repo: Path, *args: str, check: bool = True) -> tuple[int, str, str]:
    kwargs: dict = {
        "cwd": str(repo),
        "env": _clean_git_env(),
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
    }
    if os.name == "nt":
        kwargs["creationflags"] = _WIN_CREATIONFLAGS
    process = await asyncio.create_subprocess_exec("git", "-C", str(repo), *args, **kwargs)
    stdout_b, stderr_b = await process.communicate()
    stdout = (stdout_b or b"").decode("utf-8", "replace")
    stderr = (stderr_b or b"").decode("utf-8", "replace")
    if check and process.returncode != 0:
        detail = (stderr or stdout or "").strip()
        raise WorktreeError(f"git {' '.join(args)} failed ({process.returncode}): {detail}")
    return int(process.returncode or 0), stdout, stderr


def _check_no_traversal_parts(path: Path) -> None:
    text = str(path)
    if not text or not text.strip() or "\x00" in text:
        raise WorktreeError("invalid empty or null-byte path")
    if ".." in path.parts:
        raise WorktreeError(f"path traversal refused: {text!r}")
    drive, tail = ntpath.splitdrive(text)
    if drive and not tail.startswith(("/", "\\")):
        raise WorktreeError(f"drive-relative path refused: {text!r}")
    for part in tail.replace("\\", "/").split("/"):
        if ":" in part:
            raise WorktreeError(f"alternate data stream path refused: {text!r}")


def _check_chain_no_links(root: Path, path: Path, *, allow_missing: bool) -> Path:
    return safe_task_path(root, path, allow_missing=allow_missing, expect_file=False)


def validate_repo_path(repo_path: str | Path, *, workspace: str | Path | None = None) -> Path:
    if not isinstance(repo_path, (str, Path)):
        raise WorktreeError("repo_path must be a string or Path")
    raw = Path(repo_path)
    _check_no_traversal_parts(raw)
    ws_root = Path(workspace).resolve() if workspace is not None else None
    if not raw.is_absolute():
        if ws_root is None:
            raise WorktreeError(f"repo_path must be absolute when workspace is omitted: {repo_path!r}")
        candidate = ws_root / raw
    else:
        candidate = raw
    info = _lstat_if_present(candidate)
    if info is None or not stat.S_ISDIR(info.st_mode) or is_link_or_reparse(info):
        raise WorktreeError(f"unsafe or missing git repo_path: {candidate}")
    if ws_root is not None and candidate.resolve().is_relative_to(ws_root):
        _check_chain_no_links(ws_root, candidate, allow_missing=False)
    elif candidate.parent != candidate:
        _check_chain_no_links(candidate.parent, candidate, allow_missing=False)

    git_entry = candidate / ".git"
    git_info = _lstat_if_present(git_entry)
    if git_info is None or is_link_or_reparse(git_info) or not stat.S_ISDIR(git_info.st_mode):
        raise WorktreeError(f"repo_path must be a plain git repository root: {candidate}")

    top = _run_git_sync(candidate, "rev-parse", "--show-toplevel").stdout.strip()
    resolved = candidate.resolve()
    if Path(top).resolve() != resolved:
        raise WorktreeError(f"repo_path must be the git repository top-level directory: {candidate}")
    return resolved


def _repo_slug(repo_root: Path) -> str:
    raw = re.sub(r"[^A-Za-z0-9._-]+", "-", repo_root.name).strip(".-") or "repo"
    digest = hashlib.sha256(str(repo_root).encode("utf-8")).hexdigest()[:8]
    return f"{raw[:40]}-{digest}"


def _list_git_worktrees(repo_root: Path) -> list[dict[str, str]]:
    out = _run_git_sync(repo_root, "worktree", "list", "--porcelain").stdout
    entries: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in out.splitlines():
        if not line.strip():
            if current:
                entries.append(current)
                current = {}
            continue
        key, _, val = line.partition(" ")
        current[key] = val.strip()
    if current:
        entries.append(current)
    return entries


def _validate_existing_worktree_entry(
    repo_root: Path,
    wt_path: Path,
    *,
    workspace: Path | None = None,
    worktree_root: Path | None = None,
) -> Path:
    info = _lstat_if_present(wt_path)
    if info is None or not stat.S_ISDIR(info.st_mode) or is_link_or_reparse(info):
        raise WorktreeError(f"unsafe or missing worktree directory: {wt_path}")
    if workspace is not None and wt_path.resolve().is_relative_to(workspace.resolve()):
        _check_chain_no_links(workspace, wt_path, allow_missing=False)
    elif worktree_root is not None and wt_path.resolve().is_relative_to(worktree_root.resolve()):
        _check_chain_no_links(worktree_root, wt_path, allow_missing=False)
    elif wt_path.parent != wt_path:
        _check_chain_no_links(wt_path.parent, wt_path, allow_missing=False)

    git_file = wt_path / ".git"
    gf_info = _lstat_if_present(git_file)
    if gf_info is None or is_link_or_reparse(gf_info) or not stat.S_ISREG(gf_info.st_mode) or gf_info.st_nlink != 1:
        raise WorktreeError(f"unsafe worktree .git marker: {git_file}")

    resolved_wt = wt_path.resolve()
    if resolved_wt == repo_root or resolved_wt.is_relative_to(repo_root) or repo_root.is_relative_to(resolved_wt):
        raise WorktreeError(f"worktree overlaps repository internals: {wt_path}")
    return resolved_wt


def _resolve_target_worktree(
    repo_root: Path,
    task_id: str,
    *,
    workspace: Path | None = None,
    worktree_dir: str | Path | None = None,
) -> tuple[Path, Path]:
    """Return (validation_root, validated_worktree_path) enforcing snapshots path safety."""
    if worktree_dir is not None:
        if not isinstance(worktree_dir, (str, Path)):
            raise WorktreeError("worktree_dir must be a string or Path")
        raw = Path(worktree_dir)
        _check_no_traversal_parts(raw)
        if not raw.is_absolute():
            root = workspace.resolve() if workspace is not None else repo_root.parent
            validated, _ = validate_relative_subpath(
                root, raw, allow_missing=True, expect_file=False, reject_internal=False,
            )
            wt_root = root
            wt_path = validated
        else:
            if workspace is not None:
                wt_root = workspace.resolve()
                wt_path = _check_chain_no_links(wt_root, raw, allow_missing=True)
            else:
                wt_root = raw.parent
                wt_path = _check_chain_no_links(wt_root, raw, allow_missing=True)
    elif workspace is not None:
        wt_root = workspace.resolve()
        candidate = wt_root / "tasks" / task_id / "worktree"
        wt_path = _check_chain_no_links(wt_root, candidate, allow_missing=True)
    else:
        wt_root = repo_root.parent / WORKTREES_DIRNAME
        candidate = wt_root / _repo_slug(repo_root) / task_id
        _check_chain_no_links(repo_root.parent, candidate, allow_missing=True)
        wt_path = candidate

    resolved_wt = wt_path.resolve()
    if (
        resolved_wt == repo_root
        or resolved_wt.is_relative_to(repo_root)
        or repo_root.is_relative_to(resolved_wt)
    ):
        raise WorktreeError(f"worktree path cannot overlap git repository: {wt_path}")
    return wt_root, wt_path


def find_worktree(
    repo_path: str | Path,
    task: Task | str,
    *,
    workspace: str | Path | None = None,
    worktree_dir: str | Path | None = None,
) -> Path | None:
    task_id = validate_task_id(task)
    ws_root = Path(workspace).resolve() if workspace is not None else None
    repo_root = validate_repo_path(repo_path, workspace=ws_root)
    target_ref = f"refs/heads/{branch_name(task_id)}"
    for entry in _list_git_worktrees(repo_root):
        if entry.get("branch") == target_ref and entry.get("worktree"):
            wt_path = Path(entry["worktree"])
            if worktree_dir is not None:
                wt_root, expected = _resolve_target_worktree(
                    repo_root, task_id, workspace=ws_root, worktree_dir=worktree_dir,
                )
                if wt_path.resolve() != expected.resolve():
                    raise WorktreeError(
                        f"worktree for {branch_name(task_id)} is at {wt_path}, expected {expected}"
                    )
                return _validate_existing_worktree_entry(repo_root, wt_path, workspace=ws_root, worktree_root=wt_root)
            return _validate_existing_worktree_entry(repo_root, wt_path, workspace=ws_root)
    return None


def resolve_worktree_path(
    repo_path: str | Path,
    task: Task | str,
    *,
    workspace: str | Path | None = None,
    worktree_dir: str | Path | None = None,
) -> Path:
    task_id = validate_task_id(task)
    ws_root = Path(workspace).resolve() if workspace is not None else None
    repo_root = validate_repo_path(repo_path, workspace=ws_root)
    existing = find_worktree(repo_root, task_id, workspace=ws_root, worktree_dir=worktree_dir)
    if existing is not None:
        return existing
    _, wt_path = _resolve_target_worktree(
        repo_root, task_id, workspace=ws_root, worktree_dir=worktree_dir,
    )
    return wt_path


def validate_existing_worktree(
    repo_path: str | Path,
    task: Task | str,
    source_dir: str | Path,
    *,
    workspace: str | Path | None = None,
    worktree_dir: str | Path | None = None,
) -> Path:
    expected = resolve_worktree_path(repo_path, task, workspace=workspace, worktree_dir=worktree_dir)
    candidate = Path(source_dir)
    _check_no_traversal_parts(candidate)
    if candidate.resolve() != expected.resolve():
        raise ValueError("source_dir must match the coding dossier's authoritative git worktree")
    ws_root = Path(workspace).resolve() if workspace is not None else None
    repo_root = validate_repo_path(repo_path, workspace=ws_root)
    return _validate_existing_worktree_entry(repo_root, candidate, workspace=ws_root)


def _current_branch(repo_root: Path) -> str | None:
    proc = _run_git_sync(repo_root, "symbolic-ref", "--short", "-q", "HEAD", check=False)
    value = proc.stdout.strip()
    return value or None


def _branch_exists(repo_root: Path, branch: str) -> bool:
    proc = _run_git_sync(repo_root, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", check=False)
    return proc.returncode == 0


def prepare(
    repo_path: str | Path,
    task: Task | str,
    *,
    workspace: str | Path | None = None,
    worktree_dir: str | Path | None = None,
    base_branch: str | None = None,
) -> WorktreeInfo:
    """Create (or validate existing) branch ``lavender/<task_id>`` and git worktree."""
    task_id = validate_task_id(task)
    ws_root = Path(workspace).resolve() if workspace is not None else None
    repo_root = validate_repo_path(repo_path, workspace=ws_root)
    branch = branch_name(task_id)

    head_proc = _run_git_sync(repo_root, "rev-parse", "--verify", "HEAD", check=False)
    if head_proc.returncode != 0:
        raise WorktreeError(f"git repository has no commits: {repo_root}")
    head_sha = head_proc.stdout.strip()

    resolved_base = _validate_branch_ref(base_branch) if base_branch is not None else _current_branch(repo_root)
    if base_branch is not None:
        _run_git_sync(repo_root, "rev-parse", "--verify", resolved_base)
    start_point = resolved_base or head_sha

    existing = find_worktree(repo_root, task_id, workspace=ws_root, worktree_dir=worktree_dir)
    if existing is not None:
        return WorktreeInfo(
            task_id=task_id,
            repo_path=repo_root,
            path=existing,
            branch=branch,
            base_branch=resolved_base,
            resource_key=repo_resource_key(repo_root, workspace=ws_root),
        )

    wt_root, wt_path = _resolve_target_worktree(
        repo_root, task_id, workspace=ws_root, worktree_dir=worktree_dir,
    )
    if _lstat_if_present(wt_path) is not None:
        raise WorktreeError(f"refusing to overwrite non-worktree path at {wt_path}")

    wt_path.parent.mkdir(parents=True, exist_ok=True)
    base_check = repo_root.parent if (workspace is None and worktree_dir is None) else wt_root
    _check_chain_no_links(base_check, wt_path, allow_missing=True)

    if _branch_exists(repo_root, branch):
        _run_git_sync(repo_root, "worktree", "add", str(wt_path), branch)
    else:
        _run_git_sync(repo_root, "worktree", "add", "-b", branch, str(wt_path), start_point)

    validated = _validate_existing_worktree_entry(
        repo_root, wt_path, workspace=ws_root, worktree_root=base_check,
    )
    return WorktreeInfo(
        task_id=task_id,
        repo_path=repo_root,
        path=validated,
        branch=branch,
        base_branch=resolved_base,
        resource_key=repo_resource_key(repo_root, workspace=ws_root),
    )


_CLEARABLE_MERGE_BLOCKS = frozenset({
    "merge_conflict",
    "dirty_target_repo",
    "dirty_worktree",
    "verify_side_effect",
})


@dataclass(frozen=True)
class _VerifyOutcome:
    passed: bool
    error: str | None = None
    side_effect: bool = False


def _file_digest(path: Path) -> str | None:
    info = _lstat_if_present(path)
    if info is None:
        return None
    if is_link_or_reparse(info) or not stat.S_ISREG(info.st_mode):
        raise WorktreeError(f"unsafe file entry during verify check: {path}")
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tree_state(root: Path) -> tuple[dict[str, tuple[int, str]], set[str]]:
    """Snapshot regular files and directories (including empty dirs, excluding top-level .git)."""
    resolved_root = root.resolve()
    hashes: dict[str, tuple[int, str]] = {}
    dirs_seen: set[str] = set()
    for directory, dirs, names in os.walk(resolved_root, followlinks=False):
        rel_dir = Path(directory).relative_to(resolved_root)
        if rel_dir == Path():
            dirs[:] = [name for name in dirs if name != ".git"]
        for name in dirs:
            dpath = Path(directory) / name
            dinfo = dpath.lstat()
            if is_link_or_reparse(dinfo) or not stat.S_ISDIR(dinfo.st_mode):
                raise WorktreeError(f"unsafe link/reparse directory during verify: {dpath}")
            dirs_seen.add(dpath.relative_to(resolved_root).as_posix())
        for name in names:
            if rel_dir == Path() and name == ".git":
                continue
            fpath = Path(directory) / name
            finfo = fpath.lstat()
            if is_link_or_reparse(finfo) or not stat.S_ISREG(finfo.st_mode):
                raise WorktreeError(f"unsafe non-regular file during verify: {fpath}")
            digest = hashlib.sha256()
            with fpath.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1 << 16), b""):
                    digest.update(chunk)
            hashes[fpath.relative_to(resolved_root).as_posix()] = (finfo.st_size, digest.hexdigest())
    return hashes, dirs_seen


def _repo_snapshot_state(repo_root: Path) -> tuple:
    status_out = _run_git_sync(repo_root, "status", "--porcelain").stdout
    head_sym = _run_git_sync(repo_root, "symbolic-ref", "-q", "HEAD", check=False).stdout.strip()
    head_sha = _run_git_sync(repo_root, "rev-parse", "--verify", "HEAD").stdout.strip()
    index_digest = _file_digest(repo_root / ".git" / "index")
    write_tree = _run_git_sync(repo_root, "write-tree").stdout.strip()
    show_ref = _run_git_sync(repo_root, "show-ref", check=False).stdout
    tree = _tree_state(repo_root)
    return (status_out, head_sym, head_sha, index_digest, write_tree, show_ref, tree)


def _verify_scratch_parent(repo_root: Path, workspace: Path | None) -> Path:
    if workspace is not None:
        ws_root = workspace.resolve()
        candidate = ws_root / ".lavender" / "verify-tmp"
        anchor = ws_root
    else:
        anchor = repo_root.parent
        candidate = anchor / ".lavender-verify-tmp"
    candidate.mkdir(parents=True, exist_ok=True)
    _check_chain_no_links(anchor, candidate, allow_missing=False)
    return candidate


def _resolve_verify_argv(
    command: list[str],
    workdir: Path,
    workspace: Path | None,
    cache_dir: Path,
) -> list[str]:
    if not isinstance(command, list) or not command or any(not isinstance(p, str) or not p for p in command):
        raise ValueError("verify must be a list of non-empty string argv lists")
    head = command[0]
    if head == "pytest":
        args = list(command[1:])
        has_cache_override = any(
            part.startswith("cache_dir=") for part in args
        )
        if not has_cache_override:
            args.extend(["-o", f"cache_dir={cache_dir}"])
        return [sys.executable, "-m", "pytest", *args]
    if not head.lower().endswith(".py"):
        raise ValueError("verify argv[0] must be a .py script inside the worktree/workspace or 'pytest'")
    validated, rel = validate_relative_subpath(
        workdir, head, allow_missing=True, expect_file=False, reject_internal=True,
    )
    if _lstat_if_present(validated) is not None:
        safe_task_path(workdir, validated, allow_missing=False, expect_file=True)
        return [sys.executable, str(validated), *command[1:]]
    if workspace is not None:
        ws_script, _ = validate_relative_subpath(
            workspace, rel, allow_missing=False, expect_file=True, reject_internal=True,
        )
        return [sys.executable, str(ws_script), *command[1:]]
    raise ValueError(f"verify script not found inside worktree: {head!r}")


async def _run_verify_readonly(
    commands: list[list[str]],
    workdir: Path,
    *,
    repo_root: Path,
    commit_sha: str | None = None,
    workspace: Path | None = None,
    timeout_s: float = VERIFY_TIMEOUT_S,
) -> _VerifyOutcome:
    if not commands:
        return _VerifyOutcome(passed=True)
    if not commit_sha:
        raise WorktreeError("commit_sha is required for isolated pre-merge verify")
    scratch_parent = _verify_scratch_parent(repo_root, workspace)
    before_repo = _repo_snapshot_state(repo_root)
    before_wt_tree = _tree_state(workdir)
    env = dict(_clean_git_env())
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        with tempfile.TemporaryDirectory(prefix="verify-", dir=str(scratch_parent)) as tmp_root:
            tmp_path = Path(tmp_root)
            cache_dir = tmp_path / "cache"
            cache_dir.mkdir()
            isolated_dir = tmp_path / "tree"
            try:
                await _run_git_async(
                    repo_root, "worktree", "add", "--detach", str(isolated_dir), commit_sha, check=True,
                )
                before_iso_tree = _tree_state(isolated_dir)
                before_iso_head = _run_git_sync(isolated_dir, "rev-parse", "--verify", "HEAD").stdout.strip()
                if before_iso_head != commit_sha:
                    raise WorktreeError(f"isolated verify HEAD mismatch: {before_iso_head} != {commit_sha}")
                before_iso_status = _run_git_sync(isolated_dir, "status", "--porcelain").stdout
                raw_idx = Path(_run_git_sync(isolated_dir, "rev-parse", "--git-path", "index").stdout.strip())
                iso_index_path = raw_idx if raw_idx.is_absolute() else (isolated_dir / raw_idx)
                before_iso_index = _file_digest(iso_index_path)
                before_iso_write_tree = _run_git_sync(isolated_dir, "write-tree").stdout.strip()

                def check_side_effects() -> str | None:
                    reasons: list[str] = []
                    after_iso_tree = _tree_state(isolated_dir)
                    if after_iso_tree != before_iso_tree:
                        reasons.append("isolated copy files or directories modified")
                    if _tree_state(workdir) != before_wt_tree:
                        reasons.append("coding worktree modified during verify")
                    iso_head = _run_git_sync(isolated_dir, "rev-parse", "--verify", "HEAD").stdout.strip()
                    iso_status = _run_git_sync(isolated_dir, "status", "--porcelain").stdout
                    iso_index = _file_digest(iso_index_path)
                    iso_write_tree = _run_git_sync(isolated_dir, "write-tree").stdout.strip()
                    if (
                        iso_head != before_iso_head
                        or iso_status != before_iso_status
                        or iso_index != before_iso_index
                        or iso_write_tree != before_iso_write_tree
                    ):
                        reasons.append("isolated git state modified")
                    after_repo = _repo_snapshot_state(repo_root)
                    if after_repo != before_repo:
                        reasons.append("main repository status, HEAD, index, refs, or tree modified")
                    return "; ".join(reasons) if reasons else None

                for command in commands:
                    try:
                        argv = _resolve_verify_argv(command, isolated_dir, workspace, cache_dir)
                    except ValueError as exc:
                        return _VerifyOutcome(passed=False, error=str(exc))
                    options = {"env": env}
                    if os.name != "nt":
                        options["start_new_session"] = True
                    try:
                        process = await spawn_process(
                            *argv,
                            cwd=isolated_dir,
                            stdout=asyncio.subprocess.PIPE,
                            stderr=asyncio.subprocess.PIPE,
                            **options,
                        )
                    except Exception as exc:
                        side_effect_msg = check_side_effects()
                        if side_effect_msg:
                            return _VerifyOutcome(
                                passed=False,
                                error=f"verify must be read-only: {side_effect_msg}",
                                side_effect=True,
                            )
                        return _VerifyOutcome(passed=False, error=f"verify could not start: {argv[0]}: {exc}")

                    communicate = asyncio.ensure_future(process.communicate())
                    timed_out = False
                    try:
                        stdout, stderr = await asyncio.wait_for(asyncio.shield(communicate), timeout_s)
                    except TimeoutError:
                        timed_out = True
                        await kill_process_tree(process)
                        with suppress(Exception):
                            await communicate
                    except asyncio.CancelledError:
                        await kill_process_tree(process)
                        with suppress(Exception):
                            await communicate
                        raise
                    finally:
                        await kill_process_tree(process)

                    side_effect_msg = check_side_effects()
                    if side_effect_msg:
                        prefix = (
                            f"verify timed out ({argv[0]}) and must be read-only"
                            if timed_out
                            else "verify must be read-only"
                        )
                        return _VerifyOutcome(
                            passed=False,
                            error=f"{prefix}: {side_effect_msg}",
                            side_effect=True,
                        )
                    if timed_out:
                        return _VerifyOutcome(passed=False, error=f"verify timed out: {argv[0]}")
                    if process.returncode != 0:
                        tail = (stderr or stdout or b"").decode("utf-8", "replace").replace("\r\n", "\n")[-1000:]
                        return _VerifyOutcome(
                            passed=False,
                            error=f"verify failed ({process.returncode}): {argv[0]}\n{tail}".strip(),
                        )
                return _VerifyOutcome(passed=True)
            finally:
                await _run_git_async(
                    repo_root, "worktree", "remove", "--force", str(isolated_dir), check=False,
                )
                await _run_git_async(repo_root, "worktree", "prune", check=False)
    finally:
        with suppress(OSError):
            scratch_parent.rmdir()


def _git_identity_prefix(repo_root: Path) -> list[str]:
    args: list[str] = []
    name_proc = _run_git_sync(repo_root, "config", "--get", "user.name", check=False)
    email_proc = _run_git_sync(repo_root, "config", "--get", "user.email", check=False)
    if not name_proc.stdout.strip():
        args.extend(["-c", "user.name=Lavender"])
    if not email_proc.stdout.strip():
        args.extend(["-c", "user.email=lavender@localhost"])
    return args


def _record_blocked_conflict(
    repo: Repository,
    task: Task,
    *,
    reason: str,
    question: str,
    branch: str,
    target_branch: str,
    conflicts: tuple[str, ...],
) -> None:
    payload = {
        "task_id": task.id,
        "reason": reason,
        "question": question,
        "branch": branch,
        "target_branch": target_branch,
        "conflicts": list(conflicts),
    }
    repo.append_event(task.conversation_id, "dossier.blocked", payload, "core")
    repo.append_event(
        task.conversation_id,
        "card.inserted",
        {
            "kind": "task_blocked",
            "task_id": task.id,
            "reason": reason,
            "question": question,
            "branch": branch,
            "target_branch": target_branch,
            "conflicts": list(conflicts),
            "waiting_user": True,
            "buttons": [
                {"label": "answer", "action": "answer_task", "task_id": task.id},
                {"label": "cancel", "action": "cancel_task", "task_id": task.id},
            ],
            "button_actions": ["answer", "cancel"],
        },
        "core",
    )
    repo.update_task(task.id, status="waiting_user")


def _unblock_if_merge_blocked(repo: Repository | None, task: Task, task_id: str) -> None:
    if repo is None:
        return
    reason = dossier_block_reason(repo, task)
    if reason in _CLEARABLE_MERGE_BLOCKS:
        repo.append_event(
            task.conversation_id,
            "dossier.unblocked",
            {"task_id": task_id, "reason": reason},
            "core",
        )


async def merge(
    repo_path: str | Path,
    task: Task,
    *,
    repo: Repository | None = None,
    workspace: str | Path | None = None,
    verify: list[list[str]] | None = None,
    target_branch: str | None = None,
    handles: HandleManager | ResourceLocks | None = None,
    verify_timeout_s: float | None = None,
) -> MergeResult:
    """Serialize via ``repo:<path>`` lock, run read-only verify on isolated commit tree, merge SHA, or block."""
    task_id = validate_task_id(task)
    ws_root = Path(workspace).resolve() if workspace is not None else None
    repo_root = validate_repo_path(repo_path, workspace=ws_root)
    branch = branch_name(task_id)
    lock_key = repo_resource_key(repo_root, workspace=ws_root)

    from lavender.router.handles import HandleManager, ResourceLocks, default_resource_locks

    lock_manager: HandleManager | ResourceLocks = (
        handles if isinstance(handles, (HandleManager, ResourceLocks)) else default_resource_locks()
    )

    async with lock_manager.acquire([lock_key], owner_id=f"worktree-merge:{task_id}"):
        if not _branch_exists(repo_root, branch):
            raise WorktreeError(f"missing coding branch: {branch}")

        brief = repo.current_brief(task_id) if repo is not None else None
        wt_dir_cfg = coding_worktree_dir(brief)
        wt_path = find_worktree(repo_root, task_id, workspace=ws_root, worktree_dir=wt_dir_cfg)
        if wt_path is None:
            raise WorktreeError(f"missing coding worktree for branch: {branch}")

        resolved_target = target_branch or coding_base_branch(brief) or _current_branch(repo_root)
        if not resolved_target:
            raise WorktreeError("cannot determine target branch for merge")
        _validate_branch_ref(resolved_target)
        if not _branch_exists(repo_root, resolved_target):
            raise WorktreeError(f"missing target branch: {resolved_target}")

        _, wt_status_out, _ = await _run_git_async(wt_path, "status", "--porcelain", check=True)
        if wt_status_out.strip():
            question = (
                f"Coding worktree for '{branch}' has uncommitted changes before merging into "
                f"'{resolved_target}'. Should I wait for you to commit or discard them?"
            )
            if repo is not None:
                _record_blocked_conflict(
                    repo,
                    task,
                    reason="dirty_worktree",
                    question=question,
                    branch=branch,
                    target_branch=resolved_target,
                    conflicts=(),
                )
            return MergeResult(
                merged=False,
                task_id=task_id,
                repo_path=repo_root,
                worktree_path=wt_path,
                branch=branch,
                target_branch=resolved_target,
                resource_key=lock_key,
                verify_passed=True,
                conflict=False,
                blocked=True,
                question=question,
                reason="dirty_worktree",
            )

        _, rev_out, _ = await _run_git_async(repo_root, "rev-parse", "--verify", f"refs/heads/{branch}")
        verified_sha = rev_out.strip()

        verify_cmds = list(verify) if verify is not None else (list(brief.verify) if brief is not None else [])
        timeout_s = verify_timeout_s if verify_timeout_s is not None else VERIFY_TIMEOUT_S

        verify_outcome = await _run_verify_readonly(
            verify_cmds,
            wt_path,
            repo_root=repo_root,
            commit_sha=verified_sha,
            workspace=ws_root,
            timeout_s=timeout_s,
        )
        if not verify_outcome.passed:
            reason = verify_outcome.error or "verify failed"
            if repo is not None:
                repo.append_event(
                    task.conversation_id,
                    "worktree.verify_failed",
                    {
                        "task_id": task_id,
                        "branch": branch,
                        "target_branch": resolved_target,
                        "reason": reason,
                        "side_effect": verify_outcome.side_effect,
                    },
                    "core",
                )
            if verify_outcome.side_effect:
                question = (
                    f"Read-only verify for '{branch}' produced side effects ({reason}). "
                    "Should we update the verify script or discard those changes?"
                )
                if repo is not None:
                    _record_blocked_conflict(
                        repo,
                        task,
                        reason="verify_side_effect",
                        question=question,
                        branch=branch,
                        target_branch=resolved_target,
                        conflicts=(),
                    )
                return MergeResult(
                    merged=False,
                    task_id=task_id,
                    repo_path=repo_root,
                    worktree_path=wt_path,
                    branch=branch,
                    target_branch=resolved_target,
                    resource_key=lock_key,
                    verify_passed=False,
                    blocked=True,
                    question=question,
                    reason=reason,
                )
            return MergeResult(
                merged=False,
                task_id=task_id,
                repo_path=repo_root,
                worktree_path=wt_path,
                branch=branch,
                target_branch=resolved_target,
                resource_key=lock_key,
                verify_passed=False,
                reason=reason,
            )

        status_proc = await _run_git_async(repo_root, "status", "--porcelain", check=True)
        if status_proc[1].strip():
            question = (
                f"Target repository has uncommitted changes before merging '{branch}' into "
                f"'{resolved_target}'. Should I wait for you to commit or stash them?"
            )
            if repo is not None:
                _record_blocked_conflict(
                    repo,
                    task,
                    reason="dirty_target_repo",
                    question=question,
                    branch=branch,
                    target_branch=resolved_target,
                    conflicts=(),
                )
            return MergeResult(
                merged=False,
                task_id=task_id,
                repo_path=repo_root,
                worktree_path=wt_path,
                branch=branch,
                target_branch=resolved_target,
                resource_key=lock_key,
                verify_passed=True,
                conflict=False,
                blocked=True,
                question=question,
                reason="dirty_target_repo",
            )

        current = _current_branch(repo_root)
        if current != resolved_target:
            code, _, err = await _run_git_async(repo_root, "checkout", resolved_target, check=False)
            if code != 0:
                raise WorktreeError(f"could not checkout {resolved_target} cleanly: {err.strip()}")

        ancestor_code, _, _ = await _run_git_async(
            repo_root,
            "merge-base",
            "--is-ancestor",
            verified_sha,
            f"refs/heads/{resolved_target}",
            check=False,
        )
        if ancestor_code == 0:
            _, sha_out, _ = await _run_git_async(repo_root, "rev-parse", f"refs/heads/{resolved_target}")
            _unblock_if_merge_blocked(repo, task, task_id)
            return MergeResult(
                merged=True,
                task_id=task_id,
                repo_path=repo_root,
                worktree_path=wt_path,
                branch=branch,
                target_branch=resolved_target,
                resource_key=lock_key,
                commit_sha=sha_out.strip(),
                already_merged=True,
                verify_passed=True,
            )

        id_args = _git_identity_prefix(repo_root)
        merge_code, merge_out, merge_err = await _run_git_async(
            repo_root,
            *id_args,
            "merge",
            "--no-ff",
            "-m",
            f"Merge branch '{branch}' into {resolved_target}",
            verified_sha,
            check=False,
        )
        if merge_code == 0:
            _, sha_out, _ = await _run_git_async(repo_root, "rev-parse", "HEAD")
            sha = sha_out.strip()
            _unblock_if_merge_blocked(repo, task, task_id)
            if repo is not None:
                repo.append_event(
                    task.conversation_id,
                    "worktree.merged",
                    {
                        "task_id": task_id,
                        "branch": branch,
                        "target_branch": resolved_target,
                        "commit_sha": sha,
                        "verified_sha": verified_sha,
                        "resource_key": lock_key,
                    },
                    "core",
                )
            return MergeResult(
                merged=True,
                task_id=task_id,
                repo_path=repo_root,
                worktree_path=wt_path,
                branch=branch,
                target_branch=resolved_target,
                resource_key=lock_key,
                commit_sha=sha,
                verify_passed=True,
            )

        diff_code, unmerged_out, _ = await _run_git_async(
            repo_root, "diff", "--name-only", "--diff-filter=U", check=False,
        )
        conflicts = tuple(line.strip() for line in unmerged_out.splitlines() if line.strip()) if diff_code == 0 else ()
        merge_head = repo_root / ".git" / "MERGE_HEAD"
        is_conflict = bool(conflicts) or "CONFLICT" in merge_out or "CONFLICT" in merge_err or merge_head.exists()
        if merge_head.exists() or is_conflict:
            abort_code, abort_out, abort_err = await _run_git_async(repo_root, "merge", "--abort", check=False)
            if abort_code != 0 or merge_head.exists():
                abort_detail = (abort_err or abort_out).strip() or f"exit {abort_code}"
                question = (
                    f"Automatic 'git merge --abort' failed while aborting merge of '{branch}' into "
                    f"'{resolved_target}' ({abort_detail}). Please inspect the target repository."
                )
                if repo is not None:
                    _record_blocked_conflict(
                        repo,
                        task,
                        reason="merge_abort_failed",
                        question=question,
                        branch=branch,
                        target_branch=resolved_target,
                        conflicts=conflicts,
                    )
                raise WorktreeError(
                    f"git merge --abort failed ({abort_code}, MERGE_HEAD={merge_head.exists()}): {abort_detail}"
                )

        if is_conflict:
            files_desc = ", ".join(conflicts) if conflicts else "repository files"
            question = (
                f"Merge conflict merging '{branch}' into '{resolved_target}' in {files_desc}. "
                "How should we resolve this conflict?"
            )
            if repo is not None:
                _record_blocked_conflict(
                    repo,
                    task,
                    reason="merge_conflict",
                    question=question,
                    branch=branch,
                    target_branch=resolved_target,
                    conflicts=conflicts,
                )
            return MergeResult(
                merged=False,
                task_id=task_id,
                repo_path=repo_root,
                worktree_path=wt_path,
                branch=branch,
                target_branch=resolved_target,
                resource_key=lock_key,
                verify_passed=True,
                conflict=True,
                blocked=True,
                conflicts=conflicts,
                question=question,
                reason="merge_conflict",
            )

        detail = (merge_err or merge_out).strip()
        raise WorktreeError(f"git merge {branch} failed: {detail}")
