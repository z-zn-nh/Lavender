"""Durably receive each upstream event before screening or delivering it."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Callable, TYPE_CHECKING

from lavender.models.common import utcnow

if TYPE_CHECKING:
    from lavender.db import Repository

from .judge import Candidate, Judge
from .models import SourceEvent, SourceEventRecord
from .rules import matching_rules


async def ingest(repo: Repository, event: SourceEvent, *,
                 judge: Judge | None = None, main_judge: Judge | None = None,
                 now: datetime | None = None,
                 _rss_feed: str | None = None, _rss_owner_only: bool = False,
                 _github_thread: str | None = None,
                 _delivery_allowed: Callable[[], bool] | None = None,
                 _retry_screening: bool = False) -> SourceEventRecord:
    from lavender.automations import deterministic_rule
    from lavender.model.budget import BudgetBlocked
    from lavender.model.openai_compat import ModelError
    from lavender.model.rate_limit import ProviderWaitCancelled, TaskUsagePaused

    if _rss_feed is None and _github_thread is None and event.thread_key is not None:
        raise ValueError("thread_key requires trusted connector metadata")
    record, state = repo.receive_source_event(event, rss_feed=_rss_feed, github_thread=_github_thread)
    key = record.id
    with repo.claim_source_event(key) as claimed:
        deferred = state == "rules" and record.verdict in {
            BudgetBlocked.code, ProviderWaitCancelled.code, TaskUsagePaused.code,
        }
        if not claimed or state is None or (deferred and not _retry_screening):
            return record.model_copy(update={"stage": "dropped", "verdict": f"duplicate of source_events row {key}"})

        # An interrupted call may already have incurred cost. Never replay it.
        if state in {"owner_started", "judge_started"}:
            phase = "legacy owner" if state == "owner_started" else "judge"
            return repo.finish_source_event(key, state, verdict=f"uncertain {phase} outcome; not replayed",
                                            inbox=state == "judge_started")
        if _rss_owner_only and state != "received":
            return repo.finish_source_event(key, state, verdict="RSS watch only delivers to bound dossiers",
                                            discard_plan=True, inbox=True)
        if state == "ready":
            return repo.finish_source_event(key, state)

        # Retries use the original payload, not an edited upstream copy.
        event = SourceEvent.model_validate(record.payload)
        if state == "received":
            if _rss_feed is not None:
                routed = repo.route_rss_source_event(key, now=now)
                if routed is not None:
                    return routed
                if _rss_owner_only:
                    return repo.finish_source_event(key, state, verdict="no binding for RSS watch item", inbox=True)
            elif _github_thread is not None:
                routed = repo.route_github_source_event(key, event, thread_id=_github_thread, now=now)
                if routed is not None:
                    return routed
            repo.advance_source_event(key, state, "rules")

        approved, ordinary, inbox_ids = [], [], []
        direct_settings, screened_settings = {}, {}
        for rule in matching_rules(repo.automations(), event):
            snapshot = rule.model_dump(mode="json", exclude={"last_fired_at"})
            if rule.action_kind == "remind":
                # Persisted reminder text is user configuration, not event text.
                if record.automation_id is None:
                    approved.append(snapshot)
            elif rule.action_kind == "router_work":
                setting = repo.automation_setting(rule)
                if setting is None or setting.payload.get("enabled") is not True:
                    inbox_ids.append(rule.id)
                elif deterministic_rule(rule):
                    if record.automation_id is None:
                        approved.append(snapshot)
                        direct_settings[rule.id] = setting.id
                elif repo.automation_mandate_source(rule, setting) is None:
                    inbox_ids.append(rule.id)
                else:
                    ordinary.append((rule, snapshot, setting.id))

        fired_at = (now or utcnow()).isoformat()
        plan = {"fired_at": fired_at, "w5o": True, "w5aa": True, "direct_settings": direct_settings}
        screener = judge if judge is not None else (main_judge if repo.allow_main_event_screening() else None)
        phase = "rules"
        reason = None
        selected: frozenset[int] = frozenset()
        screen = getattr(screener, "screen", None)
        if ordinary and screen is not None:
            candidates = tuple(Candidate(rule.name, rule.action["prompt"]) for rule, _, _ in ordinary)
            repo.start_source_event_screening(key, {**plan, "approved": approved})
            approved = []
            phase = "judge_started"
            try:
                result = await screen(event, candidates)
                # Do not trust a custom judge or coerce IDs (including booleans).
                if (not isinstance(result, frozenset) or any(
                        type(index) is not int or not 1 <= index <= len(candidates) for index in result)):
                    raise ModelError("invalid event screening selection")
                selected = result
                reason = "judge did not select all candidates"
            except (BudgetBlocked, ProviderWaitCancelled, TaskUsagePaused) as exc:
                if _delivery_allowed is not None and not _delivery_allowed():
                    return repo.finish_source_event(key, phase, verdict="source authorization ended before delivery")
                # Even if an earlier transport attempt failed, never auto-replay after refusal.
                repo.defer_source_event_screening(key, exc.code, inbox_ids + [rule.id for rule, _, _ in ordinary])
                raise
            except ModelError:
                reason = "event screening failed"
            except asyncio.CancelledError:
                allowed = _delivery_allowed is None or _delivery_allowed()
                repo.finish_source_event(key, phase, verdict="uncertain judge outcome; not replayed" if allowed
                                         else "source authorization ended before delivery", inbox=allowed)
                raise
        if _delivery_allowed is not None and not _delivery_allowed():
            return repo.finish_source_event(key, phase, verdict="source authorization ended before delivery")

        for index, (rule, snapshot, setting_id) in enumerate(ordinary, 1):
            if index in selected:
                approved.append(snapshot)
                screened_settings[rule.id] = setting_id
            else:
                inbox_ids.append(rule.id)

        repo.advance_source_event(key, phase, "ready", plan={
            **plan,
            "approved": approved,
            "rejections": [],
            "inbox_candidates": inbox_ids,
            "screened_settings": screened_settings,
            "screening_reason": reason,
        })
        return repo.finish_source_event(key, "ready")
