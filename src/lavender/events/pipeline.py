"""TASK-28 D: ingest pipeline — dedupe → owner handoff → rules → judge → act.

Every ingested event is recorded in `source_events` exactly once (UNIQUE on
(source, external_id)); duplicates return a transient ``dropped`` record and
are never persisted twice. No speculative execution: an automation's action
runs only after both the code rules and the judge said yes.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import TYPE_CHECKING

from lavender.models import Automation
from lavender.models.common import utcnow

if TYPE_CHECKING:
    from lavender.db import Repository

from .judge import Judge, PassJudge
from .models import SourceEvent, SourceEventRecord
from .rules import match

# Owner handoff hook (TASK-28 E wires Coordinator.handle_event through this):
# given an event, return the owning Task id after delivering it, or None when
# no Task is registered as the event's owner (by source + thread key).
OwnerHandler = Callable[["Repository", SourceEvent], Awaitable[str | None]]


async def ingest(repo: Repository, event: SourceEvent, *,
                 judge: Judge | None = None,
                 owner_handler: OwnerHandler | None = None,
                 now: datetime | None = None) -> SourceEventRecord:
    # Lazy: lavender.automations imports lavender.db, which imports
    # lavender.events.models — a module-level import would circle back.
    from lavender.automations import execute_action

    if not event.source.strip() or not event.external_id.strip():
        raise ValueError("source and external_id must not be blank")
    judge = judge if judge is not None else PassJudge()
    now = now or utcnow()

    def duplicate() -> SourceEventRecord | None:
        existing = repo.find_source_event(event.source, event.external_id)
        if existing is None:
            return None
        return SourceEventRecord(
            id=existing.id, source=event.source, external_id=event.external_id,
            received_at=event.received_at, payload=event.model_dump(mode="json"),
            stage="dropped", verdict=f"duplicate of source_events row {existing.id}")

    if (existing := duplicate()) is not None:
        return existing

    if owner_handler is not None:
        owner_task_id = await owner_handler(repo, event)
        if owner_task_id is not None:
            return repo.record_source_event(
                event, stage="routed",
                verdict=f"handed to owner task {owner_task_id}",
                owner_task_id=owner_task_id)

    matched = 0
    approved: list[Automation] = []
    rejections: list[str] = []
    for automation in repo.automations():
        if (not automation.enabled or automation.archived_at is not None
                or automation.trigger_kind != "event"):
            continue
        if not match(automation.trigger, event):
            continue
        matched += 1
        context = str(automation.action.get("prompt")
                      or automation.action.get("text") or automation.name)
        handle, reason = await judge.judge(event, context)
        if not handle:
            rejections.append(reason)
            continue
        approved.append(automation)

    # Complete all decisions before any action. An admission block must not
    # leave partial side effects to replay on the next explicit poll.
    if (existing := duplicate()) is not None:
        return existing
    for automation in approved:
        execute_action(repo, automation)
        repo.save_automation(Automation.model_validate(
            {**automation.model_dump(), "last_fired_at": now}))

    if approved:
        verdict = f"routed to {len(approved)} automation(s)"
        if rejections:
            verdict += f"; judge ignored {len(rejections)}: " + " | ".join(rejections)
        return repo.record_source_event(event, stage="routed", verdict=verdict,
                                        automation_id=approved[0].id)
    if matched:
        return repo.record_source_event(
            event, stage="ignored", verdict="judge ignored: " + " | ".join(rejections))
    return repo.record_source_event(event, stage="ignored", verdict="no automation matched")
