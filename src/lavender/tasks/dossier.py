"""Deterministic, 0-token dossier status grid computed from structured records only."""

from __future__ import annotations

from collections.abc import Sequence

from lavender.db import Repository
from lavender.models import Approval, Event, Result, Run, Schedule, Task
from lavender.models.api import DossierCell, DossierState

__all__ = ["DossierCell", "DossierState", "dossier_block_reason", "dossier_state"]

_UNSET = object()


def _get_schedule(repo: Repository, task_id: str) -> Schedule | None:
    try:
        return repo.get_schedule(task_id)
    except KeyError:
        return None


def _has_active_schedule(schedule: Schedule | None) -> bool:
    return schedule is not None and schedule.enabled and schedule.next_fire_at is not None


def _cooldown_reason(
    repo: Repository,
    task: Task,
    task_events: list[Event],
    subscription_events: Sequence[Event] | None = None,
) -> str | None:
    sub_events = repo.subscription_events() if subscription_events is None else subscription_events
    cooldown_event: Event | None = None
    for event in sub_events:
        if (
            event.trust == "core"
            and event.kind == "subscription.cooldown"
            and event.payload.get("task_id") == task.id
        ):
            cooldown_event = event
    if cooldown_event is None:
        return None
    episode = cooldown_event.payload.get("episode")
    identity = cooldown_event.payload.get("identity")
    for event in sub_events:
        if event.id <= cooldown_event.id:
            continue
        if event.trust == "core" and event.kind == "subscription.reset" and (
            (episode is not None and event.payload.get("episode") == episode)
            or (identity is not None and event.payload.get("identity") == identity)
            or event.payload.get("task_id") == task.id
        ):
            return None
    for event in task_events:
        if event.id <= cooldown_event.id:
            continue
        if event.kind == "adapter.cooldown_chosen" and event.trust == "user_typed" and (
            episode is None or event.payload.get("episode") == episode
        ):
            return None
    return "subscription_cooldown"


def _hold_reason(task_events: list[Event]) -> str | None:
    if any(
        event.kind == "pi.owner_unconfirmed" and event.trust == "core"
        for event in task_events
    ):
        return "pi_owner_unconfirmed"
    explicit_hold: str | None = None
    stage_hold: str | None = None
    for event in task_events:
        if event.trust != "core":
            continue
        if event.kind == "dossier.stage":
            stage = event.payload.get("stage")
            if (
                stage == "warm_unmerged"
                or event.payload.get("hold") == "warm_unmerged"
                or event.payload.get("blocked") is True
            ):
                reason = event.payload.get("reason") or event.payload.get("hold") or stage
                stage_hold = reason if isinstance(reason, str) and reason else "warm_unmerged"
            else:
                stage_hold = None
        elif event.kind in {"dossier.blocked", "dossier.hold", "warm_unmerged"}:
            reason = event.payload.get("reason") or event.payload.get("hold") or "warm_unmerged"
            explicit_hold = reason if isinstance(reason, str) and reason else "warm_unmerged"
        elif event.kind == "dossier.unblocked":
            explicit_hold = None
            stage_hold = None
    return explicit_hold or stage_hold


def _hold_question(task_events: list[Event]) -> str | None:
    if any(
        event.kind == "pi.owner_unconfirmed" and event.trust == "core"
        for event in task_events
    ):
        return None
    explicit_question: str | None = None
    stage_question: str | None = None
    for event in task_events:
        if event.trust != "core":
            continue
        if event.kind == "dossier.stage":
            stage = event.payload.get("stage")
            if (
                stage == "warm_unmerged"
                or event.payload.get("hold") == "warm_unmerged"
                or event.payload.get("blocked") is True
            ):
                raw_q = event.payload.get("question")
                stage_question = raw_q if isinstance(raw_q, str) and raw_q else None
            else:
                stage_question = None
        elif event.kind in {"dossier.blocked", "dossier.hold", "warm_unmerged"}:
            raw_q = event.payload.get("question")
            explicit_question = raw_q if isinstance(raw_q, str) and raw_q else None
        elif event.kind == "dossier.unblocked":
            explicit_question = None
            stage_question = None
    return explicit_question or stage_question


def _stuck_question(task_events: list[Event], run_id: str | None) -> tuple[bool, str | None]:
    answered_after = max(
        (event.id for event in task_events if event.kind == "task.answer"),
        default=0,
    )
    for event in reversed(task_events):
        if event.id <= answered_after:
            break
        is_card = event.kind == "card.inserted" and event.payload.get("kind") == "task_stuck"
        is_report = event.kind == "worker.report" and event.payload.get("status") == "stuck"
        if not (is_card or is_report):
            continue
        event_run_id = event.payload.get("run_id")
        if run_id is not None and event_run_id is not None and event_run_id != run_id:
            continue
        raw_question = event.payload.get("question")
        question = raw_question if isinstance(raw_question, str) and raw_question else None
        return True, question
    return False, None


def _failure_reason(task_events: list[Event], latest_run: Run | None) -> str:
    run_id = latest_run.id if latest_run is not None else None
    for event in reversed(task_events):
        is_run_failed = event.kind in {"run.failed", "background.failed"}
        is_fail_card = (
            event.kind == "card.inserted"
            and event.payload.get("kind") in {"task_failed", "task_paused"}
        )
        if not (is_run_failed or is_fail_card):
            continue
        event_run_id = event.payload.get("run_id")
        if run_id is not None and event_run_id is not None and event_run_id != run_id:
            continue
        reason = event.payload.get("reason")
        if isinstance(reason, str) and reason:
            return reason
        if event.payload.get("timeout") is True:
            return "timeout"
        exit_code = event.payload.get("exit_code")
        if exit_code is not None:
            return f"exit_code={exit_code}"
    return "failed"


def _is_unviewed_delivery(task: Task, runs: Sequence[Run], results: Sequence[Result]) -> bool:
    latest_run = runs[-1] if runs else None
    delivered = (latest_run is not None and latest_run.status == "delivered") or task.status == "completed"
    if not delivered:
        return False
    if task.viewed_at is None:
        return True
    if results and results[-1].created_at > task.viewed_at:
        return True
    if latest_run is not None and latest_run.status == "delivered" and latest_run.created_at > task.viewed_at:
        return True
    return False


def dossier_block_reason(
    repo: Repository,
    task: Task,
    *,
    events: Sequence[Event] | None = None,
    subscription_events: Sequence[Event] | None = None,
) -> str | None:
    """Return active hold/warm_unmerged/cooldown block reason even while a Run is working."""
    conv_events = repo.events(conversation_id=task.conversation_id) if events is None else events
    task_events = [event for event in conv_events if event.payload.get("task_id") == task.id]
    return _hold_reason(task_events) or _cooldown_reason(
        repo, task, task_events, subscription_events,
    )


def dossier_state(
    repo: Repository,
    task: Task,
    *,
    events: Sequence[Event] | None = None,
    subscription_events: Sequence[Event] | None = None,
    runs: Sequence[Run] | None = None,
    results: Sequence[Result] | None = None,
    schedule: Schedule | None | object = _UNSET,
    pending_approvals: Sequence[Approval] | None = None,
) -> DossierCell:
    """Compute a Task's 7-cell status solely from structured repository records."""
    if task.status == "cancelled":
        return DossierCell(state="waiting", reason="cancelled")

    run_list = repo.list(Run, task_id=task.id) if runs is None else runs
    latest_run = run_list[-1] if run_list else None

    if any(run.status == "running" for run in run_list) or (task.status == "running" and not run_list):
        return DossierCell(state="working")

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
        return DossierCell(state="need_approval", approval_id=approvals[0].id)

    conv_events = repo.events(conversation_id=task.conversation_id) if events is None else events
    task_events = [event for event in conv_events if event.payload.get("task_id") == task.id]

    hold_reason = _hold_reason(task_events) or _cooldown_reason(
        repo, task, task_events, subscription_events,
    )
    if hold_reason is not None:
        return DossierCell(state="blocked", reason=hold_reason, question=_hold_question(task_events))

    if task.status == "waiting_user":
        if latest_run is not None and latest_run.status == "stuck":
            _, question = _stuck_question(task_events, latest_run.id)
            return DossierCell(state="need_answer", question=question)
        if not run_list:
            found, question = _stuck_question(task_events, None)
            if found:
                return DossierCell(state="need_answer", question=question)

    if any(run.status == "pending" for run in run_list):
        return DossierCell(state="waiting")

    result_list = repo.list(Result, task_id=task.id) if results is None else results
    if _is_unviewed_delivery(task, run_list, result_list):
        return DossierCell(state="ready")

    resolved_schedule = _get_schedule(repo, task.id) if schedule is _UNSET else schedule
    if task.status == "failed" or (
        latest_run is not None
        and latest_run.status == "failed"
        and not _has_active_schedule(resolved_schedule)
    ):
        return DossierCell(state="failed", reason=_failure_reason(task_events, latest_run))

    return DossierCell(state="waiting")
