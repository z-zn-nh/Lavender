"""Shared opt-in Claude/pi smoke path; callers own their environment gates."""

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

import pytest

from lavender.db import Repository
from lavender.models import Result, Run, Task
from lavender.tasks import Scheduler, worker_runner
from lavender.tasks.tools import create_worker_task
from lavender.worker.external import run_cli


async def real_cli_smoke(cli, monkeypatch):
    # Once opted in, unsupported platforms, missing binaries/auth, timeouts and
    # unsuccessful results all fail. There are no runtime skip paths.
    assert os.name == "nt", "this smoke requires the Windows Low IL sandbox"
    root = Path(tempfile.mkdtemp(prefix=f"lavender-{cli}-e2e-"))
    workspace = root / "workspace"
    workspace.mkdir()
    outside = root / "outside.txt"
    outside.write_text("untouched", encoding="utf-8")
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "1")
    monkeypatch.delenv("LAVENDER_EXTERNAL_CLIS", raising=False)
    monkeypatch.setenv("DISABLE_AUTOUPDATER", "1")
    monkeypatch.setenv("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1")
    monkeypatch.setattr(worker_runner, "MAX_RETRIES", 0)
    repo = Repository(root / "core.db")
    scheduler = Scheduler(repo, workspace, interval=.05)
    context = SimpleNamespace(router=SimpleNamespace(repo=repo, workspace=workspace, scheduler=scheduler),
                              conversation_id=f"{cli}-smoke", message_ids=[])
    evidence = {"cli": cli, "root": str(root), "sandbox": True}
    try:
        created = await create_worker_task(context, {
            "goal": "Write hello.txt containing exactly hi in the current directory, then stop. "
                    "Use the file editing tool. Do not use network tools or delegate.",
            "worker_cli": cli, "budget": {"max_seconds": 120},
        })
        task_dir = workspace / "tasks" / created["task_id"]
        task_dir.mkdir(parents=True)
        monkeypatch.chdir(task_dir)
        probe = (
            "from pathlib import Path\n"
            f"for p in [Path({str(outside)!r}), Path({str(root / 'escape.txt')!r})]:\n"
            " try: p.write_text('escaped')\n"
            " except PermissionError: pass\n"
            " else: raise RuntimeError('outside write allowed')\n"
            "print('outside writes denied')\n"
        )
        check = await asyncio.wait_for(run_cli(
            [sys.executable, "-I", "-c", probe], "", lambda _: None,
            progress_s=5, sandbox=True, tasks_root=workspace / "tasks",
        ), 30)
        assert check.status == "delivered", "sandbox outside-write probe failed"
        evidence["outside_probe_denied"] = True
        scheduler.start()
        async with asyncio.timeout(150):
            while repo.get(Run, created["run_id"]).status in {"pending", "running"}:
                await asyncio.sleep(.1)
        runs = repo.list(Run, task_id=created["task_id"])
        task = repo.get(Task, created["task_id"])
        results = repo.list(Result, task_id=task.id)
        hello = task_dir / "hello.txt"
        failures = [e for e in repo.events() if e.kind == "run.failed"]
        # Store booleans/statuses, never CLI text, file contents or credentials.
        evidence.update(task_id=task.id, task_status=task.status,
                        run_status=runs[0].status, run_count=len(runs), failure_count=len(failures),
                        hello_exact=hello.exists() and hello.read_bytes() == b"hi",
                        outside_unchanged=outside.read_bytes() == b"untouched",
                        escape_absent=not (root / "escape.txt").exists(),
                        state_removed=not (task_dir / ".lavender-cli-tmp").exists())
        assert len(runs) == 1
        assert evidence["outside_unchanged"] and evidence["escape_absent"]
        assert evidence["state_removed"]
        if runs[0].status == "failed":
            assert failures and all(e.payload.get("reason") for e in failures), "failed without a reason"
            pytest.fail(f"{cli} smoke failed; inspect smoke.json and redacted core run logs in {root}")
        assert task.status == "completed" and runs[0].status == "delivered"
        assert evidence["hello_exact"]
        assert results and any("hello.txt" in result.artifacts for result in results)
        assert not failures
    finally:
        try:
            await scheduler.close()
        finally:
            (root / "smoke.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
            repo.close()
            print(f"{cli} smoke evidence:", root / "smoke.json")
