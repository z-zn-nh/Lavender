"""Durably receive each upstream event before judging or delivering it."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import TYPE_CHECKING

from lavender.models.common import utcnow

if TYPE_CHECKING:
    from lavender.db import Repository

from .judge import Judge, PassJudge
from .models import SourceEvent, SourceEventRecord
from .rules import match

# Owner handoff hook (TASK-28 E wires Coordinator.handle_event through this):
# given an event, return the owning Task id after delivering it, or None when
# no Task is registered as the event's owner (by source + thread key). Admission
# errors must not be thrown after committing owner effects.
OwnerHandler = Callable[["Repository", SourceEvent], Awaitable[str | None]]


async def ingest(repo: Repository, event: SourceEvent, *,
                 judge: Judge | None = None,
                 owner_handler: OwnerHandler | None = None,
                 now: datetime | None = None,
                 _rss_feed: str | None = None, _rss_owner_only: bool = False) -> SourceEventRecord:
    # budget imports the repository, which imports the events package.
    from lavender.model.budget import BudgetBlocked
    from lavender.model.rate_limit import ProviderWaitCancelled, TaskUsagePaused

    admission_errors = (BudgetBlocked, ProviderWaitCancelled, TaskUsagePaused)
    # Merely setting a field on a SourceEvent is not connector provenance.
    if _rss_feed is None and event.thread_key is not None:
        raise ValueError("thread_key requires trusted connector metadata")
    record, state = repo.receive_source_event(event, rss_feed=_rss_feed)
    key = record.id
    with repo.claim_source_event(key) as claimed:
        if not claimed or state is None:
            return SourceEventRecord(
                id=key, source=event.source, external_id=event.external_id,
                received_at=event.received_at, payload=event.model_dump(mode="json"),
                stage="dropped", verdict=f"duplicate of source_events row {key}")

        # These are durable pre-call markers. A failed/cancelled process cannot
        # tell whether the owner committed effects or the judge incurred cost.
        if state in {"owner_started", "judge_started"}:
            phase = "legacy owner" if state == "owner_started" else "judge"
            return repo.finish_source_event(key, state, verdict=f"uncertain {phase} outcome; not replayed")
        if _rss_owner_only and state != "received":
            return repo.finish_source_event(key, state, verdict="RSS watch only delivers to bound dossiers",
                                            discard_plan=True)
        if state == "ready":
            return repo.finish_source_event(key, state)

        # An explicit retry must use the originally accepted payload, not
        # whatever changed upstream between polls.
        event = SourceEvent.model_validate(record.payload)
        if state == "received":
            if _rss_feed is not None:
                routed = repo.route_rss_source_event(key, now=now)
                if routed is not None:
                    return routed
                if _rss_owner_only:
                    return repo.finish_source_event(key, state, verdict="no binding for RSS watch item")
            if owner_handler is not None and _rss_feed is None:
                repo.advance_source_event(key, state, "owner_started")
                state = "owner_started"
                try:
                    owner_task_id = await owner_handler(repo, event)
                except admission_errors as exc:
                    if not getattr(exc, "prior_attempt_sent", False):
                        repo.advance_source_event(key, state, "received")
                    raise
                if owner_task_id is not None:
                    return repo.finish_source_event(
                        key, state, stage="routed", verdict=f"handed to owner task {owner_task_id}",
                        owner_task_id=owner_task_id)
            repo.advance_source_event(key, state, "rules")
            state = "rules"

        judge = judge if judge is not None else PassJudge()
        local_judge = type(judge) is PassJudge
        now = now or utcnow()
        judgments = repo.source_event_judgments(key)
        for automation in repo.automations():
            if (automation.id in judgments or not automation.enabled or automation.archived_at is not None
                    or automation.trigger_kind != "event" or not match(automation.trigger, event)):
                continue
            snapshot = automation.model_dump(mode="json", exclude={"last_fired_at"})
            context = str(automation.action.get("prompt")
                          or automation.action.get("text") or automation.name)
            if not local_judge:
                repo.advance_source_event(key, "rules", "judge_started")
            try:
                handle, reason = await judge.judge(event, context)
            except admission_errors as exc:
                if not local_judge and not getattr(exc, "prior_attempt_sent", False):
                    repo.advance_source_event(key, "judge_started", "rules")
                raise
            approved = snapshot if handle else None
            if not local_judge:
                repo.advance_source_event(key, "judge_started", "rules",
                                          judgment=(automation.id, approved, reason))
            judgments[automation.id] = approved, reason

        # No action before all judgements have returned. Once the plan is
        # durable, the local delivery can retry without another judge call.
        repo.advance_source_event(key, "rules", "ready", plan={
            "approved": [snapshot for snapshot, _ in judgments.values() if snapshot is not None],
            "rejections": [reason for snapshot, reason in judgments.values() if snapshot is None],
            "fired_at": now.isoformat(),
        })
        return repo.finish_source_event(key, "ready")
