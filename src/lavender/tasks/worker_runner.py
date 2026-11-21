"""Run one external Worker per Run, with acceptance, rollback and retries."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
import logging
import os
from pathlib import Path
import stat
import sys
import time
from uuid import uuid4

from pydantic import ValidationError

from lavender.constants import (
    DEFAULT_WORKER_ARGV, HEARTBEAT_S, MAX_RETRIES, RESULT_SUMMARY_LIMIT,
    VERIFY_TIMEOUT_S,
)
from lavender.db import Repository
from lavender.model.openai_compat import MODEL_ENV_VARS
from lavender.artifacts import public_artifacts
from lavender.redaction import redact, redact_line, redact_output
from lavender.models import (
    Brief, DeliveredReport, FailedReport, Message, ProgressEvent, Result, Run,
    SideEffect, SideEffectEvent, StuckReport, Task, Ticket, Usage, UsageEvent,
    worker_event_adapter,
)
from lavender.models.common import utcnow
from lavender.models.worker import PiProviderEvent, PiSessionEvent, PiSubscriptionEvent
from lavender.worker import pi_rpc
from lavender.worker.pi_rotation import rotation_policy, token_estimate
from lavender.worker.pi_subscription import subscription_from_env

from .runner import KILL_TIMEOUT_S, LEASE_GRACE_S, ScriptRunner
from .processes import spawn_process
from .snapshots import archive_pi_sessions, draft_matches_snapshot, rollback_directory, snapshot_directory
from .cooldown_actions import is_paid, paid_run_authorized
from .pi_lifecycle import PiDispatch, handoff_from_pi, pi_brief, pi_owner_unconfirmed, prior_run, session_dir
from .runtime_state import cleanup_cli_state
from .subscriptions import SubscriptionLedger

# How long a Worker may keep running after it closed stdout before we kill it.
EOF_GRACE_S = 1.0
PI_STOP_GRACE_S = pi_rpc.ABORT_TIMEOUT_S + 5.0
LOG = logging.getLogger(__name__)


def _worker_kind(brief: Brief | None) -> str | None:
    worker = brief.context.get("worker") if brief is not None else None
    kind = worker.get("kind") if isinstance(worker, dict) else None
    return kind if isinstance(kind, str) else None


def worker_capabilities(kind: str):
    """Return immutable advertised capabilities, or None if unadvertised."""
    return pi_rpc.CAPABILITIES if kind == "pi_rpc" else None


def _plain_file(info: os.stat_result) -> bool:
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and not getattr(info, "st_file_attributes", 0) & 0x400)


class _PiControl:
    def __init__(self, workdir: Path, *, run_id: str | None = None):
        self.run_id = run_id
        self.steers: dict[str, str] = {}
        self.policy_kill: str | None = None
        self.path = workdir / pi_rpc.CONTROL_PATH
        self.path.parent.mkdir(exist_ok=True)
        folder = self.path.parent.lstat()
        if not stat.S_ISDIR(folder.st_mode) or getattr(folder, "st_file_attributes", 0) & 0x400:
            raise ValueError("Pi control directory must not be a link or reparse point")
        try:
            with self.path.open("xb"):
                pass
        except FileExistsError:
            pass
        self.identity = self.path.lstat()
        if not _plain_file(self.identity):
            raise ValueError("Pi control file must be a regular, unlinked file")
        self.ready = False
        self.pending: list[dict] = []
        self.stop_deadline: float | None = None
        self.clock: asyncio.Timeout | None = None
        self.clock_limit: float | None = None

    def append(self, command: dict) -> None:
        if not self.ready:
            self.pending.append(command)
            return
        data = json.dumps(command, separators=(",", ":")).encode("utf-8") + b"\n"
        # Do not create a file after worker launch or write to a replaced target.
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | getattr(os, "O_BINARY", 0)
                     | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        try:
            info = os.fstat(fd)
            if not _plain_file(info) or not os.path.samestat(self.identity, info):
                raise OSError("Pi control file was replaced")
            if os.write(fd, data) != len(data):
                raise OSError("short append to Pi control file")
        finally:
            os.close(fd)

    def try_append(self, command: dict) -> bool:
        try:
            self.append(command)
        except OSError as exc:
            LOG.warning("Could not append Pi %s control: %s", command["cmd"], redact(str(exc)))
            return False
        return True

    def mark_ready(self) -> None:
        self.ready = True
        pending, self.pending = self.pending, []
        for command in pending:
            self.try_append(command)

    def stop(self) -> None:
        if self.stop_deadline is not None:
            return
        self.stop_deadline = asyncio.get_running_loop().time() + PI_STOP_GRACE_S
        if self.clock is not None:
            self.clock.reschedule(self._stop_wait_deadline(self.clock_limit))
        self.pending.clear()  # A stop supersedes all not-yet-forwarded steer commands.
        self.try_append({"cmd": "stop"})

    def _stop_wait_deadline(self, limit: float | None) -> float:
        assert self.stop_deadline is not None
        return self.stop_deadline if limit is None else min(self.stop_deadline, limit)

    @asynccontextmanager
    async def timeout(self, seconds: float, *, extend_for_stop: bool = True):
        deadline = asyncio.get_running_loop().time() + seconds
        limit = None if extend_for_stop else deadline
        clock = asyncio.timeout_at(deadline if self.stop_deadline is None else self._stop_wait_deadline(limit))
        async with clock:
            self.clock, self.clock_limit = clock, limit
            try:
                yield
            finally:
                self.clock = self.clock_limit = None


@dataclass
class _Outcome:
    report: DeliveredReport | StuckReport | FailedReport | None = None
    error: str | None = None
    retryable: bool = True
    timed_out: bool = False
    usage: Usage = field(default_factory=Usage)
    stdout: bytes = b""
    stderr: bytes = b""
    exit_code: int | None = None
    stopped: bool = False
    finish_options: dict = field(default_factory=dict)
    rotation: str | None = None
    context_tokens: int | None = None


def _add_usage(current: Usage, delta: Usage) -> Usage:
    return Usage(
        input_tokens=current.input_tokens + delta.input_tokens,
        output_tokens=current.output_tokens + delta.output_tokens,
        cached_tokens=current.cached_tokens + delta.cached_tokens,
        cost_usd=current.cost_usd + delta.cost_usd,
    )


class WorkerRunner(ScriptRunner):
    """Reuses TASK-02's process-tree kill and run-lease mechanics."""

    def __init__(self, repo: Repository, workspace: str | Path = ".",
                 *, heartbeat_s: float | None = None,
                 verify_timeout_s: float | None = None,
                 worker_argv: list[str] | None = None, now=utcnow, monotonic=time.monotonic) -> None:
        super().__init__(repo, workspace)
        self._heartbeat_override = heartbeat_s
        self._verify_timeout_override = verify_timeout_s
        self._worker_argv_override = list(worker_argv) if worker_argv is not None else None
        self._now = now
        self.subscriptions = SubscriptionLedger(repo, now, monotonic)
        self._subscription_runs = {}
        self._pi_controls: dict[str, _PiControl] = {}
        self._pi_owners: set[str] = set()  # Retained until tree drain succeeds.

    def active_pi_run_id(self, task_id: str) -> str | None:
        control = self._pi_controls.get(task_id)
        return control.run_id if control is not None else None

    def request_stop(self, task_id: str) -> bool:
        control = self._pi_controls.get(task_id)
        if control is None:
            return False
        control.stop()
        return True

    def steer(self, task_id: str, text: str) -> bool:
        control = self._pi_controls.get(task_id)
        if control is None or control.stop_deadline is not None:
            return False
        if not isinstance(text, str) or not text.strip():
            raise ValueError("steer text must not be empty")
        steer_id = uuid4().hex
        if not control.try_append({"cmd": "steer", "text": text, "steer_id": steer_id}):
            return False
        control.steers[steer_id] = text
        task = self.repo.get(Task, task_id)
        self.repo.append_event(task.conversation_id, "pi.steer", {
            "task_id": task.id, "steer_id": steer_id, "text": redact(text),
        }, "core")
        return True

    async def kill_pi_for_policy(self, run_id: str, *, out_of_bounds: bool) -> bool:
        """Called only by trusted policy code, never from worker output."""
        run = self.repo.get(Run, run_id)
        control = self._pi_controls.get(run.task_id)
        process = self._processes.get(run_id)
        if control is None or control.run_id != run_id or process is None:
            return False
        control.policy_kill = "out_of_bounds" if out_of_bounds else "watchdog"
        await self._kill_tree(process)
        return True

    def subscription(self, brief):
        if self._worker_argv_override is None and pi_brief(brief):
            return subscription_from_env(os.environ)
        return None

    def subscription_allows(self, brief, *, scheduler=False, run_id=None):
        try:
            subscription = self.subscription(brief)
        except ValueError:
            return True  # Let run() report invalid configuration without launching.
        return subscription is None or self.subscriptions.can_start(subscription, scheduler=scheduler, run_id=run_id)

    async def run(self, run: Run, *, scheduler=False) -> Run:
        task = self.repo.get(Task, run.task_id)
        current = self.repo.current_brief(task.id)
        if current is not None and current.id != run.brief_id:
            run = self.repo.update_run(run.id, brief_id=current.id)
        brief = self.repo.get(Brief, run.brief_id)
        current = run
        while True:
            meter = outcome = None
            try:
                if is_paid(brief) and not paid_run_authorized(self.repo, current, brief):
                    outcome = _Outcome(error="User spend approval is required for this Run", retryable=False)
                else:
                    outcome = None
                subscription = self.subscription(brief)
                if subscription is not None:
                    meter = self.subscriptions.begin(subscription, task, current, scheduler=scheduler)
                    if meter is None:
                        return self.repo.get(Run, current.id)
                    self._subscription_runs[current.id] = meter
                if outcome is None:
                    outcome = await self._attempt(current, task, brief)
            except Exception as exc:
                if not self.is_pi_run(current):
                    raise
                # Retries have their own Run IDs, not the scheduler's original ID.
                return self.expire(current, task, str(exc), owner_gone=self.local_pi_owner_gone(current.id))
            finally:
                if meter is not None:
                    self._subscription_runs.pop(current.id, None)
                    meter.finish(clean=outcome is not None and outcome.error is None and not outcome.stopped
                                 and isinstance(outcome.report, (DeliveredReport, StuckReport)),
                                 owner_gone=self.local_pi_owner_gone(current.id))
            report = outcome.report
            if outcome.error is None and isinstance(report, DeliveredReport):
                return self._deliver(current, task, report, **outcome.finish_options)
            if outcome.error is None and isinstance(report, StuckReport):
                return self._stuck(current, task, report, **outcome.finish_options)
            reason = outcome.error
            if reason is None:
                reason = report.reason if isinstance(report, FailedReport) else "worker failed"
            retryable = outcome.retryable and not is_paid(brief) and not (
                meter and (meter.failure_seen or meter.started.payload["probe"])
            )
            will_retry = retryable and current.retry_count < MAX_RETRIES
            if task.kind == "background":
                # A one-off background run is not steerable; tell chat once instead of retrying.
                will_retry = False
            failed = self._fail(current, task, reason, outcome, retryable, will_retry)
            if not will_retry or not outcome.retryable:
                return failed
            current = self._next_run(current, task)
            brief = self.repo.get(Brief, current.brief_id)

    def _workdir(self, task: Task, brief: Brief | None = None) -> Path:
        """Background Runs work inside the Router workspace so chat can read the outputs."""
        brief = brief if brief is not None else self.repo.current_brief(task.id)
        value = brief.context.get("workdir") if brief is not None else None
        if not isinstance(value, str) or not value:
            return self.workspace / "tasks" / task.id
        path = Path(value)
        if not path.is_absolute():
            path = self.workspace / path
        resolved = path.resolve()
        if not resolved.is_relative_to(self.workspace):
            raise ValueError("background workdir must stay inside the workspace")
        return resolved

    async def _attempt(self, run: Run, task: Task, brief: Brief) -> _Outcome:
        workdir = self._workdir(task, brief)
        workdir.mkdir(parents=True, exist_ok=True)
        snapshot = self.workspace / ".lavender" / "snapshots" / run.id
        run_dir = self.workspace / ".lavender" / "runs" / run.id
        is_pi = self._worker_argv_override is None and pi_brief(brief)
        if not is_pi and brief.context.get("cooldown_handoff"):
            archive_pi_sessions(workdir, run_dir / "handoff-pi-sessions", legacy=True)
        snapshot_directory(workdir, snapshot, pi_session=is_pi)
        self.repo.update_run(run.id, snapshot_ref=snapshot.relative_to(self.workspace).as_posix())

        max_seconds = brief.budget.max_seconds
        lease_s = (max_seconds if max_seconds is not None else HEARTBEAT_S * 2) + LEASE_GRACE_S
        started = self.repo.start_run(run.id, self._now() + timedelta(seconds=lease_s))
        self.repo.update_task(task.id, status="running")

        run_dir.mkdir(parents=True, exist_ok=True)
        outcome = _Outcome()
        process = None
        control = None
        dispatch = None
        meter = self._subscription_runs.get(run.id)
        began = time.monotonic()
        deadline = began + max_seconds if max_seconds is not None else None
        try:
            argv = [*self._worker_argv(brief), str(run_dir / "ticket.json")]
            original_context = self._context(task, run, brief)
            if is_pi:
                dispatch = PiDispatch(self.repo, task, run, brief, workdir, original_context,
                                      archive=run_dir / "previous-pi-session")
            elif self._worker_argv_override is None:
                dispatch = handoff_from_pi(self.repo, task, run, brief, workdir, original_context)
            ticket = Ticket(
                goal=brief.goal, verify=list(brief.verify),
                permissions=brief.permissions, budget=brief.budget,
                context=dispatch.context if dispatch is not None else original_context,
            )
            options = {} if os.name == "nt" else {"start_new_session": True}
            options["env"] = self._worker_env(brief)
            kind = _worker_kind(brief) if self._worker_argv_override is None else None
            if kind in {"external", "pi_rpc"}:
                options["env"]["LAVENDER_TASKS_ROOT"] = str(self.workspace / "tasks")
            if kind == "pi_rpc":
                control = self._pi_controls[task.id] = _PiControl(workdir, run_id=run.id)
                if rotation_policy(options["env"]).enabled:
                    ticket.context["pi_rotation"] = self._rotation_settings(task, dispatch)
            if meter is not None:
                ticket.context["pi_subscription"] = True
            for phase in range(2):
                if phase and meter is not None and not meter.can_continue():
                    outcome.error, outcome.retryable = "Pi subscription in cooldown before rotation launch", False
                    break
                if "pi_rotation" in ticket.context and deadline is not None:
                    ticket.context["pi_rotation"]["remaining_s"] = max(0.0, deadline - time.monotonic())
                (run_dir / "ticket.json").write_text(ticket.model_dump_json(indent=2), encoding="utf-8")
                process = await spawn_process(
                    *argv, cwd=workdir, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE, **options,
                )
                if is_pi:
                    self._pi_owners.add(run.id)
                self._processes[run.id] = process
                if meter is not None:
                    meter.launched()
                if dispatch is None:
                    self.repo.consume_feedback(task.id, run.id)
                current = await self._read_process(
                    process, run, task, brief, self._heartbeat_s(brief), deadline, lease_s, control)
                current.stdout = outcome.stdout + current.stdout
                current.stderr = outcome.stderr + current.stderr
                outcome = current
                if outcome.rotation is None or outcome.error is not None:
                    break
                await self._drain_owner(run.id, process)
                process = None
                if not cleanup_cli_state(workdir):
                    raise ValueError("Pi rotation cleanup incomplete")
                if control.stop_deadline is not None or control.policy_kill is not None:
                    break
                if phase or not dispatch.session_ref or "pi_rotation" not in ticket.context:
                    raise ValueError("Unexpected Pi rotation request")
                if deadline is not None and deadline <= time.monotonic():
                    outcome.error, outcome.retryable, outcome.timed_out = "wall-clock budget exceeded", False, True
                    break
                self._rotate_session(task, run, brief, dispatch, ticket, run_dir, outcome.rotation, original_context)
                # W1 ignores pre-launch control lines. Requeue steers after the
                # replacement announces readiness; keep the same W3a owner.
                control.ready = False
                control.pending = [{"cmd": "steer", "steer_id": key, "text": text}
                                   for key, text in control.steers.items()]
        except asyncio.CancelledError:
            await self._cancel_run(started, task, process)
            raise
        except Exception as exc:
            outcome.error = str(exc) or type(exc).__name__
            outcome.retryable = False
            if process is not None and not is_pi:
                await self._kill_tree(process)
        finally:
            self._processes.pop(run.id, None)
            try:
                if process is not None:
                    await self._drain_owner(run.id, process)
                    cleanup_cli_state(workdir)
            finally:
                if control is not None and self._pi_controls.get(task.id) is control:
                    self._pi_controls.pop(task.id)

        if control is not None and control.stop_deadline is not None:
            outcome.stopped = True
            outcome.retryable = False
            if not (isinstance(outcome.report, FailedReport) and not outcome.report.retryable
                    and outcome.error is None):
                outcome.error = ("aborted by core: Pi RPC stop grace expired"
                                 if outcome.timed_out else "aborted by core")
        if control is not None and control.policy_kill is not None:
            outcome.error = control.policy_kill
            outcome.retryable = control.policy_kill == "watchdog" and not outcome.stopped
        self._write_outputs(run_dir, outcome)
        if outcome.error is None:
            if outcome.report is None:
                outcome.error = "worker exited without report"
                outcome.retryable = True
            elif isinstance(outcome.report, DeliveredReport):
                timeout = self._verify_timeout(brief)
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        outcome.error = "wall-clock budget exceeded"
                        outcome.retryable = False
                        outcome.timed_out = True
                    else:
                        timeout = min(timeout, remaining)
                if outcome.error is None:
                    try:
                        passed, error = await self._verify(brief, workdir, timeout)
                    except asyncio.CancelledError:
                        await self._cancel_run(started, task)
                        raise
                    if not passed:
                        outcome.error = error
                        outcome.retryable = True
        if dispatch is not None and outcome.error is None and isinstance(
                outcome.report, (DeliveredReport, StuckReport)):
            try:
                checkpoint = dispatch.checkpoint(control, self._now())
                if outcome.context_tokens is not None:
                    checkpoint["context_tokens"] = outcome.context_tokens
                outcome.finish_options = {"pi_checkpoint": checkpoint, "feedback_ids": dispatch.feedback_ids}
            except (ValueError, OSError) as exc:
                outcome.error = f"unsafe Pi session checkpoint: {exc}"
                outcome.retryable = False
        return outcome

    def _rotation_settings(self, task, dispatch):
        cp = next((e.payload for e in reversed(self.repo.events(conversation_id=task.conversation_id))
                   if e.kind == "pi.session_checkpoint" and e.trust == "core"
                   and e.payload.get("task_id") == task.id), {})
        idle_s = None
        if dispatch.session_ref and cp.get("last_active_at"):
            idle_s = max(0, (self._now() - datetime.fromisoformat(cp["last_active_at"])).total_seconds())
        return {"resume": bool(dispatch.session_ref), "idle_s": idle_s,
                "context_tokens": token_estimate(cp.get("context_tokens"))}

    def _rotate_session(self, task, run, brief, dispatch, ticket, run_dir, reason, context):
        folder = session_dir(dispatch.workdir)
        archive = run_dir / "rotated-pi-session"
        if archive.exists() or archive.resolve() != archive:
            raise ValueError("Unsafe Pi rotation archive")
        folder.rename(archive)
        result = context.get("last_result") or {}
        effects = context.get("side_effects", [])[-8:]
        blocker = context.get("handoff_note")
        prior = prior_run(self.repo, run)
        if not blocker and prior is not None:
            blocker = next((e.payload.get("question") for e in reversed(self.repo.events(
                conversation_id=task.conversation_id)) if e.kind == "card.inserted"
                and e.payload.get("run_id") == prior.id and e.payload.get("question")), None)

        def short(value):
            return redact(str(value or ""))[:300]
        handoff = {
            "goal": short(brief.goal), "progress": short(result.get("summary")),
            "result_id": result.get("id"), "artifacts": [short(path) for path in result.get("artifacts", [])[:8]],
            "blocker": short(blocker),
            "unread_fact_ids": [fact["id"] for fact in ticket.context["pi_facts"][:32]],
            "side_effects": [{"action": short(e["action"]), "resource_key": short(e["resource_key"])} for e in effects],
            "reference": "Read-only shared/ (when present). Do not replay side effects.",
        }
        (run_dir / "pi-handoff.json").write_text(json.dumps(handoff, indent=2), encoding="utf-8")
        self.repo.append_event(task.conversation_id, "pi.session_rotated", {
            "task_id": task.id, "run_id": run.id, "reason": reason, "session_ref": None,
            "archive": archive.relative_to(self.workspace).as_posix(),
            "handoff": (run_dir / "pi-handoff.json").relative_to(self.workspace).as_posix(),
        })
        dispatch.session_ref, dispatch.offset = "", 0
        ticket.context.update(pi_session_ref="", pi_rotation_handoff=handoff)
        ticket.context.pop("pi_revised_goal", None)
        ticket.context["pi_rotation"].update(resume=False, context_tokens=None)

    async def _read_process(self, process: asyncio.subprocess.Process, run: Run,
                            task: Task, brief: Brief, heartbeat_s: float,
                            deadline: float | None, lease_s: float,
                            control: _PiControl | None = None) -> _Outcome:
        outcome = _Outcome()
        stderr_task = (asyncio.create_task(process.stderr.read())
                       if process.stderr is not None else None)
        meter = self._subscription_runs.get(run.id)
        usage = (meter.usage or Usage()) if meter is not None else self.repo.get(Run, run.id).usage
        outcome.usage = usage
        report: DeliveredReport | StuckReport | FailedReport | None = None
        try:
            while True:
                timeout = heartbeat_s
                if deadline is not None and (control is None or control.stop_deadline is None):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        outcome.error = "wall-clock budget exceeded"
                        outcome.retryable = False
                        outcome.timed_out = True
                        await self._kill_tree(process)
                        break
                    timeout = min(timeout, remaining)
                try:
                    if control is None:
                        line = await asyncio.wait_for(process.stdout.readline(), timeout)
                    else:
                        async with control.timeout(timeout):
                            line = await process.stdout.readline()
                except TimeoutError:
                    if deadline is not None and time.monotonic() >= deadline:
                        outcome.error = "wall-clock budget exceeded"
                    else:
                        outcome.error = f"heartbeat timeout after {heartbeat_s:g}s"
                    outcome.timed_out = True
                    outcome.retryable = control is not None and outcome.error.startswith("heartbeat timeout")
                    await self._kill_tree(process)
                    break
                if not line:
                    # stdout closed. If the process is still alive it stopped talking
                    # to us; give it a grace period and then kill the whole tree.
                    if process.returncode is None:
                        try:
                            if control is None:
                                await asyncio.wait_for(process.wait(), EOF_GRACE_S)
                            else:
                                async with control.timeout(EOF_GRACE_S, extend_for_stop=False):
                                    await process.wait()
                        except TimeoutError:
                            outcome.error = "worker closed stdout but stayed alive"
                            outcome.timed_out = control is not None and control.stop_deadline is not None
                            outcome.retryable = True
                            await self._kill_tree(process)
                    break
                text = redact_line(line.decode("utf-8", "replace").rstrip("\r\n"))
                outcome.stdout += (text + "\n").encode("utf-8")
                self._renew(run.id, lease_s)
                if report is not None or outcome.rotation is not None:
                    outcome.error = "output after report"
                    outcome.retryable = True
                    await self._kill_tree(process)
                    break
                try:
                    event = worker_event_adapter.validate_json(text)
                except ValidationError as exc:
                    detail = exc.errors()[0].get("msg", "invalid JSON") if exc.errors() else "invalid JSON"
                    outcome.error = f"invalid worker event: {detail}"
                    outcome.retryable = True
                    await self._kill_tree(process)
                    break

                if isinstance(event, ProgressEvent):
                    if control is not None and not control.ready and event.message == pi_rpc.CONTROL_READY:
                        control.mark_ready()
                    self.repo.append_event(task.conversation_id, "worker.progress",
                                           {**event.model_dump(mode="json"),
                                            "task_id": task.id, "run_id": run.id}, "untrusted")
                elif isinstance(event, UsageEvent):
                    usage = _add_usage(usage, event.usage)
                    outcome.usage = usage
                    if meter is not None:
                        meter.usage = usage
                    else:
                        self.repo.update_run(run.id, usage=usage)
                        self.repo.append_event(task.conversation_id, "worker.usage", {
                            "usage": event.usage.model_dump(mode="json"),
                            "total": usage.model_dump(mode="json"),
                        }, "untrusted")
                    if control is not None and control.stop_deadline is not None:
                        continue  # Keep accounting during stop without cutting its grace short.
                    tokens = usage.input_tokens + usage.output_tokens
                    if brief.budget.max_tokens is not None and tokens > brief.budget.max_tokens:
                        outcome.error = f"token budget exceeded: {tokens} > {brief.budget.max_tokens}"
                        outcome.retryable = False
                        await self._kill_tree(process)
                        break
                    if (brief.budget.max_cost_usd is not None
                            and usage.cost_usd > brief.budget.max_cost_usd):
                        outcome.error = (
                            f"cost budget exceeded: {usage.cost_usd} > {brief.budget.max_cost_usd}")
                        outcome.retryable = False
                        await self._kill_tree(process)
                        break
                elif isinstance(event, (PiProviderEvent, PiSubscriptionEvent)):
                    if meter is None:
                        outcome.error, outcome.retryable = "Unexpected Pi subscription event", False
                        await self._kill_tree(process)
                        break
                    if isinstance(event, PiProviderEvent):
                        meter.failed(event.failure.reason, event.failure.reset_at)
                    else:
                        meter.attempt(event.attempt, event.observable)
                elif isinstance(event, PiSessionEvent):
                    if control is None:
                        outcome.error, outcome.retryable = "Unexpected Pi session event", False
                        await self._kill_tree(process)
                        break
                    outcome.context_tokens = event.context_tokens
                    outcome.rotation = event.rotate
                elif isinstance(event, SideEffectEvent):
                    effect = self.repo.add(SideEffect(
                        conversation_id=task.conversation_id, run_id=run.id,
                        action=event.action, resource_key=event.resource_key,
                        details=event.details,
                    ))
                    self.repo.append_event(task.conversation_id, "worker.side_effect", {
                        **event.model_dump(mode="json"), "side_effect_id": effect.id,
                    }, "untrusted")
                else:
                    report = event
                    if meter is not None and isinstance(report, FailedReport) and report.provider_failure:
                        failure = report.provider_failure
                        meter.failed(failure.reason, failure.reset_at)
                    self.repo.append_event(task.conversation_id, "worker.report",
                                           event.model_dump(mode="json"), "untrusted")
        except asyncio.CancelledError:
            if stderr_task is not None:
                stderr_task.cancel()
            await self._kill_tree(process)
            raise

        # Both of these are bounded: a live process left over from stdout EOF, or a
        # grandchild that inherited stderr, must never hang the Run slot.
        if process.returncode is None:
            try:
                await asyncio.wait_for(process.wait(), KILL_TIMEOUT_S)
            except TimeoutError:
                await self._kill_tree(process)
                if outcome.error is None:
                    outcome.error = "worker did not exit after stdout closed"
                    outcome.retryable = True
        if stderr_task is not None:
            try:
                outcome.stderr = await asyncio.wait_for(
                    asyncio.shield(stderr_task), KILL_TIMEOUT_S)
            except TimeoutError:
                stderr_task.cancel()
                with suppress(BaseException):
                    await stderr_task
            except asyncio.CancelledError:
                raise
        outcome.exit_code = process.returncode
        outcome.report = report
        if meter is not None and outcome.error is None and (outcome.rotation is not None or report is not None):
            meter.stream_complete = True
        if outcome.error is None and isinstance(report, FailedReport):
            outcome.retryable = report.retryable
        if report is None and outcome.rotation is None and outcome.error is None:
            outcome.error = "worker exited without report"
            outcome.retryable = True
        return outcome

    async def _verify(self, brief: Brief, workdir: Path,
                      timeout_s: float) -> tuple[bool, str | None]:
        options = {} if os.name == "nt" else {"start_new_session": True}
        for command in brief.verify:
            try:
                argv = self._verify_argv(command)
            except ValueError as exc:
                return False, str(exc)
            try:
                process = await spawn_process(
                    *argv, cwd=workdir, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE, **options,
                )
            except Exception as exc:
                return False, f"verify could not start: {argv[0]}: {exc}"
            communicate = asyncio.ensure_future(process.communicate())
            try:
                stdout, stderr = await asyncio.wait_for(
                    asyncio.shield(communicate), timeout_s)
            except TimeoutError:
                await self._kill_tree(process)
                with suppress(Exception):
                    await communicate
                return False, f"verify timed out: {argv[0]}"
            except asyncio.CancelledError:
                await self._kill_tree(process)
                with suppress(Exception):
                    await communicate
                raise
            finally:
                await self._kill_tree(process)
            if process.returncode != 0:
                tail = (stderr or b"").decode("utf-8", "replace").replace("\r\n", "\n")[-1000:]
                return False, f"verify failed ({process.returncode}): {argv[0]}\n{tail}".strip()
        return True, None

    def _verify_argv(self, command) -> list[str]:
        if (not isinstance(command, list) or not command
                or any(not isinstance(part, str) or not part for part in command)):
            raise ValueError("verify must be a list of argv lists")
        if command[0] == "pytest":
            return [sys.executable, "-m", "pytest", *command[1:]]
        script = self._path(command[0])
        if not script.is_relative_to(self.workspace):
            raise ValueError("verify script must stay inside the workspace")
        return [sys.executable, str(script), *command[1:]]

    def _deliver(self, run: Run, task: Task, report: DeliveredReport, **finish_options) -> Run:
        summary = redact(report.summary)[:RESULT_SUMMARY_LIMIT]
        artifacts = public_artifacts(report.artifacts)
        if task.kind == "background":
            artifacts = self._background_artifacts(run, artifacts)
        result = Result(task_id=task.id, run_id=run.id, summary=summary,
                        artifacts=artifacts)
        if task.kind == "background":
            return self._deliver_background(run, task, result, **finish_options)
        waiting = self._waiting(task)
        self.repo.record_result(result, "result.created", {
            "result": result.model_dump(mode="json"),
            "task_id": task.id, "run_id": run.id,
            "waiting_user": waiting, "waiting": waiting,
            "card": {
                "kind": "task_result", "summary": summary,
                "artifacts": artifacts, "waiting_user": waiting,
            },
        }, "untrusted")
        try:
            finished = self.repo.finish_run(run.id, "delivered", **finish_options)
        except ValueError:
            finished = self.repo.get(Run, run.id)
        # A recurring subscription (TASK-23) stays open so its Schedule keeps
        # firing; every other Worker Task completes as before.
        recurring = not task.one_shot and isinstance(
            self.repo.get(Brief, run.brief_id).context.get("subscription"), dict)
        self.repo.update_task(task.id, status="open" if recurring else "completed")
        return finished

    def _background_artifacts(self, run: Run, artifacts: list[str]) -> list[str]:
        """Rewrite workdir-relative artifacts as Router-workspace-relative paths."""
        brief = self.repo.get(Brief, run.brief_id)
        prefix = brief.context.get("artifact_prefix")
        if not isinstance(prefix, str) or not prefix:
            return artifacts
        mapped = []
        for path in artifacts:
            clean = str(path).replace("\\", "/").lstrip("/")
            while clean.startswith("./"):
                clean = clean[2:]
            mapped.append(f"{prefix.rstrip('/')}/{clean}" if clean else prefix.rstrip("/"))
        return mapped

    def _deliver_background(self, run: Run, task: Task, result: Result, **finish_options) -> Run:
        self.repo.record_result(result, "background.completed", {
            "task_id": task.id, "run_id": run.id,
            "summary": result.summary, "artifacts": result.artifacts,
        }, "untrusted")
        try:
            finished = self.repo.finish_run(run.id, "delivered", **finish_options)
        except ValueError:
            finished = self.repo.get(Run, run.id)
        self.repo.update_task(task.id, status="completed")
        return finished

    def _stuck(self, run: Run, task: Task, report: StuckReport, **finish_options) -> Run:
        if task.kind == "background":
            return self._fail(run, task, f"needs input: {report.question}",
                              _Outcome(), False, False)
        try:
            finished = self.repo.finish_run(run.id, "stuck", **finish_options)
        except ValueError:
            finished = self.repo.get(Run, run.id)
        self.repo.update_task(task.id, status="waiting_user")
        self.repo.append_event(task.conversation_id, "card.inserted", {
            "kind": "task_stuck", "task_id": task.id, "run_id": run.id,
            "question": redact(report.question), "handoff_ref": report.handoff_ref,
            "waiting_user": True,
            "buttons": [
                {"label": "answer", "action": "answer_task", "task_id": task.id},
                {"label": "cancel", "action": "cancel_task", "task_id": task.id},
            ],
            "button_actions": ["answer", "cancel"],
        }, "untrusted")
        return finished

    def _fail(self, run: Run, task: Task, reason: str, outcome: _Outcome,
              retryable: bool, will_retry: bool) -> Run:
        reason = redact(reason)
        provider_pause = isinstance(outcome.report, FailedReport) and outcome.report.provider_failure is not None
        if task.kind == "background" and not provider_pause:
            return self._fail_background(run, task, reason)
        stored = self.repo.get(Run, run.id)
        clean = provider_pause and stored.snapshot_ref and draft_matches_snapshot(
            self._workdir(task, self.repo.get(Brief, run.brief_id)), self._path(stored.snapshot_ref))
        restored = clean or (stored.snapshot_ref is not None and self.rollback(run))
        if not restored and (provider_pause or stored.snapshot_ref is not None):
            reason += "; rollback incomplete"
            retryable = will_retry = outcome.retryable = False
        try:
            failed = self.repo.finish_run(run.id, "failed")
        except ValueError:
            failed = self.repo.get(Run, run.id)
        stderr = redact(outcome.stderr.decode("utf-8", "replace").replace("\r\n", "\n"))[-3000:]
        self.repo.append_event(task.conversation_id, "run.failed", {
            "task_id": task.id, "run_id": run.id, "reason": reason,
            "retryable": retryable, "will_retry": will_retry,
            "timeout": outcome.timed_out, "exit_code": outcome.exit_code,
            "stderr": stderr,
        }, "untrusted")
        if outcome.stopped:
            return failed  # The scheduler owns Task state for an explicit stop.
        if will_retry:
            self.repo.update_task(task.id, status="open")
            return failed
        self.repo.update_task(task.id, status="waiting_user")
        if provider_pause:
            if restored:
                self.repo.append_event(task.conversation_id, "adapter.draft_ready", {
                    "task_id": task.id, "run_id": run.id, "rolled_back": not clean,
                })
            return failed
        if retryable:
            self._paused_card(task, failed, reason)
        else:
            self._failed_card(task, failed, reason)
        return failed

    def _fail_background(self, run: Run, task: Task, reason: str) -> Run:
        if not self.rollback(run):
            reason += "; rollback incomplete"
        try:
            failed = self.repo.finish_run(run.id, "failed")
        except ValueError:
            failed = self.repo.get(Run, run.id)
        self.repo.append_event(task.conversation_id, "background.failed", {
            "task_id": task.id, "run_id": run.id, "reason": reason[:1000],
        }, "untrusted")
        self.repo.update_task(task.id, status="failed")
        return failed

    def is_pi_run(self, run: Run) -> bool:
        return self._worker_argv_override is None and pi_brief(self.repo.get(Brief, run.brief_id))

    async def _drain_owner(self, run_id: str, process) -> None:
        if run_id in self._pi_owners:
            job = getattr(process, "_lavender_job", None)
            # An unsuccessful Win32 drain can close the Job handle in its finally block.
            if job is not None and not job.handle and not getattr(process, "_lavender_reaped", False):
                raise RuntimeError("Pi Job drain is unconfirmed")
        await self._kill_tree(process)
        if run_id in self._pi_owners:
            if process.returncode is None:
                raise RuntimeError("Pi process exit is unconfirmed")
            self._pi_owners.discard(run_id)
        meter = self._subscription_runs.get(run_id)
        if meter is not None:
            meter.drained()

    def local_pi_owner_gone(self, run_id: str) -> bool:
        """Use only for Runs dispatched by this process, never for cold leases."""
        return run_id not in self._pi_owners

    def pi_owner_unconfirmed(self, task: Task, *, events=None) -> bool:
        return pi_owner_unconfirmed(self.repo, task, events=events)

    def expire(self, run: Run, task: Task, reason: str, *, owner_gone: bool = False) -> Run:
        """Fail an expired Run without touching a draft whose owner is unknown."""
        if self.is_pi_run(run):
            stored = self.repo.get(Run, run.id)
            if stored.status not in {"pending", "running"}:
                return stored
            if not owner_gone or not stored.snapshot_ref:
                try:
                    failed = self.repo.finish_run(run.id, "failed")
                except ValueError:
                    return self.repo.get(Run, run.id)
                if not owner_gone:
                    reason += "; Pi process ownership unconfirmed"
                    self.repo.append_event(task.conversation_id, "pi.owner_unconfirmed", {
                        "task_id": task.id, "run_id": run.id,
                    })
                reason = redact(reason)
                self.repo.append_event(task.conversation_id, "run.failed", {
                    "task_id": task.id, "run_id": run.id, "reason": reason,
                    "retryable": False, "will_retry": False,
                })
                self.repo.update_task(task.id, status="waiting_user")
                self._failed_card(task, failed, reason, show_retry=owner_gone)
                return failed
            outcome = _Outcome()
            retry = task.kind != "background" and run.retry_count < MAX_RETRIES
            failed = self._fail(run, task, reason, outcome, True, retry)
            if retry and outcome.retryable:
                self._next_run(run, task)
            return failed
        if task.kind == "background":
            return self._fail(run, task, reason, _Outcome(), False, False)
        if not self.rollback(run):
            reason += "; rollback incomplete"
        try:
            failed = self.repo.finish_run(run.id, "failed")
        except ValueError:
            failed = self.repo.get(Run, run.id)
            if failed.status != "failed":
                return failed
        self.repo.append_event(task.conversation_id, "run.failed", {
            "task_id": task.id, "run_id": run.id, "reason": reason,
            "retryable": False, "will_retry": False,
        }, "untrusted")
        self.repo.update_task(task.id, status="waiting_user")
        self._failed_card(task, failed, reason)
        return failed

    def _paused_card(self, task: Task, run: Run, reason: str) -> None:
        self.repo.append_event(task.conversation_id, "card.inserted", {
            "kind": "task_paused", "task_id": task.id, "run_id": run.id,
            "reason": reason[:2000], "waiting_user": True,
            "buttons": [
                {"label": "retry", "action": "retry_task", "task_id": task.id},
                {"label": "cancel", "action": "cancel_task", "task_id": task.id},
            ],
            "button_actions": ["retry", "cancel"],
        }, "untrusted")

    def _failed_card(self, task: Task, run: Run, reason: str, *, show_retry: bool = True) -> None:
        actions = ["retry", "cancel"] if show_retry else ["cancel"]
        self.repo.append_event(task.conversation_id, "card.inserted", {
            "kind": "task_failed", "task_id": task.id, "run_id": run.id,
            "reason": reason[:2000], "retryable": False, "waiting_user": True,
            "buttons": [{"label": action, "action": f"{action}_task", "task_id": task.id}
                        for action in actions],
            "button_actions": actions,
        }, "untrusted")

    def _next_run(self, run: Run, task: Task) -> Run:
        current = self.repo.current_brief(task.id)
        return self.repo.add(Run(
            task_id=task.id, brief_id=current.id if current is not None else run.brief_id,
            status="pending", retry_count=run.retry_count + 1,
        ))

    async def _cancel_run(self, run: Run, task: Task,
                          process: asyncio.subprocess.Process | None = None) -> None:
        if process is not None:
            await self._drain_owner(run.id, process)
        self._processes.pop(run.id, None)
        restored = self.rollback(run)
        try:
            self.repo.finish_run(run.id, "cancelled")
        except ValueError:
            return
        # Shutdown only cancels the Run; keep the Task and its schedule intact.
        self.repo.append_event(task.conversation_id, "run.cancelled",
                               {"task_id": task.id, "run_id": run.id,
                                "rollback_complete": restored})

    def rollback(self, run: Run) -> bool:
        stored = self.repo.get(Run, run.id)
        reference = stored.snapshot_ref or run.snapshot_ref
        if not reference:
            return False
        snapshot = Path(reference)
        if not snapshot.is_absolute():
            snapshot = self.workspace / snapshot
        task = self.repo.get(Task, run.task_id)
        brief = self.repo.get(Brief, run.brief_id)
        workdir = self._workdir(task, brief)
        failed = workdir / ".failed_runs" / run.id
        is_pi = self._worker_argv_override is None and pi_brief(brief)
        archive = self.workspace / ".lavender" / "runs" / run.id / "failed-pi-session"
        return rollback_directory(workdir, snapshot, failed, pi_session=is_pi, pi_archive=archive if is_pi else None)

    def _write_outputs(self, run_dir: Path, outcome: _Outcome) -> None:
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "stdout.txt").write_text(redact_output(outcome.stdout.decode("utf-8", "replace")), encoding="utf-8")
        (run_dir / "stderr.txt").write_text(redact_output(outcome.stderr.decode("utf-8", "replace")), encoding="utf-8")

    def _waiting(self, task: Task) -> bool:
        """No new user message in the conversation since the Task was created."""
        return not any(message.created_at > task.created_at
                       for message in self.repo.list(
                           Message, conversation_id=task.conversation_id))

    def _current_mandate(self, task: Task):
        mandate = self.repo.current_mandate(task.id)
        if mandate is None and task.parent_task_id is not None:
            mandate = self.repo.current_mandate(task.parent_task_id)
        return mandate

    def _context(self, task: Task, run: Run, brief: Brief) -> dict:
        previous = [item for item in self.repo.list(Run, task_id=task.id) if item.id != run.id]
        results = self.repo.list(Result, task_id=task.id)
        last_result = results[-1].model_dump(mode="json") if results else None
        events = self.repo.events(conversation_id=task.conversation_id)
        answers = [event for event in events
                   if event.kind == "task.answer" and event.payload.get("task_id") == task.id]
        handoffs = [event for event in events
                    if event.kind == "task.handoff" and event.payload.get("task_id") == task.id]
        feedback = self.repo.unconsumed_feedback(task.id)
        answer = answers[-1].payload.get("answer") if answers else None
        handoff_note = brief.context.get("handoff_note")
        if handoffs:
            handoff_note = handoffs[-1].payload.get("handoff_note") or handoff_note
        previous_ids = {item.id for item in previous}
        dead_ends = [
            event.payload.get("reason", "") for event in events
            if event.kind == "run.failed"
            and event.payload.get("task_id") == task.id
            and event.payload.get("run_id") in previous_ids
        ]
        side_effects = [
            {
                "id": effect.id, "run_id": effect.run_id, "action": effect.action,
                "resource_key": effect.resource_key, "details": effect.details,
            }
            for effect in self.repo.list(SideEffect)
            if effect.run_id in previous_ids
        ]
        context = {
            "runs_so_far": len(previous),
            "run_count": len(previous),
            "run_number": len(previous) + 1,
            "retry_count": run.retry_count,
            "last_result": last_result,
            "last_result_summary": last_result["summary"] if last_result else None,
            "handoff_note": handoff_note,
            "answer": answer,
            "user_answer": answer,
            "feedback": [item.text for item in feedback],
            "feedback_records": [item.model_dump(mode="json") for item in feedback],
        }
        mandate = self._current_mandate(task)
        if mandate is not None:
            context["mandate"] = {**mandate.model_dump(mode="json"), "read_only": True}
        if "step" in brief.context:
            context["step"] = brief.context["step"]
        if dead_ends or side_effects:
            context["epitaph"] = {"dead_ends": dead_ends, "side_effects": side_effects}
            context["dead_ends"] = dead_ends
            context["side_effects"] = side_effects
        return context

    def _worker_env(self, brief: Brief) -> dict[str, str]:
        # Only the built-in Worker needs Router credentials. Never persist this
        # environment or forward model settings to custom workers/CLI adapters.
        kind = _worker_kind(brief) if self._worker_argv_override is None else None
        values = {key: value for key, value in os.environ.items()
                  if key.upper() != "LAVENDER_MODEL" and not key.upper().startswith("LAVENDER_MODEL_")
                  and (kind != "pi_rpc" or key.upper() not in {"PYTHONPATH", "PYTHONHOME"})}
        builtin = self._worker_argv_override is None and kind not in {"external", "pi_rpc"}
        if brief.context.get("cooldown_handoff"):
            runtime = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
                       "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "LANG", "LC_ALL"}
            cli = {"LAVENDER_EXTERNAL_CLIS", "LAVENDER_EXTERNAL_SANDBOX", "LAVENDER_EXTERNAL_EXIT_IDLE_S"}
            values = {key: value for key, value in values.items()
                      if key.upper() in runtime or (not builtin and key.upper() in cli)}
        if builtin and not values.get("LAVENDER_WORKER_MODEL", "").startswith("fake:"):
            if is_paid(brief) and "LAVENDER_WORKER_MODEL" in os.environ:
                values["LAVENDER_WORKER_MODEL"] = os.environ["LAVENDER_WORKER_MODEL"]
            values.update({key: os.environ[key] for key in MODEL_ENV_VARS if key in os.environ})
        return values

    def _worker_argv(self, brief: Brief | None = None) -> list[str]:
        value = self._worker_argv_override
        kind = _worker_kind(brief)
        # Task files and PYTHONPATH must never supply code to the trusted adapters.
        if value is None and kind == "external":
            value = [sys.executable, "-I", "-m", "lavender.worker.external", str(brief.context["worker"].get("cli"))]
        elif value is None and kind == "pi_rpc":
            value = [sys.executable, "-I", "-m", "lavender.worker.pi_rpc"]
        elif self._worker_argv_override is None and is_paid(brief):
            value = [sys.executable, "-I", "-m", "lavender.worker"]
        if value is None:
            value = list(DEFAULT_WORKER_ARGV)
        if (not isinstance(value, list) or not value
                or any(not isinstance(item, str) or not item for item in value)):
            raise ValueError("worker_argv must be a non-empty list of strings")
        return list(value)

    def _heartbeat_s(self, brief: Brief) -> float:
        value = (self._heartbeat_override if self._heartbeat_override is not None
                 else brief.context.get("heartbeat_s"))
        return _positive_number(value, HEARTBEAT_S)

    def _verify_timeout(self, brief: Brief) -> float:
        value = (self._verify_timeout_override if self._verify_timeout_override is not None
                 else brief.context.get("verify_timeout_s"))
        return _positive_number(value, VERIFY_TIMEOUT_S)


def _positive_number(value, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default
