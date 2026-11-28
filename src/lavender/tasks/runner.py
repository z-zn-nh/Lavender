"""Run one script Brief in a subprocess and persist runs, results, and notifications."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import timedelta
import hashlib
import os
from pathlib import Path
import signal
import sys

from pydantic import ValidationError

from lavender.db import Repository
from lavender.models import Brief, Result, Run, Task
from lavender.models.common import utcnow
from lavender.models.script import ScriptBrief

from .processes import spawn_process
from .worker_registry import worker_budget, worker_for_task

SUMMARY_LIMIT = 3000
TAIL_LIMIT = 3000
LEASE_GRACE_S = 60
KILL_TIMEOUT_S = 5


class ScriptRunner:
    def __init__(self, repo: Repository, workspace: str | Path) -> None:
        self.repo = repo
        self.workspace = Path(workspace).resolve()
        self._processes: dict[str, asyncio.subprocess.Process] = {}

    def _path(self, value: str) -> Path:
        path = Path(value)
        return (path if path.is_absolute() else self.workspace / path).resolve()

    async def run(self, run: Run) -> Run:
        task = self.repo.get(Task, run.task_id)
        current = self.repo.current_brief(task.id)
        if current is not None and current.id != run.brief_id:
            run = self.repo.update_run(run.id, brief_id=current.id)
        brief = self.repo.get(Brief, run.brief_id)
        try:
            config = ScriptBrief.model_validate(brief.context)
        except ValidationError:
            return self._reject(task, run, "invalid script brief")
        script = self._path(config.script.argv[0])
        if (not script.is_relative_to(self.workspace) or script.suffix.lower() != ".py"
                or not script.is_file()):
            return self._reject(task, run, "script must be an existing .py file inside the workspace")

        worker = worker_for_task(self.repo, task.id)
        timeout_s = config.script.timeout_s
        if worker is not None:
            if not worker.allows(task, brief):
                return run
            budget = worker_budget(worker, brief.budget)
            if budget.max_seconds is not None:
                timeout_s = min(timeout_s, budget.max_seconds)
        lease_s = timeout_s + LEASE_GRACE_S
        run = self.repo.start_run(run.id, utcnow() + timedelta(seconds=lease_s))
        self.repo.update_task(task.id, status="running")
        renewal = asyncio.create_task(self._renew_lease(run.id, lease_s), name=f"lease:{run.id}")

        run_dir = self.workspace / ".lavender" / "runs" / run.id
        run_dir.mkdir(parents=True, exist_ok=True)
        stdout_path = run_dir / "stdout.txt"
        stderr_path = run_dir / "stderr.txt"

        options = {}
        if os.name != "nt":
            options["start_new_session"] = True
        process = None
        communicate = None
        timed_out = False
        try:
            process = await spawn_process(
                sys.executable, str(script), *config.script.argv[1:],
                cwd=self.workspace, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, **options,
            )
            self._processes[run.id] = process
            communicate = asyncio.ensure_future(process.communicate())
            try:
                stdout, stderr = await asyncio.wait_for(
                    asyncio.shield(communicate), timeout_s)
            except TimeoutError:
                timed_out = True
                await self._kill_tree(process)
                stdout, stderr = await communicate
        except asyncio.CancelledError:
            if process is not None:
                await self._kill_tree(process)
                if worker is not None and process.returncode is None:
                    raise RuntimeError("Registered script process exit is unconfirmed")
            if communicate is not None:
                with suppress(Exception):
                    await communicate
            self._processes.pop(run.id, None)
            # Shutdown only cancels the Run; the Task status and its schedule stay
            # untouched so a restart can keep using the Task.
            try:
                self.repo.finish_run(run.id, "cancelled")
                self.repo.append_event(task.conversation_id, "run.cancelled",
                                       {"task_id": task.id, "run_id": run.id})
            except ValueError:
                pass
            raise
        finally:
            renewal.cancel()
            await asyncio.gather(renewal, return_exceptions=True)
            self._processes.pop(run.id, None)
            if process is not None:
                await self._kill_tree(process)
                if worker is not None and process.returncode is None:
                    raise RuntimeError("Registered script process exit is unconfirmed")

        out = (stdout or b"").decode("utf-8", "replace").replace("\r\n", "\n")
        err = (stderr or b"").decode("utf-8", "replace").replace("\r\n", "\n")
        stdout_path.write_bytes(stdout or b"")
        stderr_path.write_bytes(stderr or b"")
        output_digest = "sha256:" + hashlib.sha256(stdout or b"").hexdigest()
        exit_code = process.returncode if process is not None else None
        summary = out[-SUMMARY_LIMIT:]
        artifacts = [stdout_path.relative_to(self.workspace).as_posix(),
                     stderr_path.relative_to(self.workspace).as_posix(), str(exit_code)]

        if timed_out or exit_code != 0:
            failed = self.repo.finish_run(run.id, "failed")
            self.repo.append_event(task.conversation_id, "run.failed", {
                "task_id": task.id, "run_id": run.id, "exit_code": exit_code,
                "timeout": timed_out, "stderr": err[-TAIL_LIMIT:],
            }, "untrusted")
            self.repo.update_task(task.id, status="failed" if task.one_shot else "open")
            return failed

        previous_digest = self._previous_digest(task)
        same = previous_digest is not None and previous_digest == output_digest
        result = Result(task_id=task.id, run_id=run.id, summary=summary, artifacts=artifacts)
        silent = config.notify == "never" or (config.notify == "on_change" and same)
        kind = "result.silent" if silent else "result.created"
        folded = config.notify == "on_change"
        self.repo.record_result(result, kind, {
            "result": result.model_dump(mode="json"), "task_id": task.id,
            "run_id": run.id, "folded": folded, "output_digest": output_digest,
        }, "untrusted")
        delivered = self.repo.finish_run(run.id, "delivered")
        self.repo.update_task(task.id, status="completed" if task.one_shot else "open")
        return delivered

    def _previous_digest(self, task: Task) -> str | None:
        for event in reversed(self.repo.events(conversation_id=task.conversation_id)):
            if event.kind not in {"result.created", "result.silent"}:
                continue
            if event.payload.get("task_id") != task.id:
                continue
            digest = event.payload.get("output_digest")
            return digest if isinstance(digest, str) else None
        return None

    def _renew(self, run_id: str, lease_s: float) -> None:
        try:
            current = self.repo.get(Run, run_id)
        except KeyError:
            return
        if current.status != "running":
            return
        self.repo.update_run(run_id, lease_until=utcnow() + timedelta(seconds=lease_s))

    async def _renew_lease(self, run_id: str, lease_s: float) -> None:
        interval = max(lease_s / 2, 0.05)
        while True:
            await asyncio.sleep(interval)
            try:
                self._renew(run_id, lease_s)
            except Exception:
                return

    def _reject(self, task: Task, run: Run, reason: str) -> Run:
        failed = self.repo.finish_run(run.id, "failed")
        self.repo.append_event(task.conversation_id, "run.failed", {
            "task_id": task.id, "run_id": run.id, "reason": reason,
        }, "untrusted")
        self.repo.update_task(task.id, status="failed" if task.one_shot else "open")
        return failed

    async def _kill_tree(self, process: asyncio.subprocess.Process, *, graceful: bool = True) -> None:
        if getattr(process, "_lavender_reaped", False) is True:
            return
        if os.name == "nt":
            job = getattr(process, "_lavender_job", None)
            if job is not None:
                await job.kill(KILL_TIMEOUT_S)
            else:
                killer = await asyncio.create_subprocess_exec(
                    "taskkill", "/T", "/F", "/PID", str(process.pid),
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                await killer.wait()
        else:
            # Every owned POSIX process starts a session: pid is the recorded pgid,
            # still usable after the group leader exits (getpgid(pid) is not).
            if graceful and process.returncode is None:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGTERM)
                # Let adapters reap their separate CLI groups before killing them.
                with suppress(TimeoutError):
                    await asyncio.wait_for(process.wait(), KILL_TIMEOUT_S)
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
        with suppress(TimeoutError):
            await asyncio.wait_for(process.wait(), KILL_TIMEOUT_S)
        process._lavender_reaped = True
