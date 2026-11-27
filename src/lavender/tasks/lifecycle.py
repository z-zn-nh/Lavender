"""Deterministic hot / warm / cold dossier lifecycle classification and W4i cold teardown."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import errno
import hashlib
import json
import ntpath
import os
from pathlib import Path, PurePosixPath
import stat
from typing import Literal, TypeVar
from uuid import uuid4

from lavender.artifacts import public_artifacts
from lavender.constants import HOT_HOURS, WARM_DAYS
from lavender.db import Repository
from lavender.events.models import EXTERNAL_SOURCE_FACT
from lavender.models import Approval, Brief, Event, Feedback, Result, Run, Task
from lavender.models.common import utcnow
from lavender.router.security import SNAPSHOT_META_KIND

from .archive import _last_activity, _trusted_activity_stamps
from .dossier import _cooldown_reason, _hold_reason
from .snapshots import (
    _lstat_if_present, is_link_or_reparse, safe_task_path, snapshot_meta_path, validate_relative_subpath,
    walk_plain_tree,
)
from .worktree import (
    WorktreeBusyError, WorktreeColdState, WorktreeError, _existing_ancestor, _run_git_sync,
    coding_repo_path, inspect_worktree_cold_state, teardown_worktree_to_trash,
)

DossierStage = Literal["hot", "warm", "cold"]

HOT_WINDOW = timedelta(hours=HOT_HOURS)
WARM_WINDOW = timedelta(days=WARM_DAYS)

_ACTIVE_TASK_STATUSES = {"open", "running", "waiting_user", "failed"}
_FINISHED_RUN_STATUSES = {"delivered", "stuck", "failed", "cancelled"}
_TRUSTED_ACTIVITY_LEVELS = {"core", "user_typed"}
_USER_FACT_KINDS = {"router.quote", "task.answer", "mandate.versioned", "feedback.created"}
_TRASH_DIRNAME = ".trash"
_TRASH_MANIFEST_DIRNAME = ".manifest"
_TASK_TRASH_SUBDIRS = ("drafts", ".failed_runs", "snapshots", ".lavender-cli-tmp", ".lavender")
_WORKSPACE_RUN_TRASH_SUBDIRS = ("runs", "snapshots", "shared_snapshots")

_T = TypeVar("_T")


def group_by_task_id(items: Iterable[_T]) -> dict[str, list[_T]]:
    """Group rows by their ``task_id`` attribute in a single pass."""
    grouped: dict[str, list[_T]] = {}
    for item in items:
        tid = getattr(item, "task_id", None)
        if isinstance(tid, str) and tid:
            grouped.setdefault(tid, []).append(item)
    return grouped


def bucket_events(
    events: Sequence[Event],
) -> tuple[dict[str, list[Event]], dict[str, list[Event]]]:
    """Bucket a conversation's events into (all_task_events, payload_task_events) by task_id."""
    by_task: dict[str, list[Event]] = {}
    by_payload_task: dict[str, list[Event]] = {}
    for event in events:
        payload = event.payload
        tid = payload.get("task_id")
        if isinstance(tid, str) and tid:
            by_task.setdefault(tid, []).append(event)
            by_payload_task.setdefault(tid, []).append(event)
        elif event.kind in {"tasks.created", "task.updated"}:
            obj_id = payload.get("id")
            if isinstance(obj_id, str) and obj_id:
                by_task.setdefault(obj_id, []).append(event)
    return by_task, by_payload_task


def bucket_conversation_events(
    repo: Repository,
    tasks: Sequence[Task],
) -> tuple[dict[str, list[Event]], dict[str, list[Event]], dict[str, list[Event]]]:
    """Read events once per distinct conversation and bucket them by task_id."""
    task_events_by_id: dict[str, list[Event]] = {}
    payload_events_by_id: dict[str, list[Event]] = {}
    events_by_conv: dict[str, list[Event]] = {}
    for conv_id in dict.fromkeys(task.conversation_id for task in tasks):
        conv_events = repo.events(conversation_id=conv_id)
        events_by_conv[conv_id] = conv_events
        by_task, by_payload = bucket_events(conv_events)
        for tid, items in by_task.items():
            task_events_by_id.setdefault(tid, []).extend(items)
        for tid, items in by_payload.items():
            payload_events_by_id.setdefault(tid, []).extend(items)
    return task_events_by_id, payload_events_by_id, events_by_conv


def _belongs_to_task(event: Event, task_id: str) -> bool:
    payload = event.payload
    if payload.get("task_id") == task_id:
        return True
    return event.kind in {"tasks.created", "task.updated"} and payload.get("id") == task_id


def _task_events(events: Sequence[Event], task_id: str) -> list[Event]:
    return [event for event in events if _belongs_to_task(event, task_id)]


def _latest_delivery_at(runs: Sequence[Run], results: Sequence[Result]) -> datetime | None:
    stamps = [result.created_at for result in results]
    stamps.extend(run.created_at for run in runs if run.status == "delivered")
    return max(stamps) if stamps else None


def has_delivery_after(
    runs: Sequence[Run],
    results: Sequence[Result],
    stamp: datetime,
) -> bool:
    latest = _latest_delivery_at(runs, results)
    return latest is not None and latest > stamp


def _inbox_cursor_from_events(task_events: Sequence[Event]) -> int:
    cursor = 0
    for event in task_events:
        if event.trust != "core":
            continue
        if event.kind not in {"pi.session_checkpoint", "dossier.inbox_checkpoint"}:
            continue
        read_through = event.payload.get("read_through")
        if isinstance(read_through, int) and not isinstance(read_through, bool) and read_through > cursor:
            cursor = read_through
    return cursor


def _persisted_stage_event(task_events: Sequence[Event]) -> Event | None:
    latest: Event | None = None
    for event in task_events:
        if event.trust == "core" and event.kind == "dossier.stage":
            latest = event
    return latest


def _stage_event_at(event: Event) -> datetime:
    raw = event.payload.get("at")
    if isinstance(raw, str) and raw:
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            pass
    return event.created_at


def has_unread_fact(
    repo: Repository,
    task: Task,
    *,
    task_events: Sequence[Event] | None = None,
    runs: Sequence[Run] | None = None,
    unconsumed_feedback: Sequence[Feedback] | None = None,
) -> bool:
    """Detect unread rework facts without extending the trusted activity clock."""
    events_list = (
        _task_events(repo.events(conversation_id=task.conversation_id), task.id)
        if task_events is None
        else task_events
    )
    run_list = repo.list(Run, task_id=task.id) if runs is None else runs
    feedback_list = (
        repo.unconsumed_feedback(task.id)
        if unconsumed_feedback is None
        else unconsumed_feedback
    )

    cursor = _inbox_cursor_from_events(events_list)
    finished_run_ids = {run.id for run in run_list if run.status in _FINISHED_RUN_STATUSES}

    settled_id = cursor
    last_status: str | None = None
    for event in events_list:
        if event.trust == "core" and event.kind == "dossier.stage":
            if event.payload.get("stage") in {"warm", "warm_unmerged", "cold"} and event.id > settled_id:
                settled_id = event.id
        elif event.kind == "results.created":
            if event.id > settled_id:
                settled_id = event.id
        elif event.kind == "tasks.created":
            status = event.payload.get("status")
            if status == "completed" and event.id > settled_id:
                settled_id = event.id
            if isinstance(status, str):
                last_status = status
        elif event.kind == "task.updated":
            status = event.payload.get("status")
            if status == "completed" and last_status != "completed" and event.id > settled_id:
                settled_id = event.id
            if isinstance(status, str):
                last_status = status
        elif event.kind == "run.started" and event.payload.get("run_id") in finished_run_ids:
            if event.id > settled_id:
                settled_id = event.id

    unconsumed_user_ids = {
        fb.id for fb in feedback_list if fb.consumed_by_run_id is None and fb.trust == "user_typed"
    }
    for event in events_list:
        if event.id <= settled_id:
            continue
        if event.trust == "core" and event.kind == "delegate.result":
            return True
        if event.trust == "untrusted" and event.kind == EXTERNAL_SOURCE_FACT:
            return True  # Connector-routed evidence, not user intent or authorization.
        if event.trust != "user_typed":
            continue
        if event.kind in {"router.quote", "task.answer", "mandate.versioned"}:
            return True
        if event.kind == "feedback.created" and event.payload.get("id") in unconsumed_user_ids:
            return True
    return False


def has_unread_activity(
    repo: Repository,
    task: Task,
    *,
    task_events: Sequence[Event] | None = None,
    runs: Sequence[Run] | None = None,
    results: Sequence[Result] | None = None,
    unconsumed_feedback: Sequence[Feedback] | None = None,
) -> bool:
    """Return True for unread rework facts or a newer delivery after viewed_at."""
    run_list = repo.list(Run, task_id=task.id) if runs is None else runs
    result_list = repo.list(Result, task_id=task.id) if results is None else results
    if task.viewed_at is not None and has_delivery_after(run_list, result_list, task.viewed_at):
        return True
    if task.status == "completed" and has_unread_fact(
        repo,
        task,
        task_events=task_events,
        runs=run_list,
        unconsumed_feedback=unconsumed_feedback,
    ):
        return True
    return False


def _completed_last_activity(
    task: Task,
    task_events: Sequence[Event],
    results: Sequence[Result],
    viewed: bool,
) -> datetime:
    """Compute last activity for a completed dossier, ignoring metadata updates,
    post-completion background core events, and post-cold user facts."""
    activity = max(
        [
            task.created_at,
            *(res.created_at for res in results),
            *_trusted_activity_stamps(task, task_events, exclude_kinds=_USER_FACT_KINDS),
        ]
    )

    fact_stamps = sorted(
        event.created_at
        for event in task_events
        if event.kind in _USER_FACT_KINDS and event.trust == "user_typed"
    )
    for stamp in fact_stamps:
        if viewed and task.viewed_at is not None:
            warm_at = min(task.viewed_at, activity + HOT_WINDOW)
        elif task.archived_at is not None:
            warm_at = min(task.archived_at, activity + HOT_WINDOW)
        else:
            warm_at = activity + HOT_WINDOW
        if stamp >= warm_at + WARM_WINDOW:
            break
        if stamp > activity:
            activity = stamp
    return activity


def stage(
    repo: Repository,
    task: Task,
    now: datetime | None = None,
    *,
    events: Sequence[Event] | None = None,
    task_events: Sequence[Event] | None = None,
    fact_events: list[Event] | None = None,
    subscription_events: Sequence[Event] | None = None,
    runs: Sequence[Run] | None = None,
    results: Sequence[Result] | None = None,
    pending_approvals: Sequence[Approval] | None = None,
    unconsumed_feedback: Sequence[Feedback] | None = None,
) -> DossierStage:
    """Classify a dossier deterministically as ``hot``, ``warm``, or ``cold``."""
    current = now or utcnow()

    if task.status in _ACTIVE_TASK_STATUSES:
        return "hot"

    run_list = repo.list(Run, task_id=task.id) if runs is None else runs
    if any(run.status in {"pending", "running"} for run in run_list):
        return "hot"

    if pending_approvals is None:
        approvals = repo.list(
            Approval,
            task_id=task.id,
            conversation_id=task.conversation_id,
            status="pending",
        )
    else:
        approvals = [
            approval
            for approval in pending_approvals
            if (
                approval.task_id == task.id
                and approval.conversation_id == task.conversation_id
                and approval.status == "pending"
            )
        ]
    if approvals:
        return "hot"

    if task_events is not None:
        all_task_events = task_events
    else:
        conv_events = repo.events(conversation_id=task.conversation_id) if events is None else events
        all_task_events = _task_events(conv_events, task.id)

    payload_events = (
        [event for event in all_task_events if event.payload.get("task_id") == task.id]
        if fact_events is None
        else fact_events
    )

    hold = _hold_reason(payload_events) or _cooldown_reason(
        repo, task, payload_events, subscription_events,
    )
    if hold == "warm_unmerged":
        return "warm"
    if hold is not None:
        return "hot"

    persisted_event = _persisted_stage_event(payload_events)
    persisted_stage = persisted_event.payload.get("stage") if persisted_event is not None else None
    if persisted_stage == "cold":
        return "cold"
    effective_persisted = "warm" if persisted_stage == "warm_unmerged" else persisted_stage

    result_list = repo.list(Result, task_id=task.id) if results is None else results
    viewed = task.viewed_at is not None and not has_delivery_after(run_list, result_list, task.viewed_at)

    if task.status == "completed":
        last_activity = _completed_last_activity(task, all_task_events, result_list, viewed)
    else:
        last_activity = _last_activity(repo, task, task_events=all_task_events, results=result_list)

    if viewed:
        assert task.viewed_at is not None
        warm_at = min(task.viewed_at, last_activity + HOT_WINDOW)
    elif task.archived_at is not None:
        warm_at = min(task.archived_at, last_activity + HOT_WINDOW)
    elif effective_persisted == "warm" and persisted_event is not None:
        warm_at = min(_stage_event_at(persisted_event), last_activity + HOT_WINDOW)
    else:
        warm_at = last_activity + HOT_WINDOW

    if task.archived_at is not None:
        warm_at = min(warm_at, task.archived_at)

    if current >= warm_at + WARM_WINDOW:
        return "cold"

    if task.status == "completed" and has_unread_fact(
        repo,
        task,
        task_events=all_task_events,
        runs=run_list,
        unconsumed_feedback=unconsumed_feedback,
    ):
        return "hot"

    if viewed or task.archived_at is not None or effective_persisted == "warm":
        return "warm"

    return "hot" if current < warm_at else "warm"


@dataclass(frozen=True)
class ColdGuardReport:
    hold: bool
    busy: bool = False
    reasons: tuple[str, ...] = ()
    unarchived_artifacts: tuple[str, ...] = ()
    worktree: WorktreeColdState | None = None
    unsafe_errors: tuple[str, ...] = ()
    details: dict = field(default_factory=dict)


def _is_safe_id_segment(value: str) -> bool:
    return bool(
        isinstance(value, str)
        and value
        and "\x00" not in value
        and "/" not in value
        and "\\" not in value
        and ".." not in value
        and ":" not in value
    )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _formal_artifact_dirs(
    workspace_root: Path,
    task_dir: Path,
    brief: Brief | None,
) -> tuple[list[Path], list[str]]:
    from lavender.router.workspace import router_workspace

    errors: list[str] = []
    dirs: list[Path] = []

    shared_dir = task_dir / "shared"
    if _lstat_if_present(task_dir) is not None:
        try:
            safe_task_path(workspace_root, shared_dir, allow_missing=True, expect_file=False)
            dirs.append(shared_dir)
        except ValueError as exc:
            errors.append(str(exc))

    try:
        router_ws = router_workspace(workspace_root)
        r_info = _lstat_if_present(router_ws)
        if r_info is not None:
            if is_link_or_reparse(r_info) or not stat.S_ISDIR(r_info.st_mode):
                raise ValueError(f"unsafe router workspace directory: {router_ws}")
            dirs.append(router_ws)
    except (OSError, ValueError) as exc:
        errors.append(str(exc))

    raw_formal = brief.context.get("formal_dir") if brief and isinstance(brief.context, dict) else None
    if isinstance(raw_formal, str) and raw_formal.strip():
        candidate = Path(raw_formal.strip())
        try:
            if "\x00" in raw_formal or ".." in candidate.parts:
                raise ValueError(f"unsafe formal_dir: {raw_formal!r}")
            if not candidate.is_absolute():
                resolved, _ = validate_relative_subpath(
                    workspace_root, candidate, allow_missing=True, expect_file=False, reject_internal=False,
                )
            else:
                parent = candidate.parent if candidate.parent != candidate else candidate
                resolved = safe_task_path(parent, candidate, allow_missing=True, expect_file=False)
            dirs.append(resolved)
        except ValueError as exc:
            errors.append(str(exc))

    return dirs, errors


def _normalize_snapshot_ref(raw_ref: str) -> tuple[str, str] | None:
    """Normalize a workspace-relative ``.lavender/(snapshots|shared_snapshots)/<seg>`` ref."""
    text = raw_ref.strip()
    if not text or "\x00" in text:
        return None
    drive, tail = ntpath.splitdrive(text)
    if drive or text.startswith(("/", "\\")):
        return None
    pure = PurePosixPath(tail.replace("\\", "/"))
    if pure.is_absolute() or any(part == ".." for part in pure.parts):
        return None
    parts = [part for part in pure.parts if part not in ("", ".")]
    if len(parts) == 3 and parts[0] == ".lavender" and parts[1] in {"snapshots", "shared_snapshots"}:
        seg = parts[2]
        if _is_safe_id_segment(seg):
            return parts[1], seg
    return None


def _workspace_run_trash_candidates(
    workspace_root: Path,
    runs: Sequence[Run],
) -> list[tuple[Path, str, bool, str | None]]:
    """Collect workspace-level run/snapshot dirs and their sibling snapshot metadata sidecars.

    Each tuple is ``(path, rel, expect_file, snapshot_meta_for)``, where
    ``snapshot_meta_for`` is the paired snapshot directory's POSIX relative path
    for metadata sidecar entries and ``None`` otherwise.
    """
    candidates: list[tuple[Path, str, bool, str | None]] = []
    seen: set[str] = set()

    def _add(path: Path, rel: str, expect_file: bool, snapshot_meta_for: str | None = None) -> None:
        if rel in seen:
            return
        seen.add(rel)
        candidates.append((path, rel, expect_file, snapshot_meta_for))

    for run in runs:
        if _is_safe_id_segment(run.id):
            for subroot in _WORKSPACE_RUN_TRASH_SUBDIRS:
                run_sub = workspace_root / ".lavender" / subroot / run.id
                run_rel = f".lavender/{subroot}/{run.id}"
                _add(run_sub, run_rel, False)
                if subroot in {"snapshots", "shared_snapshots"}:
                    meta_sub = snapshot_meta_path(run_sub)
                    _add(meta_sub, f".lavender/{subroot}/{meta_sub.name}", True, run_rel)
        raw_ref = getattr(run, "snapshot_ref", None)
        if isinstance(raw_ref, str) and raw_ref.strip():
            parsed = _normalize_snapshot_ref(raw_ref)
            if parsed is not None:
                subroot, seg = parsed
                ref_sub = workspace_root / ".lavender" / subroot / seg
                ref_rel = f".lavender/{subroot}/{seg}"
                _add(ref_sub, ref_rel, False)
                meta_ref = snapshot_meta_path(ref_sub)
                _add(meta_ref, f".lavender/{subroot}/{meta_ref.name}", True, ref_rel)
    return candidates


def _validate_candidate_trees(
    workspace_root: Path,
    task_dir: Path,
    runs: Sequence[Run],
) -> list[str]:
    errors: list[str] = []
    if _lstat_if_present(task_dir) is not None:
        try:
            safe_task_path(workspace_root, task_dir, allow_missing=False, expect_file=False)
        except (OSError, ValueError) as exc:
            errors.append(str(exc))
            return errors
        for name in _TASK_TRASH_SUBDIRS:
            sub = task_dir / name
            if _lstat_if_present(sub) is None:
                continue
            try:
                safe_task_path(task_dir, sub, allow_missing=False, expect_file=False)
                walk_plain_tree(sub, include_internal=True)
            except (OSError, ValueError) as exc:
                errors.append(str(exc))
    for run_sub, _, expect_file, _ in _workspace_run_trash_candidates(workspace_root, runs):
        if _lstat_if_present(run_sub) is None:
            continue
        try:
            safe_task_path(workspace_root, run_sub, allow_missing=False, expect_file=expect_file)
            if not expect_file:
                walk_plain_tree(run_sub, include_internal=True)
        except (OSError, ValueError) as exc:
            errors.append(str(exc))
    return errors


def _check_draft_artifacts_cold_guard(
    task: Task,
    brief: Brief | None,
    runs: Sequence[Run],
    results: Sequence[Result],
    workspace_root: Path,
) -> tuple[list[str], list[str]]:
    unarchived: list[str] = []
    unsafe_errors: list[str] = []

    if not _is_safe_id_segment(task.id):
        return unarchived, [f"unsafe task id: {task.id!r}"]

    task_dir = workspace_root / "tasks" / task.id
    unsafe_errors.extend(_validate_candidate_trees(workspace_root, task_dir, runs))
    if unsafe_errors or _lstat_if_present(task_dir) is None:
        return unarchived, unsafe_errors

    drafts_root = task_dir / "drafts"
    if _lstat_if_present(drafts_root) is None:
        return unarchived, unsafe_errors

    formal_dirs, formal_errors = _formal_artifact_dirs(workspace_root, task_dir, brief)
    unsafe_errors.extend(formal_errors)

    seen: set[str] = set()
    for result in results:
        if not _is_safe_id_segment(result.run_id):
            unsafe_errors.append(f"unsafe result run_id: {result.run_id!r}")
            continue
        run_draft_dir = drafts_root / result.run_id
        if _lstat_if_present(run_draft_dir) is None:
            continue
        try:
            safe_task_path(drafts_root, run_draft_dir, allow_missing=False, expect_file=False)
        except (OSError, ValueError) as exc:
            unsafe_errors.append(str(exc))
            continue

        for raw_rel in public_artifacts(list(result.artifacts)):
            try:
                draft_file, clean_rel = validate_relative_subpath(
                    run_draft_dir, raw_rel, allow_missing=True, expect_file=False, reject_internal=True,
                )
            except ValueError as exc:
                unsafe_errors.append(str(exc))
                continue
            if _lstat_if_present(draft_file) is None:
                continue
            try:
                safe_task_path(run_draft_dir, draft_file, allow_missing=False, expect_file=True)
                draft_digest = _sha256_file(draft_file)
            except (OSError, ValueError) as exc:
                unsafe_errors.append(str(exc))
                continue

            matched = False
            for formal_root in formal_dirs:
                if _lstat_if_present(formal_root) is None:
                    continue
                try:
                    formal_file, _ = validate_relative_subpath(
                        formal_root, clean_rel, allow_missing=True, expect_file=False, reject_internal=True,
                    )
                    if _lstat_if_present(formal_file) is None:
                        continue
                    safe_task_path(formal_root, formal_file, allow_missing=False, expect_file=True)
                    if _sha256_file(formal_file) == draft_digest:
                        matched = True
                        break
                except (OSError, ValueError):
                    continue

            if not matched:
                key = f"drafts/{result.run_id}/{clean_rel}"
                if key not in seen:
                    seen.add(key)
                    unarchived.append(key)

    return unarchived, unsafe_errors


def evaluate_cold_teardown(
    repo: Repository,
    task: Task,
    *,
    brief: Brief | None = None,
    runs: Sequence[Run] | None = None,
    results: Sequence[Result] | None = None,
    workspace: str | Path | None = None,
    handles=None,
) -> ColdGuardReport:
    """Run deterministic W4i pre-cold checks across coding worktrees and draft cells."""
    resolved_brief = brief if brief is not None else repo.current_brief(task.id)
    run_list = list(repo.list(Run, task_id=task.id) if runs is None else runs)
    result_list = list(repo.list(Result, task_id=task.id) if results is None else results)
    ws_root = Path(workspace).resolve() if workspace is not None else None

    active_reasons: list[str] = []
    active_runs = [run.id for run in run_list if run.status in {"pending", "running"}]
    if task.status in _ACTIVE_TASK_STATUSES:
        active_reasons.append("active_task")
    if active_runs:
        active_reasons.append("active_run")
    if active_reasons:
        return ColdGuardReport(
            hold=True,
            reasons=tuple(active_reasons),
            details={"task_status": task.status, "active_runs": active_runs},
        )

    reasons: list[str] = []
    unsafe_errors: list[str] = []
    wt_state: WorktreeColdState | None = None

    repo_path: Path | None = None
    try:
        repo_path = coding_repo_path(resolved_brief)
    except WorktreeError as exc:
        reasons.append("unsafe_worktree_path")
        unsafe_errors.append(str(exc))

    if repo_path is not None:
        try:
            wt_state = inspect_worktree_cold_state(
                repo_path,
                task,
                workspace=ws_root,
                brief=resolved_brief,
                handles=handles,
            )
            if wt_state.hold_required:
                for reason in wt_state.reasons:
                    if reason not in reasons:
                        reasons.append(reason)
                if wt_state.error:
                    unsafe_errors.append(wt_state.error)
        except WorktreeBusyError:
            return ColdGuardReport(hold=False, busy=True)
        except (WorktreeError, ValueError, OSError) as exc:
            if "unsafe_worktree_path" not in reasons:
                reasons.append("unsafe_worktree_path")
            unsafe_errors.append(str(exc))

    unarchived: list[str] = []
    if ws_root is not None:
        unarchived, draft_errors = _check_draft_artifacts_cold_guard(
            task, resolved_brief, run_list, result_list, ws_root,
        )
        if unarchived and "unarchived_draft_artifacts" not in reasons:
            reasons.append("unarchived_draft_artifacts")
        if draft_errors:
            unsafe_errors.extend(draft_errors)
            if "unsafe_draft_path" not in reasons:
                reasons.append("unsafe_draft_path")

    details: dict = {}
    if wt_state is not None:
        details["branch"] = wt_state.branch
        details["target_branch"] = wt_state.target_branch
        details["dirty"] = wt_state.dirty
        details["unmerged"] = wt_state.unmerged
        details["unmerged_count"] = wt_state.unmerged_count
        if wt_state.worktree_path is not None:
            details["worktree_path"] = str(wt_state.worktree_path)
    if unarchived:
        details["unarchived_artifacts"] = list(unarchived)
    if unsafe_errors:
        details["errors"] = list(unsafe_errors)

    return ColdGuardReport(
        hold=bool(reasons),
        busy=False,
        reasons=tuple(reasons),
        unarchived_artifacts=tuple(unarchived),
        worktree=wt_state,
        unsafe_errors=tuple(unsafe_errors),
        details=details,
    )


def _has_warm_unmerged_reminder(fact_events: Sequence[Event]) -> bool:
    reminded = False
    for event in fact_events:
        if event.trust != "core":
            continue
        if event.kind == "dossier.unblocked":
            reminded = False
        elif event.kind == "router.reminder" and event.payload.get("reason") == "warm_unmerged":
            reminded = True
    return reminded


def _format_warm_unmerged_reminder(task: Task, report: ColdGuardReport) -> str:
    parts: list[str] = []
    if report.worktree is not None:
        wt = report.worktree
        if wt.dirty:
            parts.append(f"worktree 有未提交改动 ({wt.branch})")
        if wt.unmerged:
            count_note = f" ({wt.unmerged_count} 个提交)" if wt.unmerged_count else ""
            target = wt.target_branch or "目标分支"
            parts.append(f"分支 {wt.branch} 有未合并提交{count_note}未合入 {target}")
        if "detached_head" in report.reasons:
            parts.append("worktree 处于 detached HEAD 状态")
        if "wrong_branch" in report.reasons:
            parts.append(f"worktree 当前不在预期分支 {wt.branch} 上")
        if "stash_present" in report.reasons:
            parts.append(f"仓库存在关联 {wt.branch} 的 stash 条目")
        if "external_worktree" in report.reasons:
            parts.append(f"编码 worktree 位于工作区外 ({wt.worktree_path})")
        if "missing_target_branch" in report.reasons or "invalid_target_branch" in report.reasons:
            parts.append("目标分支缺失或不可解析")
    if "cross_device_exdev" in report.reasons:
        parts.append("目标目录与回收站跨卷（EXDEV），拒绝复制删除")
    if report.unarchived_artifacts:
        joined = ", ".join(report.unarchived_artifacts[:5])
        if len(report.unarchived_artifacts) > 5:
            joined += f" 等共 {len(report.unarchived_artifacts)} 项"
        parts.append(f"草稿格仍有未归入正式目录/shared/ 的已交付产物: {joined}")
    if not parts:
        detail = ", ".join(report.reasons) or "pending work"
        parts.append(f"检测到未安全收尾内容 ({detail})")
    summary = "；".join(parts)
    return f"档案袋「{task.goal}」暂未转入冷态（warm_unmerged），已保留现场：{summary}。请合并、归档或确认后再清理。"


def _emit_warm_unmerged_hold(
    repo: Repository,
    task: Task,
    fact_events: list[Event],
    report: ColdGuardReport,
    *,
    previous_stage: str,
    current: datetime,
) -> Event:
    reminder_text = _format_warm_unmerged_reminder(task, report)
    blocked_payload = {
        "task_id": task.id,
        "reason": "warm_unmerged",
        "hold_reasons": list(report.reasons),
        "question": reminder_text,
        "details": report.details,
    }
    blocked_ev = repo.append_event(task.conversation_id, "dossier.blocked", blocked_payload, "core")
    fact_events.append(blocked_ev)

    stage_ev = repo.append_event(
        task.conversation_id,
        "dossier.stage",
        {
            "task_id": task.id,
            "stage": "warm_unmerged",
            "previous_stage": previous_stage,
            "hold": "warm_unmerged",
            "reason": "warm_unmerged",
            "hold_reasons": list(report.reasons),
            "question": reminder_text,
            "at": current.isoformat(),
        },
        "core",
    )
    fact_events.append(stage_ev)

    if not _has_warm_unmerged_reminder(fact_events):
        reply_ev = repo.reply(task.conversation_id, reminder_text, [], trust="core")
        reminder_ev = repo.append_event(
            task.conversation_id,
            "router.reminder",
            {
                "task_id": task.id,
                "reason": "warm_unmerged",
                "hold_reasons": list(report.reasons),
                "text": reminder_text,
                "reply_event_id": reply_ev.id,
                "details": report.details,
            },
            "core",
        )
        fact_events.append(reminder_ev)

    return stage_ev


def _measure_plain_tree(root: Path) -> tuple[int, int]:
    info = _lstat_if_present(root)
    if info is None:
        return 0, 0
    if is_link_or_reparse(info):
        raise ValueError(f"link/reparse point refused: {root}")
    if stat.S_ISREG(info.st_mode):
        if info.st_nlink != 1:
            raise ValueError(f"hard-linked file refused: {root}")
        return 1, info.st_size
    files, _ = walk_plain_tree(root, include_internal=True)
    total_bytes = 0
    for fpath in files.values():
        finfo = fpath.lstat()
        total_bytes += finfo.st_size
    return len(files), total_bytes


def _remove_empty_dirs_bottom_up(root: Path) -> None:
    """Clean empty directory shells using only rmdir() (never rmtree/unlink)."""
    info = _lstat_if_present(root)
    if info is None or is_link_or_reparse(info) or not stat.S_ISDIR(info.st_mode):
        return
    for child in list(root.iterdir()):
        c_info = _lstat_if_present(child)
        if c_info is not None and not is_link_or_reparse(c_info) and stat.S_ISDIR(c_info.st_mode):
            _remove_empty_dirs_bottom_up(child)
    try:
        if not any(root.iterdir()):
            root.rmdir()
    except OSError:
        pass


def _teardown_to_recoverable_trash(
    workspace_root: Path,
    task: Task,
    brief: Brief | None,
    runs: Sequence[Run],
    report: ColdGuardReport,
    *,
    handles=None,
    current: datetime,
) -> dict | None:
    if not _is_safe_id_segment(task.id):
        raise ValueError(f"unsafe task id: {task.id!r}")

    trash_root = workspace_root / _TRASH_DIRNAME
    manifest_dir = trash_root / _TRASH_MANIFEST_DIRNAME
    safe_task_path(workspace_root, trash_root, allow_missing=True, expect_file=False)
    safe_task_path(workspace_root, manifest_dir, allow_missing=True, expect_file=False)

    task_dir = workspace_root / "tasks" / task.id
    candidates: list[tuple[Path, str, str | None]] = []
    wt_state = report.worktree
    wt_path = wt_state.worktree_path if wt_state is not None else None
    wt_resolved = wt_path.resolve() if wt_path is not None else None

    if _lstat_if_present(task_dir) is not None:
        safe_task_path(workspace_root, task_dir, allow_missing=False, expect_file=False)
        for name in _TASK_TRASH_SUBDIRS:
            src = task_dir / name
            if _lstat_if_present(src) is None:
                continue
            if wt_resolved is not None and src.resolve() == wt_resolved:
                continue
            safe_task_path(task_dir, src, allow_missing=False, expect_file=False)
            candidates.append((src, f"tasks/{task.id}/{name}", None))

    for src, rel, expect_file, snapshot_meta_for in _workspace_run_trash_candidates(workspace_root, runs):
        if _lstat_if_present(src) is None:
            continue
        safe_task_path(workspace_root, src, allow_missing=False, expect_file=expect_file)
        candidates.append((src, rel, snapshot_meta_for))

    if not candidates and wt_path is None:
        return None

    # Pre-validate all directory trees before creating trash entry or moving anything.
    measured_candidates: list[tuple[Path, str, int, int, str | None]] = []
    for src, rel, snapshot_meta_for in candidates:
        count, size = _measure_plain_tree(src)
        measured_candidates.append((src, rel, count, size, snapshot_meta_for))

    wt_count, wt_size = (0, 0)
    wt_rel: str | None = None
    if wt_path is not None:
        ws_resolved = workspace_root.resolve()
        assert wt_resolved is not None
        if not wt_resolved.is_relative_to(ws_resolved):
            raise WorktreeError(f"refusing to move external worktree outside workspace: {wt_path}")
        wt_count, wt_size = _measure_plain_tree(wt_path)
        wt_rel = wt_resolved.relative_to(ws_resolved).as_posix()

    # Cross-volume move (EXDEV) must never fall back to copy+delete (rmtree/unlink);
    # verify source and trash share a device beforehand so cross-volume stays warm_unmerged.
    trash_anchor = _existing_ancestor(trash_root)
    if trash_anchor is not None:
        trash_dev = trash_anchor.lstat().st_dev
        for src, _, _, _, _ in measured_candidates:
            if src.lstat().st_dev != trash_dev:
                raise OSError(errno.EXDEV, f"cross-device move refused for {src} -> {trash_root}")
        if wt_path is not None and wt_path.lstat().st_dev != trash_dev:
            raise OSError(errno.EXDEV, f"cross-device worktree move refused for {wt_path} -> {trash_root}")

    entry_id = f"{datetime.now(UTC).strftime('%Y%m%d-%H%M%S-%f')}-{uuid4().hex[:8]}"
    entry_dir = trash_root / entry_id
    safe_task_path(workspace_root, entry_dir, allow_missing=True, expect_file=False)

    moved: list[tuple[str, Path, Path, Path | None]] = []
    files_manifest: list[dict] = []
    total_bytes = 0
    worktree_manifest: dict | None = None
    tmp_manifest: Path | None = None
    manifest_replaced = False

    try:
        for src, rel, count, size, snapshot_meta_for in measured_candidates:
            dest = entry_dir.joinpath(*rel.split("/"))
            safe_task_path(workspace_root, dest, allow_missing=True, expect_file=False)
            if _lstat_if_present(dest) is not None:
                raise ValueError(f"trash destination collision: {dest}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            # Atomic same-volume move only: EXDEV raises without copy+delete fallback.
            os.replace(src, dest)
            entry_type = "dir" if dest.is_dir() else "file"
            moved.append((entry_type, src, dest, None))
            total_bytes += size
            manifest_item: dict = {
                "path": rel,
                "type": entry_type,
                "size": size,
                "files": count,
            }
            if snapshot_meta_for is not None:
                manifest_item["kind"] = SNAPSHOT_META_KIND
                manifest_item["snapshot_path"] = snapshot_meta_for
            files_manifest.append(manifest_item)

        if wt_path is not None and wt_state is not None and wt_rel is not None:
            wt_dest = entry_dir.joinpath(*wt_rel.split("/"))
            safe_task_path(workspace_root, wt_dest, allow_missing=True, expect_file=False)
            wt_dest.parent.mkdir(parents=True, exist_ok=True)
            teardown_worktree_to_trash(
                wt_state.repo_path,
                task,
                trash_dest=wt_dest,
                workspace=workspace_root,
                brief=brief,
                target_branch=wt_state.target_branch,
                handles=handles,
            )
            moved.append(("worktree", wt_path, wt_dest, wt_state.repo_path))
            total_bytes += wt_size
            files_manifest.append({
                "path": wt_rel,
                "type": "dir",
                "size": wt_size,
                "files": wt_count,
                "original_path": str(wt_path),
            })
            worktree_manifest = {
                "repo_path": str(wt_state.repo_path),
                "branch": wt_state.branch,
                "target_branch": wt_state.target_branch,
                "original_path": str(wt_path),
                "trash_rel": wt_rel,
            }

        if not files_manifest:
            return None

        manifest = {
            "id": entry_id,
            "created_at": current.isoformat(),
            "conversation_id": task.conversation_id,
            "task_id": task.id,
            "reason": "cold_teardown",
            "total_bytes": total_bytes,
            "files": files_manifest,
        }
        if worktree_manifest is not None:
            manifest["worktree"] = worktree_manifest

        manifest_dir.mkdir(parents=True, exist_ok=True)
        manifest_file = manifest_dir / f"{entry_id}.json"
        safe_task_path(workspace_root, manifest_file, allow_missing=True, expect_file=False)
        tmp_manifest = manifest_dir / f".{entry_id}.{uuid4().hex[:8]}.tmp"
        safe_task_path(workspace_root, tmp_manifest, allow_missing=True, expect_file=False)
        tmp_manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp_manifest, manifest_file)
        manifest_replaced = True
        return manifest
    except Exception:
        if not manifest_replaced and tmp_manifest is not None and _lstat_if_present(tmp_manifest) is not None:
            try:
                tmp_manifest.unlink()
            except OSError:
                pass
        for kind, orig_src, dest, repo_arg in reversed(moved):
            if kind == "worktree" and repo_arg is not None:
                try:
                    if _lstat_if_present(dest) is not None and _lstat_if_present(orig_src) is None:
                        orig_src.parent.mkdir(parents=True, exist_ok=True)
                        _run_git_sync(repo_arg, "worktree", "move", str(dest), str(orig_src), check=True)
                except (WorktreeError, OSError):
                    pass
            else:
                try:
                    if _lstat_if_present(dest) is not None and _lstat_if_present(orig_src) is None:
                        orig_src.parent.mkdir(parents=True, exist_ok=True)
                        os.replace(dest, orig_src)
                except OSError:
                    pass
        _remove_empty_dirs_bottom_up(entry_dir)
        raise


def _shared_artifact_paths(workspace_root: Path | None, task_id: str) -> list[str]:
    if workspace_root is None or not _is_safe_id_segment(task_id):
        return []
    shared_dir = workspace_root / "tasks" / task_id / "shared"
    if _lstat_if_present(shared_dir) is None:
        return []
    try:
        files, _ = walk_plain_tree(shared_dir, include_internal=False)
        return sorted(files.keys())
    except (OSError, ValueError):
        return []


def _write_thin_ledger(
    workspace_root: Path | None,
    task: Task,
    runs: Sequence[Run],
    results: Sequence[Result],
    report: ColdGuardReport,
    trash_manifest: dict | None,
    current: datetime,
) -> dict:
    latest_result = results[-1] if results else None
    latest_run = runs[-1] if runs else None
    shared_files = _shared_artifact_paths(workspace_root, task.id)

    ledger: dict = {
        "task_id": task.id,
        "goal": task.goal,
        "status": task.status,
        "stage": "cold",
        "cold_at": current.isoformat(),
        "result_id": latest_result.id if latest_result is not None else None,
        "run_id": (
            latest_result.run_id
            if latest_result is not None
            else (latest_run.id if latest_run is not None else None)
        ),
        "summary": latest_result.summary if latest_result is not None else "",
        "artifacts": list(latest_result.artifacts) if latest_result is not None else [],
        "shared_artifacts": shared_files,
        "trash_entry_id": trash_manifest["id"] if trash_manifest is not None else None,
        "trashed_paths": [item["path"] for item in (trash_manifest.get("files") or [])] if trash_manifest else [],
    }
    if report.worktree is not None:
        wt = report.worktree
        ledger["coding"] = {
            "repo_path": str(wt.repo_path),
            "branch": wt.branch,
            "target_branch": wt.target_branch,
            "head_sha": wt.head_sha,
            "target_sha": wt.target_sha,
        }

    if workspace_root is not None and _is_safe_id_segment(task.id):
        task_dir = workspace_root / "tasks" / task.id
        if _lstat_if_present(task_dir) is not None or trash_manifest is not None or latest_result is not None:
            ledger_path = task_dir / "ledger.json"
            safe_task_path(workspace_root, ledger_path, allow_missing=True, expect_file=False)
            task_dir.mkdir(parents=True, exist_ok=True)
            ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")

    return ledger


def sync_dossier_stages(
    repo: Repository,
    now: datetime | None = None,
    *,
    tasks: Sequence[Task] | None = None,
    task_events_by_id: dict[str, list[Event]] | None = None,
    payload_events_by_id: dict[str, list[Event]] | None = None,
    subscription_events: Sequence[Event] | None = None,
    runs_by_task: dict[str, list[Run]] | None = None,
    results_by_task: dict[str, list[Result]] | None = None,
    approvals_by_task: dict[str, list[Approval]] | None = None,
    unconsumed_feedback_by_task: dict[str, list[Feedback]] | None = None,
    unarchived_ids: set[str] | None = None,
    workspace: str | Path | None = None,
    handles=None,
) -> list[Event]:
    """Persist dossier lifecycle transitions as core ``dossier.stage`` events (idempotent)."""
    current = now or utcnow()
    task_list = list(repo.list(Task) if tasks is None else tasks)
    if not task_list:
        return []

    if task_events_by_id is None or payload_events_by_id is None:
        task_events_by_id, payload_events_by_id, _ = bucket_conversation_events(repo, task_list)
    sub_events = repo.subscription_events() if subscription_events is None else subscription_events
    if runs_by_task is None:
        runs_by_task = group_by_task_id(repo.list(Run))
    if results_by_task is None:
        results_by_task = group_by_task_id(repo.list(Result))
    if approvals_by_task is None:
        approvals_by_task = group_by_task_id(
            a for a in repo.list(Approval, status="pending") if a.task_id is not None
        )
    if unconsumed_feedback_by_task is None:
        unconsumed_feedback_by_task = group_by_task_id(repo.list(Feedback, consumed_by_run_id=None))

    ws_root = Path(workspace).resolve() if workspace is not None else None
    emitted: list[Event] = []
    for task in task_list:
        t_events = task_events_by_id.get(task.id, [])
        fact_events = payload_events_by_id.get(task.id, [])

        # Preserve any active hold (warm_unmerged, pi_owner_unconfirmed, explicit hold) until unblocked.
        if _hold_reason(fact_events) is not None:
            continue

        last_stage_event = _persisted_stage_event(fact_events)
        persisted = last_stage_event.payload.get("stage") if last_stage_event is not None else None

        task_runs = runs_by_task.get(task.id, [])
        task_results = results_by_task.get(task.id, [])
        target = stage(
            repo,
            task,
            current,
            task_events=t_events,
            fact_events=fact_events,
            subscription_events=sub_events,
            runs=task_runs,
            results=task_results,
            pending_approvals=approvals_by_task.get(task.id, []),
            unconsumed_feedback=unconsumed_feedback_by_task.get(task.id, []),
        )
        if (
            target == "hot"
            and task.archived_at is not None
            and task.status == "completed"
            and persisted != "cold"
        ):
            repo.update_task(task.id, archived_at=None)
            if unarchived_ids is not None:
                unarchived_ids.add(task.id)

        effective_prev = (
            persisted
            if isinstance(persisted, str) and persisted in {"hot", "warm", "cold", "warm_unmerged"}
            else "hot"
        )
        if target == effective_prev:
            continue

        if target == "cold":
            brief = repo.current_brief(task.id)
            report = evaluate_cold_teardown(
                repo,
                task,
                brief=brief,
                runs=task_runs,
                results=task_results,
                workspace=ws_root,
                handles=handles,
            )
            if report.busy:
                continue
            if report.hold:
                emitted.append(
                    _emit_warm_unmerged_hold(
                        repo,
                        task,
                        fact_events,
                        report,
                        previous_stage=effective_prev,
                        current=current,
                    )
                )
                continue

            trash_manifest: dict | None = None
            if ws_root is not None:
                try:
                    trash_manifest = _teardown_to_recoverable_trash(
                        ws_root,
                        task,
                        brief,
                        task_runs,
                        report,
                        handles=handles,
                        current=current,
                    )
                except WorktreeBusyError:
                    continue
                except (WorktreeError, ValueError, OSError) as exc:
                    hold_reason = (
                        "cross_device_exdev"
                        if isinstance(exc, OSError) and exc.errno == errno.EXDEV
                        else "unsafe_teardown"
                    )
                    hold_report = ColdGuardReport(
                        hold=True,
                        reasons=(hold_reason,),
                        worktree=report.worktree,
                        unsafe_errors=(str(exc),),
                        details={**report.details, "errors": [str(exc)]},
                    )
                    emitted.append(
                        _emit_warm_unmerged_hold(
                            repo,
                            task,
                            fact_events,
                            hold_report,
                            previous_stage=effective_prev,
                            current=current,
                        )
                    )
                    continue

            ledger = _write_thin_ledger(
                ws_root, task, task_runs, task_results, report, trash_manifest, current,
            )
            teardown_ev = repo.append_event(
                task.conversation_id, "dossier.cold_teardown", ledger, "core",
            )
            fact_events.append(teardown_ev)
            emitted.append(
                repo.append_event(
                    task.conversation_id,
                    "dossier.stage",
                    {
                        "task_id": task.id,
                        "stage": "cold",
                        "previous_stage": effective_prev,
                        "at": current.isoformat(),
                        "ledger": ledger,
                    },
                    "core",
                )
            )
            continue

        emitted.append(
            repo.append_event(
                task.conversation_id,
                "dossier.stage",
                {
                    "task_id": task.id,
                    "stage": target,
                    "previous_stage": effective_prev,
                    "at": current.isoformat(),
                },
                "core",
            )
        )
    return emitted

