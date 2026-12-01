"""Core-owned task admission and advisory daily warnings, backed by W5s receipts."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from lavender import constants
from lavender.db import Repository
from lavender.model.budget import UsageLedger, UsdLimits, _utc_iso, period_window
from lavender.model.rate_limit import Origin, ProviderPermit, ProviderRateLimiter, ProviderWaitCancelled
from lavender.models import Task
from lavender.models.common import Trust, utcnow

PAUSED = "usage_guard.task_paused"
DECIDED = "usage_guard.task_decided"
ONE_MICROSECOND = timedelta(microseconds=1)
ENV_VAR = "LAVENDER_USAGE_GUARD"
Decision = Literal["continue", "stop"]
PositiveInt = Annotated[int, Field(strict=True, gt=0)]
WindowSeconds = Annotated[int, Field(strict=True, gt=0, le=31_536_000)]


class UsageGuardLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    task_tokens: PositiveInt | None = constants.DEFAULT_TASK_TOKEN_LIMIT
    task_token_window_s: WindowSeconds = constants.DEFAULT_TASK_TOKEN_WINDOW_S
    task_requests: PositiveInt | None = constants.DEFAULT_TASK_REQUEST_LIMIT
    task_request_window_s: WindowSeconds = constants.DEFAULT_TASK_REQUEST_WINDOW_S
    daily_tokens: PositiveInt | None = constants.DEFAULT_DAILY_TOKEN_WARNING

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> UsageGuardLimits:
        raw = (os.environ if env is None else env).get(ENV_VAR, "").strip()
        try:
            return cls.model_validate_json(raw) if raw else cls()
        except ValueError as exc:
            raise ValueError(f"Invalid {ENV_VAR}: {exc}") from exc


class TaskUsageGuard:
    def __init__(self, repo: Repository, limiter: ProviderRateLimiter, limits: UsageGuardLimits | None = None,
                 *, clock: Callable[[], datetime] = utcnow, usd_limits: UsdLimits | None = None):
        self.repo = repo
        self.limiter = limiter
        self.limits = limits if limits is not None else UsageGuardLimits()
        self.clock = clock
        self.ledger = UsageLedger(repo, usd_limits, clock=clock, on_record=self._observe_receipt)
        limiter.bind_task_usage_gate(self.is_paused)

    def is_paused(self, task_id: str) -> bool:
        row = self.repo.task_usage_guard(task_id)
        return row is not None and row["state"] in {"paused", "stopping"}

    def active_episode(self, task_id: str) -> str | None:
        row = self.repo.task_usage_guard(task_id)
        return row["episode"] if row is not None and row["state"] == "paused" else None

    def _check_not_cancelled(self, task_id: str) -> None:
        try:
            task = self.repo.get(Task, task_id)
        except KeyError:
            return  # Historical attribution need not reference a live Task.
        if task.status == "cancelled":
            raise ProviderWaitCancelled("Task was cancelled before dispatch")

    async def acquire(self, provider: str, *, source: Origin = "core", task_id: str | None = None,
                      foreground: bool = False) -> ProviderPermit:
        """Common admission for W5t/u/v; record a receipt only for an actual send."""
        before_send = None
        if task_id is not None:
            self._check_not_cancelled(task_id)
            before_send = lambda: self._check_not_cancelled(task_id)
        return await self.limiter.acquire(provider, source=source, task_id=task_id, before_send=before_send,
                                          foreground=foreground)

    def _observe_receipt(self, task_id: str | None, at: datetime) -> Callable[[], None] | None:
        # Runs inside the receipt transaction. Events and their claims commit together.
        paused = task_id is not None and self._observe_task(task_id, at)
        reminded = self._observe_day(at)
        if paused:
            return self._task_changed
        if reminded:
            return self.repo.publish_usage_guard_changes
        return None

    def _observe_task(self, task_id: str, at: datetime) -> bool:
        state = self.repo.task_usage_guard(task_id)
        if state is not None and state["state"] != "watching":
            return False
        try:
            task = self.repo.get(Task, task_id)
        except KeyError:
            return False
        if task.status in {"cancelled", "completed", "failed"}:
            return False
        continued_at = state["continued_at"] if state is not None else None
        # Ledger starts have microsecond precision. The sliding bounds are
        # (now - window, now] and exclude starts at or before a continue decision.
        first_new_start = (_utc_iso(datetime.fromisoformat(continued_at) + ONE_MICROSECOND)
                           if continued_at is not None else None)
        end = _utc_iso(at + ONE_MICROSECOND)
        reasons = []
        by_start = {}
        for metric, limit, seconds, col in (
            ("tokens", self.limits.task_tokens, self.limits.task_token_window_s, 1),
            ("requests", self.limits.task_requests, self.limits.task_request_window_s, 0),
        ):
            if limit is None:
                continue
            start = _utc_iso(at - timedelta(seconds=seconds) + ONE_MICROSECOND)
            if first_new_start is not None:
                start = max(start, first_new_start)
            if start not in by_start:
                by_start[start] = self.repo.usage_guard_totals(start, end, task_id=task_id)
            observed = by_start[start][col]
            if observed is not None and observed > limit:
                reasons.append({"metric": metric, "observed": observed, "limit": limit, "window_s": seconds})
        if not reasons:
            return False
        episode = uuid4().hex
        self.repo.save_task_usage_guard(task, "paused", episode, continued_at, PAUSED, {
            "episode": episode, "reasons": reasons, "goal": task.goal[:120],
        })
        return True

    def _observe_day(self, at: datetime) -> bool:
        limit = self.limits.daily_tokens
        if limit is None:
            return False
        start, end = period_window("day", at)
        day = start.date().isoformat()
        if self.repo.daily_usage_reminded(day):
            return False
        _, tokens = self.repo.usage_guard_totals(_utc_iso(start), _utc_iso(end))
        return tokens is not None and tokens > limit and self.repo.save_daily_usage_reminder(
            day, {"tokens": tokens, "limit": limit},
        )

    def _task_changed(self) -> None:
        self.repo.publish_usage_guard_changes()
        self.limiter.task_usage_changed()

    def decide(self, task: Task, episode: str, decision: Decision, *, trust: Trust) -> bool:
        if trust != "user_typed":
            raise PermissionError("Only a trusted user can decide a usage pause")
        if decision not in {"continue", "stop"}:
            raise ValueError("Invalid usage pause decision")
        with self.repo.model_usage_transaction():
            row = self.repo.task_usage_guard(task.id)
            if row is None or row["state"] != "paused" or row["episode"] != episode:
                return False
            task = self.repo.get(Task, task.id)
            if task.status == "cancelled":
                return False
            continuing = decision == "continue"
            self.repo.save_task_usage_guard(task, "watching" if continuing else "stopping",
                                            None if continuing else episode,
                                            _utc_iso(self.clock()) if continuing else row["continued_at"],
                                            DECIDED, {"episode": episode, "decision": decision}, trust=trust)
        if not continuing:
            self.limiter.cancel_task_waits(task.id)
        self._task_changed()
        return True

    def finish_cancel(self, task: Task) -> None:
        """Clear the guard after ordinary Task cleanup, including cancellation outside the card."""
        with self.repo.model_usage_transaction():
            row = self.repo.task_usage_guard(task.id)
            if row is None or row["state"] == "watching":
                return
            self.repo.save_task_usage_guard(task, "watching", None, row["continued_at"],
                                            "usage_guard.task_cancelled", {"episode": row["episode"]})
        self._task_changed()
