"""Worker-side watchdog: loop, overreach, fingerprint, and time budget."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import time
from typing import Callable

from pydantic import JsonValue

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
