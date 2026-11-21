"""Deterministic hot / warm / cold dossier lifecycle classification (W4d)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import Literal, TypeVar

from lavender.constants import HOT_HOURS, WARM_DAYS
from lavender.db import Repository
from lavender.models import Approval, Event, Feedback, Result, Run, Task
from lavender.models.common import utcnow

from .archive import _last_activity, _trusted_activity_stamps
from .dossier import _cooldown_reason, _hold_reason

DossierStage = Literal["hot", "warm", "cold"]

HOT_WINDOW = timedelta(hours=HOT_HOURS)
WARM_WINDOW = timedelta(days=WARM_DAYS)

_ACTIVE_TASK_STATUSES = {"open", "running", "waiting_user", "failed"}
_FINISHED_RUN_STATUSES = {"delivered", "stuck", "failed", "cancelled"}
_TRUSTED_ACTIVITY_LEVELS = {"core", "user_typed"}
_USER_FACT_KINDS = {"router.quote", "task.answer", "mandate.versioned", "feedback.created"}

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
    """Return True if a completed dossier has unread user_typed inbox facts.

    Matches Scheduler._wake_unread_leads delivered-rework trust gate: only
    ``user_typed`` facts pull a completed/warm dossier back to ``hot``.
    """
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
    """Return True if a completed dossier has unread user_typed facts or a newer delivery after viewed_at."""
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
    elif persisted_stage == "warm" and persisted_event is not None:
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

    if viewed or task.archived_at is not None or persisted_stage == "warm":
        return "warm"

    return "hot" if current < warm_at else "warm"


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

    emitted: list[Event] = []
    for task in task_list:
        t_events = task_events_by_id.get(task.id, [])
        fact_events = payload_events_by_id.get(task.id, [])

        # Preserve any active hold (warm_unmerged, pi_owner_unconfirmed, explicit hold) until unblocked.
        if _hold_reason(fact_events) is not None:
            continue

        last_stage_event = _persisted_stage_event(fact_events)
        persisted = last_stage_event.payload.get("stage") if last_stage_event is not None else None

        target = stage(
            repo,
            task,
            current,
            task_events=t_events,
            fact_events=fact_events,
            subscription_events=sub_events,
            runs=runs_by_task.get(task.id, []),
            results=results_by_task.get(task.id, []),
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
