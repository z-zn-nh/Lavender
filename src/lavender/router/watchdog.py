"""Bounded Router turn, handle, and service watchdogs."""

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
from itertools import islice, takewhile
from json import JSONEncoder
from math import isfinite
from typing import Protocol

from lavender import constants


class StopReason(str, Enum):
    REPEATED_CALL = "repeated_call"
    REPEATED_ERROR = "repeated_error"
    OSCILLATION = "oscillation"
    SEVERE_DENIAL = "repeated_severe_denial"
    CALL_LIMIT = "call_limit"


class TurnAborted(Exception):
    """Only a fixed reason code leaves the detector, never observed input."""

    def __init__(self, reason: StopReason) -> None:
        super().__init__(reason.value)
        self.reason = reason


_ENCODER = JSONEncoder(sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def fingerprint(value) -> bytes:
    """Compare canonical JSON without keeping raw content or clipping into collisions."""
    digest = sha256()
    for chunk in _ENCODER.iterencode(value):
        digest.update(chunk.encode("ascii"))
    return digest.digest()


@dataclass(frozen=True)
class Observation:
    call: bytes
    state: bytes | None = None
    error: bytes | None = None
    severe_kind: str | None = None

    def same_step(self, other: "Observation") -> bool:
        # Changing error text alone does not make a failed call progress.
        return self.call == other.call and (
            (self.error is not None and other.error is not None)
            or (self.state is not None and self.state == other.state)
        )


class TurnWatchdog:
    def __init__(self) -> None:
        self._calls = 0
        self._response = 0
        self._recent: deque[tuple[int, Observation]] = deque(maxlen=constants.ROUTER_WATCHDOG_CALL_LIMIT)

    def before_call(self, name: str, arguments: dict) -> bytes:
        if self._calls >= constants.ROUTER_WATCHDOG_CALL_LIMIT:
            raise TurnAborted(StopReason.CALL_LIMIT)
        self._calls += 1
        return fingerprint([name, arguments])

    def observe(self, observation: Observation) -> None:
        self._recent.append((self._response, observation))
        if observation.severe_kind is not None and sum(
            item.severe_kind == observation.severe_kind
            for _, item in islice(reversed(self._recent), constants.ROUTER_WATCHDOG_WINDOW)
        ) >= constants.ROUTER_WATCHDOG_SEVERE_LIMIT:
            raise TurnAborted(StopReason.SEVERE_DENIAL)

    def finish_response(self) -> None:
        """Check for model feedback loops only after its whole tool batch runs."""
        response = self._response
        self._response += 1
        if not self._recent or self._recent[-1][0] != response:
            return
        observation = self._recent[-1][1]
        if observation.error is None and observation.state is None:
            return  # A gate denial is not a stalled tool result.

        def repeated(matches) -> bool:
            streak = takewhile(lambda step: matches(step[1]), reversed(self._recent))
            return len({batch for batch, _ in streak}) >= constants.ROUTER_WATCHDOG_REPEAT_LIMIT

        if observation.error is not None and repeated(lambda item: item.error == observation.error):
            raise TurnAborted(StopReason.REPEATED_ERROR)
        if repeated(observation.same_step):
            raise TurnAborted(StopReason.REPEATED_CALL)
        if len(self._recent) >= 4:
            (rb2, b2), (ra2, a2), (rb, b), (ra, a) = islice(reversed(self._recent), 4)
            if ra < ra2 and rb < rb2 and a.call != b.call and a.same_step(a2) and b.same_step(b2):
                raise TurnAborted(StopReason.OSCILLATION)


@dataclass(frozen=True)
class HandlePolicy:
    """Opt-in limits for a trusted tool registration, never model arguments."""

    runtime_s: float | None = None
    heartbeat_s: float | None = None
    max_steps: int | None = None  # checkpoint and perform calls combined

    def __post_init__(self) -> None:
        for limit in (self.runtime_s, self.heartbeat_s):
            if limit is not None and (isinstance(limit, bool) or not isfinite(limit) or limit <= 0):
                raise ValueError("Handle time limits must be positive and finite")
        if self.max_steps is not None and (type(self.max_steps) is not int or self.max_steps <= 0):
            raise ValueError("Handle step limit must be a positive integer")


class HandleStop(str, Enum):
    CANCELLED = "Core is shutting down"
    REVOKED = "permission_revoked"
    REPEATED = "handle_repeated_step"
    STEP_BUDGET = "handle_step_budget"
    TIME_BUDGET = "handle_time_budget"
    BUDGET_BLOCKED = "handle_budget_blocked"
    HEARTBEAT = "handle_heartbeat_lost"


class HandleStopped(Exception):
    def __init__(self, reason: HandleStop) -> None:
        super().__init__(reason.value)
        self.reason = reason


class HandleClock(Protocol):
    def time(self) -> float: ...

    def call_later(self, delay: float, callback: Callable[[], None]) -> asyncio.TimerHandle: ...


class HandleWatchdog:
    """One execution, with sticky stops and no deadlines while queued or gating."""

    def __init__(self, policy: HandlePolicy, clock: HandleClock, task: asyncio.Task) -> None:
        self.policy = policy
        self.clock = clock
        self.task = task
        self.reason: HandleStop | None = None
        self._closed = False
        self._timer: asyncio.TimerHandle | None = None
        self._runtime: float | None = None
        self._heartbeat: float | None = None
        self._steps = 0
        self._checkpoint: tuple[bytes, int] | None = None
        self._action: tuple[Observation, int] | None = None

    def start(self) -> None:
        now = self.clock.time()
        if self.policy.runtime_s is not None:
            self._runtime = now + self.policy.runtime_s
        if self.policy.heartbeat_s is not None:
            self._heartbeat = now + self.policy.heartbeat_s
        self._arm()

    def _arm(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        deadlines = [value for value in (self._runtime, self._heartbeat) if value is not None]
        if not self._closed and self.reason is None and deadlines:
            self._timer = self.clock.call_later(max(0, min(deadlines) - self.clock.time()), self._expire)

    def _due(self) -> HandleStop | None:
        now = self.clock.time()
        if self._runtime is not None and now >= self._runtime:
            return HandleStop.TIME_BUDGET
        if self._heartbeat is not None and now >= self._heartbeat:
            return HandleStop.HEARTBEAT
        return None

    def _expire(self) -> None:
        if self._closed or self.task.done() or self.reason is not None:
            return
        reason = self._due()
        if reason is None:
            self._arm()  # The event loop may deliver a timer slightly early.
        else:
            self.stop(reason)
            self.task.cancel()

    def stop(self, reason: HandleStop) -> None:
        if self.reason is None:
            self.reason = reason
            self.close()

    def close(self) -> None:
        self._closed = True
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def check(self) -> None:
        if self.reason is None:
            if self._closed or self.task.cancelling():
                self.stop(HandleStop.CANCELLED)
            elif (reason := self._due()) is not None:
                self.stop(reason)
        if self.reason is not None:
            raise HandleStopped(self.reason)

    def output(self) -> bool:
        # A pipe pump can run in another task. Do not let it consume the timer's
        # stop decision or refresh an already expired deadline.
        if self._closed or self.task.cancelling() or self._due() is not None:
            return False
        self._refresh_heartbeat()
        return True

    def heartbeat(self) -> None:
        self.check()
        self._refresh_heartbeat()

    def _refresh_heartbeat(self) -> None:
        interval = self.policy.heartbeat_s
        if self._heartbeat is not None and interval is not None:
            self._heartbeat = self.clock.time() + interval
            # Moving a deadline later needs no new timer. The original timer
            # rechecks the deadline when it fires.

    def before_step(self) -> None:
        self.check()
        if self.policy.max_steps is not None and self._steps >= self.policy.max_steps:
            self.stop(HandleStop.STEP_BUDGET)
            self.check()
        self._steps += 1

    def checkpoint(self, progress) -> None:
        self.heartbeat()
        step = fingerprint(progress)
        prev, count = self._checkpoint or (None, 0)
        if prev is not None and prev != step:
            self._action = None
        count = count + 1 if step == prev else 1
        self._checkpoint = (step, count)
        self._check_repeat(count)

    def observe_action(self, observation: Observation) -> None:
        self.heartbeat()
        prev, count = self._action or (None, 0)
        if prev is None or not prev.same_step(observation):
            count = 0
            if observation.state is not None:
                self._checkpoint = None
        self._action = (observation, count + 1)
        self._check_repeat(count + 1)

    def _check_repeat(self, count: int) -> None:
        if count >= constants.ROUTER_WATCHDOG_REPEAT_LIMIT:
            self.stop(HandleStop.REPEATED)
            self.check()


async def supervise_service(
    serve: Callable[[], Awaitable[None]], report: Callable[[Exception], None], *,
    now: Callable[[], float] | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Restart only on failure, with a finite budget per burst of failures."""
    now = now or asyncio.get_running_loop().time
    failures = 0
    delays = constants.ROUTER_SERVICE_BACKOFF_S
    while True:
        started = now()
        try:
            await serve()
        except Exception as exc:
            if asyncio.current_task().cancelling():
                return
            if now() - started >= constants.ROUTER_SERVICE_STABLE_S:
                failures = 0
            if failures == 0:
                report(exc)
            if failures == len(delays):
                return
            await sleep(delays[failures])
            failures += 1
        else:
            return


class LoopHeartbeat:
    """Measure how late a callback runs, independently of Router turns and storage."""

    def __init__(self, clock: HandleClock) -> None:
        self._clock = clock
        self._timer: asyncio.TimerHandle | None = None
        self._due = 0.0
        self._last_delay = 0.0

    def start(self) -> None:
        self._due = self._clock.time() + constants.CORE_HEARTBEAT_INTERVAL_S
        self._timer = self._clock.call_later(constants.CORE_HEARTBEAT_INTERVAL_S, self._tick)

    def _tick(self) -> None:
        self._last_delay = max(0.0, self._clock.time() - self._due)
        self.start()

    def snapshot(self) -> dict[str, float | bool]:
        delay = self._last_delay
        if self._timer is not None:
            # A request may be dispatched before an already-overdue timer callback.
            delay = max(delay, self._clock.time() - self._due)
        return {"loop_delay_ms": round(delay * 1000, 1),
                "loop_stalled": delay >= constants.CORE_LOOP_STALL_S}

    def close(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
