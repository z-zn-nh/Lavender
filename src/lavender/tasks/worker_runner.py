"""Run one external Worker per Run, with acceptance, rollback and retries."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from typing import TYPE_CHECKING
from uuid import uuid4

from pydantic import ValidationError

from lavender import constants
from lavender.constants import (
    DEFAULT_WORKER_ARGV, HEARTBEAT_S, MAX_RETRIES, RESULT_SUMMARY_LIMIT,
    VERIFY_TIMEOUT_S,
)
from lavender.db import Repository
from lavender.model import ChatRequest, ModelClient
from lavender.model.budget import BudgetBlocked
from lavender.model.openai_compat import MODEL_ENV_VARS, ModelError, OpenAICompatClient
from lavender.model.rate_limit import ProviderWaitCancelled, TaskUsagePaused
from lavender.artifacts import public_artifacts
from lavender.redaction import redact, redact_line, redact_output
from lavender.models import (
    Approval, Brief, Budget, DeliveredReport, FailedReport, Message, ProgressEvent, Result, Run,
    SideEffect, SideEffectEvent, StuckReport, Task, Ticket, Usage, UsageEvent,
    worker_event_adapter,
)
from lavender.models.common import Permissions, utcnow
from lavender.models.worker import (
    AdapterAttempt, DelegateEvent, PiProviderEvent, PiSessionEvent, PiSubscriptionEvent, WorkerModelCall, WorkerModelReply,
)
from lavender.tasks.thread_backends import CLAUDE, CODEX, GEMINI, LIVE_THREAD_BACKENDS, THREAD_BACKENDS
from lavender.worker import claude_cli, codex_app_server, gemini_acp
from lavender.worker import external, pi_rpc
from lavender.worker.cli import load_model
from lavender.worker.loop import TOOLS as BUILTIN_TOOLS
from lavender.worker.pi_rotation import rotation_policy, token_estimate
from lavender.worker.pi_subscription import subscription_from_env
from lavender.worker.watchdog import PiWatchdog, PiWatchdogFrame

from .adapter_usage import AdapterRouteBlocked, AdapterUsage
from .delegate import (
    OUTLINE_TOOL, DelegationError, delegate_tasks, on_child_finished, outline_approval,
    outsourcing_approval, user_approved,
)
from .runner import KILL_TIMEOUT_S, LEASE_GRACE_S, ScriptRunner
from .processes import spawn_process
from .snapshots import (
    _lstat_if_present, archive_pi_sessions, delete_snapshot, draft_matches_snapshot, is_link_or_reparse,
    rollback_directory, rmtree_writable, safe_task_path, set_readonly, set_writable,
    snapshot_directory, validate_relative_subpath, walk_plain_files, walk_plain_tree,
)
from .cooldown_actions import is_paid, paid_run_authorized
from .pi_lifecycle import (
    PiDispatch, fallback_note, handoff_from_pi, pi_brief, pi_owner_unconfirmed, prior_run, session_dir,
    thread_permissions, unread_facts,
)
from .runtime_state import cleanup_cli_state
from .subscriptions import SubscriptionLedger
from .workspace_delivery import run_paths
from .worker_registry import worker_budget, worker_for_task
from .worktree import (
    capture_base_commit, coding_base_branch, coding_config, coding_repo_path, coding_worktree_dir,
    merge as merge_coding_worktree, prepare as prepare_coding_worktree,
    require_base_commit, resolve_worktree_path, validate_existing_worktree,
)

if TYPE_CHECKING:
    from lavender.model.usage_guard import TaskUsageGuard

# How long a Worker may keep running after it closed stdout before we kill it.
EOF_GRACE_S = 1.0
WORKER_MODEL_FRAME_LIMIT = 16 * 1024 * 1024
_OUTLINE_SIDE_EFFECT_ERROR = "The outline Run must not change the draft or perform side effects"
PI_STOP_GRACE_S = pi_rpc.ABORT_TIMEOUT_S + 5.0
LOG = logging.getLogger(__name__)
_TASK_RESERVED_ROOTS = frozenset({
    "drafts", "shared", "attachments", ".lavender", "snapshots", ".failed_runs", ".lavender-cli-tmp",
})
_TASK_SNAPSHOT_IGNORE = frozenset({"shared", "drafts"})
_WORKTREE_SNAPSHOT_IGNORE = frozenset({".git"})
_ATTACHMENTS_IGNORE = frozenset({"attachments"})
_SAFE_ATTACHMENT_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_HARD_FAIL_EVENT_KINDS = frozenset({
    "run.failed", "background.failed", "run.cancelled", "pi.owner_unconfirmed",
})


def _staged_attachment_rel(attachment_id: str, filename: str) -> tuple[str, str]:
    safe_name = Path(filename.replace("\\", "/")).name.strip(". ") or "attachment.bin"
    return safe_name, f"attachments/{attachment_id}/{safe_name}"


def _plain_file(info: os.stat_result) -> bool:
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and not getattr(info, "st_file_attributes", 0) & 0x400)


def _open_nofollow_plain_read(
    path: Path, *, expected_stat: os.stat_result | None = None,
) -> tuple[int, os.stat_result]:
    linfo = path.lstat()
    if not _plain_file(linfo):
        raise ValueError(f"refusing non-regular or linked file: {path}")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        finfo = os.fstat(fd)
        if not _plain_file(finfo) or not os.path.samestat(linfo, finfo):
            raise ValueError(f"file changed or unsafe after open: {path}")
        if expected_stat is not None and not os.path.samestat(expected_stat, finfo):
            raise ValueError(f"file identity changed before open: {path}")
        return fd, finfo
    except Exception:
        os.close(fd)
        raise


def _sha256_file(path: Path) -> str:
    fd, _ = _open_nofollow_plain_read(path)
    digest = hashlib.sha256()
    try:
        while True:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                break
            digest.update(chunk)
    finally:
        os.close(fd)
    return digest.hexdigest()


def _unlink_temp(path: Path) -> None:
    info = _lstat_if_present(path)
    if info is not None:
        set_writable(path)
        path.unlink()


def _stream_nofollow_to_temp(
    src_path: Path, expected_stat: os.stat_result | None, tmp_path: Path,
) -> tuple[str, int]:
    src_fd, _ = _open_nofollow_plain_read(src_path, expected_stat=expected_stat)
    tmp_flags = (
        os.O_WRONLY | os.O_CREAT | os.O_EXCL
        | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    )
    tmp_fd: int | None = None
    digest = hashlib.sha256()
    total_bytes = 0
    try:
        tmp_fd = os.open(tmp_path, tmp_flags, stat.S_IREAD | stat.S_IWRITE)
        while True:
            chunk = os.read(src_fd, 1 << 16)
            if not chunk:
                break
            digest.update(chunk)
            view = memoryview(chunk)
            while view:
                written = os.write(tmp_fd, view)
                if written <= 0:
                    raise OSError(f"short write staging artifact: {tmp_path}")
                view = view[written:]
            total_bytes += len(chunk)
    finally:
        os.close(src_fd)
        if tmp_fd is not None:
            os.close(tmp_fd)
    return digest.hexdigest(), total_bytes


def _uses_task_root(
    repo: Repository,
    task: Task,
    brief: Brief | None,
    run: Run | None = None,
    *,
    allow_pi: bool = True,
) -> bool:
    if brief is None:
        return True
    if allow_pi and pi_brief(brief):
        return True
    if brief.context.get("cooldown_handoff"):
        return True
    if allow_pi:
        runs = repo.list(Run, task_id=task.id)
        if run is not None:
            prior_runs: list[Run] = []
            for item in runs:
                if item.id == run.id:
                    break
                prior_runs.append(item)
        else:
            prior_runs = runs
        clean = [item for item in prior_runs if item.status in {"stuck", "delivered"}]
        if clean and pi_brief(repo.get(Brief, clean[-1].brief_id)):
            return True
    return False


def _is_coding_task(task: Task, brief: Brief | None) -> bool:
    return task.kind != "background" and coding_repo_path(brief) is not None


def _coding_auto_merge(brief: Brief | None) -> bool:
    cfg = coding_config(brief)
    return bool(cfg and cfg.get("auto_merge") is True)


def _authoritative_workdir(
    repo: Repository,
    workspace: Path,
    task: Task,
    brief: Brief | None,
    run: Run | None = None,
    *,
    allow_pi: bool = True,
) -> Path:
    task_dir = workspace / "tasks" / task.id
    value = brief.context.get("workdir") if brief is not None else None
    if isinstance(value, str) and value:
        path = Path(value)
        if not path.is_absolute():
            path = workspace / path
        resolved = path.resolve()
        if not resolved.is_relative_to(workspace.resolve()):
            raise ValueError("background workdir must stay inside the workspace")
        return resolved
    coding_repo = coding_repo_path(brief) if task.kind != "background" else None
    if coding_repo is not None:
        return resolve_worktree_path(
            coding_repo,
            task,
            workspace=workspace,
            worktree_dir=coding_worktree_dir(brief),
        )
    if run is not None and task.kind != "background" and not _uses_task_root(
        repo, task, brief, run, allow_pi=allow_pi,
    ):
        candidate = task_dir / "drafts" / run.id
        safe_task_path(workspace, candidate, allow_missing=True)
        return candidate
    return task_dir


@dataclass
class _StagedPromotion:
    promoted: list[dict]
    hashes: dict[str, str]
    events: list
    _commit_fn: Callable[[], None]
    _rollback_fn: Callable[[], None]
    _finalized: bool = False

    def commit(self) -> None:
        if self._finalized:
            return
        self._commit_fn()
        self._finalized = True

    def rollback(self) -> None:
        if self._finalized:
            return
        try:
            self._rollback_fn()
        finally:
            self._finalized = True


def _promote_artifacts(
    repo: Repository,
    workspace: str | Path,
    task: Task,
    run: Run,
    artifacts: list[str] | None = None,
    *,
    source_dir: str | Path | None = None,
    allow_running_admission: bool = False,
    destination_parent: Task | None = None,
) -> _StagedPromotion | None:
    """Validate and stage artifacts for W4g delivery or re-export to a Lead's shared/."""
    stored_run = repo.get(Run, run.id)
    if run.task_id != task.id or stored_run.task_id != task.id:
        raise ValueError("run does not belong to task")
    if allow_running_admission:
        if stored_run.status != "running":
            return None
    elif run.status != "delivered" or stored_run.status != "delivered":
        return None
    events = repo.events(conversation_id=task.conversation_id)
    if any(
        event.kind in _HARD_FAIL_EVENT_KINDS and event.payload.get("run_id") == run.id
        for event in events
    ):
        return None
    if pi_owner_unconfirmed(repo, task, events=events):
        return None
    if destination_parent is not None:
        if (allow_running_admission or source_dir is not None
                or task.parent_task_id != destination_parent.id
                or task.conversation_id != destination_parent.conversation_id):
            raise ValueError("invalid delegated promotion source or destination")
        if (pi_owner_unconfirmed(repo, destination_parent, events=events)
                or repo.list(Run, task_id=destination_parent.id, status="running")):
            return None

    if artifacts is None:
        results = [item for item in repo.list(Result, task_id=task.id) if item.run_id == run.id]
        artifacts = list(results[-1].artifacts) if results else []
    if not artifacts:
        return _StagedPromotion([], {}, events, lambda: None, lambda: None)

    workspace_root = Path(workspace).resolve()
    task_dir = workspace_root / "tasks" / task.id
    safe_task_path(workspace_root, task_dir)
    brief = repo.get(Brief, stored_run.brief_id)
    coding_repo = (coding_repo_path(brief)
                   if task.kind != "background" and destination_parent is None else None)
    if destination_parent is not None:
        resolved_source = task_dir / "shared"
    elif source_dir is not None:
        resolved_source = Path(source_dir)
        if not resolved_source.is_absolute():
            resolved_source = workspace_root / resolved_source
    else:
        resolved_source = _authoritative_workdir(
            repo, workspace_root, task, brief, stored_run, allow_pi=True,
        )
    if coding_repo is not None:
        resolved_source = validate_existing_worktree(
            coding_repo,
            task,
            resolved_source,
            workspace=workspace_root,
            worktree_dir=coding_worktree_dir(brief),
        )
    else:
        safe_task_path(task_dir, resolved_source, allow_missing=False, expect_file=False)

    target_dir = (task_dir if destination_parent is None
                  else workspace_root / "tasks" / destination_parent.id)
    safe_task_path(workspace_root, target_dir, allow_missing=destination_parent is not None)
    shared_dir = target_dir / "shared"
    safe_task_path(target_dir, shared_dir, allow_missing=True, expect_file=False)
    shared_info = _lstat_if_present(shared_dir)
    if shared_info is not None and not stat.S_ISDIR(shared_info.st_mode):
        raise ValueError(f"unsafe non-directory shared/: {shared_dir}")

    # Stage 1: Fully plan and validate every source and target before touching disk.
    planned: list[tuple[str, Path, os.stat_result, Path]] = []
    seen: set[str] = set()
    for raw in artifacts:
        src_path, rel = validate_relative_subpath(
            resolved_source, raw, allow_missing=False, expect_file=True, reject_internal=True,
        )
        if coding_repo is not None and any(
            part.split(":", 1)[0].rstrip(" .").casefold() == ".git"
            for part in rel.split("/")
        ):
            raise ValueError(f"refusing git metadata artifact: {raw!r}")
        src_lstat = src_path.lstat()
        if not _plain_file(src_lstat):
            raise ValueError(f"unsafe source artifact: {src_path}")
        dest_rel = rel if destination_parent is None else f"delegates/{task.id}/{rel}"
        dest_path, clean_rel = validate_relative_subpath(
            shared_dir, dest_rel, allow_missing=True, expect_file=False, reject_internal=True,
        )
        dest_info = _lstat_if_present(dest_path)
        if dest_info is not None and not _plain_file(dest_info):
            raise ValueError(f"refusing to overwrite unsafe shared target: {dest_path}")
        if clean_rel not in seen:
            seen.add(clean_rel)
            planned.append((clean_rel, src_path, src_lstat, dest_path))

    seen_parts = [tuple(item[0].split("/")) for item in planned]
    for i, parts_a in enumerate(seen_parts):
        for j, parts_b in enumerate(seen_parts):
            if i != j and len(parts_a) < len(parts_b) and parts_b[:len(parts_a)] == parts_a:
                raise ValueError(
                    f"conflicting artifact paths: {'/'.join(parts_a)} and {'/'.join(parts_b)}"
                )

    created_dirs: list[Path] = []
    tmp_files: list[Path] = []
    bak_files: list[Path] = []
    committed: list[tuple[Path, Path | None]] = []
    rollback_errors: list[str] = []
    preserved_baks: set[Path] = set()

    def _ensure_dir_tracked(directory: Path) -> None:
        missing: list[Path] = []
        cursor = directory
        while True:
            info = _lstat_if_present(cursor)
            if info is not None:
                if not stat.S_ISDIR(info.st_mode) or is_link_or_reparse(info):
                    raise ValueError(f"unsafe directory in shared/: {cursor}")
                break
            missing.append(cursor)
            if cursor == target_dir:
                break
            cursor = cursor.parent
        for folder in reversed(missing):
            folder.mkdir()
            created_dirs.append(folder)

    def _rollback_batch(cause: Exception | None = None) -> None:
        for dest_path, bak_path in reversed(committed):
            try:
                if bak_path is not None:
                    if _lstat_if_present(bak_path) is None:
                        rollback_errors.append(f"{dest_path}: missing backup {bak_path}")
                        continue
                    if os.name == "nt" and _lstat_if_present(dest_path) is not None:
                        set_writable(dest_path)
                    os.replace(bak_path, dest_path)
                    set_readonly(dest_path)
                elif _lstat_if_present(dest_path) is not None:
                    set_writable(dest_path)
                    dest_path.unlink()
            except Exception as rb_exc:
                rollback_errors.append(f"{dest_path}: {rb_exc}")
                if bak_path is not None:
                    preserved_baks.add(bak_path)
        for tmp_path in tmp_files:
            with suppress(OSError, ValueError):
                _unlink_temp(tmp_path)
        for bak_path in bak_files:
            if bak_path in preserved_baks:
                continue
            with suppress(OSError, ValueError):
                _unlink_temp(bak_path)
        for folder in reversed(created_dirs):
            with suppress(OSError):
                folder.rmdir()
        if rollback_errors:
            detail = "; ".join(rollback_errors)
            if cause is not None:
                raise OSError(f"{cause}; shared rollback incomplete: {detail}") from cause
            raise OSError(f"shared rollback incomplete: {detail}")

    def _commit_batch() -> None:
        for bak_path in bak_files:
            with suppress(OSError, ValueError):
                _unlink_temp(bak_path)

    # Stage 2: Open each source once (O_NOFOLLOW + fstat + samestat), stream-hash to same-dir temp.
    # Stage 3: Atomically swap via os.replace; any mid-batch failure rolls back the whole batch.
    staged: list[tuple[str, Path, Path, str, int]] = []
    promoted: list[dict] = []
    hashes: dict[str, str] = {}
    try:
        _ensure_dir_tracked(shared_dir)
        safe_task_path(target_dir, shared_dir, allow_missing=False, expect_file=False)

        for clean_rel, src_path, src_lstat, dest_path in planned:
            _ensure_dir_tracked(dest_path.parent)
            safe_task_path(shared_dir, dest_path, allow_missing=True, expect_file=False)
            dest_info = _lstat_if_present(dest_path)
            if dest_info is not None and not _plain_file(dest_info):
                raise ValueError(f"refusing to overwrite unsafe shared target: {dest_path}")
            tmp_path = dest_path.parent / f".promote-{uuid4().hex}.tmp"
            tmp_files.append(tmp_path)
            digest_hex, total_bytes = _stream_nofollow_to_temp(src_path, src_lstat, tmp_path)
            set_readonly(tmp_path)
            staged.append((clean_rel, dest_path, tmp_path, digest_hex, total_bytes))

        for clean_rel, dest_path, tmp_path, digest_hex, total_bytes in staged:
            safe_task_path(shared_dir, dest_path, allow_missing=True, expect_file=False)
            dest_info = _lstat_if_present(dest_path)
            bak_path: Path | None = None
            made_writable = False
            if dest_info is not None:
                if not _plain_file(dest_info):
                    raise ValueError(f"refusing to overwrite unsafe shared file: {dest_path}")
                if _sha256_file(dest_path) == digest_hex:
                    set_readonly(dest_path)
                    _unlink_temp(tmp_path)
                    promoted.append({"path": clean_rel, "sha256": digest_hex, "size": total_bytes})
                    hashes[clean_rel] = digest_hex
                    continue
                bak_path = dest_path.parent / f".promote-bak-{uuid4().hex}.tmp"
                bak_files.append(bak_path)
                _stream_nofollow_to_temp(dest_path, dest_info, bak_path)
                if os.name == "nt":
                    set_writable(dest_path)
                    made_writable = True
            try:
                os.replace(tmp_path, dest_path)
            except Exception:
                if made_writable:
                    try:
                        set_readonly(dest_path)
                    except Exception as ro_exc:
                        rollback_errors.append(f"{dest_path}: {ro_exc}")
                        if bak_path is not None:
                            preserved_baks.add(bak_path)
                raise
            committed.append((dest_path, bak_path))
            set_readonly(dest_path)
            promoted.append({"path": clean_rel, "sha256": digest_hex, "size": total_bytes})
            hashes[clean_rel] = digest_hex
    except Exception as exc:
        _rollback_batch(exc)
        raise

    return _StagedPromotion(
        promoted=promoted,
        hashes=hashes,
        events=events,
        _commit_fn=_commit_batch,
        _rollback_fn=_rollback_batch,
    )


def _emit_shared_promoted(
    repo: Repository,
    task: Task,
    run: Run,
    promoted: list[dict],
    hashes: dict[str, str],
    events: list,
    *,
    child_task_id: str | None = None,
) -> None:
    if not promoted:
        return
    payload = {
        "task_id": task.id,
        "run_id": run.id,
        "files": promoted,
        "hashes": hashes,
        **({"child_task_id": child_task_id} if child_task_id is not None else {}),
    }
    already_emitted = any(
        event.kind == "shared.promoted"
        and event.trust == "core"
        and event.payload.get("task_id") == task.id
        and event.payload.get("run_id") == run.id
        and event.payload.get("hashes") == hashes
        for event in events
    )
    if not already_emitted:
        repo.append_event(task.conversation_id, "shared.promoted", payload, "core")


def promote(
    repo: Repository,
    workspace: str | Path,
    task: Task,
    run: Run,
    artifacts: list[str] | None = None,
    *,
    source_dir: str | Path | None = None,
) -> list[dict]:
    """Promote accepted Run artifacts into read-only task shared/ and record hashes (trust=core)."""
    staged = _promote_artifacts(
        repo, workspace, task, run, artifacts,
        source_dir=source_dir, allow_running_admission=False,
    )
    if staged is None:
        return []
    staged.commit()
    _emit_shared_promoted(repo, task, run, staged.promoted, staged.hashes, staged.events)
    return staged.promoted


def _worker_kind(brief: Brief | None) -> str | None:
    worker = brief.context.get("worker") if brief is not None else None
    kind = worker.get("kind") if isinstance(worker, dict) else None
    return kind if isinstance(kind, str) else None


def external_adapter(brief: Brief | None) -> tuple[str, external.Adapter] | None:
    if _worker_kind(brief) != "external":
        return None
    name = brief.context["worker"].get("cli")
    configured = external.registry()
    if not isinstance(name, str) or name not in configured:
        raise ValueError(f"Unknown external adapter {name!r}")
    return name, configured[name]


def external_queues_tune(brief: Brief | None) -> bool:
    try:
        adapter = external_adapter(brief)
        return adapter is not None and not adapter[1].supports_steer
    except ValueError:
        return False


@dataclass(frozen=True)
class _ExternalSubscription:
    name: str

    @property
    def identity(self):
        return ["external", self.name]


def worker_capabilities(kind: str):
    """Return immutable advertised capabilities, or None if unadvertised."""
    if kind == CODEX:
        return codex_app_server.CAPABILITIES
    if kind == CLAUDE:
        return claude_cli.CAPABILITIES
    if kind == GEMINI:
        return gemini_acp.CAPABILITIES
    return pi_rpc.CAPABILITIES if kind == "pi_rpc" else None


class LiveThreadDispatch:
    """Bind bridge requests to Core's owning Run; never replay a submitted turn."""

    def __init__(self, repo, task, run, brief, thread):
        self.repo, self.run = repo, run
        self.adapter = thread["adapter"]
        self.claude = self.adapter == CLAUDE
        self.gemini = self.adapter == GEMINI
        self.label = {CLAUDE: "Claude", CODEX: "Codex", GEMINI: "Gemini"}[self.adapter]
        self.prefix = self.label.lower() + "_"
        self.session_id = thread["session_id"]
        _, self.cursor, facts, self.feedback_ids = unread_facts(repo, task)
        prompt = brief.goal
        if facts:
            prompt = (f"Thread goal: {brief.goal}\nNew inbox facts (with provenance):\n"
                      + json.dumps(facts, ensure_ascii=False))
        for queued in repo.thread_queued_inputs(task, run.id):
            prompt += "\n" + ("User" if queued.get("speaker", "user") == "user" else "R") + \
                      " follow-up for this turn:\n" + queued["text"]
        self.context = {self.prefix + "session_id": self.session_id, self.prefix + "prompt": prompt}
        self.submitted = False
        self.reserved_id: str | None = None
        self.session_confirmed = False
        self.pending: dict[str, str] = {}

    def handle(self, frame, control):
        kind = frame.get("type") if isinstance(frame, dict) else None
        if not isinstance(kind, str) or not kind.startswith(self.prefix):
            return False
        kind = kind.removeprefix(self.prefix)
        if kind == "ready":
            control.mark_ready()
        elif kind == "submit":
            session = frame.get("session_id")
            if self.submitted or not isinstance(session, str) or not session or (
                    self.session_id is not None and self.session_id != session):
                raise ValueError("Unexpected session binding")
            if control.stop_deadline is None:
                if self.adapter == CODEX:
                    self.repo.record_thread_session(self.run.id, session, fresh=self.session_id is None)
                    self.session_confirmed = True
                elif self.gemini:
                    if frame.get("session_confirmed") is not True:
                        raise ValueError("Gemini session was not confirmed before submission")
                    self.session_confirmed = True
                self.reserved_id = session
                self.repo.record_thread_submission(self.run.id, self.cursor, self.feedback_ids)
                self.submitted = True
                control.append({"cmd": "submitted"})
        elif kind == "live_session" and self.claude:
            if control.stop_deadline is not None:
                return True
            session = frame.get("session_id")
            if not self.submitted or self.session_confirmed or session != self.reserved_id:
                raise ValueError("Unexpected Claude session confirmation")
            self.session_confirmed = True
        elif kind == "session_persisted" and (self.claude or self.gemini):
            if control.stop_deadline is not None:
                return True
            session = frame.get("session_id")
            if not self.session_confirmed or self.session_id is not None or session != self.reserved_id:
                raise ValueError(f"Unexpected {self.label} persisted session")
            self.repo.record_thread_session(self.run.id, session, fresh=True)
            self.session_id = session
        elif kind == "session_missing" and self.gemini:
            session = frame.get("session_id")
            if self.session_confirmed or not self.session_id or session != self.session_id:
                raise ValueError("Unexpected Gemini session loss")
            self.repo.clear_missing_thread_session(self.run.id, session, adapter=GEMINI)
            self.session_id = None
        elif kind == "session_missing" and self.claude:
            session = frame.get("session_id")
            if self.session_confirmed or not self.session_id or session != self.session_id:
                raise ValueError("Unexpected Claude session loss")
            self.repo.clear_missing_claude_session(self.run.id, session)
            self.session_id = None
        elif kind == "approval":
            if control.stop_deadline is not None:
                return True
            token = frame.get("token")
            if (not self.session_confirmed or not isinstance(token, str) or token in self.pending
                    or frame.get("tool_name") not in ({"read_file"} if self.claude else {"read_file", "run_command"})):
                raise ValueError("Invalid live approval request")
            approval = self.repo.create_live_thread_approval(self.run.id, StuckReport(
                question=frame["question"], need="permission", tool_name=frame["tool_name"],
                arguments=frame["arguments"],
            ))
            self.pending[token] = approval.id
        elif self.adapter == CODEX and kind == "steer_ready":
            if self.submitted and control.stop_deadline is None:
                control.accepting_steers = True
        elif self.adapter == CODEX and kind == "steer_result":
            steer_id = frame.get("steer_id")
            if not isinstance(steer_id, str) or steer_id not in control.steers:
                raise ValueError("Unexpected Codex steer result")
            del control.steers[steer_id]
            task = self.repo.get(Task, self.run.task_id)
            self.repo.append_event(task.conversation_id, "thread.steer_result", {
                "task_id": task.id, "run_id": self.run.id, "steer_id": steer_id,
                "accepted": frame.get("accepted") is True,
            })
        elif kind == "approval_resolved":
            token = frame.get("token")
            if isinstance(token, str) and (approval_id := self.pending.pop(token, None)) is not None:
                self.repo.withdraw_live_thread_approval(self.run.id, approval_id)
        elif kind == "poll":
            if control.stop_deadline is None:
                for token, approval_id in list(self.pending.items()):
                    approval = self.repo.get(Approval, approval_id)
                    if approval.status == "pending":
                        continue
                    receipt = self.repo.approval_decision_metadata(approval_id)
                    trusted = receipt["decided_by"] == "user" or (
                        receipt["decided_by"] == "router_on_behalf" and receipt["consumed_at"] is not None)
                    control.append({"cmd": "approval", "token": token,
                                    "approved": trusted and approval.status == "approved"})
                    del self.pending[token]
        else:
            return False
        return True


class _PiControl:
    def __init__(self, workdir: Path, *, run_id: str | None = None):
        self.run_id = run_id
        self.steers: dict[str, str] = {}
        self.policy_kill: str | None = None
        self.path = workdir / pi_rpc.CONTROL_PATH
        self.path.parent.mkdir(exist_ok=True)
        folder = self.path.parent.lstat()
        if not stat.S_ISDIR(folder.st_mode) or getattr(folder, "st_file_attributes", 0) & 0x400:
            raise ValueError("Pi control directory must not be a link or reparse point")
        try:
            with self.path.open("xb"):
                pass
        except FileExistsError:
            pass
        self.identity = self.path.lstat()
        if not _plain_file(self.identity):
            raise ValueError("Pi control file must be a regular, unlinked file")
        self.ready = False
        self.accepting_steers = True
        self.pending: list[dict] = []
        self.stop_deadline: float | None = None
        self.stopping = asyncio.Event()
        self.clock: asyncio.Timeout | None = None
        self.clock_limit: float | None = None

    def append(self, command: dict) -> None:
        if not self.ready:
            self.pending.append(command)
            return
        data = json.dumps(command, separators=(",", ":")).encode("utf-8") + b"\n"
        # Do not create a file after worker launch or write to a replaced target.
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | getattr(os, "O_BINARY", 0)
                     | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        try:
            info = os.fstat(fd)
            if not _plain_file(info) or not os.path.samestat(self.identity, info):
                raise OSError("Pi control file was replaced")
            if os.write(fd, data) != len(data):
                raise OSError("short append to Pi control file")
        finally:
            os.close(fd)

    def try_append(self, command: dict) -> bool:
        try:
            self.append(command)
        except OSError as exc:
            LOG.warning("Could not append Pi %s control: %s", command["cmd"], redact(str(exc)))
            return False
        return True

    def mark_ready(self) -> None:
        self.ready = True
        pending, self.pending = self.pending, []
        for command in pending:
            self.try_append(command)

    def stop(self) -> None:
        if self.stop_deadline is not None:
            return
        self.stop_deadline = asyncio.get_running_loop().time() + PI_STOP_GRACE_S
        self.stopping.set()
        if self.clock is not None:
            self.clock.reschedule(self._stop_wait_deadline(self.clock_limit))
        self.pending.clear()  # A stop supersedes all not-yet-forwarded steer commands.
        self.try_append({"cmd": "stop"})

    def _stop_wait_deadline(self, limit: float | None) -> float:
        assert self.stop_deadline is not None
        return self.stop_deadline if limit is None else min(self.stop_deadline, limit)

    @asynccontextmanager
    async def timeout(self, seconds: float, *, extend_for_stop: bool = True):
        deadline = asyncio.get_running_loop().time() + seconds
        limit = None if extend_for_stop else deadline
        clock = asyncio.timeout_at(deadline if self.stop_deadline is None else self._stop_wait_deadline(limit))
        async with clock:
            self.clock, self.clock_limit = clock, limit
            try:
                yield
            finally:
                self.clock = self.clock_limit = None


@dataclass
class _Outcome:
    report: DeliveredReport | StuckReport | FailedReport | None = None
    error: str | None = None
    retryable: bool = True
    timed_out: bool = False
    usage: Usage = field(default_factory=Usage)
    stdout: bytes = b""
    stderr: bytes = b""
    exit_code: int | None = None
    stopped: bool = False
    finish_options: dict = field(default_factory=dict)
    rotation: str | None = None
    context_tokens: int | None = None
    attempted_delegation: bool = False
    reported_side_effect: bool = False
    outline: list[str] | None = None
    outline_invalid: bool = False
    model_block: BudgetBlocked | ProviderWaitCancelled | TaskUsagePaused | AdapterRouteBlocked | None = None
    usage_interrupted: bool = False
    planning: bool = False
    policy_reason: str | None = None


@dataclass
class _WorkerModelSession:
    model: ModelClient
    turn: int = 0
    waited_s: float = 0.0
    unreported: dict[str, Usage] = field(default_factory=dict)

    async def chat(self, call: WorkerModelCall, task: Task, run: Run, timeout: float) -> WorkerModelReply:
        if call.run_id != run.id or call.turn != self.turn + 1 or self.unreported:
            raise ValueError("out of sequence Worker model call")
        self.turn = call.turn
        # The owning Run, not a request payload, supplies attribution and the tool allowlist.
        chat = ChatRequest(phase="act", role="worker", conversation_id=task.conversation_id,
                           task_id=task.id, run_id=run.id, background=task.kind == "background",
                           messages=call.request["messages"], tool_history=call.request["tool_history"],
                           tools=BUILTIN_TOOLS)
        waited_before = self.waited_s
        loop = asyncio.get_running_loop()
        async with asyncio.timeout(timeout) as clock:
            @asynccontextmanager
            async def admission_wait():
                # Keep W4 time limits on work/transport, not on queueing or a user's decision.
                began = loop.time()
                remaining = clock.when() - began
                if remaining <= 0:
                    raise TimeoutError
                clock.reschedule(None)
                try:
                    yield
                finally:
                    self.waited_s += loop.time() - began
                    clock.reschedule(loop.time() + remaining)

            reply = WorkerModelReply(run_id=run.id, turn=call.turn)
            try:
                if isinstance(self.model, OpenAICompatClient):
                    response = await self.model.chat(chat, admission_wait=admission_wait)
                else:
                    response = await self.model.chat(chat)  # Explicit local fake script; no HTTP.
                if isinstance(self.model, OpenAICompatClient) and response.request_id is not None:
                    self.unreported[response.request_id] = response.usage
                reply.response = response.model_dump(mode="json")
            except ModelError as exc:
                reply.error, reply.retryable = str(exc), exc.retryable
        reply.waited_s = self.waited_s - waited_before
        return reply


def _permission_question(report) -> bool:
    if not isinstance(report, StuckReport):
        return False
    if report.need == "permission":
        return True
    # Only for malformed legacy approvals: require a concrete file/directory
    # access request, not a generic approval or mention of permissions.
    return report.need == "approval" and bool(re.search(
        r"(?:请(?:您|你|先)?\s*授权|(?:请(?:您|你|先)?\s*授予|缺少|没有|未获得|需要)"
        r"(?=[^\r\n。！？]{0,100}权限))"
        r"(?=[^\r\n。！？]{0,100}(?:读|写|列出|创建|修改))"
        r"(?=[^\r\n。！？]{0,100}(?:目录|文件))"
        r"|\b(?:please grant|can you grant|I (?:need|lack)|we (?:need|lack)|missing)\b"
        r"(?=[^\r\n.!?]{0,120}\b(?:read|write|list|create|edit|modify)\b)"
        r"(?=[^\r\n.!?]{0,120}\b(?:files?|director(?:y|ies)|folders?)\b)"
        r"[^\r\n.!?]{0,120}\b(?:permissions?|access|authori[sz]ation)\b",
        report.question, re.IGNORECASE,
    ))


def _outline_lines(report) -> list[str]:
    if not isinstance(report, StuckReport) or report.need != "approval":
        raise ValueError('Outline required: stop with need="approval" and a 3–5 line outline in question')
    lines = [line.strip() for line in redact(report.question).strip().splitlines()]
    if not 3 <= len(lines) <= 5 or not all(lines):
        raise ValueError("Outline must contain 3–5 non-empty lines")
    return lines


def _add_usage(current: Usage, delta: Usage) -> Usage:
    return Usage(
        input_tokens=current.input_tokens + delta.input_tokens,
        output_tokens=current.output_tokens + delta.output_tokens,
        cached_tokens=current.cached_tokens + delta.cached_tokens,
        cost_usd=current.cost_usd + delta.cost_usd,
    )


class WorkerRunner(ScriptRunner):
    """Reuses TASK-02's process-tree kill and run-lease mechanics."""

    def __init__(self, repo: Repository, workspace: str | Path = ".",
                 *, heartbeat_s: float | None = None,
                 verify_timeout_s: float | None = None,
                 worker_argv: list[str] | None = None, now=utcnow, monotonic=time.monotonic) -> None:
        super().__init__(repo, workspace)
        self._heartbeat_override = heartbeat_s
        self._verify_timeout_override = verify_timeout_s
        self._worker_argv_override = list(worker_argv) if worker_argv is not None else None
        self._now = now
        self._monotonic = monotonic
        self.handles = None
        self.workspace_delivery = None
        self.subscriptions = SubscriptionLedger(repo, now, monotonic)
        self._subscription_runs = {}
        self._pi_controls: dict[str, _PiControl] = {}
        self._thread_controls: dict[str, _PiControl] = {}
        self._pi_owners: set[str] = set()  # Retained until tree drain succeeds.
        self.usage_guard: TaskUsageGuard | None = None
        self._model_drains: set[asyncio.Task] = set()

    async def drain_model_transports(self) -> None:
        if self._model_drains:
            await asyncio.shield(asyncio.gather(*self._model_drains))

    def _drain_model_later(self, model: ModelClient) -> None:
        if isinstance(model, OpenAICompatClient):
            owner = asyncio.create_task(model.drain(), name="worker-model-drain")
            self._model_drains.add(owner)
            owner.add_done_callback(self._model_drains.discard)

    def request_delegate(
        self,
        task_id: str,
        children,
        *,
        request_id: str | None = None,
        parent_run_id: str | None = None,
        max_fanout: int | None = None,
    ) -> dict:
        """Create one-shot delegated child Tasks with independent draft cells (one layer only)."""
        return delegate_tasks(
            self.repo,
            task_id,
            children,
            workspace=self.workspace,
            request_id=request_id,
            parent_run_id=parent_run_id,
            max_fanout=max_fanout,
        )

    def _handle_delegate_event(self, task: Task, run: Run, event: DelegateEvent) -> dict:
        return delegate_tasks(
            self.repo,
            task.id,
            event.children,
            workspace=self.workspace,
            request_id=event.request_id,
            parent_run_id=run.id,
            worker_request=True,
        )

    def _notify_delegate_parent(
        self,
        child_task: Task,
        child_run: Run,
        *,
        status: str,
        summary: str | None = None,
        reason: str | None = None,
        question: str | None = None,
        artifacts: list[str] | None = None,
    ) -> None:
        on_child_finished(
            self.repo, self.workspace, child_task, child_run,
            status=status, summary=summary, reason=reason, question=question, artifacts=artifacts,
        )

    def active_pi_run_id(self, task_id: str) -> str | None:
        control = self._pi_controls.get(task_id)
        return control.run_id if control is not None else None

    def active_thread_run_id(self, task_id: str) -> str | None:
        control = self._pi_controls.get(task_id) or self._thread_controls.get(task_id)
        return control.run_id if control is not None else None

    def request_stop(self, task_id: str) -> bool:
        control = self._pi_controls.get(task_id) or self._thread_controls.get(task_id)
        if control is None:
            return False
        control.stop()
        return True

    def steer(self, task_id: str, text: str, *, speaker: str = "user") -> bool:
        control = self._pi_controls.get(task_id)
        codex = False
        if control is None:
            thread = self.repo.thread_for_task(task_id)
            codex = thread is not None and thread["adapter"] == CODEX
            control = self._thread_controls.get(task_id) if codex else None
        if (control is None or not control.accepting_steers or control.stop_deadline is not None
                or (codex and len(control.steers) >= 16)):
            return False
        if not isinstance(text, str) or not text.strip():
            raise ValueError("steer text must not be empty")
        steer_id = uuid4().hex
        if not control.try_append({"cmd": "steer", "text": text, "steer_id": steer_id}):
            return False
        control.steers[steer_id] = text
        task = self.repo.get(Task, task_id)
        self.repo.append_event(task.conversation_id, "thread.steer" if codex else "pi.steer", {
            "task_id": task.id, "run_id": control.run_id, "steer_id": steer_id, "text": redact(text),
            "speaker": speaker,
        }, "core")
        return True

    async def kill_pi_for_policy(self, run_id: str, *, out_of_bounds: bool) -> bool:
        """Called only by trusted policy code, never from worker output."""
        run = self.repo.get(Run, run_id)
        control = self._pi_controls.get(run.task_id)
        process = self._processes.get(run_id)
        if (control is None or control.run_id != run_id or process is None or process.returncode is not None
                or control.stop_deadline is not None or control.policy_kill is not None):
            return False
        control.policy_kill = "out_of_bounds" if out_of_bounds else "watchdog"
        await self._kill_tree(process)
        return True

    def outline_admitted(self, task: Task) -> bool:
        approval = outline_approval(self.repo, task)
        return approval is None or user_approved(self.repo, approval)

    def external_admitted(self, task: Task, run: Run, brief: Brief) -> bool:
        handoff = bool(brief.context.get("cooldown_handoff"))
        if _worker_kind(brief) != "external" or not (brief.context.get("external_outsource") or handoff):
            return True
        name, _ = external_adapter(brief)
        approval = outsourcing_approval(self.repo, task, brief, {name}, arguments={"run_id": run.id},
                                        allow_coding_auto=not handoff)
        if approval is None or user_approved(self.repo, approval):
            return True
        if approval.status != "pending" and self.repo.get(Run, run.id).status == "pending":
            self.repo.finish_run(run.id, "cancelled")
            if not handoff:
                self.repo.update_task(task.id, status="cancelled")
        return False

    def subscription(self, brief):
        if self._worker_argv_override is None:
            if pi_brief(brief):
                return subscription_from_env(os.environ)
            adapter = external_adapter(brief)
            if adapter is not None and not adapter[1].supports_usage:
                return _ExternalSubscription(adapter[0])
        return None

    def subscription_allows(self, brief, *, scheduler=False, run_id=None):
        try:
            subscription = self.subscription(brief)
        except ValueError:
            return True  # Let run() report invalid configuration without launching.
        return subscription is None or self.subscriptions.can_start(subscription, scheduler=scheduler, run_id=run_id)

    def _adapter_usage(self, task: Task, run: Run, brief: Brief) -> AdapterUsage | None:
        if self.usage_guard is None or self._worker_argv_override is not None:
            return None
        if pi_brief(brief):
            billing, provider = pi_rpc.usage_route(os.environ)
            return AdapterUsage(self.usage_guard, task, run, pi=True, adapter_name="pi_rpc",
                                billing=billing, provider=provider, controlled=pi_rpc.transport_enabled(os.environ))
        selected = external_adapter(brief)
        if selected is None:
            return None
        name, adapter = selected
        return AdapterUsage(self.usage_guard, task, run, pi=False, adapter_name=name, provider=adapter.provider)

    async def run(self, run: Run, *, scheduler=False) -> Run:
        task = self.repo.get(Task, run.task_id)
        current = self.repo.current_brief(task.id)
        if current is not None and current.id != run.brief_id:
            run = self.repo.update_run(run.id, brief_id=current.id)
        brief = self.repo.get(Brief, run.brief_id)
        worker = worker_for_task(self.repo, task.id)
        thread = self.repo.thread_for_task(task.id)
        if thread is not None and (self.pi_owner_unconfirmed(task) or
                                   self.repo.list(Run, task_id=task.id, status="running")):
            return self.repo.get(Run, run.id)
        if worker is not None and not worker.allows(task, brief):
            return run
        limits = worker_budget(worker, brief.budget) if worker is not None else None
        if not self.outline_admitted(task) or not self.external_admitted(task, run, brief):
            return self.repo.get(Run, run.id)
        current = run
        correction = None
        if task.kind == "single_step":
            correction = next((
                event.payload for event in reversed(self.repo.events(conversation_id=task.conversation_id))
                if event.kind == "worker.outline_correction_queued" and event.trust == "core"
                and event.payload.get("task_id") == task.id
            ), None)
        # One queued correction exhausts the automatic attempt for this Task,
        # even if admission pauses it before the corrected prompt is sent.
        outline_error = correction["outline_error"] if correction is not None else None
        while True:
            task = self.repo.get(Task, task.id)
            if task.status == "cancelled" or (self.usage_guard is not None and self.usage_guard.is_paused(task.id)):
                return self.repo.get(Run, current.id)
            meter = outcome = adapter_usage = None
            run_buckets = ()
            try:
                if is_paid(brief) and not paid_run_authorized(self.repo, current, brief):
                    outcome = _Outcome(error="User spend approval is required for this Run", retryable=False)
                else:
                    outcome = None
                subscription = self.subscription(brief)
                if isinstance(subscription, _ExternalSubscription):
                    starts = self.repo.subscription_events(identity=subscription.identity)
                    count = sum(e.kind == "subscription.started" and e.payload.get("task_id") == task.id for e in starts)
                    if count >= external.MAX_OPAQUE_ROUNDS:
                        outcome = _Outcome(error="external subscription round budget exceeded", retryable=False)
                        subscription = None
                if outcome is None:
                    adapter_usage = self._adapter_usage(task, current, brief)
                    if adapter_usage is not None:
                        try:
                            run_buckets = adapter_usage.check_route()
                            await adapter_usage.acquire_run(run_buckets)
                        except (BudgetBlocked, AdapterRouteBlocked, ProviderWaitCancelled, TaskUsagePaused) as exc:
                            if self.repo.get(Task, task.id).status == "cancelled":
                                return self.repo.get(Run, current.id)
                            _, _, planning = self._outline_state(current, task, brief)
                            outcome = _Outcome(model_block=exc, planning=planning or outline_error is not None,
                                               retryable=False)
                if subscription is not None and outcome is None:
                    # Waiting or failing closed is not a subscription probe. Recheck
                    # cooldown admission now that the Run has its provider slot.
                    meter = self.subscriptions.begin(subscription, task, current, scheduler=scheduler)
                    if meter is None:
                        return self.repo.get(Run, current.id)
                    self._subscription_runs[current.id] = meter
                if outcome is None:
                    options = {} if adapter_usage is None else {"adapter_usage": adapter_usage, "run_buckets": run_buckets}
                    if outline_error is not None:
                        options["outline_error"] = outline_error
                    if limits is not None:
                        options["execution_budget"] = limits
                    outcome = await self._attempt(current, task, brief, **options)
            except Exception as exc:
                if worker is not None or not self.requires_confirmed_owner(current):
                    raise
                # Retries have their own Run IDs, not the scheduler's original ID.
                return self.expire(current, task, str(exc), owner_gone=self.local_pi_owner_gone(current.id))
            finally:
                if adapter_usage is not None:
                    adapter_usage.release_run()
                if meter is not None:
                    self._subscription_runs.pop(current.id, None)
                    meter.finish(clean=outcome is not None and outcome.error is None and not outcome.stopped
                                 and isinstance(outcome.report, (DeliveredReport, StuckReport)),
                                 owner_gone=self.local_pi_owner_gone(current.id))
            report = outcome.report
            if thread is not None and outcome.stopped:
                await self._cancel_run(current, task)
                return self.repo.get(Run, current.id)
            if outcome.usage_interrupted:
                # The existing usage card is the only decision. Continue does not
                # relaunch an adapter that could not pause at a request boundary.
                finished = self.repo.finish_run(current.id, "stuck")
                self.repo.append_event(task.conversation_id, "worker.usage_interrupted", {
                    "task_id": task.id, "run_id": current.id, "planning": outcome.planning,
                }, "core")
                if self.repo.get(Task, task.id).status != "cancelled":
                    self.repo.update_task(task.id, status="waiting_user")
                return finished
            if outcome.model_block is not None:
                from lavender.router.text import format_router_error

                exc = outcome.model_block
                details = exc.details() if isinstance(exc, BudgetBlocked) else {
                    "code": exc.code, "retryable": False,
                }
                self.repo.append_event(task.conversation_id, "worker.model_blocked", {
                    **details, "task_id": task.id, "run_id": current.id, "planning": outcome.planning,
                }, "core")
                question = str(exc) if isinstance(exc, AdapterRouteBlocked) else format_router_error(exc)
                return self._stuck(current, task, StuckReport(question=question, need="blocked"), model_blocked=True)
            if outcome.error is None and isinstance(report, DeliveredReport):
                delivered = self._deliver(current, task, report, **outcome.finish_options)
                if delivered.status == "delivered" and thread is None and _coding_auto_merge(brief):
                    await self.merge_worktree(task, handles=self.handles)
                return delivered
            if outcome.error is None and isinstance(report, StuckReport):
                if outcome.outline is not None:
                    return self.repo.finish_run(current.id, "stuck", outline=Approval(
                        conversation_id=task.conversation_id, task_id=task.id, tool_name=OUTLINE_TOOL,
                        action_tiers=[], arguments={"run_id": current.id, "draft": "\n".join(outcome.outline)},
                    ), **outcome.finish_options)
                if outcome.planning:
                    self.repo.append_event(task.conversation_id, "worker.outline_deferred", {
                        "task_id": task.id, "run_id": current.id, "planning": True,
                    }, "core")
                return self._stuck(current, task, report, **outcome.finish_options)
            reason = outcome.error
            if reason is None:
                reason = report.reason if isinstance(report, FailedReport) else "worker failed"
            # Use the normal rollback/next-Run path, but never repeat a malformed
            # correction or replay a Run with reported side effects.
            correct_outline = (outcome.outline_invalid and outline_error is None
                               and current.retry_count < MAX_RETRIES)
            outcome.retryable |= correct_outline
            live_thread = thread is not None and thread["adapter"] in LIVE_THREAD_BACKENDS
            retryable = outcome.retryable and not live_thread and not is_paid(brief) and not (
                meter and (meter.failure_seen or meter.started.payload["probe"])
            )
            will_retry = retryable and current.retry_count < MAX_RETRIES
            if task.kind == "background" or worker is not None or thread is not None:
                # Do not automatically replay a registered occurrence with uncertain effects.
                will_retry = False
            outline_retry = self._retry_run(current, task) if correct_outline and will_retry else None
            failed = self._fail(current, task, reason, outcome, retryable, will_retry, outline_retry=outline_retry)
            if not will_retry or not outcome.retryable:
                return failed
            if outline_retry is not None:
                outline_error = reason
            current = outline_retry if outline_retry is not None else self._next_run(current, task)
            brief = self.repo.get(Brief, current.brief_id)

    async def merge_worktree(
        self,
        task: Task,
        *,
        verify: list[list[str]] | None = None,
        target_branch: str | None = None,
        handles=None,
    ):
        """Run lock-serialized read-only verify + merge for a coding dossier."""
        if self.repo.thread_for_task(task.id) is not None:
            raise ValueError("Registered threads cannot merge worktrees")
        brief = self.repo.current_brief(task.id)
        repo_path = coding_repo_path(brief)
        if repo_path is None:
            raise ValueError(f"task {task.id} is not a coding dossier")
        return await merge_coding_worktree(
            repo_path,
            task,
            repo=self.repo,
            workspace=self.workspace,
            verify=verify if verify is not None else (list(brief.verify) if brief is not None else None),
            target_branch=target_branch or coding_base_branch(brief),
            handles=handles if handles is not None else self.handles,
            verify_timeout_s=self._verify_timeout(brief) if brief is not None else VERIFY_TIMEOUT_S,
        )

    def promote(
        self,
        task: Task,
        run: Run,
        artifacts: list[str] | None = None,
        *,
        source_dir: str | Path | None = None,
    ) -> list[dict]:
        """Promote accepted Run artifacts into read-only task shared/ and record hashes (trust=core)."""
        if source_dir is None:
            stored_run = self.repo.get(Run, run.id)
            if run.task_id == task.id and stored_run.task_id == task.id:
                brief = self.repo.get(Brief, stored_run.brief_id)
                source_dir = self._workdir(task, brief, stored_run)
        return promote(self.repo, self.workspace, task, run, artifacts, source_dir=source_dir)

    def _task_dir(self, task: Task) -> Path:
        return self.workspace / "tasks" / task.id

    def draft_dir(self, task: Task, run: Run) -> Path:
        task_dir = self._task_dir(task)
        candidate = task_dir / "drafts" / run.id
        safe_task_path(self.workspace, candidate, allow_missing=True)
        return candidate

    def shared_dir(self, task: Task) -> Path:
        task_dir = self._task_dir(task)
        candidate = task_dir / "shared"
        safe_task_path(self.workspace, candidate, allow_missing=True)
        return candidate

    def _uses_task_root(self, task: Task, brief: Brief | None, run: Run | None = None) -> bool:
        return _uses_task_root(
            self.repo, task, brief, run, allow_pi=self._worker_argv_override is None,
        )

    def _is_background_workdir(self, task: Task, brief: Brief | None) -> bool:
        value = brief.context.get("workdir") if brief is not None else None
        return task.kind == "background" or (isinstance(value, str) and bool(value))

    def _workdir(self, task: Task, brief: Brief | None = None, run: Run | None = None) -> Path:
        """Background Runs work in Router workspace; Worker Runs use per-Run draft cells."""
        brief = brief if brief is not None else self.repo.current_brief(task.id)
        return _authoritative_workdir(
            self.repo, self.workspace, task, brief, run,
            allow_pi=self._worker_argv_override is None,
        )

    def _failed_dir(self, task: Task, run: Run, brief: Brief | None = None) -> Path:
        if self._is_background_workdir(task, brief):
            return self._workdir(task, brief, run) / ".failed_runs" / run.id
        return self._task_dir(task) / ".failed_runs" / run.id

    def _seed_draft_from_task(self, task: Task, draft: Path) -> None:
        task_dir = self._task_dir(task)
        if _lstat_if_present(task_dir) is None:
            draft.mkdir(parents=True, exist_ok=True)
            return
        safe_task_path(self.workspace, task_dir)
        seed_files = walk_plain_files(task_dir, ignore=_TASK_RESERVED_ROOTS)
        draft.mkdir(parents=True, exist_ok=True)
        for rel, src_path in sorted(seed_files.items()):
            dest = draft / rel
            if _lstat_if_present(dest) is None:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_path, dest, follow_symlinks=False)

    def _capture_shared_baseline(
        self, task: Task, run: Run,
    ) -> tuple[Path, bool, dict[str, str], set[str], Path | None]:
        task_dir = self._task_dir(task)
        safe_task_path(self.workspace, task_dir, allow_missing=True)
        shared_dir = self.shared_dir(task)
        info = _lstat_if_present(shared_dir)
        if info is None:
            return shared_dir, False, {}, set(), None
        safe_task_path(task_dir, shared_dir, allow_missing=False, expect_file=False)
        plain, dirs = walk_plain_tree(shared_dir, include_internal=True)
        hashes: dict[str, str] = {}
        for rel, fpath in sorted(plain.items()):
            set_readonly(fpath)
            hashes[rel] = _sha256_file(fpath)
        shared_snapshot = self.workspace / ".lavender" / "shared_snapshots" / run.id
        delete_snapshot(shared_snapshot)
        shutil.copytree(shared_dir, shared_snapshot)
        return shared_dir, True, hashes, dirs, shared_snapshot

    def _copy_parent_shared(self, task: Task, destination: Path) -> list[str] | None:
        """Borrow a point-in-time view, never a rollback target, from the parent."""
        parent = self.repo.get(Task, task.parent_task_id)
        parent_dir = self._task_dir(parent)
        safe_task_path(self.workspace, parent_dir, allow_missing=True)
        source = self.shared_dir(parent)
        if _lstat_if_present(source) is None:
            return None
        safe_task_path(parent_dir, source, expect_file=False)
        files, dirs = walk_plain_tree(source)
        destination.mkdir()
        for rel in sorted(dirs):
            (destination / rel).mkdir(parents=True, exist_ok=True)
        for rel, src in sorted(files.items()):
            target = destination / rel
            _stream_nofollow_to_temp(src, src.lstat(), target)
            set_readonly(target)
        return sorted(files)

    def _stage_run_attachments(self, attachments: list[dict], destination_root: Path) -> list[dict]:
        att_store = self.repo.attachments_root(self.workspace)
        staged: list[dict] = []
        root_parent = destination_root.parent
        safe_task_path(root_parent, destination_root, allow_missing=True, expect_file=False)
        destination_root.mkdir(parents=True, exist_ok=True)
        for att in attachments:
            aid = att.get("id")
            if not isinstance(aid, str) or not _SAFE_ATTACHMENT_ID_RE.fullmatch(aid):
                continue
            try:
                record = self.repo.get_attachment(aid)
            except KeyError:
                continue
            src = (att_store / record.storage_path).resolve()
            if not src.is_relative_to(att_store):
                continue
            try:
                safe_task_path(att_store, src, allow_missing=False, expect_file=True)
                src_stat = src.lstat()
            except (OSError, ValueError):
                continue
            safe_name, rel_path = _staged_attachment_rel(aid, record.filename)
            dest_dir = destination_root / aid
            safe_task_path(destination_root, dest_dir, allow_missing=True, expect_file=False)
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest_file = dest_dir / safe_name
            safe_task_path(destination_root, dest_file, allow_missing=True, expect_file=False)
            existing = _lstat_if_present(dest_file)
            need_copy = True
            if existing is not None:
                if _plain_file(existing) and _sha256_file(dest_file) == _sha256_file(src):
                    set_readonly(dest_file)
                    need_copy = False
                else:
                    _unlink_temp(dest_file)
            if need_copy:
                tmp_path = dest_dir / f".stage-{uuid4().hex}.tmp"
                try:
                    _stream_nofollow_to_temp(src, src_stat, tmp_path)
                    set_readonly(tmp_path)
                    os.replace(tmp_path, dest_file)
                    set_readonly(dest_file)
                finally:
                    with suppress(OSError, ValueError):
                        _unlink_temp(tmp_path)
            staged.append({
                "id": record.id,
                "filename": safe_name,
                "mime": record.mime,
                "size": record.size,
                "path": rel_path,
                "read_only": True,
            })
        return staged

    def _verify_and_restore_shared(
        self,
        task: Task,
        state: tuple[Path, bool, dict[str, str], set[str], Path | None] | None,
    ) -> str | None:
        if state is None:
            return None
        shared_dir, shared_present, expected_hashes, expected_dirs, shared_snapshot = state
        task_dir = self._task_dir(task)
        tampered = False
        restore_ok = True
        try:
            try:
                info = _lstat_if_present(shared_dir)
            except (OSError, ValueError) as exc:
                restore_ok = False
                return f"worker attempted to modify read-only shared/ and restore failed: {exc}"
            if not shared_present:
                if info is not None:
                    tampered = True
                    try:
                        rmtree_writable(shared_dir)
                        if _lstat_if_present(shared_dir) is not None:
                            raise OSError(f"shared/ still present after restore: {shared_dir}")
                    except (OSError, shutil.Error, ValueError) as exc:
                        restore_ok = False
                        return f"worker attempted to modify read-only shared/ and restore failed: {exc}"
                return "worker attempted to modify read-only shared/" if tampered else None
            if info is None:
                tampered = True
            else:
                try:
                    safe_task_path(task_dir, shared_dir, allow_missing=False, expect_file=False)
                    current_files, current_dirs = walk_plain_tree(shared_dir, include_internal=True)
                    current_hashes = {rel: _sha256_file(path) for rel, path in sorted(current_files.items())}
                    if current_hashes != expected_hashes or current_dirs != expected_dirs:
                        tampered = True
                    else:
                        for fpath in current_files.values():
                            set_readonly(fpath)
                except (OSError, ValueError):
                    tampered = True
            if tampered:
                try:
                    rmtree_writable(shared_dir)
                    if shared_snapshot is None or not shared_snapshot.is_dir():
                        raise ValueError("missing shared_snapshot backup")
                    shutil.copytree(shared_snapshot, shared_dir)
                    restored_files, restored_dirs = walk_plain_tree(shared_dir, include_internal=True)
                    restored_hashes = {rel: _sha256_file(path) for rel, path in sorted(restored_files.items())}
                    if restored_hashes != expected_hashes or restored_dirs != expected_dirs:
                        raise ValueError("restored shared/ does not match baseline")
                    for fpath in restored_files.values():
                        set_readonly(fpath)
                except (OSError, shutil.Error, ValueError) as exc:
                    restore_ok = False
                    return f"worker attempted to modify read-only shared/ and restore failed: {exc}"
                return "worker attempted to modify read-only shared/"
            return None
        finally:
            if (
                restore_ok
                and shared_snapshot is not None
                and _lstat_if_present(shared_snapshot) is not None
            ):
                with suppress(OSError, shutil.Error, ValueError):
                    delete_snapshot(shared_snapshot)

    def _outline_state(self, run: Run, task: Task, brief: Brief) -> tuple[bool, Approval | None, bool]:
        lead = task.kind == "single_step" and task.parent_task_id is None and not self._is_background_workdir(task, brief)
        approval = outline_approval(self.repo, task) if lead else None
        if approval is not None and not user_approved(self.repo, approval):
            approval = None
        planning = lead and approval is None and (brief.budget.max_seconds or 0) > constants.OUTLINE_SECONDS
        if planning:
            prior_runs = [r for r in self.repo.list(Run, task_id=task.id) if r.id != run.id]
            # A blocked planning Run never reached outline approval; it does not count as first work.
            blocked_plans = {
                e.payload.get("run_id") for e in self.repo.events(conversation_id=task.conversation_id)
                if e.trust == "core" and e.kind in {
                    "worker.model_blocked", "worker.usage_interrupted", "worker.outline_deferred",
                }
                and e.payload.get("task_id") == task.id and e.payload.get("planning") is True
            } if any(r.status == "stuck" for r in prior_runs) else set()
            planning = not any(r.status == "delivered" or (r.status == "stuck" and r.id not in blocked_plans)
                               for r in prior_runs)
        return lead, approval, planning

    def _staged_workdir_attachments_marker(self, run: Run) -> Path:
        return self.workspace / ".lavender" / "runs" / run.id / ".staged-workdir-attachments"

    def _ignore_for_run(
        self,
        task: Task,
        brief: Brief | None,
        run: Run,
        workdir: Path,
        *,
        guarded: bool = False,
    ) -> frozenset[str]:
        is_bg = self._is_background_workdir(task, brief)
        is_coding = _is_coding_task(task, brief) and not is_bg
        ignore: set[str] = set()
        if is_coding or guarded:
            ignore.update(_WORKTREE_SNAPSHOT_IGNORE)
        if not is_coding and not is_bg and workdir == self._task_dir(task):
            ignore.update(_TASK_SNAPSHOT_IGNORE)
        if not is_coding and self._staged_workdir_attachments_marker(run).is_file():
            ignore.update(_ATTACHMENTS_IGNORE)
        return frozenset(ignore)

    def _thread_root(self, thread: dict) -> Path:
        from lavender.folder_registry import validate_folder_root
        from lavender.memory import MemoryStore
        from lavender.router.security import load_policy
        from lavender.router.workspace import router_workspace

        database = self.workspace / "core.db" if self.repo.db_path == ":memory:" else Path(self.repo.db_path)
        root = validate_folder_root(
            thread["root_path"], workspace=self.workspace, db_path=database,
            memory=MemoryStore.from_env(self.workspace).root, router_workspace=router_workspace(self.workspace),
            policy=load_policy(self.workspace, create=False),
        )
        if Path(root) != Path(thread["root_path"]):
            raise ValueError("Registered folder root has changed")
        return Path(root)

    async def _attempt(self, run: Run, task: Task, brief: Brief, *, adapter_usage: AdapterUsage | None = None,
                       run_buckets: tuple[str, ...] = (), outline_error: str | None = None,
                       execution_budget: Budget | None = None) -> _Outcome:
        thread = self.repo.thread_for_task(task.id)
        thread_root = None
        if thread is not None:
            try:
                kind = _worker_kind(brief)
                if (thread["adapter"] not in THREAD_BACKENDS or kind != thread["adapter"]
                        or self._worker_argv_override is not None):
                    raise ValueError("Registered thread adapter is unavailable")
                thread_root = self._thread_root(thread)
            except (ValueError, OSError, RuntimeError) as exc:
                return _Outcome(error=f"Registered folder cannot launch: {exc}", retryable=False)
        is_bg = thread is None and self._is_background_workdir(task, brief)
        lead, approval, planning = self._outline_state(run, task, brief) if thread is None else (False, None, False)
        if execution_budget is not None:
            brief = brief.model_copy(update={"budget": execution_budget})
        planning = planning or (outline_error is not None and approval is None)
        approved = approval is not None
        if thread is None:
            coding_repo = coding_repo_path(brief) if not is_bg else None
        elif thread["directory_mode"] == "worktree":
            try:
                require_base_commit(thread["worktree_repo"], thread["worktree_base"], workspace=self.workspace)
                if Path(thread["worktree_repo"]).resolve() != thread_root.resolve():
                    raise ValueError("Pinned worktree repository no longer matches its registered folder")
            except (ValueError, OSError, RuntimeError) as exc:
                return _Outcome(error=f"Pinned thread worktree base is unavailable: {exc}", retryable=False)
            coding_repo = Path(thread["worktree_repo"])
        elif thread["directory_mode"] == "shared":
            coding_repo = None
        else:
            coding_repo = (thread_root if thread["adapter"] != CLAUDE
                           and _lstat_if_present(thread_root / ".git") is not None else None)
        is_coding = coding_repo is not None
        selected = external_adapter(brief) if self._worker_argv_override is None else None
        adapter = selected[1] if selected else None
        is_pi = self._worker_argv_override is None and pi_brief(brief)
        fresh = adapter is not None and not adapter.supports_resume
        opaque = adapter is not None and not adapter.supports_usage
        managed = bool(brief.context.get("delegate") or brief.context.get("external_outsource"))
        guarded = managed and adapter is not None and not adapter.supports_pre_tool_hook
        if guarded and os.name != "nt":
            return _Outcome(error="This external adapter requires the Windows sandbox", retryable=False)
        worktree_info = None
        if is_coding:
            worktree_dir = (self._task_dir(task) / "worktree") if thread is not None else coding_worktree_dir(brief)
            worktree_info = prepare_coding_worktree(
                coding_repo, task, workspace=self.workspace, worktree_dir=worktree_dir,
                base_branch=None if thread is not None else coding_base_branch(brief),
                base_commit=thread["worktree_base"] if thread is not None and thread["directory_mode"] == "worktree" else None,
            )
            workdir = worktree_info.path
        elif thread_root is not None:
            workdir = thread_root
        else:
            workdir = self._workdir(task, brief, run)
        pi_state = workdir
        if thread is not None:
            # Reject aliased and special entries before the adapter can traverse them.
            walk_plain_tree(workdir, include_internal=True)
            if not is_coding:
                pi_state = self._task_dir(task) / "thread-state"
                safe_task_path(self.workspace, pi_state, allow_missing=True)
                pi_state.mkdir(parents=True, exist_ok=True, mode=0o700)
                safe_task_path(self.workspace, pi_state)
        task_dir = self._task_dir(task)
        is_task_root = workdir == task_dir
        if thread is None and not is_task_root and not is_bg and not is_coding:
            self._seed_draft_from_task(task, workdir)
        if thread is None:
            workdir.mkdir(parents=True, exist_ok=True)
        snapshot = self.workspace / ".lavender" / "snapshots" / run.id
        run_dir = self.workspace / ".lavender" / "runs" / run.id
        staged_att_marker = self._staged_workdir_attachments_marker(run)
        with suppress(FileNotFoundError):
            staged_att_marker.unlink(missing_ok=True)
        preexisting_workdir_attachments = _lstat_if_present(workdir / "attachments") is not None
        if not is_pi and brief.context.get("cooldown_handoff"):
            archive_pi_sessions(workdir, run_dir / "handoff-pi-sessions", legacy=True)
        if thread is None:
            snapshot_directory(
                workdir,
                snapshot,
                pi_session=is_pi,
                ignore_names=self._ignore_for_run(task, brief, run, workdir),
            )
            self.repo.update_run(run.id, snapshot_ref=snapshot.relative_to(self.workspace).as_posix())

        max_seconds = brief.budget.max_seconds
        if opaque:
            max_seconds = min(max_seconds or external.MAX_OPAQUE_SECONDS, external.MAX_OPAQUE_SECONDS)
        lease_s = (max_seconds if max_seconds is not None else HEARTBEAT_S * 2) + LEASE_GRACE_S
        started = self.repo.start_run(run.id, self._now() + timedelta(seconds=lease_s))
        self.repo.update_task(task.id, status="running")

        def draft_changed() -> bool:
            # Non-coding external adapters get a core-initialized .git after the snapshot.
            return not draft_matches_snapshot(
                workdir,
                snapshot,
                ignore_names=self._ignore_for_run(task, brief, run, workdir, guarded=guarded),
            )

        run_dir.mkdir(parents=True, exist_ok=True)
        outcome = _Outcome()
        process = None
        control = None
        dispatch = None
        shared_state = None
        shared_input = None
        attachments_input = None
        shared_violation: str | None = None
        facts_cursor = None
        feedback_ids = []
        meter = self._subscription_runs.get(run.id)
        model_session = None
        known_builtin = self._worker_argv_override is None and _worker_kind(brief) not in {*THREAD_BACKENDS, "external"}
        began = time.monotonic()
        deadline = began + max_seconds if max_seconds is not None else None
        launched = False
        try:
            if guarded and not is_coding:
                # Give mixed dossiers without a source repo their own Git worktree.
                subprocess.run(["git", "init", "--template=", str(workdir)], cwd=self.workspace,
                               env=self._worker_env(brief, credentials=False), check=True,
                               capture_output=True, timeout=15)
            ticket_arg = str(run_dir / "ticket.json")
            if self.usage_guard is not None and known_builtin:
                model = load_model(os.environ.get("LAVENDER_WORKER_MODEL"))
                if isinstance(model, OpenAICompatClient):
                    model.usage_guard = self.usage_guard
                model_session = _WorkerModelSession(model)
                argv = [sys.executable, "-I", "-m", "lavender.worker", "--core-model", run.id, ticket_arg]
            else:
                argv = [*self._worker_argv(brief), ticket_arg]
            original_context = self._context(task, run, brief) if thread is None else {}
            if worktree_info is not None and thread is None:
                original_context["coding"] = {
                    "repo_path": str(worktree_info.repo_path),
                    "worktree_path": str(worktree_info.path),
                    "branch": worktree_info.branch,
                    "base_branch": worktree_info.base_branch,
                    "resource_key": worktree_info.resource_key,
                }
            permissions = brief.permissions if thread is None else Permissions(**thread_permissions(thread["role"]))
            if thread is not None and thread["adapter"] in LIVE_THREAD_BACKENDS:
                permissions = Permissions(**thread_permissions("reviewer"))
            if not is_bg and thread is None:
                shared_state = self._capture_shared_baseline(task, run)
                shared_dir, shared_present, shared_hashes, _, _ = shared_state
                shared_files = sorted(shared_hashes) if shared_present else None
                if shared_files is None and selected and task.parent_task_id is not None:
                    shared_input = run_dir / "shared-input"
                    shared_files = self._copy_parent_shared(task, shared_input)
                    shared_dir = shared_input
                read_paths = list(permissions.read_paths)
                if "shared/" not in read_paths:
                    read_paths.append("shared/")
                permissions = permissions.model_copy(update={"read_paths": read_paths})
                if shared_files is not None:
                    try:
                        rel_shared = os.path.relpath(shared_dir, workdir).replace("\\", "/")
                    except ValueError:
                        rel_shared = str(shared_dir).replace("\\", "/")
                    original_context["shared"] = {
                        "path": rel_shared,
                        "task_path": "shared/",
                        "read_only": True,
                        "files": shared_files,
                    }
            if raw_atts := original_context.get("attachments"):
                stage_outside_workdir = is_coding or preexisting_workdir_attachments
                att_dest = (run_dir / "attachments") if stage_outside_workdir else (workdir / "attachments")
                if stage_outside_workdir:
                    attachments_input = att_dest
                staged_atts = self._stage_run_attachments(raw_atts, att_dest)
                if staged_atts:
                    if not stage_outside_workdir:
                        staged_att_marker.write_text("1", encoding="utf-8")
                    original_context["attachments"] = staged_atts
                    read_paths = list(permissions.read_paths)
                    if "attachments/" not in read_paths:
                        read_paths.append("attachments/")
                    permissions = permissions.model_copy(update={"read_paths": read_paths})
                    try:
                        rel_att = (
                            os.path.relpath(att_dest, workdir).replace("\\", "/")
                            if stage_outside_workdir
                            else "attachments"
                        )
                    except ValueError:
                        rel_att = None
                    if rel_att is not None:
                        original_context["attachments_mount"] = {
                            "path": rel_att,
                            "task_path": "attachments/",
                            "read_only": True,
                        }
                else:
                    original_context.pop("attachments", None)
            if is_pi:
                dispatch = PiDispatch(self.repo, task, run, brief, pi_state, original_context,
                                      archive=run_dir / "previous-pi-session", thread=thread)
            elif thread is not None and thread["adapter"] in LIVE_THREAD_BACKENDS:
                dispatch = LiveThreadDispatch(self.repo, task, run, brief, thread)
            elif self._worker_argv_override is None:
                dispatch = handoff_from_pi(self.repo, task, run, brief, workdir, original_context)
            if (fresh or approved or planning) and dispatch is None:
                _, facts_cursor, original_context["inbox"], feedback_ids = unread_facts(self.repo, task)
                if fresh:
                    note = fallback_note(self.repo, task, prior_run(self.repo, run), workdir, original_context)
                    for key in ("answer", "user_answer", "feedback", "feedback_records", "last_result", "last_result_summary"):
                        original_context.pop(key, None)
                    original_context["handoff_note"] = note
            if guarded:
                original_context["external_sandbox_required"] = True
                # Never launch in a repo worktree outside the sandbox scope.
                if not workdir.resolve().is_relative_to((self.workspace / "tasks").resolve()):
                    raise ValueError("External adapter worktree must be inside the tasks sandbox")
            ticket = Ticket(
                goal=brief.goal, verify=list(brief.verify) if thread is None else [], permissions=permissions,
                budget=brief.budget.model_copy(update={"max_seconds": max_seconds}),
                context=dispatch.context if dispatch is not None else original_context,
            )
            if planning:
                ticket.context["outline_policy"] = "required"
                if outline_error is not None:
                    ticket.context["outline_error"] = outline_error
            elif lead and not approved and is_pi:
                ticket.context["outline_policy"] = "before_delegate"
            elif approved:
                ticket.context["outline_policy"] = "approved"
            if thread is not None:
                ticket.context["thread_settings"] = self.repo.thread_settings(thread["id"], task)
            else:
                ticket.context.pop("thread_settings", None)
            options = {} if os.name == "nt" else {"start_new_session": True}
            options["env"] = self._worker_env(brief, credentials=model_session is None, pi_thread=thread is not None)
            # These are core-owned, not Brief context parameters.
            ticket.context.pop("pi_usage_mode", None)
            ticket.context.pop("external_usage_observe", None)
            ticket.context.pop("pi_watchdog_v1", None)
            for key in ("pi_thread_role", "pi_thread_cwd", "pi_thread_state"):
                ticket.context.pop(key, None)
            if is_pi:
                ticket.context["pi_watchdog_v1"] = True
            if adapter_usage is not None:
                if is_pi:
                    ticket.context["pi_usage_mode"] = "gate_v1" if adapter_usage.controlled else "observe"
                elif adapter.supports_usage:
                    ticket.context["external_usage_observe"] = True
            if model_session is not None or (adapter_usage is not None and adapter_usage.controlled):
                options.update(stdin=asyncio.subprocess.PIPE, limit=WORKER_MODEL_FRAME_LIMIT)
            kind = _worker_kind(brief) if self._worker_argv_override is None else None
            if kind in {"external", "pi_rpc", CODEX}:
                options["env"]["LAVENDER_TASKS_ROOT"] = str(self.workspace / "tasks")
            if kind in LIVE_THREAD_BACKENDS:
                if thread is None or thread["adapter"] != kind:
                    raise ValueError(f"{kind} is reserved for registered threads")
                control = self._thread_controls[task.id] = _PiControl(run_dir, run_id=run.id)
                control.accepting_steers = False
            elif kind == "pi_rpc":
                control = self._pi_controls[task.id] = _PiControl(pi_state, run_id=run.id)
                if thread is not None:
                    ticket.context["pi_thread_role"] = thread["role"]
                    ticket.context["pi_thread_cwd"] = str(workdir)
                    if pi_state != workdir:
                        ticket.context["pi_thread_state"] = str(pi_state)
                if thread is None and rotation_policy(options["env"]).enabled and not planning and not (
                    approved and (prior := prior_run(self.repo, run)) is not None
                    and prior.id == approval.arguments.get("run_id")
                ):
                    ticket.context["pi_rotation"] = self._rotation_settings(task, dispatch)
            if meter is not None and is_pi:
                ticket.context["pi_subscription"] = True
            for phase in range(2):
                if phase and meter is not None and not meter.can_continue():
                    outcome.error, outcome.retryable = "Pi subscription in cooldown before rotation launch", False
                    break
                if "pi_rotation" in ticket.context and deadline is not None:
                    ticket.context["pi_rotation"]["remaining_s"] = max(0.0, deadline - time.monotonic() + (
                        adapter_usage.waited_s if adapter_usage is not None else 0))
                (run_dir / "ticket.json").write_text(ticket.model_dump_json(indent=2), encoding="utf-8")
                if thread is not None:
                    root = self._thread_root(thread)
                    if root != thread_root or (not is_coding and workdir != root):
                        raise ValueError("Registered folder root has changed")
                    if is_coding:
                        safe_task_path(self.workspace, workdir)
                    safe_task_path(self.workspace, pi_state)
                process = await spawn_process(
                    *argv, cwd=workdir, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE, **options,
                )
                launched = True
                if adapter_usage is not None:
                    adapter_usage.owner_gone = False
                if is_pi or kind in LIVE_THREAD_BACKENDS:
                    self._pi_owners.add(run.id)
                self._processes[run.id] = process
                if meter is not None:
                    meter.launched()
                if dispatch is None and facts_cursor is None:
                    self.repo.consume_feedback(task.id, run.id)
                args = (process, run, task, brief, self._heartbeat_s(brief), deadline, lease_s, control)
                model_options = {} if model_session is None else {
                    "model_session": model_session, "planning_draft_changed": draft_changed if planning else None,
                }
                if adapter_usage is not None:
                    model_options.update(adapter_usage=adapter_usage,
                                         planning_draft_changed=draft_changed if planning else None)
                if kind in LIVE_THREAD_BACKENDS:
                    model_options["live_thread_dispatch"] = dispatch
                elif thread is not None:
                    model_options["observe_thread_session"] = dispatch.observe_thread_session
                try:
                    current = await self._read_process(*args, **model_options)
                finally:
                    if control is not None:
                        control.accepting_steers = False
                current.stdout = outcome.stdout + current.stdout
                current.stderr = outcome.stderr + current.stderr
                current.attempted_delegation |= outcome.attempted_delegation
                current.reported_side_effect |= outcome.reported_side_effect
                outcome = current
                if outcome.rotation is None or outcome.error is not None or outcome.usage_interrupted:
                    break
                await self._drain_owner(run.id, process)
                if adapter_usage is not None:
                    adapter_usage.owner_gone = True
                    adapter_usage.close(owner_gone=True)
                process = None
                if not cleanup_cli_state(workdir):
                    raise ValueError("Pi rotation cleanup incomplete")
                if control.stop_deadline is not None or control.policy_kill is not None:
                    break
                if phase or not dispatch.session_ref or "pi_rotation" not in ticket.context:
                    raise ValueError("Unexpected Pi rotation request")
                if deadline is not None and deadline + (adapter_usage.waited_s if adapter_usage else 0) <= time.monotonic():
                    outcome.error, outcome.retryable, outcome.timed_out = "wall-clock budget exceeded", False, True
                    break
                self._rotate_session(task, run, brief, dispatch, ticket, run_dir, outcome.rotation, original_context)
                # W1 ignores pre-launch control lines. Requeue steers after the
                # replacement announces readiness; keep the same W3a owner.
                control.ready = False
                control.pending = [{"cmd": "steer", "steer_id": key, "text": text}
                                   for key, text in control.steers.items()]
                control.accepting_steers = True
        except asyncio.CancelledError:
            if control is not None:
                control.accepting_steers = False
            await self._cancel_run(started, task, process)
            self._verify_and_restore_shared(task, shared_state)
            raise
        except Exception as exc:
            outcome.error = str(exc) or type(exc).__name__
            outcome.retryable = False
            # A failed Job drain can close its handle. Let _drain_owner check
            # that state before another kill can incorrectly mark it reaped.
            if process is not None and thread is None and not is_pi and not run_buckets and execution_budget is None:
                await self._kill_tree(process)
        finally:
            if control is not None:
                control.accepting_steers = False
            self._processes.pop(run.id, None)
            if model_session is not None:
                self._drain_model_later(model_session.model)
            try:
                if process is not None:
                    await self._drain_owner(run.id, process, confirm_tree=(
                        thread is not None or bool(run_buckets) or execution_budget is not None))
                    if adapter_usage is not None:
                        adapter_usage.owner_gone = True
                        await self._drain_adapter_receipts(process, adapter_usage)
                    if thread is None or is_coding:
                        cleanup_cli_state(workdir)
                if shared_input is not None and shared_input.is_dir():
                    with suppress(OSError, shutil.Error, ValueError):
                        rmtree_writable(shared_input)
                if attachments_input is not None and attachments_input.is_dir():
                    with suppress(OSError, shutil.Error, ValueError):
                        rmtree_writable(attachments_input)
            finally:
                if adapter_usage is not None:
                    adapter_usage.release_run()
                    adapter_usage.close(owner_gone=adapter_usage.owner_gone)
                    if launched and (not adapter_usage.controlled or adapter_usage.coverage_gap):
                        self.repo.append_event(task.conversation_id, "worker.usage_unobserved", {
                            "task_id": task.id, "run_id": run.id, "adapter": adapter_usage.adapter_name,
                            "unobserved_requests": None, "observed_reports": adapter_usage.observed,
                            "admission": "run_concurrency" if run_buckets else (
                                "per_request" if adapter_usage.controlled else "observe_only"),
                            "run_concurrency_providers": list(run_buckets),
                        }, "core")
                if control is not None and self._pi_controls.get(task.id) is control:
                    self._pi_controls.pop(task.id)
                if control is not None and self._thread_controls.get(task.id) is control:
                    self._thread_controls.pop(task.id)

        if control is not None and control.stop_deadline is not None:
            outcome.stopped = True
            outcome.model_block = None
            outcome.usage_interrupted = False
            outcome.retryable = False
            if not (isinstance(outcome.report, FailedReport) and not outcome.report.retryable
                    and outcome.error is None):
                outcome.error = (("aborted by core: Pi RPC stop grace expired" if is_pi
                                  else "aborted by core: stop grace expired")
                                 if outcome.timed_out else "aborted by core")
        if control is not None and control.policy_kill is not None:
            outcome.error = control.policy_kill
            outcome.retryable = control.policy_kill == "watchdog" and not outcome.stopped
        self._write_outputs(run_dir, outcome)
        if deadline is not None and model_session is not None:
            deadline += model_session.waited_s
        if deadline is not None and adapter_usage is not None:
            deadline += adapter_usage.waited_s
        if outcome.error is not None:
            outcome.usage_interrupted = False  # A real failure still follows W4 rollback.
        if outcome.model_block is not None or outcome.usage_interrupted:
            # Preserve valid drafts, but do not bypass W4 planning/shared policy.
            shared_violation = self._verify_and_restore_shared(task, shared_state) if shared_state is not None else None
            violations = [shared_violation] if shared_violation is not None else []
            if planning and (outcome.reported_side_effect or draft_changed()):
                violations.append(_OUTLINE_SIDE_EFFECT_ERROR)
            if violations:
                outcome.model_block = None
                outcome.usage_interrupted = False
                outcome.error, outcome.retryable = "; ".join(violations), False
            outcome.planning = planning
            return outcome
        offered_outline = (is_pi and lead and not approved and isinstance(outcome.report, StuckReport)
                           and outcome.report.need == "approval")
        if outcome.error is None and (planning or outcome.attempted_delegation or offered_outline):
            lines = None
            outline_failure = None
            permission_question = False
            try:
                lines = _outline_lines(outcome.report)
            except ValueError as exc:
                outline_failure = str(exc)
                permission_question = _permission_question(outcome.report)
            if (planning or outcome.attempted_delegation or not permission_question) and (
                outcome.reported_side_effect or draft_changed()
            ):
                outcome.error, outcome.retryable = _OUTLINE_SIDE_EFFECT_ERROR, False
            elif permission_question:
                outcome.planning = planning
            elif approved:
                outcome.error = "This task's outline was already approved; continue without another outline"
                outcome.retryable = False
            elif outline_failure is not None:
                outcome.error, outcome.retryable = outline_failure, False
                outcome.outline_invalid = isinstance(outcome.report, (StuckReport, DeliveredReport))
            else:
                outcome.outline = lines
        if outcome.error is None:
            if outcome.report is None:
                outcome.error = "worker exited without report"
                outcome.retryable = True
            elif isinstance(outcome.report, DeliveredReport):
                timeout = self._verify_timeout(brief)
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        outcome.error = "wall-clock budget exceeded"
                        outcome.retryable = False
                        outcome.timed_out = True
                    else:
                        timeout = min(timeout, remaining)
                if outcome.error is None:
                    try:
                        passed, error = await self._verify(brief, workdir, timeout, is_coding=is_coding or guarded)
                    except asyncio.CancelledError:
                        await self._cancel_run(started, task)
                        self._verify_and_restore_shared(task, shared_state)
                        shared_state = None
                        raise
                    if not passed:
                        outcome.error = error
                        outcome.retryable = True
        if shared_state is not None:
            shared_violation = self._verify_and_restore_shared(task, shared_state)
            shared_state = None
            if shared_violation is not None:
                outcome.outline_invalid = False
                outcome.error = (f"{shared_violation}; {outcome.error}"
                                 if outcome.error == _OUTLINE_SIDE_EFFECT_ERROR else shared_violation)
                outcome.retryable = False
        if thread is not None and outcome.error is None and isinstance(outcome.report, DeliveredReport):
            outcome.report.artifacts = []  # Thread files stay in their folder/worktree, not in the legacy artifact store.
        if (outcome.error is None and isinstance(outcome.report, DeliveredReport)
                and task.kind == "single_step" and not is_bg):
            try:
                for raw_artifact in public_artifacts(outcome.report.artifacts):
                    _, rel = validate_relative_subpath(
                        workdir, raw_artifact, allow_missing=False, expect_file=True, reject_internal=True,
                    )
                    if (is_coding or guarded) and any(
                        part.split(":", 1)[0].rstrip(" .").casefold() == ".git"
                        for part in rel.split("/")
                    ):
                        raise ValueError(f"refusing git metadata artifact: {raw_artifact!r}")
            except ValueError as exc:
                outcome.error = f"invalid delivered artifact: {exc}"
                outcome.retryable = False
        if dispatch is not None and not isinstance(dispatch, LiveThreadDispatch) and outcome.error is None and isinstance(
                outcome.report, (DeliveredReport, StuckReport)):
            try:
                checkpoint = dispatch.checkpoint(control, self._now())
                if outcome.outline is not None and is_pi and not checkpoint.get("session_ref"):
                    raise ValueError("outline requires a saved Pi session")
                if outcome.context_tokens is not None:
                    checkpoint["context_tokens"] = outcome.context_tokens
                outcome.finish_options = {"pi_checkpoint": checkpoint, "feedback_ids": dispatch.feedback_ids}
                if thread is not None:
                    outcome.finish_options["thread_steer_ids"] = tuple(control.steers)
            except (ValueError, OSError) as exc:
                outcome.error = f"unsafe Pi session checkpoint: {exc}"
                outcome.retryable = False
        if (facts_cursor is not None and outcome.error is None
                and isinstance(outcome.report, (DeliveredReport, StuckReport))):
            outcome.finish_options = {"inbox_cursor": facts_cursor, "feedback_ids": feedback_ids}
        return outcome

    def _rotation_settings(self, task, dispatch):
        cp = next((e.payload for e in reversed(self.repo.events(conversation_id=task.conversation_id))
                   if e.kind == "pi.session_checkpoint" and e.trust == "core"
                   and e.payload.get("task_id") == task.id), {})
        idle_s = None
        if dispatch.session_ref and cp.get("last_active_at"):
            idle_s = max(0, (self._now() - datetime.fromisoformat(cp["last_active_at"])).total_seconds())
        return {"resume": bool(dispatch.session_ref), "idle_s": idle_s,
                "context_tokens": token_estimate(cp.get("context_tokens"))}

    def _rotate_session(self, task, run, brief, dispatch, ticket, run_dir, reason, context):
        folder = session_dir(dispatch.workdir)
        archive = run_dir / "rotated-pi-session"
        if archive.exists() or archive.resolve() != archive:
            raise ValueError("Unsafe Pi rotation archive")
        folder.rename(archive)
        result = context.get("last_result") or {}
        effects = context.get("side_effects", [])[-8:]
        blocker = context.get("handoff_note")
        prior = prior_run(self.repo, run)
        if not blocker and prior is not None:
            blocker = next((e.payload.get("question") for e in reversed(self.repo.events(
                conversation_id=task.conversation_id)) if e.kind == "card.inserted"
                and e.payload.get("run_id") == prior.id and e.payload.get("question")), None)

        def short(value):
            return redact(str(value or ""))[:300]
        handoff = {
            "goal": short(brief.goal), "progress": short(result.get("summary")),
            "result_id": result.get("id"), "artifacts": [short(path) for path in result.get("artifacts", [])[:8]],
            "blocker": short(blocker),
            "unread_fact_ids": [fact["id"] for fact in ticket.context["pi_facts"][:32]],
            "side_effects": [{"action": short(e["action"]), "resource_key": short(e["resource_key"])} for e in effects],
            "reference": "Read-only shared/ (when present). Do not replay side effects.",
        }
        (run_dir / "pi-handoff.json").write_text(json.dumps(handoff, indent=2), encoding="utf-8")
        self.repo.append_event(task.conversation_id, "pi.session_rotated", {
            "task_id": task.id, "run_id": run.id, "reason": reason, "session_ref": None,
            "archive": archive.relative_to(self.workspace).as_posix(),
            "handoff": (run_dir / "pi-handoff.json").relative_to(self.workspace).as_posix(),
        })
        dispatch.session_ref, dispatch.offset = "", 0
        if dispatch.thread is not None:
            # A rotated session cannot act on a decision bound to the previous generation.
            ticket.context["pi_facts"] = [fact for fact in ticket.context["pi_facts"]
                                          if fact["kind"] != "pi.approval_applied"]
        ticket.context.update(pi_session_ref="", pi_rotation_handoff=handoff)
        ticket.context.pop("pi_revised_goal", None)
        ticket.context["pi_rotation"].update(resume=False, context_tokens=None)

    async def _answer_model_call(self, process, model_session, call, task, run, timeout):
        # The child must wait for the reply. Detect exit (or a pipelined call)
        # even if admission is paused indefinitely.
        model = asyncio.create_task(model_session.chat(call, task, run, timeout))
        stdout = asyncio.create_task(process.stdout.readline())
        try:
            done, _ = await asyncio.wait((model, stdout), return_when=asyncio.FIRST_COMPLETED)
            if stdout in done:
                raise ValueError("Worker left the model call before its reply")
            reply = model.result()
        finally:
            for waiter in (model, stdout):
                if not waiter.done():
                    waiter.cancel()
            await asyncio.gather(model, stdout, return_exceptions=True)
        process.stdin.write(reply.model_dump_json().encode("utf-8") + b"\n")
        await process.stdin.drain()

    async def _drain_adapter_receipts(self, process, session):
        # On cancellation the last transport receipt may already be in the
        # pipe. Only settle existing work; never grant from the teardown path.
        try:
            async with asyncio.timeout(EOF_GRACE_S):
                while line := await process.stdout.readline():
                    try:
                        frame = json.loads(line)
                        if isinstance(frame, dict) and frame.get("type") in {
                            "adapter_started", "adapter_settled", "adapter_unsent", "adapter_observed",
                        }:
                            session.consume(AdapterAttempt.model_validate(frame))
                    except ValueError:
                        session.coverage_gap = True
        except (OSError, TimeoutError, ValueError):
            session.coverage_gap = True

    async def _answer_adapter_call(self, process, session, frame, control, lease_s):
        began = time.monotonic()
        admit = asyncio.create_task(session.acquire(frame))
        stdout = asyncio.create_task(process.stdout.readline())
        stop = asyncio.create_task(control.stopping.wait())
        lease = asyncio.create_task(self._renew_lease(session.run.id, lease_s))
        try:
            done, _ = await asyncio.wait((admit, stdout, stop), return_when=asyncio.FIRST_COMPLETED)
            if stop in done:
                raise ProviderWaitCancelled("Pi stopped during admission")
            if stdout in done:
                raise ValueError("Pi left the model call before its reply")
            request, permit = admit.result()
            session.grant(frame, request, permit)
            process.stdin.write(b'{"admitted":true}\n')
            await asyncio.wait_for(process.stdin.drain(), EOF_GRACE_S)
        finally:
            for waiter in (admit, stdout, stop, lease):
                waiter.cancel()
            await asyncio.gather(admit, stdout, stop, lease, return_exceptions=True)
            if not admit.cancelled() and admit.exception() is None:
                admit.result()[1].release_unsent()
            session.waited_s += time.monotonic() - began

    async def _read_process(self, process: asyncio.subprocess.Process, run: Run,
                            task: Task, brief: Brief, heartbeat_s: float,
                            deadline: float | None, lease_s: float,
                            control: _PiControl | None = None, *,
                            model_session: _WorkerModelSession | None = None,
                            adapter_usage: AdapterUsage | None = None,
                            planning_draft_changed: Callable[[], bool] | None = None,
                            observe_thread_session: Callable[[], None] | None = None,
                            live_thread_dispatch: LiveThreadDispatch | None = None) -> _Outcome:
        outcome = _Outcome()
        stderr_task = (asyncio.create_task(process.stderr.read())
                       if process.stderr is not None else None)
        meter = self._subscription_runs.get(run.id)
        usage = (meter.usage or Usage()) if meter is not None else self.repo.get(Run, run.id).usage
        outcome.usage = usage
        report: DeliveredReport | StuckReport | FailedReport | None = None
        watchdog = PiWatchdog(self._monotonic) if control is not None and live_thread_dispatch is None else None

        def observing() -> bool:
            return (watchdog is not None and control.stop_deadline is None and control.policy_kill is None
                    and (adapter_usage is None or adapter_usage.active is None)
                    and (self.usage_guard is None or not self.usage_guard.is_paused(task.id)))

        async def policy_stop(reason: str) -> bool:
            if not observing() or not await self.kill_pi_for_policy(run.id, out_of_bounds=False):
                return False
            outcome.policy_reason = reason
            outcome.timed_out = reason == "settlement_stalled"
            return True

        try:
            while True:
                timeout = heartbeat_s
                waited = (model_session.waited_s if model_session is not None else
                          adapter_usage.waited_s if adapter_usage is not None else 0)
                if deadline is not None and (control is None or control.stop_deadline is None):
                    remaining = deadline + waited - time.monotonic()
                    if remaining <= 0:
                        outcome.error = "wall-clock budget exceeded"
                        outcome.retryable = False
                        outcome.timed_out = True
                        await self._kill_tree(process)
                        break
                    timeout = min(timeout, remaining)
                settlement_wait = watchdog.remaining() if observing() else None
                settlement_due_first = settlement_wait is not None and settlement_wait <= timeout
                if settlement_due_first:
                    timeout = settlement_wait
                try:
                    if control is None:
                        line = await asyncio.wait_for(process.stdout.readline(), timeout)
                    else:
                        async with control.timeout(timeout):
                            line = await process.stdout.readline()
                except TimeoutError:
                    if deadline is not None and time.monotonic() >= deadline + waited:
                        outcome.error = "wall-clock budget exceeded"
                    elif settlement_due_first and control.stop_deadline is None:
                        if observing() and watchdog.remaining() == 0 and await policy_stop("settlement_stalled"):
                            break
                        if not observing() or process.returncode is not None:
                            watchdog.reset()
                        continue
                    else:
                        outcome.error = f"heartbeat timeout after {heartbeat_s:g}s"
                    outcome.timed_out = True
                    outcome.retryable = control is not None and outcome.error.startswith("heartbeat timeout")
                    await self._kill_tree(process)
                    break
                if not line:
                    # stdout closed. If the process is still alive it stopped talking
                    # to us; give it a grace period and then kill the whole tree.
                    if process.returncode is None:
                        try:
                            if control is None:
                                await asyncio.wait_for(process.wait(), EOF_GRACE_S)
                            else:
                                async with control.timeout(EOF_GRACE_S, extend_for_stop=False):
                                    await process.wait()
                        except TimeoutError:
                            outcome.error = "worker closed stdout but stayed alive"
                            outcome.timed_out = control is not None and control.stop_deadline is not None
                            outcome.retryable = True
                            await self._kill_tree(process)
                    break
                self._renew(run.id, lease_s)
                if report is not None or outcome.rotation is not None:
                    outcome.error = "output after report"
                    outcome.retryable = True
                    await self._kill_tree(process)
                    break
                if live_thread_dispatch is not None:
                    try:
                        if live_thread_dispatch.handle(json.loads(line), control):
                            continue
                    except (ValueError, OSError, KeyError) as exc:
                        outcome.error = f"{live_thread_dispatch.label} control exchange: {exc}"
                        outcome.retryable = False
                        await self._kill_tree(process)
                        break
                private_delta = None
                adapter_frame = False
                if watchdog is not None or model_session is not None or adapter_usage is not None:
                    try:
                        frame = json.loads(line)
                    except ValueError:
                        frame = None
                    if watchdog is not None and isinstance(frame, dict) and frame.get("type") == "pi_watchdog":
                        if observing():
                            try:
                                observation = PiWatchdogFrame.model_validate(frame)
                            except ValidationError:
                                watchdog.reset()  # An incomplete observation is not a Worker failure.
                            else:
                                if (reason := watchdog.observe(observation)) and await policy_stop(reason):
                                    break
                        else:
                            watchdog.reset()
                        continue  # Never persist observation frames in the worker transcript.
                    if adapter_usage is not None and isinstance(frame, dict) and str(frame.get("type", "")).startswith("adapter_"):
                        try:
                            attempt = AdapterAttempt.model_validate(frame)
                            if attempt.type == "adapter_attempt":
                                if watchdog is not None:
                                    watchdog.observe(PiWatchdogFrame(kind="busy"))
                                if (planning_draft_changed is not None and self.usage_guard.is_paused(task.id)
                                        and (outcome.reported_side_effect or planning_draft_changed())):
                                    outcome.error, outcome.retryable = _OUTLINE_SIDE_EFFECT_ERROR, False
                                else:
                                    await self._answer_adapter_call(process, adapter_usage, attempt, control, lease_s)
                            else:
                                private_delta = adapter_usage.consume(attempt)
                                if (not adapter_usage.controlled and self.usage_guard.is_paused(task.id)
                                        and (control is None or control.stop_deadline is None)):
                                    outcome.usage_interrupted = True
                        except (BudgetBlocked, ProviderWaitCancelled, TaskUsagePaused) as exc:
                            outcome.model_block = exc
                        except (ValueError, OSError, TimeoutError):
                            outcome.error, outcome.retryable = "invalid adapter model exchange", False
                        if outcome.error is not None or outcome.model_block is not None:
                            await self._kill_tree(process)
                            break
                        if private_delta is None:
                            if outcome.usage_interrupted:
                                await self._kill_tree(process)
                                break
                            continue
                        adapter_frame = True
                    if model_session is not None and isinstance(frame, dict) and frame.get("type") == "model_call":
                        # A usage pause waits for the user instead of raising a model block.
                        if (planning_draft_changed is not None and self.usage_guard is not None
                                and self.usage_guard.is_paused(task.id)
                                and (outcome.reported_side_effect or planning_draft_changed())):
                            outcome.error, outcome.retryable = _OUTLINE_SIDE_EFFECT_ERROR, False
                            await self._kill_tree(process)
                            break
                        try:
                            call = WorkerModelCall.model_validate(frame)
                            await self._answer_model_call(process, model_session, call, task, run, timeout)
                        except (BudgetBlocked, ProviderWaitCancelled, TaskUsagePaused) as exc:
                            outcome.model_block = exc
                        except TimeoutError:
                            outcome.error, outcome.retryable, outcome.timed_out = "model call timed out", False, True
                        except (ValueError, KeyError, OSError):
                            outcome.error, outcome.retryable = "invalid Worker model exchange", False
                        if outcome.error is not None or outcome.model_block is not None:
                            await self._kill_tree(process)
                            break
                        continue  # Model frames can contain private tool output; never persist them.
                if adapter_frame:
                    event = UsageEvent(usage=private_delta)
                else:
                    text = redact_line(line.decode("utf-8", "replace").rstrip("\r\n"))
                    outcome.stdout += (text + "\n").encode("utf-8")
                    try:
                        event = worker_event_adapter.validate_json(text)
                    except ValidationError as exc:
                        detail = exc.errors()[0].get("msg", "invalid JSON") if exc.errors() else "invalid JSON"
                        outcome.error = f"invalid worker event: {detail}"
                        outcome.retryable = True
                        await self._kill_tree(process)
                        break

                if observe_thread_session is not None:
                    observe_thread_session()
                if isinstance(event, ProgressEvent):
                    if watchdog is not None and not control.ready and event.message == pi_rpc.CONTROL_READY:
                        control.mark_ready()
                    self.repo.append_event(task.conversation_id, "worker.progress",
                                           {**event.model_dump(mode="json"),
                                            "task_id": task.id, "run_id": run.id}, "untrusted")
                elif isinstance(event, UsageEvent):
                    delta = event.usage
                    if model_session is not None and isinstance(model_session.model, OpenAICompatClient):
                        # The transport already committed the authoritative receipt. Only
                        # the first report of a reply issued to this Run updates the Run display.
                        delta = model_session.unreported.pop(event.request_id, None)
                        if delta is None:
                            continue
                    usage = _add_usage(usage, delta)
                    outcome.usage = usage
                    if meter is not None:
                        meter.usage = usage
                    else:
                        self.repo.update_run(run.id, usage=usage)
                        self.repo.append_event(task.conversation_id, "worker.usage", {
                            "usage": delta.model_dump(mode="json"),
                            "total": usage.model_dump(mode="json"),
                            "task_id": task.id,
                            "run_id": run.id,
                            **({"request_id": event.request_id}
                               if model_session is not None and event.request_id is not None else {}),
                        }, "untrusted")
                    if control is not None and control.stop_deadline is not None:
                        continue  # Keep accounting during stop without cutting its grace short.
                    tokens = usage.input_tokens + usage.output_tokens
                    if brief.budget.max_tokens is not None and tokens > brief.budget.max_tokens:
                        outcome.error = f"token budget exceeded: {tokens} > {brief.budget.max_tokens}"
                        outcome.retryable = False
                        await self._kill_tree(process)
                        break
                    if (brief.budget.max_cost_usd is not None
                            and usage.cost_usd > brief.budget.max_cost_usd):
                        outcome.error = (
                            f"cost budget exceeded: {usage.cost_usd} > {brief.budget.max_cost_usd}")
                        outcome.retryable = False
                        await self._kill_tree(process)
                        break
                    if outcome.usage_interrupted:
                        await self._kill_tree(process)
                        break
                elif isinstance(event, (PiProviderEvent, PiSubscriptionEvent)):
                    if meter is None:
                        outcome.error, outcome.retryable = "Unexpected Pi subscription event", False
                        await self._kill_tree(process)
                        break
                    if isinstance(event, PiProviderEvent):
                        meter.failed(event.failure.reason, event.failure.reset_at)
                    else:
                        meter.attempt(event.attempt, event.observable)
                elif isinstance(event, PiSessionEvent):
                    if control is None:
                        outcome.error, outcome.retryable = "Unexpected Pi session event", False
                        await self._kill_tree(process)
                        break
                    outcome.context_tokens = event.context_tokens
                    outcome.rotation = event.rotate
                elif isinstance(event, SideEffectEvent):
                    outcome.reported_side_effect = True
                    effect = self.repo.add(SideEffect(
                        conversation_id=task.conversation_id, run_id=run.id,
                        action=event.action, resource_key=event.resource_key,
                        details=event.details,
                    ))
                    self.repo.append_event(task.conversation_id, "worker.side_effect", {
                        **event.model_dump(mode="json"), "side_effect_id": effect.id,
                        "task_id": task.id, "run_id": run.id,
                    }, "untrusted")
                elif isinstance(event, DelegateEvent):
                    if control is None:
                        outcome.error, outcome.retryable = "Unexpected Pi delegate event", False
                        await self._kill_tree(process)
                        break
                    try:
                        decision = self._handle_delegate_event(task, run, event)
                        outcome.attempted_delegation |= decision.get("status") == "outline_required"
                    except DelegationError as exc:
                        LOG.warning("Rejected delegate request for task %s: %s", task.id, exc)
                else:
                    report = event
                    if meter is not None and isinstance(report, FailedReport) and report.provider_failure:
                        failure = report.provider_failure
                        meter.failed(failure.reason, failure.reset_at)
                    self.repo.append_event(task.conversation_id, "worker.report", {
                        **event.model_dump(mode="json"), "task_id": task.id, "run_id": run.id,
                    }, "untrusted")
        except asyncio.CancelledError:
            if stderr_task is not None:
                stderr_task.cancel()
            await self._kill_tree(process)
            raise

        # Both of these are bounded: a live process left over from stdout EOF, or a
        # grandchild that inherited stderr, must never hang the Run slot.
        if process.returncode is None:
            try:
                await asyncio.wait_for(process.wait(), KILL_TIMEOUT_S)
            except TimeoutError:
                await self._kill_tree(process)
                if outcome.error is None:
                    outcome.error = "worker did not exit after stdout closed"
                    outcome.retryable = True
        if stderr_task is not None:
            try:
                outcome.stderr = await asyncio.wait_for(
                    asyncio.shield(stderr_task), KILL_TIMEOUT_S)
            except TimeoutError:
                stderr_task.cancel()
                with suppress(BaseException):
                    await stderr_task
            except asyncio.CancelledError:
                raise
        outcome.exit_code = process.returncode
        outcome.report = report
        if (meter is not None and not isinstance(meter.subscription, _ExternalSubscription)
                and outcome.error is None and (outcome.rotation is not None or report is not None)):
            meter.stream_complete = True
        if outcome.error is None and isinstance(report, FailedReport):
            outcome.retryable = report.retryable
        if (report is None and outcome.rotation is None and outcome.error is None
                and outcome.model_block is None and not outcome.usage_interrupted):
            outcome.error = "worker exited without report"
            outcome.retryable = True
        return outcome

    async def _verify(self, brief: Brief, workdir: Path,
                      timeout_s: float, *, is_coding: bool = False) -> tuple[bool, str | None]:
        options: dict = {} if os.name == "nt" else {"start_new_session": True}
        if is_coding or _worker_kind(brief) == "external":
            env = self._worker_env(brief, credentials=False) if _worker_kind(brief) == "external" else dict(os.environ)
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            options["env"] = env
        with (tempfile.TemporaryDirectory(prefix="lavender-verify-") if is_coding else suppress()) as tmp_cache:
            cache_dir = Path(tmp_cache) if is_coding and tmp_cache else None
            for command in brief.verify:
                try:
                    argv = self._verify_argv(
                        command,
                        workdir=workdir if is_coding else None,
                        cache_dir=cache_dir,
                    )
                except ValueError as exc:
                    return False, str(exc)
                try:
                    process = await spawn_process(
                        *argv, cwd=workdir, stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE, **options,
                    )
                except Exception as exc:
                    return False, f"verify could not start: {argv[0]}: {exc}"
                communicate = asyncio.ensure_future(process.communicate())
                try:
                    stdout, stderr = await asyncio.wait_for(
                        asyncio.shield(communicate), timeout_s)
                except TimeoutError:
                    await self._kill_tree(process)
                    with suppress(Exception):
                        await communicate
                    return False, f"verify timed out: {argv[0]}"
                except asyncio.CancelledError:
                    await self._kill_tree(process)
                    with suppress(Exception):
                        await communicate
                    raise
                finally:
                    await self._kill_tree(process)
                if process.returncode != 0:
                    tail = (stderr or b"").decode("utf-8", "replace").replace("\r\n", "\n")[-1000:]
                    return False, f"verify failed ({process.returncode}): {argv[0]}\n{tail}".strip()
        return True, None

    def _verify_argv(
        self,
        command,
        *,
        workdir: Path | None = None,
        cache_dir: Path | None = None,
    ) -> list[str]:
        if (not isinstance(command, list) or not command
                or any(not isinstance(part, str) or not part for part in command)):
            raise ValueError("verify must be a list of argv lists")
        if command[0] == "pytest":
            args = list(command[1:])
            if cache_dir is not None and not any(part.startswith("cache_dir=") for part in args):
                args.extend(["-o", f"cache_dir={cache_dir}"])
            return [sys.executable, "-m", "pytest", *args]
        if workdir is not None:
            validated, _ = validate_relative_subpath(
                workdir, command[0], allow_missing=True, expect_file=False, reject_internal=True,
            )
            if _lstat_if_present(validated) is not None:
                safe_task_path(workdir, validated, allow_missing=False, expect_file=True)
                return [sys.executable, str(validated), *command[1:]]
        script = self._path(command[0])
        if not script.is_relative_to(self.workspace):
            raise ValueError("verify script must stay inside the workspace")
        return [sys.executable, str(script), *command[1:]]

    def _rollback_staged_promotion(
        self, task: Task, run: Run, artifacts: list[str], promotion: _StagedPromotion,
    ) -> None:
        try:
            promotion.rollback()
        except Exception as rb_exc:
            reason = redact(f"artifact promotion rollback failed: {rb_exc}")
            self.repo.append_event(task.conversation_id, "shared.promote_failed", {
                "task_id": task.id, "run_id": run.id,
                "reason": reason[:1000], "artifacts": list(artifacts),
            }, "core")
            raise

    def _deliver(self, run: Run, task: Task, report: DeliveredReport, *,
                 merged_artifacts: set[str] | None = None, **finish_options) -> Run:
        summary = redact(report.summary)[:RESULT_SUMMARY_LIMIT]
        artifacts = public_artifacts(report.artifacts)
        if task.kind == "background":
            artifacts = self._background_artifacts(run, artifacts)
        result = Result(task_id=task.id, run_id=run.id, summary=summary,
                        artifacts=artifacts)
        if task.kind == "background":
            return self._deliver_background(run, task, result, **finish_options)
        brief = self.repo.get(Brief, run.brief_id)
        stored_run = self.repo.get(Run, run.id)
        thread = self.repo.thread_for_task(task.id)
        paths = [] if thread is not None else run_paths(self.repo, task, brief)
        is_multi = task.kind == "multi_step"
        publishable = ([] if thread is not None else artifacts if not is_multi else
                       [path for path in paths if path in artifacts and path in (merged_artifacts or ())])
        promotion: _StagedPromotion | None = None
        if (stored_run.status == "running" and (task.kind == "single_step" or is_multi)
                and not self._is_background_workdir(task, brief) and publishable):
            try:
                promotion = _promote_artifacts(
                    self.repo,
                    self.workspace,
                    task,
                    stored_run,
                    publishable,
                    source_dir=self._task_dir(task) if is_multi else self._workdir(task, brief, stored_run),
                    allow_running_admission=True,
                )
                if promotion is None:
                    raise ValueError("artifact promotion blocked by run or task safety state")
            except Exception as exc:
                reason = redact(f"artifact promotion failed: {exc}")
                self.repo.append_event(task.conversation_id, "shared.promote_failed", {
                    "task_id": task.id, "run_id": run.id,
                    "reason": reason[:1000], "artifacts": list(artifacts),
                }, "core")
                try:
                    restored = self.rollback(run)
                except Exception:
                    restored = False
                if not restored:
                    reason += "; rollback incomplete"
                try:
                    failed = self.repo.finish_run(run.id, "failed")
                except ValueError:
                    failed = self.repo.get(Run, run.id)
                self.repo.append_event(task.conversation_id, "run.failed", {
                    "task_id": task.id, "run_id": run.id, "reason": reason,
                    "retryable": False, "will_retry": False,
                }, "core")
                self.repo.update_task(task.id, status="waiting_user")
                self._failed_card(task, failed, reason)
                self._notify_delegate_parent(task, failed, status="failed", reason=reason)
                return failed
        waiting = self._waiting(task)

        def result_payload() -> dict:
            return {
                "result": result.model_dump(mode="json"), "task_id": task.id, "run_id": run.id,
                "waiting_user": waiting, "waiting": waiting,
                "card": {"kind": "task_result", "summary": summary, "artifacts": artifacts, "waiting_user": waiting},
            }

        try:
            if paths:
                approvals, skipped = (self.workspace_delivery.propose(task, run, paths, promotion.promoted if promotion else [])
                                      if self.workspace_delivery is not None else ([], paths))
                note = "工作区尚未写入。"
                if approvals:
                    note += f"{len(approvals)} 个文件等待落盘审批。"
                if skipped:
                    note += f"{len(skipped)} 个目标未生成提议（缺少对应的已验收产物或未通过安全检查）。"
                summary = summary[:RESULT_SUMMARY_LIMIT - len(note) - 1] + "\n" + note
                result = result.model_copy(update={"summary": summary})
                finish_options["workspace_delivery"] = (result, result_payload(), approvals)
            if thread is not None:
                finish_options["thread_result"] = (result, result_payload())
            finished = self.repo.finish_run(run.id, "delivered", **finish_options)
        except ValueError:
            if promotion is not None:
                self._rollback_staged_promotion(task, run, artifacts, promotion)
            finished = self.repo.get(Run, run.id)
            if finished.status in {"cancelled", "failed", "stuck"}:
                return finished
            raise
        except Exception:
            if promotion is not None:
                self._rollback_staged_promotion(task, run, artifacts, promotion)
            raise
        if finished.status != "delivered":
            if promotion is not None:
                self._rollback_staged_promotion(task, run, artifacts, promotion)
            return finished
        if promotion is not None:
            promotion.commit()
            _emit_shared_promoted(
                self.repo, task, finished, promotion.promoted, promotion.hashes, promotion.events,
            )
        if not paths and thread is None:
            self.repo.record_result(result, "result.created", result_payload(), "untrusted")
            recurring = not task.one_shot and isinstance(brief.context.get("subscription"), dict)
            self.repo.update_task(task.id, status="open" if recurring else "completed")
        self._notify_delegate_parent(
            task,
            finished,
            status="delivered",
            summary=summary,
            artifacts=artifacts,
        )
        return finished

    def _background_artifacts(self, run: Run, artifacts: list[str]) -> list[str]:
        """Rewrite workdir-relative artifacts as Router-workspace-relative paths."""
        brief = self.repo.get(Brief, run.brief_id)
        prefix = brief.context.get("artifact_prefix")
        if not isinstance(prefix, str) or not prefix:
            return artifacts
        mapped = []
        for path in artifacts:
            clean = str(path).replace("\\", "/").lstrip("/")
            while clean.startswith("./"):
                clean = clean[2:]
            mapped.append(f"{prefix.rstrip('/')}/{clean}" if clean else prefix.rstrip("/"))
        return mapped

    def _deliver_background(self, run: Run, task: Task, result: Result, **finish_options) -> Run:
        self.repo.record_result(result, "background.completed", {
            "task_id": task.id, "run_id": run.id, "result_id": result.id,
            "summary": result.summary, "artifacts": result.artifacts,
        }, "untrusted")
        try:
            finished = self.repo.finish_run(run.id, "delivered", **finish_options)
        except ValueError:
            finished = self.repo.get(Run, run.id)
        self.repo.update_task(task.id, status="completed")
        return finished

    def _stuck(self, run: Run, task: Task, report: StuckReport, *, model_blocked: bool = False,
               **finish_options) -> Run:
        if task.kind == "background" and not model_blocked:
            return self._fail(run, task, f"needs input: {report.question}",
                              _Outcome(), False, False)
        if report.need in {"approval", "permission"} and self.repo.thread_for_task(task.id) is not None:
            return self.repo.finish_run(run.id, "stuck", thread_approval=report, **finish_options)
        try:
            finished = self.repo.finish_run(run.id, "stuck", thread_question=report.question, **finish_options)
        except ValueError:
            finished = self.repo.get(Run, run.id)
        if finished.status != "stuck":
            return finished
        if finish_options.get("pi_checkpoint") is None or self.repo.thread_for_task(task.id) is None:
            self.repo.update_task(task.id, status="waiting_user")
        self.repo.append_event(task.conversation_id, "card.inserted", {
            "kind": "task_stuck", "task_id": task.id, "run_id": run.id,
            "question": redact(report.question), "handoff_ref": report.handoff_ref,
            "waiting_user": True,
            "buttons": [
                {"label": "answer", "action": "answer_task", "task_id": task.id},
                {"label": "cancel", "action": "cancel_task", "task_id": task.id},
            ],
            "button_actions": ["answer", "cancel"],
        }, "untrusted")
        self._notify_delegate_parent(task, finished, status="stuck", question=report.question)
        return finished

    def _fail(self, run: Run, task: Task, reason: str, outcome: _Outcome,
              retryable: bool, will_retry: bool, *, outline_retry: Run | None = None) -> Run:
        reason = redact(reason)
        provider_pause = isinstance(outcome.report, FailedReport) and outcome.report.provider_failure is not None
        if task.kind == "background" and not provider_pause:
            return self._fail_background(run, task, reason)
        stored = self.repo.get(Run, run.id)
        if self.repo.thread_for_task(task.id) is not None:
            clean = restored = False  # User folders/worktrees are never rolled back by the dossier runner.
        else:
            brief = self.repo.get(Brief, run.brief_id)
            workdir = self._workdir(task, brief, run)
            ignore_names = self._ignore_for_run(task, brief, stored, workdir)
            clean = provider_pause and stored.snapshot_ref and draft_matches_snapshot(
                workdir, self._path(stored.snapshot_ref), ignore_names=ignore_names)
            restored = clean or (stored.snapshot_ref is not None and self.rollback(run))
        if not restored and (provider_pause or stored.snapshot_ref is not None):
            reason += "; rollback incomplete"
            retryable = will_retry = outcome.retryable = False
        try:
            if outline_retry is not None and will_retry:
                failed = self.repo.finish_run(run.id, "failed", outline_retry=(outline_retry, reason))
            else:
                failed = self.repo.finish_run(run.id, "failed", failure_reason=reason)
        except ValueError:
            failed = self.repo.get(Run, run.id)
            if outline_retry is not None and will_retry:
                retryable = will_retry = outcome.retryable = False
        stderr = redact(outcome.stderr.decode("utf-8", "replace").replace("\r\n", "\n"))[-3000:]
        self.repo.append_event(task.conversation_id, "run.failed", {
            "task_id": task.id, "run_id": run.id, "reason": reason,
            "retryable": retryable, "will_retry": will_retry,
            "timeout": outcome.timed_out, "exit_code": outcome.exit_code,
            **({"policy_reason": outcome.policy_reason} if outcome.policy_reason is not None else {}),
            "stderr": stderr,
        }, "untrusted")
        if outcome.stopped:
            self._notify_delegate_parent(task, failed, status="failed", reason=reason)
            return failed  # The scheduler owns Task state for an explicit stop.
        if will_retry:
            if outline_retry is None:
                self.repo.update_task(task.id, status="open")
            return failed
        self.repo.update_task(task.id, status="waiting_user")
        if provider_pause:
            if restored:
                self.repo.append_event(task.conversation_id, "adapter.draft_ready", {
                    "task_id": task.id, "run_id": run.id, "rolled_back": not clean,
                })
            self._notify_delegate_parent(task, failed, status="failed", reason=reason)
            return failed
        if retryable:
            self._paused_card(task, failed, reason)
        else:
            self._failed_card(task, failed, reason)
        self._notify_delegate_parent(task, failed, status="failed", reason=reason)
        return failed

    def _fail_background(self, run: Run, task: Task, reason: str) -> Run:
        if not self.rollback(run):
            reason += "; rollback incomplete"
        try:
            failed = self.repo.finish_run(run.id, "failed")
        except ValueError:
            failed = self.repo.get(Run, run.id)
        self.repo.append_event(task.conversation_id, "background.failed", {
            "task_id": task.id, "run_id": run.id, "reason": reason[:1000],
        }, "untrusted")
        self.repo.update_task(task.id, status="failed")
        return failed

    def is_pi_run(self, run: Run) -> bool:
        return (self._worker_argv_override is None and pi_brief(self.repo.get(Brief, run.brief_id))) or (
            (thread := self.repo.thread_for_task(run.task_id)) is not None and thread["adapter"] == "pi_rpc")

    def requires_confirmed_owner(self, run: Run) -> bool:
        return self.is_pi_run(run) or self.repo.thread_for_task(run.task_id) is not None

    async def _drain_owner(self, run_id: str, process, *, confirm_tree: bool = False) -> None:
        is_pi_owner = run_id in self._pi_owners
        if is_pi_owner or confirm_tree:
            job = getattr(process, "_lavender_job", None)
            # An unsuccessful Win32 drain can close the Job handle in its finally block.
            if job is not None and not job.handle and not getattr(process, "_lavender_reaped", False):
                raise RuntimeError(f"{'Pi' if is_pi_owner else 'Worker'} Job drain is unconfirmed")
        await self._kill_tree(process)
        if (is_pi_owner or confirm_tree) and process.returncode is None:
            raise RuntimeError(f"{'Pi' if is_pi_owner else 'Worker'} process exit is unconfirmed")
        self._pi_owners.discard(run_id)
        meter = self._subscription_runs.get(run_id)
        if meter is not None:
            meter.drained()

    def local_pi_owner_gone(self, run_id: str) -> bool:
        """Use only for Runs dispatched by this process, never for cold leases."""
        return run_id not in self._pi_owners

    def pi_owner_unconfirmed(self, task: Task, *, events=None) -> bool:
        return pi_owner_unconfirmed(self.repo, task, events=events)

    def expire(self, run: Run, task: Task, reason: str, *, owner_gone: bool = False) -> Run:
        is_pi = self.is_pi_run(run)
        thread = self.repo.thread_for_task(run.task_id)
        if is_pi or thread is not None:
            stored = self.repo.get(Run, run.id)
            if stored.status not in {"pending", "running"}:
                return stored
            if not owner_gone or not stored.snapshot_ref:
                if not owner_gone:
                    name = "Pi" if is_pi else "Claude" if thread["adapter"] == CLAUDE else "Codex"
                    reason += f"; {name} process ownership unconfirmed"
                reason = redact(reason)
                try:
                    if thread is None:
                        failed = self.repo.finish_run(run.id, "failed")
                    else:
                        # Reuse the historical Pi ownership marker so all scheduling gates see it.
                        failed = self.repo.finish_run(run.id, "failed", pi_owner_lost=not owner_gone,
                                                      failure_reason=reason)
                except ValueError:
                    return self.repo.get(Run, run.id)
                if not owner_gone and thread is None:
                    self.repo.append_event(task.conversation_id, "pi.owner_unconfirmed", {
                        "task_id": task.id, "run_id": run.id,
                    })
                self.repo.append_event(task.conversation_id, "run.failed", {
                    "task_id": task.id, "run_id": run.id, "reason": reason,
                    "retryable": False, "will_retry": False,
                })
                self.repo.update_task(task.id, status="waiting_user")
                self._failed_card(task, failed, reason, show_retry=owner_gone)
                self._notify_delegate_parent(task, failed, status="failed", reason=reason)
                return failed
            outcome = _Outcome()
            retry = task.kind != "background" and thread is None and run.retry_count < MAX_RETRIES
            failed = self._fail(run, task, reason, outcome, is_pi, retry)
            if retry and outcome.retryable:
                self._next_run(run, task)
            return failed
        if task.kind == "background":
            return self._fail(run, task, reason, _Outcome(), False, False)
        if not self.rollback(run):
            reason += "; rollback incomplete"
        try:
            failed = self.repo.finish_run(run.id, "failed")
        except ValueError:
            failed = self.repo.get(Run, run.id)
            if failed.status != "failed":
                return failed
        self.repo.append_event(task.conversation_id, "run.failed", {
            "task_id": task.id, "run_id": run.id, "reason": reason,
            "retryable": False, "will_retry": False,
        }, "untrusted")
        self.repo.update_task(task.id, status="waiting_user")
        self._failed_card(task, failed, reason)
        self._notify_delegate_parent(task, failed, status="failed", reason=reason)
        return failed

    def _paused_card(self, task: Task, run: Run, reason: str) -> None:
        self.repo.append_event(task.conversation_id, "card.inserted", {
            "kind": "task_paused", "task_id": task.id, "run_id": run.id,
            "reason": reason[:2000], "waiting_user": True,
            "buttons": [
                {"label": "retry", "action": "retry_task", "task_id": task.id},
                {"label": "cancel", "action": "cancel_task", "task_id": task.id},
            ],
            "button_actions": ["retry", "cancel"],
        }, "untrusted")

    def _failed_card(self, task: Task, run: Run, reason: str, *, show_retry: bool = True) -> None:
        actions = ["retry", "cancel"] if show_retry else ["cancel"]
        self.repo.append_event(task.conversation_id, "card.inserted", {
            "kind": "task_failed", "task_id": task.id, "run_id": run.id,
            "reason": reason[:2000], "retryable": False, "waiting_user": True,
            "buttons": [{"label": action, "action": f"{action}_task", "task_id": task.id}
                        for action in actions],
            "button_actions": actions,
        }, "untrusted")

    def _retry_run(self, run: Run, task: Task) -> Run:
        current = self.repo.current_brief(task.id)
        return Run(
            task_id=task.id, brief_id=current.id if current is not None else run.brief_id,
            status="pending", retry_count=run.retry_count + 1,
        )

    def _next_run(self, run: Run, task: Task) -> Run:
        return self.repo.add(self._retry_run(run, task))

    async def _cancel_run(self, run: Run, task: Task,
                          process: asyncio.subprocess.Process | None = None) -> None:
        thread = self.repo.thread_for_task(task.id)
        if process is not None:
            await self._drain_owner(run.id, process, confirm_tree=(
                thread is not None or worker_for_task(self.repo, task.id) is not None))
        if thread is not None and not self.local_pi_owner_gone(run.id):
            raise RuntimeError("Pi process exit is unconfirmed")
        self._processes.pop(run.id, None)
        restored = self.rollback(run)
        try:
            cancelled = self.repo.finish_run(run.id, "cancelled")
        except ValueError:
            return
        # Thread shutdown leaves the thread available for an explicit prompt, not a replay.
        if thread is not None and self.repo.get(Task, task.id).status == "running":
            self.repo.update_task(task.id, status="open")
        self.repo.append_event(task.conversation_id, "run.cancelled",
                               {"task_id": task.id, "run_id": run.id,
                                "rollback_complete": restored})
        self._notify_delegate_parent(task, cancelled, status="cancelled", reason="delegated child cancelled")

    def rollback(self, run: Run) -> bool:
        if self.repo.thread_for_task(run.task_id) is not None:
            return False
        stored = self.repo.get(Run, run.id)
        reference = stored.snapshot_ref or run.snapshot_ref
        if not reference:
            return False
        snapshot = Path(reference)
        if not snapshot.is_absolute():
            snapshot = self.workspace / snapshot
        task = self.repo.get(Task, run.task_id)
        brief = self.repo.get(Brief, run.brief_id)
        workdir = self._workdir(task, brief, run)
        failed = self._failed_dir(task, run, brief)
        is_pi = self._worker_argv_override is None and pi_brief(brief)
        archive = self.workspace / ".lavender" / "runs" / run.id / "failed-pi-session"
        ignore_names = self._ignore_for_run(task, brief, stored, workdir)
        return rollback_directory(
            workdir, snapshot, failed, pi_session=is_pi,
            pi_archive=archive if is_pi else None, ignore_names=ignore_names,
        )

    def _write_outputs(self, run_dir: Path, outcome: _Outcome) -> None:
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "stdout.txt").write_text(redact_output(outcome.stdout.decode("utf-8", "replace")), encoding="utf-8")
        (run_dir / "stderr.txt").write_text(redact_output(outcome.stderr.decode("utf-8", "replace")), encoding="utf-8")

    def _waiting(self, task: Task) -> bool:
        """No new user message in the conversation since the Task was created."""
        return not any(message.created_at > task.created_at
                       for message in self.repo.list(
                           Message, conversation_id=task.conversation_id))

    def _current_mandate(self, task: Task):
        mandate = self.repo.current_mandate(task.id)
        if mandate is None and task.parent_task_id is not None:
            mandate = self.repo.current_mandate(task.parent_task_id)
        return mandate

    def _context(self, task: Task, run: Run, brief: Brief) -> dict:
        previous = [item for item in self.repo.list(Run, task_id=task.id) if item.id != run.id]
        results = self.repo.list(Result, task_id=task.id)
        last_result = results[-1].model_dump(mode="json") if results else None
        events = self.repo.events(conversation_id=task.conversation_id)
        answers = [event for event in events
                   if event.kind == "task.answer" and event.payload.get("task_id") == task.id]
        handoffs = [event for event in events
                    if event.kind == "task.handoff" and event.payload.get("task_id") == task.id]
        feedback = self.repo.unconsumed_feedback(task.id)
        answer = answers[-1].payload.get("answer") if answers else None
        handoff_note = brief.context.get("handoff_note")
        if handoffs:
            handoff_note = handoffs[-1].payload.get("handoff_note") or handoff_note
        previous_ids = {item.id for item in previous}
        dead_ends = [
            event.payload.get("reason", "") for event in events
            if event.kind == "run.failed"
            and event.payload.get("task_id") == task.id
            and event.payload.get("run_id") in previous_ids
        ]
        side_effects = [
            {
                "id": effect.id, "run_id": effect.run_id, "action": effect.action,
                "resource_key": effect.resource_key, "details": effect.details,
            }
            for effect in self.repo.list(SideEffect)
            if effect.run_id in previous_ids
        ]
        context = {
            "runs_so_far": len(previous),
            "run_count": len(previous),
            "run_number": len(previous) + 1,
            "retry_count": run.retry_count,
            "last_result": last_result,
            "last_result_summary": last_result["summary"] if last_result else None,
            "handoff_note": handoff_note,
            "answer": answer,
            "user_answer": answer,
            "feedback": [item.text for item in feedback],
            "feedback_records": [item.model_dump(mode="json") for item in feedback],
        }
        mandate = self._current_mandate(task)
        if mandate is not None:
            context["mandate"] = {**mandate.model_dump(mode="json"), "read_only": True}
        export_paths = run_paths(self.repo, task, brief) or brief.context.get("workspace_delivery_artifacts")
        if export_paths:
            context["workspace_delivery"] = {
                "artifact_paths": export_paths,
                "instruction": "Produce and report matching relative files in your private work directory. "
                               "Do not write the user's workspace. Core will request approval after acceptance.",
            }
        if "step" in brief.context:
            context["step"] = brief.context["step"]
        if "delegate" in brief.context:
            context["delegate"] = brief.context["delegate"]
        for key in (
            "promoted_handle",
            "promoted_handle_id",
            "promoted_handle_kind",
            "handoff_path",
            "shared_handoff_path",
        ):
            if key in brief.context:
                context[key] = brief.context[key]
        delegate_results = [
            item
            for item in self.repo.inbox(task.id, task=task, events=events, unconsumed_feedback=feedback)
            if item.get("kind") == "delegate.result" and item.get("trust") == "core"
        ]
        if delegate_results:
            context["delegate_results"] = delegate_results
        if dead_ends or side_effects:
            context["epitaph"] = {"dead_ends": dead_ends, "side_effects": side_effects}
            context["dead_ends"] = dead_ends
            context["side_effects"] = side_effects
        source_message_ids = brief.context.get("source_message_ids")
        if isinstance(source_message_ids, list) and source_message_ids:
            attached: list[dict] = []
            seen_att_ids: set[str] = set()
            for mid in source_message_ids:
                if not isinstance(mid, str) or not mid:
                    continue
                try:
                    src_msg = self.repo.get(Message, mid)
                except KeyError:
                    continue
                for att in src_msg.attachments:
                    if not isinstance(att, dict):
                        continue
                    aid = att.get("id")
                    if not isinstance(aid, str) or not _SAFE_ATTACHMENT_ID_RE.fullmatch(aid) or aid in seen_att_ids:
                        continue
                    seen_att_ids.add(aid)
                    raw_name = att.get("filename") if isinstance(att.get("filename"), str) else ""
                    safe_name, rel_path = _staged_attachment_rel(aid, raw_name)
                    mime = att.get("mime") if isinstance(att.get("mime"), str) and att.get("mime") else "application/octet-stream"
                    size = att.get("size") if isinstance(att.get("size"), int) and att.get("size") >= 0 else 0
                    attached.append({
                        "id": aid,
                        "filename": safe_name,
                        "mime": mime,
                        "size": size,
                        "path": rel_path,
                        "read_only": True,
                    })
            if attached:
                context["attachments"] = attached
        return context

    def _worker_env(self, brief: Brief, *, credentials: bool = True, pi_thread: bool = False) -> dict[str, str]:
        runtime = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
                   "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "LANG", "LC_ALL",
                   "SYSTEMDRIVE", "HOMEDRIVE", "HOMEPATH", "OS", "USER", "USERNAME",
                   "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR",
                   "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
                   "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES",
                   "COMMONPROGRAMFILES(X86)", "COMMONPROGRAMW6432", "ALLUSERSPROFILE", "PUBLIC",
                   "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS"}
        if self._worker_argv_override is not None and credentials:
            # A host-supplied command may need application-specific variables.
            # Strip adapter declarations (including any other argv) and credentials.
            adapters = (*external.DEFAULT_ADAPTERS.values(), *external.registry().values())
            private = {key for adapter in adapters for key in adapter.credential_env}
            private.update({"ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"})
            private.update({external.ENV_CONFIG, "LAVENDER_MODEL", "LAVENDER_PI_RPC_ARGV"})
            return {key: value for key, value in os.environ.items()
                    if key.upper() not in private and not key.upper().startswith("LAVENDER_MODEL_")}

        # Managed workers use an allowlist; custom adapters can declare arbitrary credential names.
        kind = _worker_kind(brief) if self._worker_argv_override is None else None
        selected = external_adapter(brief) if kind == "external" else None
        allowed = set(runtime)
        if selected and credentials:
            allowed.update(selected[1].credential_env)
            allowed.update({"LAVENDER_EXTERNAL_SANDBOX", "LAVENDER_EXTERNAL_EXIT_IDLE_S"})
        elif kind == CODEX:
            allowed.add("CODEX_HOME")
        elif kind == CLAUDE:
            allowed.update({"CLAUDE_CONFIG_DIR", "CLAUDE_CODE_GIT_BASH_PATH"})
            if credentials:
                allowed.add("ANTHROPIC_API_KEY")
                if os.environ.get("ANTHROPIC_API_KEY", "").strip():
                    allowed.add("ANTHROPIC_BASE_URL")
        elif kind == GEMINI and credentials:
            allowed.update(gemini_acp.CREDENTIAL_ENV)
        elif kind == "pi_rpc":
            allowed.update({"LAVENDER_PI_RPC_ARGV", "LAVENDER_PI_PROVIDER", "LAVENDER_PI_MODEL",
                            "LAVENDER_PI_PRICES", "LAVENDER_PI_RPC_ALLOW_UNSANDBOXED", "LAVENDER_EXTERNAL_SANDBOX",
                            "LAVENDER_PI_SEED_HOME", "PI_CODING_AGENT_DIR",
                            "LAVENDER_PI_SESSION_SOFT_TOKENS", "LAVENDER_PI_SESSION_LONG_HISTORY_TOKENS",
                            "LAVENDER_PI_SESSION_IDLE_S", "LAVENDER_PI_COMPACT_TIMEOUT_S"})
            if pi_thread:
                allowed.update({"LAVENDER_PI_SUBSCRIPTION_PROFILE", "LAVENDER_PI_THREAD_ALLOW_UNSANDBOXED"})
                if credentials:
                    from lavender.worker.pi_thread_auth import API_KEY_ENV, PI_API_KEY_PREFIX
                    allowed.update(API_KEY_ENV)
                    allowed.update(key.upper() for key in os.environ if key.upper().startswith(PI_API_KEY_PREFIX))
        elif self._worker_argv_override is None and credentials:
            allowed.add("LAVENDER_WORKER_MODEL")
            if not os.environ.get("LAVENDER_WORKER_MODEL", "").startswith("fake:"):
                allowed.update(MODEL_ENV_VARS)
        values = {key: value for key, value in os.environ.items() if key.upper() in allowed}
        if selected and credentials:
            overrides = json.loads(os.environ.get(external.ENV_CONFIG) or "{}")
            if selected[0] in overrides:
                values[external.ENV_CONFIG] = json.dumps({selected[0]: overrides[selected[0]]})
        return values

    def _worker_argv(self, brief: Brief | None = None) -> list[str]:
        value = self._worker_argv_override
        kind = _worker_kind(brief)
        # Task files and PYTHONPATH must never supply code to the trusted adapters.
        if value is None and kind == "external":
            value = [sys.executable, "-I", "-m", "lavender.worker.external", str(brief.context["worker"].get("cli"))]
        elif value is None and kind == CODEX:
            value = [sys.executable, "-I", "-m", "lavender.worker.codex_app_server"]
        elif value is None and kind == CLAUDE:
            value = [sys.executable, "-I", "-m", "lavender.worker.claude_cli"]
        elif value is None and kind == GEMINI:
            value = [sys.executable, "-I", "-m", "lavender.worker.gemini_acp"]
        elif value is None and kind == "pi_rpc":
            value = [sys.executable, "-I", "-m", "lavender.worker.pi_rpc"]
        elif self._worker_argv_override is None and is_paid(brief):
            value = [sys.executable, "-I", "-m", "lavender.worker"]
        if value is None:
            value = list(DEFAULT_WORKER_ARGV)
        if (not isinstance(value, list) or not value
                or any(not isinstance(item, str) or not item for item in value)):
            raise ValueError("worker_argv must be a non-empty list of strings")
        return list(value)

    def _heartbeat_s(self, brief: Brief) -> float:
        value = (self._heartbeat_override if self._heartbeat_override is not None
                 else brief.context.get("heartbeat_s"))
        return _positive_number(value, HEARTBEAT_S)

    def _verify_timeout(self, brief: Brief) -> float:
        value = (self._verify_timeout_override if self._verify_timeout_override is not None
                 else brief.context.get("verify_timeout_s"))
        return _positive_number(value, VERIFY_TIMEOUT_S)


def _positive_number(value, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default
