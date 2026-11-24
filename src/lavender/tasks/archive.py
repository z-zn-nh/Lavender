"""TASK-28 A: archive finished Tasks without deleting any record."""

from __future__ import annotations

from collections.abc import Sequence, Set as AbstractSet
from datetime import datetime, timedelta

from lavender.constants import HOT_HOURS
from lavender.db import Repository
from lavender.models import Approval, Event, Feedback, Result, Run, Task

# A finished Task whose last result/event is at least this old is archived even
# when the user never opened it.
ARCHIVE_AFTER = timedelta(hours=HOT_HOURS)
# Failed and waiting_user Tasks are never archived automatically.
ARCHIVABLE_STATUSES = {"completed", "cancelled"}
_TRUSTED_ACTIVITY_LEVELS = ("core", "user_typed")
_TERMINAL_STATUSES = frozenset({"completed", "cancelled"})
_TERMINAL_IGNORED_CORE_KINDS = frozenset({
    "pi.subscription_update",
    "pi.approval_applied",
    "pi.steer",
    "feedback.created",
    "dossier.blocked",
    "dossier.unblocked",
    "router.reminder",
    "dossier.stage",
    "dossier.cold_teardown",
    "worktree.merged",
})
_METADATA_ONLY_FIELDS = ("archived_at", "viewed_at", "unarchived_at")


def _belongs_to_task(event: Event, task_id: str) -> bool:
    payload = event.payload
    if payload.get("task_id") == task_id:
        return True
    return event.kind in {"tasks.created", "task.updated"} and payload.get("id") == task_id


def _trusted_activity_stamps(
    task: Task,
    task_events: Sequence[Event],
    *,
    exclude_kinds: AbstractSet[str] = frozenset(),
) -> list[datetime]:
    """Return timestamps of trusted activity events, ignoring stage markers,
    metadata-only ``task.updated`` writes, and post-completion background core events."""
    stamps: list[datetime] = []
    prev_status: str | None = None
    for event in task_events:
        if event.kind == "tasks.created":
            status = event.payload.get("status")
            if isinstance(status, str):
                prev_status = status
            if event.trust in _TRUSTED_ACTIVITY_LEVELS and event.kind not in exclude_kinds:
                stamps.append(event.created_at)
            continue

        if event.kind == "task.updated":
            status = event.payload.get("status")
            if prev_status is not None:
                status_changed = isinstance(status, str) and status != prev_status
            else:
                has_meta = any(event.payload.get(field) is not None for field in _METADATA_ONLY_FIELDS)
                status_changed = isinstance(status, str) and not (status == task.status and has_meta)
            if isinstance(status, str):
                prev_status = status
            if not status_changed:
                continue
            if event.trust in _TRUSTED_ACTIVITY_LEVELS and event.kind not in exclude_kinds:
                stamps.append(event.created_at)
            continue

        if event.kind == "dossier.stage" or event.trust not in _TRUSTED_ACTIVITY_LEVELS:
            continue

        in_terminal = prev_status in _TERMINAL_STATUSES or (
            prev_status is None and task.status in _TERMINAL_STATUSES
        )
        if in_terminal and event.trust == "core" and event.kind in _TERMINAL_IGNORED_CORE_KINDS:
            continue

        if event.kind not in exclude_kinds:
            stamps.append(event.created_at)
    return stamps


def _last_activity(
    repo: Repository,
    task: Task,
    *,
    task_events: Sequence[Event] | None = None,
    results: Sequence[Result] | None = None,
) -> datetime:
    """Newest of: the Task's creation, its results, and its trusted ledger events."""
    stamps = [task.created_at]
    result_list = repo.list(Result, task_id=task.id) if results is None else results
    stamps.extend(result.created_at for result in result_list)
    events_list = (
        [e for e in repo.events(conversation_id=task.conversation_id) if _belongs_to_task(e, task.id)]
        if task_events is None
        else task_events
    )
    stamps.extend(_trusted_activity_stamps(task, events_list))
    return max(stamps)


def archive_due(
    repo: Repository,
    now: datetime,
    *,
    tasks: Sequence[Task] | None = None,
    task_events_by_id: dict[str, list[Event]] | None = None,
    runs_by_task: dict[str, list[Run]] | None = None,
    results_by_task: dict[str, list[Result]] | None = None,
    approvals_by_task: dict[str, list[Approval]] | None = None,
    unconsumed_feedback_by_task: dict[str, list[Feedback]] | None = None,
) -> list[str]:
    """Archive completed/cancelled Tasks that are viewed or quiet for 24 hours.

    Deterministic in ``now``; writes only ``archived_at`` through the repository
    and returns the ids archived by this call. Already-archived Tasks are kept.
    """
    from .lifecycle import bucket_conversation_events, group_by_task_id, has_delivery_after, has_unread_fact

    all_tasks = repo.list(Task) if tasks is None else tasks
    candidates = [
        task for task in all_tasks
        if (task.status in ARCHIVABLE_STATUSES
            and task.archived_at is None
            and task.unarchived_at is None)
    ]
    if not candidates:
        return []

    if task_events_by_id is None:
        task_events_by_id, _, _ = bucket_conversation_events(repo, candidates)
    if runs_by_task is None:
        runs_by_task = group_by_task_id(repo.list(Run))
    if results_by_task is None:
        results_by_task = group_by_task_id(repo.list(Result))
    if unconsumed_feedback_by_task is None:
        unconsumed_feedback_by_task = group_by_task_id(repo.list(Feedback, consumed_by_run_id=None))

    if approvals_by_task is None:
        approvals_by_task = group_by_task_id(repo.list(Approval, status="pending"))

    archived: list[str] = []
    for task in candidates:
        if any(a.conversation_id == task.conversation_id and a.status == "pending"
               for a in approvals_by_task.get(task.id, [])):
            continue
        t_events = task_events_by_id.get(task.id, [])
        t_results = results_by_task.get(task.id, [])
        if task.status == "completed":
            t_runs = runs_by_task.get(task.id, [])
            t_feedback = unconsumed_feedback_by_task.get(task.id, [])
            if has_unread_fact(
                repo,
                task,
                task_events=t_events,
                runs=t_runs,
                unconsumed_feedback=t_feedback,
            ):
                continue
            unviewed_after_view = (
                task.viewed_at is not None
                and has_delivery_after(t_runs, t_results, task.viewed_at)
            )
            if (
                (task.viewed_at is None or unviewed_after_view)
                and now - _last_activity(repo, task, task_events=t_events, results=t_results) < ARCHIVE_AFTER
            ):
                continue
        elif (
            task.viewed_at is None
            and now - _last_activity(repo, task, task_events=t_events, results=t_results) < ARCHIVE_AFTER
        ):
            continue
        repo.update_task(task.id, archived_at=now)
        archived.append(task.id)
    return archived
