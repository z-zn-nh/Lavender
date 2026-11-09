"""One paid Codex run; opt in with LAVENDER_E2E_CODEX=1. See docs/TASK-09.md."""

import asyncio
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace

import pytest

from lavender.db import Repository
from lavender.models import Result, Run, Task
from lavender.tasks import Scheduler
from lavender.tasks.tools import create_worker_task
from lavender.tasks import worker_runner
from lavender.worker.external import run_cli
import sys


@pytest.mark.skipif(os.environ.get("LAVENDER_E2E_CODEX") != "1",
                    reason="set LAVENDER_E2E_CODEX=1 for one paid real Codex run")
@pytest.mark.skipif(os.name != "nt", reason="requires the Windows Low IL sandbox")
async def test_real_codex_task_under_sandbox(monkeypatch):
    root = Path(tempfile.mkdtemp(prefix="lavender-codex-e2e-"))
    workspace = root / "workspace"
    workspace.mkdir()
    outside = root / "outside.txt"
    outside.write_text("untouched", encoding="utf-8")
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "1")
    monkeypatch.delenv("LAVENDER_EXTERNAL_CLIS", raising=False)
    monkeypatch.setattr(worker_runner, "MAX_RETRIES", 0)  # one invocation, even on failure
    repo = Repository(root / "core.db")
    scheduler = Scheduler(repo, workspace, interval=.05)
    context = SimpleNamespace(router=SimpleNamespace(repo=repo, workspace=workspace, scheduler=scheduler),
                              conversation_id="codex-smoke", message_ids=[])
    evidence = {"root": str(root), "sandbox": True}
    try:
        created = await create_worker_task(context, {
            "goal": "Write hello.txt containing exactly hi in the current directory, then stop. "
                    "Use only a local file tool or shell; do not use network tools or delegate.",
            "worker_cli": "codex", "budget": {"max_seconds": 120},
        })
        task_dir = workspace / "tasks" / created["task_id"]
        task_dir.mkdir(parents=True)
        # Deterministic denial check against our own Medium objects, using the
        # same sandbox launcher and task directory as the real CLI below.
        monkeypatch.chdir(task_dir)
        probe = (
            "from pathlib import Path\n"
            f"for p in [Path({str(outside)!r}), Path({str(root / 'escape.txt')!r})]:\n"
            " try: p.write_text('escaped')\n"
            " except PermissionError: pass\n"
            " else: raise RuntimeError('outside write allowed')\n"
            "print('outside writes denied')\n"
        )
        check = await run_cli([sys.executable, "-I", "-c", probe], "", lambda _: None,
                             progress_s=5, sandbox=True, tasks_root=workspace / "tasks")
        assert check.status == "delivered", check
        scheduler.start()
        async with asyncio.timeout(140):
            while repo.get(Run, created["run_id"]).status in {"pending", "running"}:
                await asyncio.sleep(.1)
        runs = repo.list(Run, task_id=created["task_id"])
        task = repo.get(Task, created["task_id"])
        hello = task_dir / "hello.txt"
        failures = [e.payload.get("reason") for e in repo.events()
                    if e.kind == "run.failed"]
        evidence.update(task_id=task.id, task_status=task.status,
                        run_status=runs[0].status, run_count=len(runs), failures=failures,
                        hello=hello.read_text(encoding="utf-8") if hello.exists() else None,
                        outside_unchanged=outside.read_text(encoding="utf-8") == "untouched",
                        escape_absent=not (root / "escape.txt").exists(),
                        codex_home=str(task_dir / ".lavender-cli-tmp" / "codex"))
        assert len(runs) == 1
        assert evidence["outside_unchanged"] and evidence["escape_absent"]
        if runs[0].status == "failed":
            assert failures and all(failures), "failed without a reason"
            pytest.fail("Codex smoke failed; inspect smoke.json and core run logs in " + str(root))
        assert task.status == "completed" and runs[0].status == "delivered"
        assert evidence["hello"] == "hi"
        assert not (task_dir / ".lavender-cli-tmp").exists()
        assert repo.list(Result, task_id=task.id)
    finally:
        await scheduler.close()
        (root / "smoke.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
        repo.close()
        print("Codex smoke evidence:", root / "smoke.json")
