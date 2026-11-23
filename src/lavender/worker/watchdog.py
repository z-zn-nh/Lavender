"""Worker-side watchdog: loop, overreach, fingerprint, and time budget."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import time
from typing import Callable, Literal

from pydantic import BaseModel, Field, JsonValue

from lavender import constants

from lavender.constants import FINGERPRINT_STUCK_TURNS, REPEAT_LIMIT
from lavender.models import Budget, FailedReport, StuckReport


class WatchdogBreach(Exception):
    """A terminal watchdog decision, carrying the report to emit."""

    def __init__(self, report: FailedReport | StuckReport) -> None:
        self.report = report
        detail = getattr(report, "reason", None) or getattr(report, "question", "")
        super().__init__(detail)


def _short(value: str, limit: int = 200) -> str:
    return value if len(value) <= limit else value[: limit - 3] + "..."


def call_signature(name: str, arguments: dict[str, JsonValue]) -> str:
    payload = json.dumps(arguments, sort_keys=True, ensure_ascii=False,
                         default=str, separators=(",", ":"))
    return f"{name}:{payload}"


def state_fingerprint(workdir: Path, errors: list[str] | tuple[str, ...] = ()) -> str:
    digest = hashlib.sha256()
    entries: list[tuple[str, int, int]] = []
    for root, _dirs, files in os.walk(workdir, onerror=lambda _: None):
        for name in files:
            path = Path(root) / name
            try:
                stat = path.stat()
                relative = path.relative_to(workdir).as_posix()
            except (OSError, ValueError):
                continue
            entries.append((relative, stat.st_size, stat.st_mtime_ns))
    for relative, size, mtime in sorted(entries):
        digest.update(relative.encode("utf-8", "replace"))
        digest.update(b"\0")
        digest.update(str(size).encode("ascii"))
        digest.update(b"\0")
        digest.update(str(mtime).encode("ascii"))
        digest.update(b"\0")
    digest.update(b"errors\0")
    for error in sorted({str(item) for item in errors}):
        digest.update(error.encode("utf-8", "replace"))
        digest.update(b"\0")
    return digest.hexdigest()


class Watchdog:
    def __init__(self, workdir: str | Path, *,
                 now: Callable[[], float] = time.monotonic,
                 repeat_limit: int = REPEAT_LIMIT,
                 fingerprint_turns: int = FINGERPRINT_STUCK_TURNS) -> None:
        self.workdir = Path(workdir).resolve()
        self._now = now
        self._started = now()
        self._repeat_limit = repeat_limit
        self._fingerprint_turns = fingerprint_turns
        self._calls: list[str] = []
        self._last_call: str | None = None
        self._repeat = 0
        self._last_error: str | None = None
        self._error_repeat = 0
        self._overreach: dict[str, int] = {}
        self._last_fingerprint: str | None = None
        self._unchanged_turns = 0

    def check_budget(self, budget: Budget) -> None:
        if budget.max_seconds is None:
            return
        elapsed = self._now() - self._started
        if elapsed >= budget.max_seconds:
            raise WatchdogBreach(FailedReport(
                reason=f"wall-clock budget exceeded: {elapsed:.2f}s >= {budget.max_seconds:g}s"))

    def before_call(self, name: str, arguments: dict[str, JsonValue]) -> None:
        signature = call_signature(name, arguments)
        if signature == self._last_call:
            self._repeat += 1
        else:
            self._repeat = 1
        self._last_call = signature
        self._calls.append(signature)
        if self._repeat >= self._repeat_limit:
            raise WatchdogBreach(FailedReport(
                reason=(f"loop detected: same tool with same arguments "
                        f"{self._repeat_limit} times in a row: {_short(signature)}")))
        if (len(self._calls) >= 4
                and self._calls[-4] == self._calls[-2]
                and self._calls[-3] == self._calls[-1]
                and self._calls[-4] != self._calls[-3]):
            raise WatchdogBreach(FailedReport(
                reason=(f"loop detected: A-B-A-B oscillation: "
                        f"{_short(self._calls[-4])} / {_short(self._calls[-3])}")))

    def after_result(self, error: str | None) -> None:
        if not error:
            self._last_error = None
            self._error_repeat = 0
            return
        if error == self._last_error:
            self._error_repeat += 1
        else:
            self._last_error = error
            self._error_repeat = 1
        if self._error_repeat >= self._repeat_limit:
            raise WatchdogBreach(FailedReport(
                reason=(f"loop detected: same error {self._repeat_limit} times in a row: "
                        f"{_short(error)}")))

    def overreach(self, kind: str, value: str) -> None:
        count = self._overreach.get(kind, 0) + 1
        self._overreach[kind] = count
        if count >= 2:
            raise WatchdogBreach(FailedReport(
                reason=(f"overreach brake: second {kind} path outside the working directory: "
                        f"{_short(str(value))}")))

    def after_turn(self, errors: list[str] | tuple[str, ...] = ()) -> None:
        fingerprint = state_fingerprint(self.workdir, errors)
        if fingerprint == self._last_fingerprint:
            self._unchanged_turns += 1
        else:
            self._last_fingerprint = fingerprint
            self._unchanged_turns = 1
        if self._unchanged_turns >= self._fingerprint_turns:
            raise WatchdogBreach(StuckReport(
                question=(f"Worker stuck (卡住了): state fingerprint unchanged for "
                          f"{self._unchanged_turns} consecutive turns. Provide guidance or cancel.")))


class PiWatchdogFrame(BaseModel):
    """Private frames emitted by the core-launched Pi wrapper, not WorkerEvents."""

    type: Literal["pi_watchdog"] = "pi_watchdog"
    kind: Literal["busy", "reset", "settling", "step"]
    call: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    state: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    failed: bool = False


class PiToolTrace:
    """Only one matched, read-only tool per complete native Pi turn is evidence."""

    _READ_ONLY = frozenset({"read", "ls", "find", "grep"})
    _MAX_RECORD = 64 * 1024

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        self._in_turn = False
        self._call: tuple[str, str, str] | None = None
        self._step: PiWatchdogFrame | None = None

    def observe(self, kind, event: dict, size: int) -> PiWatchdogFrame | None:
        if kind == "turn_start":
            duplicate = self._in_turn
            self.clear()
            self._in_turn = True
            return PiWatchdogFrame(kind="reset") if duplicate else None
        if kind == "turn_end":
            step = self._step
            self.clear()
            message = event.get("message")
            if (step is not None and isinstance(message, dict) and message.get("role") == "assistant"
                    and message.get("stopReason") == "toolUse"):
                return step
            return PiWatchdogFrame(kind="reset")
        if kind not in {"tool_execution_start", "tool_execution_end"} or not self._in_turn:
            return None
        # Import lazily: the Router package also imports WorkerRunner.
        from lavender.router.watchdog import fingerprint

        tool_id, name = event.get("toolCallId"), event.get("toolName")
        if (size <= self._MAX_RECORD and isinstance(tool_id, str) and 0 < len(tool_id) <= 256
                and isinstance(name, str) and name in self._READ_ONLY):
            if kind == "tool_execution_start" and self._call is None and isinstance(event.get("args"), dict):
                self._call = (tool_id, name, fingerprint([name, event["args"]]).hex())
                return None
            result = event.get("result")
            if (kind == "tool_execution_end" and self._call is not None and self._call[:2] == (tool_id, name)
                    and self._step is None and type(event.get("isError")) is bool
                    and isinstance(result, dict) and isinstance(result.get("content"), list) and result["content"]):
                self._step = PiWatchdogFrame(kind="step", call=self._call[2],
                                             state=fingerprint(result).hex(), failed=event["isError"])
                return None
        self.clear()  # Incomplete, duplicated, mutating or multi-tool turn.
        return PiWatchdogFrame(kind="reset")


class PiWatchdog:
    """Core policy for a single Pi subprocess; ordinary progress is not evidence."""

    def __init__(self, now: Callable[[], float]) -> None:
        self._now = now
        self._settlement: float | None = None
        self.reset()

    def reset(self) -> None:
        from lavender.router.watchdog import TurnWatchdog

        self._loop = TurnWatchdog()
        self._settlement = None

    def remaining(self) -> float | None:
        return None if self._settlement is None else max(0, self._settlement - self._now())

    def observe(self, frame: PiWatchdogFrame) -> str | None:
        from lavender.router.watchdog import Observation, TurnAborted

        if frame.kind == "settling":
            if self._settlement is None:
                self._settlement = self._now() + constants.PI_SETTLEMENT_STALL_S
            return None
        self._settlement = None
        if frame.kind == "busy":
            return None  # A normal provider wait is not a break in tool history.
        if frame.kind == "reset" or frame.call is None or frame.state is None:
            self.reset()
            return None
        state = bytes.fromhex(frame.state)
        self._loop.observe(Observation(call=bytes.fromhex(frame.call), state=state,
                                       error=state if frame.failed else None))
        try:
            self._loop.finish_response()
        except TurnAborted as exc:
            return exc.reason.value
        return None
