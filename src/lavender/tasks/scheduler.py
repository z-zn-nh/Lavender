"""Background scheduler: fire due script Tasks and execute queued runs."""

from __future__ import annotations

import asyncio
from datetime import datetime
import logging
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from lavender.db import Repository
from lavender.models import Brief, Run, Schedule, Task
from lavender.models.common import Model, Trust, utcnow
from lavender.models.script import ScheduleSpec, ScriptBrief

from .multistep import MultiStepRunner
from .runner import KILL_TIMEOUT_S, ScriptRunner
from .archive import archive_due
from .schedule import next_fire
from .worker_runner import PI_STOP_GRACE_S, WorkerRunner

LOG = logging.getLogger(__name__)


class _SubscriptionConfig(Model):
    """The schedule half of a Worker subscription stored in `Brief.context`.

    Script tasks carry a full ScriptBrief; a Worker task created through
    ``POST /tasks`` only needs its schedule rule, so the Scheduler reads that back
    from ``context["subscription"]`` and treats the Task like any other.
    """

    schedule: ScheduleSpec | None = None
    misfire_policy: Literal["run_once", "skip"] = "run_once"


def _subscription_config(context: object) -> _SubscriptionConfig | None:
    value = context.get("subscription") if isinstance(context, dict) else None
    if value is None:
        return None
    try:
        return _SubscriptionConfig.model_validate(value)
    except ValidationError:
        return None


class Scheduler:
    def __init__(self, repo: Repository, workspace: str | Path = ".",
                 *, runner: ScriptRunner | None = None,
                 worker_runner: WorkerRunner | None = None, now=utcnow,
                 sleep=asyncio.sleep, interval: float = 1.0) -> None:
        self.repo = repo
        self.workspace = Path(workspace)
        self.runner = runner or ScriptRunner(repo, workspace)
        self.worker_runner = worker_runner or WorkerRunner(repo, workspace)
        self.multistep = MultiStepRunner(repo, workspace, self.worker_runner)
        self._now = now
        self._sleep = sleep
        self.interval = interval
        self._running: dict[str, asyncio.Task] = {}
        self._loop: asyncio.Task | None = None
        self.last_error: Exception | None = None

    def start(self) -> None:
        if self._loop is not None:
            raise RuntimeError("Scheduler already started")
        # Recover databases closed by older versions that cancelled Runs but left
        # their Tasks running. Explicit user cancellation also cancels the Task.
        for task in self.repo.list(Task, status="running"):
            runs = self.repo.list(Run, task_id=task.id)
            if (task.kind in {"multi_step", "single_step", "background"} and runs
                    and runs[-1].status == "cancelled"
                    and (not task.parent_task_id or self.repo.get(Task, task.parent_task_id).status != "cancelled")):
                self._queue(task)
                self.repo.update_task(task.id, status="open")
        self._expire_leases(self._now())
        self._catch_up()
        self._loop = asyncio.create_task(self._serve(), name="scheduler")

    async def _serve(self) -> None:
        while True:
            try:
                self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = exc
            await self._sleep(self.interval)

    def tick(self, now: datetime | None = None) -> None:
        # Lazy: lavender.automations imports lavender.tasks.schedule, which would
        # circle back through this package's __init__ if imported at module top.
        from lavender.automations import fire_due

        current = now or self._now()
        self._expire_leases(current)
        for run in self.repo.list(Run, status="pending"):
            task = self.repo.get(Task, run.task_id)
            if task.status == "cancelled" or (task.parent_task_id and
                    self.repo.get(Task, task.parent_task_id).status == "cancelled"):
                self.repo.update_task(task.id, status="cancelled")
                self.repo.finish_run(run.id, "cancelled")
                continue
            self._spawn(run)
        for schedule in self.repo.schedules():
            if not schedule.enabled or schedule.next_fire_at is None:
                continue
            if schedule.next_fire_at > current:
                continue
            task = self.repo.get(Task, schedule.task_id)
            config = self._config(task.id)
            if task.status in {"cancelled", "completed", "failed"} or config is None or config.schedule is None:
                self._save(schedule, next_at=None)
                continue
            if self._busy(task.id):
                self.repo.append_event(task.conversation_id, "schedule.skipped",
                                       {"task_id": task.id, "reason": "still_running"})
            else:
                self._spawn(self._queue(task))
            self._advance(schedule, config, current)
        fire_due(self.repo, current)
        archive_due(self.repo, current)

    def _expire_leases(self, current: datetime) -> None:
        """Fail running Runs whose lease expired; never touch the Task on shutdown."""
        for run in self.repo.list(Run, status="running"):
            if run.task_id in self._running:
                continue
            if run.lease_until is not None and run.lease_until > current:
                continue
            task = self.repo.get(Task, run.task_id)
            if task.kind in {"single_step", "background"}:
                self.worker_runner.expire(run, task, "lease expired")
                continue
            if task.kind == "multi_step":
                self.multistep._fail(run, task, "lease expired", retryable=True)
                continue
            try:
                self.repo.finish_run(run.id, "failed")
            except ValueError:
                continue
            self.repo.append_event(task.conversation_id, "run.failed", {
                "task_id": task.id, "run_id": run.id, "reason": "lease expired",
            }, "untrusted")
            if task.status not in {"cancelled", "completed"}:
                self.repo.update_task(task.id, status="failed" if task.one_shot else "open")

    async def drain(self) -> None:
        while self._running:
            await asyncio.gather(*list(self._running.values()), return_exceptions=True)

    async def close(self) -> None:
        if self._loop is not None:
            self._loop.cancel()
            await asyncio.gather(self._loop, return_exceptions=True)
            self._loop = None
        tasks = list(self._running.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._running.clear()
        # Shutdown is resumable, unlike explicit user cancellation.
        for run in self.repo.list(Run):
            if run.status in {"pending", "running"}:
                try:
                    self.repo.finish_run(run.id, "cancelled")
                    task = self.repo.get(Task, run.task_id)
                    if task.status not in {"cancelled", "completed"} and task.kind in {"multi_step", "single_step", "background"}:
                        self.repo.update_task(task.id, status="open")
                        self.repo.add(Run(task_id=task.id, brief_id=run.brief_id, status="pending"))
                except Exception:
                    pass

    def active_pi_run_id(self, task_id: str) -> str | None:
        if task_id not in self._running:
            return None
        return self.worker_runner.active_pi_run_id(task_id)

    def steer_run(self, task_id: str, text: str) -> bool:
        """Queue text for an active Pi RPC turn. Other workers are not steerable."""
        return task_id in self._running and self.worker_runner.steer(task_id, text)

    async def _stop_running(self, task_id: str) -> bool:
        running = self._running.get(task_id)
        if running is None:
            return False
        pi_stop = self.worker_runner.request_stop(task_id)
        done = asyncio.gather(running, return_exceptions=True)
        if pi_stop:
            try:
                await asyncio.wait_for(asyncio.shield(done), PI_STOP_GRACE_S + 2 * KILL_TIMEOUT_S + 5)
            except TimeoutError:
                LOG.warning("Pi RPC stop for task %s timed out; cancelling the runner", task_id)
            else:
                return True
        if self._running.get(task_id) is running:
            self._running.pop(task_id)
        running.cancel()
        await done
        return pi_stop

    async def cancel_task(self, task_id: str, *, trust: Trust = "core") -> Task:
        task = self.repo.get(Task, task_id)
        self.repo.update_task(task_id, status="cancelled")
        await self._stop_running(task_id)
        for child in self.repo.list(Task, parent_task_id=task_id):
            if child.status not in {"completed", "cancelled"}:
                await self.cancel_task(child.id, trust=trust)
        for schedule in [item for item in self.repo.schedules() if item.task_id == task_id]:
            self._save(schedule, next_at=None)
        for run in self.repo.list(Run, task_id=task_id):
            if run.status in {"pending", "running"}:
                try:
                    self.repo.finish_run(run.id, "cancelled")
                except ValueError:
                    pass
        task = self.repo.update_task(task_id, status="cancelled")
        self.repo.append_event(task.conversation_id, "task.cancelled",
                               {"task_id": task.id}, trust)
        return task

    async def cancel_run(self, task_id: str, *, expected_run_id: str | None = None) -> bool:
        """Stop active Runs without cancelling the Task or changing its schedule."""
        if expected_run_id is not None and self.active_pi_run_id(task_id) != expected_run_id:
            raise ValueError("The targeted Pi Run is no longer active")
        cancelled = await self._stop_running(task_id)
        runs = self.repo.list(Run, task_id=task_id)
        if (cancelled and self.repo.get(Task, task_id).status == "running"
                and (expected_run_id is None or (runs and runs[-1].id == expected_run_id))):
            self.repo.update_task(task_id, status="open")
        for run in runs:
            if expected_run_id is not None and run.id != expected_run_id:
                continue
            if run.status not in {"pending", "running"}:
                continue
            try:
                self.repo.finish_run(run.id, "cancelled")
            except ValueError:
                continue
            task = self.repo.get(Task, task_id)
            self.repo.append_event(task.conversation_id, "run.cancelled",
                                   {"task_id": task_id, "run_id": run.id})
            cancelled = True
        return cancelled

    def _spawn(self, run: Run) -> None:
        if run.task_id in self._running:
            return
        self._running[run.task_id] = asyncio.create_task(
            self._execute(run), name=f"run:{run.id}")

    async def _execute(self, run: Run) -> None:
        task = self.repo.get(Task, run.task_id)
        try:
            if task.status == "cancelled" or (task.parent_task_id and
                    self.repo.get(Task, task.parent_task_id).status == "cancelled"):
                if self.repo.get(Run, run.id).status in {"pending", "running"}:
                    self.repo.finish_run(run.id, "cancelled")
                self.repo.update_task(task.id, status="cancelled")
                return
            if task.kind in {"single_step", "background"}:
                await self.worker_runner.run(run)
            elif task.kind == "multi_step":
                await self.multistep.run(run)
            else:
                await self.runner.run(run)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.last_error = exc
            try:
                task = self.repo.get(Task, run.task_id)
                if self.repo.get(Run, run.id).status in {"pending", "running"}:
                    if task.kind in {"single_step", "background"}:
                        self.worker_runner.expire(run, task, str(exc))
                    elif task.kind == "multi_step":
                        self.multistep._fail(run, task, str(exc), retryable=True)
                    else:
                        self.repo.finish_run(run.id, "failed")
                        self.repo.append_event(task.conversation_id, "run.failed", {
                            "task_id": task.id, "run_id": run.id, "reason": str(exc),
                        }, "untrusted")
                        self.repo.update_task(task.id, status="failed" if task.one_shot else "open")
            except Exception:
                pass
        finally:
            if self._running.get(run.task_id) is asyncio.current_task():
                self._running.pop(run.task_id)

    def _catch_up(self) -> None:
        now = self._now()
        for schedule in self.repo.schedules():
            task = self.repo.get(Task, schedule.task_id)
            config = self._config(task.id)
            if (config is None or config.schedule is None
                    or task.status in {"cancelled", "completed", "failed"}):
                self._save(schedule, next_at=None)
                continue
            if not schedule.enabled:
                continue
            if schedule.next_fire_at is not None and schedule.next_fire_at <= now:
                if config.misfire_policy == "run_once":
                    self._queue(task)
                else:
                    self.repo.append_event(task.conversation_id, "schedule.skipped",
                                           {"task_id": task.id, "reason": "misfire"})
                self._advance(schedule, config, now)
            else:
                self._save(schedule, next_at=next_fire(config.schedule, now))

    def _queue(self, task: Task) -> Run:
        brief = self.repo.current_brief(task.id)
        if brief is None:
            raise ValueError(f"Task {task.id} has no Brief")
        return self.repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))

    def _config(self, task_id: str) -> ScriptBrief | _SubscriptionConfig | None:
        brief = self.repo.current_brief(task_id)
        if brief is None:
            return None
        try:
            return ScriptBrief.model_validate(brief.context)
        except ValidationError:
            return _subscription_config(brief.context)

    def _busy(self, task_id: str) -> bool:
        if task_id in self._running:
            return True
        return any(run.status in {"pending", "running"} for run in self.repo.list(Run, task_id=task_id))

    def _save(self, schedule: Schedule, *, next_at, last_fire_at=None) -> None:
        self.repo.save_schedule(Schedule(
            task_id=schedule.task_id, next_fire_at=next_at,
            last_fire_at=last_fire_at if last_fire_at is not None else schedule.last_fire_at,
            enabled=next_at is not None,
        ))

    def _advance(self, schedule: Schedule, config: ScriptBrief | _SubscriptionConfig, now: datetime) -> None:
        next_at = next_fire(config.schedule, now) if config.schedule is not None else None
        self._save(schedule, next_at=next_at, last_fire_at=now)
