"""Live Windows Pi RPC smoke test. Run only when the provider slot is idle."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import suppress
import ctypes as c
from ctypes import wintypes as w
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time
from uuid import uuid4

from lavender.db import Repository
from lavender.models import Brief, Budget, Result, Run, Task, Ticket, Usage
from lavender.redaction import redact_line
from lavender.tasks import Scheduler, WorkerRunner
from lavender.worker import external, pi_rpc

ROOT = Path(__file__).resolve().parents[1]
TIMEOUT_S = 300
CONTENT = b"lavender smoke ok"
DELIVER = (
    'Use your built-in tools to create notes/hello.txt with exactly "lavender smoke ok" '
    'as its contents (no trailing newline). Create the notes directory if needed. '
    'Finish with exactly this line, without a code fence:\n'
    'LAVENDER_REPORT {"status":"delivered","summary":"smoke delivered","artifacts":["notes/hello.txt"]}'
)
RESUME = (
    'What file did you create in the previous run? Answer from session memory only. '
    'Do not call any tools, inspect the filesystem, or modify anything. Give the path '
    'in the summary of a LAVENDER_REPORT delivered line with no artifacts.'
)


def counting_goal(total: int) -> str:
    return (
        f'Use your tools to write the numbers 1 through {total} into count.txt, one per line. '
        'Make exactly one tool call per number, in order, and wait for each result '
        'before calling the tool for the next number. Leave a trailing newline after '
        'each number so another process can observe partial progress. Use a one-second '
        'delay within each append call if the bash tool is available (for the first '
        'number, e.g. `sleep 1; printf "%s\\n" 1 >> count.txt`). Otherwise use the '
        'write or edit tool one number at a time. Do not use a loop, batch the calls, '
        'or write a script. Finish with a LAVENDER_REPORT delivered line when done.'
    )


class SmokeFailure(Exception):
    """Contains only script-authored text, safe for the JSON summary."""


def require(condition, message: str) -> None:
    if not condition:
        raise SmokeFailure(message)


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def job_pids(job) -> list[int]:
    """Query members of this Job (not unrelated system-wide Node processes)."""
    for capacity in (32, 256, 2048):
        class PidList(c.Structure):
            _fields_ = [("assigned", w.DWORD), ("listed", w.DWORD),
                        ("pids", c.c_size_t * capacity)]

        data = PidList()
        if job.api.QueryInformationJobObject(job.handle, 3, c.byref(data), c.sizeof(data), None):
            if data.listed == data.assigned:
                return sorted(data.pids[:data.listed])
        elif c.get_last_error() != 234:  # ERROR_MORE_DATA
            raise c.WinError(c.get_last_error())
    raise SmokeFailure("could not get the complete Job PID list")


class ObservedRunner(WorkerRunner):
    """Keep core launch/kill behavior intact; observe the Job just before cleanup."""

    def __init__(self, repo, workspace):
        super().__init__(repo, workspace)
        self.cleanup = []

    async def _kill_tree(self, process, *, graceful=True):
        if not getattr(process, "_lavender_reaped", False):
            job = getattr(process, "_lavender_job", None)
            sample = {"adapter_pid": process.pid, "adapter_exit": process.returncode, "live_pids": None}
            if job is not None and job.handle:
                try:
                    sample["live_pids"] = job_pids(job)
                except (OSError, SmokeFailure):
                    pass  # Still run core's cleanup; missing evidence fails the stop check.
            self.cleanup.append(sample)
        await super()._kill_tree(process, graceful=graceful)


class JobWatch:
    """Retain process handles, not a Job handle, so PID reuse cannot fool the check."""

    def __init__(self):
        import _winapi

        self.win = _winapi
        kernel = c.WinDLL("kernel32", use_last_error=True)
        self.image_name = kernel.QueryFullProcessImageNameW
        self.image_name.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD)]
        self.image_name.restype = w.BOOL
        self.members = {}

    def capture(self, pids: list[int]) -> None:
        for pid in pids:
            try:
                handle = self.win.OpenProcess(0x101000, False, pid)  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
            except OSError as exc:
                if exc.winerror == 87:  # A short-lived tool already exited.
                    continue
                raise
            self.members[pid] = (handle, "unknown")
            size = w.DWORD(32768)
            name = c.create_unicode_buffer(size.value)
            if self.image_name(handle, 0, name, c.byref(size)):
                self.members[pid] = (handle, Path(name.value).name.casefold())

    def after(self) -> list[dict]:
        result = []
        for pid, (handle, image) in sorted(self.members.items()):
            state = self.win.WaitForSingleObject(handle, 0)
            require(state in (0, 258), "could not determine whether a Job member exited")
            code = self.win.GetExitCodeProcess(handle) & 0xFFFFFFFF if state == 0 else None
            result.append({"pid": pid, "image": image, "alive": state == 258, "exit_code": code})
        return result

    def close(self) -> None:
        for handle, _ in self.members.values():
            self.win.CloseHandle(handle)


class Smoke:
    def __init__(self, root: Path, report: dict):
        self.root = root
        self.report = report
        self.repo = Repository(root / "core.db")
        self.runner = ObservedRunner(self.repo, root)
        self.scheduler = Scheduler(self.repo, root, worker_runner=self.runner)
        self.cursor = 0
        self.run = None
        self.task = None
        self.workdir = None

    def start(self, goal: str, *, resume=False) -> None:
        self.cursor = max((event.id for event in self.repo.events()), default=0)
        if resume:
            brief = self.repo.version_brief(self.repo.get(Brief, self.run.brief_id), goal=goal,
                                            reason="live smoke resume")
        else:
            self.task = self.repo.add(Task(conversation_id="smoke", goal=goal))
            brief = self.repo.add(Brief(task_id=self.task.id, version=1, goal=goal,
                                       budget=Budget(max_seconds=TIMEOUT_S),
                                       context={"worker": {"kind": "pi_rpc"}}))
        self.run = self.repo.add(Run(task_id=self.task.id, brief_id=brief.id))
        self.workdir = self.root / "tasks" / self.task.id
        self.report["paths"].update(workspace=str(self.workdir),
                                    run_logs=str(self.root / ".lavender" / "runs" / self.run.id))
        self.scheduler.tick()

    def events(self, kind: str) -> list:
        return [event for event in self.repo.events(after=self.cursor) if event.kind == kind]

    async def done(self):
        await asyncio.wait_for(self.scheduler.drain(), TIMEOUT_S)
        require(self.scheduler.last_error is None, "scheduler error; see the local event log")
        require(not (self.workdir / ".lavender-cli-tmp" / "pi-agent").exists(),
                "task-local Pi agent directory survived the run")
        return self.repo.get(Run, self.run.id)

    def delivered(self, run) -> Result:
        require(run.status == "delivered", "expected the original Run to deliver without a retry")
        results = self.repo.list(Result, run_id=run.id)
        require(len(results) == 1, "delivered Run did not persist exactly one result")
        return results[0]

    async def deliver(self) -> None:
        self.start(DELIVER)
        run = await self.done()
        result = self.delivered(run)
        path = self.workdir / "notes" / "hello.txt"
        self.report["paths"]["hello"] = str(path)
        require(path.resolve().is_relative_to(self.workdir) and path.is_file() and path.read_bytes() == CONTENT,
                "notes/hello.txt is missing or does not contain the exact expected bytes")
        require(result.summary == "smoke delivered" and result.artifacts == ["notes/hello.txt"],
                "expected the exact delivered report (including the artifact)")
        require(run.usage.input_tokens > 0 and run.usage.output_tokens > 0, "missing input or output usage")
        require(bool(os.environ.get("LAVENDER_PI_PRICES")) or run.usage.cost_usd == 0,
                "unpriced Run reported nonzero cost")

    def session_file(self) -> Path:
        files = list((self.workdir / ".lavender" / "pi-session").glob("*.jsonl"))
        require(len(files) == 1 and files[0].resolve().is_relative_to(self.workdir),
                "expected one task-local Pi session file")
        return files[0]

    async def resume(self) -> None:
        began = time.monotonic()
        await self.deliver()
        original = self.repo.get(Run, self.run.id)
        self.report["setup"] = {"run_id": original.id, "duration_s": round(time.monotonic() - began, 3),
                                "usage": original.usage.model_dump(mode="json")}
        session = self.session_file()
        self.report["paths"]["session"] = str(session)
        before = session.read_bytes()
        self.start(RESUME, resume=True)
        run = await self.done()
        result = self.delivered(run)
        ticket_path = self.root / ".lavender" / "runs" / run.id / "ticket.json"
        ticket = Ticket.model_validate_json(ticket_path.read_bytes())
        require("hello.txt" not in external.build_prompt(ticket).casefold(),
                "resume prompt leaked the filename; recall is inconclusive")
        require(not any(e.payload.get("message", "").startswith("Pi tool ") for e in self.events("worker.progress")),
                "resume used tools; recall is inconclusive")
        require("hello.txt" in result.summary.casefold(), "resume answer did not mention hello.txt")
        after = self.session_file().read_bytes()
        require(self.session_file() == session and len(after) > len(before) and after.startswith(before),
                "Pi did not append to the same saved session")

    async def wait_for_count(self, count: int) -> bool:
        path = self.workdir / "count.txt"
        self.report["paths"]["count"] = str(path)
        async with asyncio.timeout(TIMEOUT_S):
            while self.task.id in self.scheduler._running:
                # Only count complete lines, and do not touch alternate paths.
                with suppress(FileNotFoundError, PermissionError):
                    if path.resolve() == path and path.is_file():
                        with path.open("rb") as stream:
                            lines = stream.read(256).replace(b"\r\n", b"\n").split(b"\n")[:-1]
                        if len(lines) >= count:
                            require(lines[:count] == [str(i).encode() for i in range(1, count + 1)],
                                    "count.txt does not start with the expected numbers")
                            return True
                await asyncio.sleep(0.05)
        return False

    async def stop(self) -> None:
        self.start(counting_goal(60))
        require(await self.wait_for_count(3), "Run exited before count.txt reached three lines")
        process = self.runner._processes.get(self.run.id)
        job = getattr(process, "_lavender_job", None)
        require(job is not None and job.handle, "no live Windows Job for the Run")
        before = job_pids(job)
        self.report["pids_before"] = before
        trace = {"before_cancel": before, "before_cleanup": self.runner.cleanup, "after_cancel": []}
        evidence = self.root / "stop-pids.json"
        self.report["paths"]["job_pids"] = str(evidence)
        watch = JobWatch()
        try:
            watch.capture(before)
            began = time.monotonic()
            cancelled = await asyncio.wait_for(self.scheduler.cancel_task(self.task.id, trust="user_typed"), 45)
            self.report["cancel_s"] = round(time.monotonic() - began, 3)
            trace["after_cancel"] = watch.after()
            self.report["pids_after"] = [row["pid"] for row in trace["after_cancel"] if row["alive"]]
        finally:
            watch.close()
            write_json(evidence, trace)
        run = await self.done()
        failures = [e.payload for e in self.events("run.failed") if e.payload.get("run_id") == run.id]
        reports = [e.payload for e in self.events("worker.report")]
        require(run.status == "failed" and cancelled.status == "cancelled" and len(failures) == len(reports) == 1,
                "expected a failed Run, a cancelled Task and one abort report")
        failure, worker_report = failures[0], reports[0]
        require(failure.get("reason") == worker_report.get("reason") == "aborted by core"
                and failure.get("retryable") is False and failure.get("will_retry") is False
                and worker_report.get("retryable") is False and not failure.get("timeout"),
                "stop did not settle as a non-retryable cooperative abort")
        require(len(self.repo.list(Run, task_id=self.task.id)) == 1, "stop case retried")
        failed = self.workdir / ".failed_runs" / run.id
        self.report["paths"].update(count=str(failed / "count.txt"), control=str(failed / pi_rpc.CONTROL_PATH))
        require((failed / pi_rpc.CONTROL_PATH).read_bytes() == b'{"cmd":"stop"}\n',
                "missing the core stop record in the rollback archive")
        cleanup = [sample for sample in self.runner.cleanup if sample["adapter_pid"] == process.pid]
        require(cleanup and all(sample["adapter_exit"] == 1 and sample["live_pids"] == [] for sample in cleanup),
                "the adapter did not exit with its failed report before core Job cleanup")
        after = trace["after_cancel"]
        require(not any(row["alive"] for row in after), "a watched Job member survived cancellation")
        pi_children = [row for row in after if row["image"] in {"node.exe", "pi.exe"}]
        require(pi_children and all(row["exit_code"] in (0, pi_rpc.WINDOWS_SHUTDOWN_ASSERTION) for row in pi_children),
                "no Pi/Node was observed, or it did not exit cleanly before reaping")
        aborts = [e.id for e in self.events("worker.progress") if e.payload.get("message") == "Pi turn was aborted"]
        deltas = self.events("worker.usage")
        require(aborts and deltas and deltas[-1].id > aborts[-1]
                and deltas[-1].payload.get("usage") == Usage().model_dump(),
                "the aborted turn did not emit all-zero usage")
        self.report.update(aborted_turn_usage=deltas[-1].payload["usage"], hard_kill=False)

    async def steer(self) -> None:
        marker = f"STEERED-{uuid4().hex[:12]}"
        self.start(counting_goal(6))
        forwarded = False
        if await self.wait_for_count(1):
            forwarded = self.scheduler.steer_run(
                self.task.id, f'Stop counting. Finish with a LAVENDER_REPORT delivered line with summary "{marker}".')
        run = await self.done()
        queued = any(e.payload.get("message") == "Pi steer queued for a later turn"
                     for e in self.events("worker.progress"))
        applied = False
        if run.status == "delivered":
            session = self.session_file()
            self.report["paths"]["session"] = str(session)
            # The marker must occur in a later user entry, not just in a model reply.
            later_user_entry = any(
                entry.get("type") == "message" and entry.get("message", {}).get("role") == "user"
                and marker in json.dumps(entry["message"])
                for line in session.read_text(encoding="utf-8").splitlines() if line
                for entry in (json.loads(line),)
            )
            applied = later_user_entry and marker in self.delivered(run).summary
        self.report["steer"] = {"forwarded": forwarded, "queued": queued, "applied_later": applied}

    async def close(self) -> None:
        try:
            await self.scheduler.close()
        finally:
            try:
                if self.run is not None:
                    run = self.repo.get(Run, self.run.id)
                    self.report.update(run_id=run.id, run_status=run.status, usage=run.usage.model_dump(mode="json"))
                events = self.root / "events.jsonl"
                self.report["paths"]["events"] = str(events)
                with events.open("w", encoding="utf-8") as stream:
                    for event in self.repo.events():
                        stream.write(redact_line(event.model_dump_json()) + "\n")
            finally:
                self.repo.close()


async def smoke(case: str, report: dict) -> None:
    require(os.name == "nt", "run live smoke with the native Windows venv")
    parent = ROOT / ".smoke-pi"
    require(parent.resolve() == parent, ".smoke-pi must not be a redirected directory")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    root = parent / stamp
    root.mkdir(parents=True)
    (root / "tasks").mkdir()
    report["paths"].update(smoke_dir=str(root), database=str(root / "core.db"))
    os.environ["LAVENDER_EXTERNAL_SANDBOX"] = "1"
    os.environ.pop("LAVENDER_PI_RPC_ALLOW_UNSANDBOXED", None)
    os.environ["LAVENDER_MEMORY_DIR"] = str(root / "memory")
    check = Smoke(root, report)
    try:
        await getattr(check, case)()
    finally:
        await check.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, choices=("deliver", "resume", "stop", "steer"),
                        help="resume first performs a delivery; steer is observational")
    args = parser.parse_args()
    report = {"case": args.case, "ok": False, "run_status": None, "usage": None, "paths": {}}
    began = time.monotonic()
    try:
        asyncio.run(smoke(args.case, report))
    except SmokeFailure as exc:
        report["error"] = str(exc)
    except KeyboardInterrupt:
        report["error"] = "interrupted"
    except Exception as exc:
        # Do not print provider errors, command lines, or exception data that may contain keys.
        report["error"] = type(exc).__name__
    else:
        report["ok"] = True
    report["duration_s"] = round(time.monotonic() - began, 3)
    print(json.dumps(report), flush=True)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
