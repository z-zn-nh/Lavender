"""Single-loop, core-owned admission. Adapters must acquire once per transport attempt."""

from __future__ import annotations

import asyncio
import json
import os
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from time import monotonic
from typing import Annotated, Literal, Protocol
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from lavender.constants import DEFAULT_PROVIDER_RATE_LIMITS, PROVIDER_RATE_WINDOW_S

Origin = Literal["core", "router", "dreaming", "flash", "worker", "pi"]
WaitReason = Literal["concurrency", "rpm", "fifo"]
PositiveInt = Annotated[int, Field(strict=True, gt=0)]
ENV_VAR = "LAVENDER_PROVIDER_RATE_LIMITS"


def _provider_key(provider: str) -> str:
    key = provider.strip().casefold()
    if not key:
        raise ValueError("A canonical provider ID is required")
    return key


class ProviderLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    concurrency: PositiveInt | None = None
    rpm: PositiveInt | None = None


class ProviderWait(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    provider: str
    source: Origin
    reasons: tuple[WaitReason, ...]


class ProviderWaitCancelled(RuntimeError):
    """User cancelled a queued attempt; do not auto-retry it or treat it as HTTP 429."""

    code = "provider_wait_cancelled"
    retryable = False


class TaskUsagePaused(RuntimeError):
    """A permit reserved before the pause cannot start a transport."""

    code = "task_usage_paused"
    retryable = False


class Timer(Protocol):
    def cancel(self) -> None: ...


Schedule = Callable[[float, Callable[[], None]], Timer]


@dataclass(eq=False)
class _Bucket:
    limits: ProviderLimits
    active: int = 0  # Reservations plus sent attempts that have not settled.
    unsent: int = 0
    starts: deque[float] = field(default_factory=deque)
    pending: dict[str, _Pending] = field(default_factory=dict)  # insertion order is FIFO
    reasons: tuple[WaitReason, ...] = ()
    timer: tuple[float, Timer] | None = None


@dataclass
class _Pending:
    bucket: _Bucket
    provider: str
    source: Origin
    ready: asyncio.Future[None]
    task_id: str | None
    foreground: bool = False


class ProviderPermit:
    """Mark sent at dispatch, then settle only when the actual transport ends.

    If the caller goes away after dispatch, the transport owner still settles (e.g.
    in a shielded transport task or on a trusted late Worker receipt). If it goes
    away before dispatch, release_unsent returns the reservation without spending RPM.
    """

    def __init__(self, limiter: ProviderRateLimiter, bucket: _Bucket | None,
                 task_id: str | None, before_send: Callable[[], None] | None):
        self._limiter = limiter
        self._bucket = bucket
        self._task_id = task_id
        self._before_send = before_send
        self._state = "reserved"
        if bucket is not None:
            bucket.active += 1
            bucket.unsent += 1

    def mark_sent(self, *, reserve: Callable[[], None] | None = None) -> None:
        if self._state != "reserved":
            raise RuntimeError("Provider permit is no longer reserved")
        if self._limiter._closed:
            self.release_unsent()
            raise ProviderWaitCancelled("Provider rate limiter is closed")
        try:
            if self._limiter._paused(self._task_id):
                raise TaskUsagePaused("Task usage is paused")
            if self._before_send is not None:
                self._before_send()
            if reserve is not None:
                reserve()
        except Exception:
            self.release_unsent()
            raise
        self._state = "sent"
        if self._bucket is not None:
            self._bucket.unsent -= 1
            if self._bucket.limits.rpm is not None:
                self._bucket.starts.append(self._limiter._clock())
            self._limiter._wake(self._bucket)

    def release_unsent(self) -> bool:
        if self._state != "reserved":
            return False
        self._state = "done"
        if self._bucket is not None:
            self._bucket.unsent -= 1
            self._release()
        return True

    def settle(self) -> bool:
        if self._state == "reserved":
            raise RuntimeError("Use release_unsent before dispatch")
        if self._state != "sent":
            return False
        self._state = "done"
        self._release()
        return True

    def _release(self) -> None:
        if self._bucket is not None:
            self._bucket.active -= 1
            self._limiter._wake(self._bucket)


class ProviderRateLimiter:
    def __init__(self, limits: Mapping[str, ProviderLimits] | None = None, *,
                 clock: Callable[[], float] = monotonic, schedule: Schedule | None = None):
        if limits is None:
            limits = {provider: ProviderLimits(**entry) for provider, entry in DEFAULT_PROVIDER_RATE_LIMITS.items()}
        self._buckets: dict[str, _Bucket] = {}
        seen: set[str] = set()
        for provider, limit in limits.items():
            key = _provider_key(provider)
            if key in seen:
                raise ValueError("Duplicate canonical provider ID")
            seen.add(key)
            if limit.concurrency is not None or limit.rpm is not None:
                self._buckets[key] = _Bucket(limit)
        self._clock = clock
        self._schedule = schedule if schedule is not None else self._call_later
        self._pending: dict[str, _Pending] = {}
        self._listeners: set[asyncio.Event] = set()
        self._closed = False
        self._task_paused: Callable[[str], bool] = lambda _task_id: False
        self._limited_providers = frozenset(self._buckets)

    @property
    def limited_providers(self) -> frozenset[str]:
        return self._limited_providers

    def limits_for(self, provider: str) -> ProviderLimits | None:
        key = _provider_key(provider)
        return self._buckets[key].limits if key in self._limited_providers else None

    def bind_task_usage_gate(self, paused: Callable[[str], bool]) -> None:
        self._task_paused = paused

    def _paused(self, task_id: str | None) -> bool:
        return task_id is not None and self._task_paused(task_id)

    def task_usage_changed(self) -> None:
        self._notify()
        for bucket in self._buckets.values():
            self._wake(bucket)

    def cancel_task_waits(self, task_id: str) -> None:
        for wait_id, pending in list(self._pending.items()):
            if pending.task_id == task_id:
                self.cancel_wait(wait_id)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for bucket in self._buckets.values():
            if bucket.timer is not None:
                bucket.timer[1].cancel()
                bucket.timer = None
        for wait_id in list(self._pending):
            self.cancel_wait(wait_id)
        self._listeners.clear()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, *, clock: Callable[[], float] = monotonic,
                 schedule: Schedule | None = None) -> ProviderRateLimiter:
        """JSON per provider, e.g. {"chatflowsai":{"rpm":12}} keeps default concurrency 1.

        Omitted fields keep defaults; explicit null disables that cap. Invalid
        config fails at startup instead of silently omitting a requested limit.
        """
        values = os.environ if env is None else env
        raw = values.get(ENV_VAR, "").strip()
        merged = dict(DEFAULT_PROVIDER_RATE_LIMITS)
        if raw:
            try:
                def unique_object(pairs):
                    obj = {}
                    for key, value in pairs:
                        if key in obj:
                            raise ValueError("Duplicate configuration key")
                        obj[key] = value
                    return obj

                data = json.loads(raw, object_pairs_hook=unique_object)
                if not isinstance(data, dict):
                    raise ValueError("Expected a provider map")
                seen: set[str] = set()
                for provider, entry in data.items():
                    key = _provider_key(provider)
                    if key in seen:
                        raise ValueError("Duplicate canonical provider ID")
                    seen.add(key)
                    overrides = ProviderLimits.model_validate(entry).model_dump(exclude_unset=True)
                    merged[key] = {**merged.get(key, {}), **overrides}
            except ValueError:
                raise ValueError(f"Invalid {ENV_VAR}: expected provider IDs with positive integer or null caps") from None
        return cls({provider: ProviderLimits(**entry) for provider, entry in merged.items()},
                   clock=clock, schedule=schedule)

    async def acquire(self, provider: str, *, source: Origin = "core", task_id: str | None = None,
                      before_send: Callable[[], None] | None = None, foreground: bool = False) -> ProviderPermit:
        """Reserve both caps without counting a start. Canonical aliases are resolved by adapters.

        Do not hold a scheduler/Router lock or serial dispatcher while awaiting this.
        Dispatch synchronously after acquisition or release the permit if abandoned.
        """
        if self._closed:
            raise ProviderWaitCancelled("Provider rate limiter is closed")
        key = _provider_key(provider)
        bucket = self._buckets.get(key)
        if not self._paused(task_id) and (bucket is None or (not self._head(bucket) and not self._blocked(bucket))):
            return ProviderPermit(self, bucket, task_id, before_send)
        if bucket is None:
            bucket = self._buckets[key] = _Bucket(ProviderLimits())

        wait_id = uuid4().hex
        loop = asyncio.get_running_loop()
        pending = _Pending(bucket, key, source, loop.create_future(), task_id, foreground)
        bucket.pending[wait_id] = self._pending[wait_id] = pending
        self._notify()
        try:
            while True:
                self._wake(bucket)
                await pending.ready
                if wait_id not in self._pending:
                    raise ProviderWaitCancelled("Provider wait cancelled")
                # A pause or a different task's resumption may change the head
                # after the wake but before this coroutine claims the reservation.
                if self._head(bucket) is pending and not self._blocked(bucket):
                    return ProviderPermit(self, bucket, task_id, before_send)
                pending.ready = loop.create_future()
        finally:
            self._remove(wait_id)

    def waits(self) -> list[ProviderWait]:
        return [ProviderWait(id=wait_id, provider=pending.provider, source=pending.source,
                             reasons=pending.bucket.reasons or ("fifo",))
                for wait_id, pending in self._pending.items() if not self._paused(pending.task_id)]

    def cancel_wait(self, wait_id: str) -> bool:
        """Cancel only pending acquisition, never a reserved or issued permit."""
        pending = self._remove(wait_id)
        if pending is None:
            return False
        if not pending.ready.done():
            pending.ready.set_result(None)
        return True

    def subscribe(self) -> asyncio.Event:
        listener = asyncio.Event()
        self._listeners.add(listener)
        return listener

    def unsubscribe(self, listener: asyncio.Event) -> None:
        self._listeners.discard(listener)

    def _notify(self) -> None:
        for listener in self._listeners:
            listener.set()

    def _remove(self, wait_id: str) -> _Pending | None:
        pending = self._pending.pop(wait_id, None)
        if pending is not None:
            del pending.bucket.pending[wait_id]
            self._notify()
            self._wake(pending.bucket)
        return pending

    def _blocked(self, bucket: _Bucket) -> tuple[WaitReason, ...]:
        now = self._clock()
        while bucket.starts and bucket.starts[0] + PROVIDER_RATE_WINDOW_S <= now:
            bucket.starts.popleft()
        reasons: list[WaitReason] = []
        if bucket.limits.concurrency is not None and bucket.active >= bucket.limits.concurrency:
            reasons.append("concurrency")
        if bucket.limits.rpm is not None and len(bucket.starts) + bucket.unsent >= bucket.limits.rpm:
            reasons.append("rpm")
        return tuple(reasons)

    @staticmethod
    def _call_later(delay: float, callback: Callable[[], None]) -> Timer:
        return asyncio.get_running_loop().call_later(delay, callback)

    def _head(self, bucket: _Bucket) -> _Pending | None:
        pending = [item for item in bucket.pending.values() if not self._paused(item.task_id)]
        return next((item for item in pending if item.foreground), pending[0] if pending else None)

    def _wake(self, bucket: _Bucket) -> None:
        if self._closed:
            return
        head = self._head(bucket)
        reasons = self._blocked(bucket) if head is not None else ()
        if reasons != bucket.reasons:
            bucket.reasons = reasons
            if head is not None:
                self._notify()
        # Only the eligible head can claim capacity.
        if head is not None and not reasons and not head.ready.done():
            head.ready.set_result(None)

        deadline = bucket.starts[0] + PROVIDER_RATE_WINDOW_S if "rpm" in reasons and bucket.starts else None
        if bucket.timer is not None:
            if bucket.timer[0] == deadline:
                return
            bucket.timer[1].cancel()
            bucket.timer = None
        if deadline is not None:
            def wake_on_expiry():
                bucket.timer = None
                self._wake(bucket)

            bucket.timer = (deadline, self._schedule(max(0, deadline - self._clock()), wake_on_expiry))
