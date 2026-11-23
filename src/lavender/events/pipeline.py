"""Durably receive each upstream event before judging or delivering it."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from lavender.models.common import utcnow

if TYPE_CHECKING:
    from lavender.db import Repository

from .judge import Judge
from .models import SourceEvent, SourceEventRecord
from .rules import match

async def ingest(repo: Repository, event: SourceEvent, *,
                 judge: Judge | None = None,
                 now: datetime | None = None,
                 _rss_feed: str | None = None, _rss_owner_only: bool = False) -> SourceEventRecord:
    # Keep the judge argument for existing connectors; W5aa will own screening.
    from lavender.automations import deterministic_rule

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
            repo.advance_source_event(key, state, "rules")
            state = "rules"

        now = now or utcnow()
        approved, candidates, blocked = [], [], []
        direct_settings = {}
        for automation in repo.automations():
            if (not automation.enabled or automation.archived_at is not None
                    or automation.trigger_kind != "event" or not match(automation.trigger, event)):
                continue
            snapshot = automation.model_dump(mode="json", exclude={"last_fired_at"})
            if automation.action_kind == "remind":
                # Reminder text is an explicit user-configured action; it never needs a judge or Mandate.
                approved.append(snapshot)
                continue
            if automation.action_kind == "router_work":
                setting = repo.automation_setting(automation)
                if (setting is None or setting.payload["enabled"] is not True
                        or repo.automation_mandate_source(automation, setting) is None):
                    blocked.append(automation.id)
                    candidates.append(automation.id)
                elif deterministic_rule(automation):
                    approved.append(snapshot)
                    direct_settings[automation.id] = setting.id
                else:
                    candidates.append(automation.id)

        repo.advance_source_event(key, "rules", "ready", plan={
            "approved": approved,
            "rejections": [],
            "fired_at": now.isoformat(),
            "w5o": True,
            "inbox_candidates": candidates,
            "blocked_rules": blocked,
            "direct_settings": direct_settings,
        })
        return repo.finish_source_event(key, "ready")
