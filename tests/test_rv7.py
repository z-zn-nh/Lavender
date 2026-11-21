"""rv7 credential disposal, output boundaries and profile-only Git undo."""

import asyncio
from datetime import timedelta
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from unittest.mock import Mock

import pytest

from conftest import external_cli_config
from pydantic import ValidationError

from lavender.memory import MemoryStore
from lavender.memory.dreaming import Dreamer
from lavender.model import FakeModelClient
from lavender.models import Brief, Budget, DeliveredReport, Result, Run, Task
from lavender.models.common import utcnow
from lavender.models.multistep import MultiStepBrief
from lavender.tasks.multistep import MultiStepRunner
from lavender.tasks.runtime_state import cleanup_cli_state
from lavender.tasks.worker_runner import WorkerRunner
from lavender.tasks import worker_runner, runtime_state
from lavender.worker import codex_state
from lavender.redaction import redact_line


@pytest.mark.parametrize("argument", ['a&b', 'a|b', 'a>b', 'a<b', 'a^b', '%PATH%', '!PATH!',
                                      'a"b', 'a\nb', 'a\rb'])
def test_helper_rejects_batch_injection_and_cleans_seed(tmp_path, monkeypatch, argument):
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / "auth.json").write_text('{"fixture": true}')
    task = tmp_path / "task"
    task.mkdir()
    monkeypatch.chdir(task)
    monkeypatch.setenv("LAVENDER_CODEX_SEED_HOME", str(seed))
    monkeypatch.setattr(sys, "argv", ["codex_state.py", "fake.cmd", argument])
    spawn = Mock()
    monkeypatch.setattr(codex_state.subprocess, "call", spawn)
    assert codex_state.main() == 1
    spawn.assert_not_called()
    assert not (task / ".lavender-cli-tmp").exists()
    assert (seed / "auth.json").read_text() == '{"fixture": true}'


@pytest.mark.parametrize("mode", ["seed_failure", "launch_failure"])
def test_helper_startup_failure_leaves_cleanup_to_drained_owner(tmp_path, monkeypatch, mode):
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / "config.toml").write_text('model = "fixture"')
    (seed / "auth.json").write_text('{"fixture": true}')
    task = tmp_path / "task"
    task.mkdir()
    monkeypatch.chdir(task)
    monkeypatch.setenv("LAVENDER_CODEX_SEED_HOME", str(seed))
    monkeypatch.setattr(sys, "argv", ["codex_state.py", "missing.exe"])
    if mode == "seed_failure":
        copy = shutil.copyfile
        def failing_copy(source, destination):
            if source.name == "auth.json":
                raise PermissionError("fixture")
            return copy(source, destination)
        monkeypatch.setattr(shutil, "copyfile", failing_copy)
        assert codex_state.main() == 1
    else:
        monkeypatch.setattr(subprocess, "call", Mock(side_effect=FileNotFoundError("fixture")))
        with pytest.raises(FileNotFoundError):
            codex_state.main()
    assert (task / ".lavender-cli-tmp/codex/config.toml").exists()
    assert cleanup_cli_state(task)
    assert not (task / ".lavender-cli-tmp").exists()


def test_cleanup_best_effort_reports_failure_and_retries(tmp_path, monkeypatch, caplog):
    target = tmp_path / ".lavender-cli-tmp"
    target.mkdir()
    (target / "auth.json").write_text("fixture")
    with monkeypatch.context() as m:
        if os.name == "nt":
            m.setattr(runtime_state._WindowsStateRemover, "remove", Mock(side_effect=PermissionError("fixture")))
        else:
            m.setattr(runtime_state, "_remove_posix", Mock(side_effect=PermissionError("fixture")))
        assert not cleanup_cli_state(tmp_path)
    assert "cleanup incomplete" in caplog.text
    assert cleanup_cli_state(tmp_path)
    assert not target.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows junction")
def test_cleanup_unlinks_junction_without_touching_target(tmp_path):
    task = tmp_path / "task"
    task.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    link = task / ".lavender-cli-tmp"
    subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(outside)],
                   check=True, capture_output=True)
    assert cleanup_cli_state(task)
    assert not link.exists()
    assert (outside / "keep.txt").read_text() == "keep"


@pytest.mark.skipif(os.name != "nt", reason="Windows Low IL Job cleanup")
@pytest.mark.parametrize("mode", ["timeout", "cancel", "kill_adapter"])
async def test_core_cleans_credentials_after_forced_stop(repo, tmp_path, monkeypatch, mode):
    monkeypatch.setattr(worker_runner, "MAX_RETRIES", 0)
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / "config.toml").write_text('model = "fixture"')
    (seed / "auth.json").write_text('{"fixture": true}')
    stub = tmp_path / "stub.py"
    stub.write_text("import os,pathlib,sys,time\nsys.stdin.read()\n"
                    "assert (pathlib.Path(os.environ['CODEX_HOME'])/'auth.json').exists()\n"
                    "pathlib.Path('ready').write_text('yes')\n"
                    "while True: time.sleep(.05)\n")
    monkeypatch.setenv("LAVENDER_CODEX_SEED_HOME", str(seed))
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "1")
    monkeypatch.setenv("LAVENDER_EXTERNAL_CLIS", json.dumps({"codex": [sys.executable, "-I", str(stub)]}))
    task = repo.add(Task(conversation_id="chat", goal="fixture"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal="fixture", budget=Budget(max_seconds=4),
                          context={"worker": {"kind": "external", "cli": "codex"}}))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id))
    runner = WorkerRunner(repo, tmp_path / "workspace")
    task_dir = runner.workspace / "tasks" / task.id
    workdir = task_dir / "drafts" / run.id
    running = asyncio.create_task(runner.run(run))
    try:
        async with asyncio.timeout(12):
            while not (workdir / "ready").exists():
                assert not running.done()
                await asyncio.sleep(.02)
        assert (workdir / ".lavender-cli-tmp/codex/auth.json").exists()
        if mode == "cancel":
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
        else:
            if mode == "kill_adapter":
                runner._processes[run.id].kill()
            result = await asyncio.wait_for(running, 15)
            assert result.status == "failed"
        assert not (workdir / ".lavender-cli-tmp").exists()
        assert not list((task_dir / ".failed_runs").rglob("auth.json"))
        assert (seed / "auth.json").read_text() == '{"fixture": true}'
    finally:
        if not running.done():
            running.cancel()
        await asyncio.gather(running, return_exceptions=True)


def test_wide_glob_merge_and_parent_result_exclude_internal_state(repo, tmp_path):
    parent = repo.add(Task(conversation_id="chat", goal="parent", kind="multi_step"))
    table = MultiStepBrief.model_validate({"steps": [{"id": "a", "goal": "write", "write_globs": ["**"]}]})
    brief = repo.add(Brief(task_id=parent.id, version=1, goal="parent", context=table.model_dump(mode="json")))
    run = repo.add(Run(task_id=parent.id, brief_id=brief.id))
    repo.start_run(run.id, utcnow() + timedelta(seconds=30))
    runner = MultiStepRunner(repo, tmp_path, WorkerRunner(repo, tmp_path))
    parent_dir = runner.task_dir(parent.id)
    parent_dir.mkdir(parents=True)
    child = runner._start_step(parent, brief, table, table.steps[0])
    child_dir = runner.task_dir(child.id)
    hidden = [".lavender-cli-tmp/codex/auth.json", ".failed_runs/old/out.txt",
              "nested/.LAVENDER-CLI-TMP/config.toml", "nested/.FAILED_RUNS/out.txt"]
    for rel in hidden:
        path = child_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("private fixture")
    (child_dir / "ok.txt").write_text("public")
    # Old manifests must not make reserved paths eligible for deletion either.
    old = parent_dir / ".lavender-cli-tmp/keep"
    old.parent.mkdir()
    old.write_text("runtime")
    runner._manifest_path(child.id).write_text(json.dumps({".lavender-cli-tmp/keep": "old"}))
    runner._merge(parent, child, table.steps[0])
    assert (parent_dir / "ok.txt").read_text() == "public"
    assert old.read_text() == "runtime"
    assert all(not (parent_dir / rel).exists() for rel in hidden)
    merge = next(e.payload for e in repo.events() if e.kind == "step.merged")
    assert merge["merged"] == ["ok.txt"] and merge["deleted"] == []
    repo.add(Result(task_id=child.id, summary="done", artifacts=["ok.txt", *hidden]))
    runner._deliver(run, parent, table)
    result, = repo.list(Result, task_id=parent.id)
    assert result.artifacts == ["ok.txt"]
    card = next(e.payload["card"] for e in repo.events() if e.kind == "result.created")
    assert card["artifacts"] == ["ok.txt"]


@pytest.mark.parametrize("path", [".lavender-cli-tmp/codex/auth.json", ".failed_runs/old/out.txt",
                                  r"C:\task\.LAVENDER-CLI-TMP\config.toml",
                                  "nested/.failed_runs./out", ".lavender-cli-tmp:stream"])
def test_reports_reject_internal_artifacts(path):
    with pytest.raises(ValidationError, match="internal task state"):
        DeliveredReport(summary="done", artifacts=[path])


@pytest.mark.parametrize("status", ["delivered", "failed"])
async def test_cli_secrets_redacted_before_logs_events_and_result(repo, tmp_path, monkeypatch, status):
    # Only fabricated credentials; assert at persistent boundaries, never print.
    secrets = ["sk-fixture0123456789", "fixture-bearer-value", "fixture-access-value"]
    text = f'{secrets[0]} Bearer {secrets[1]} access_token="{secrets[2]}"'
    report = {"status": status, "summary" if status == "delivered" else "reason": text}
    stub = tmp_path / "stub.py"
    stub.write_text("import sys,json\nsys.stdin.read()\n"
                    f"print({text!r}, flush=True)\nprint({text!r}, file=sys.stderr)\n"
                    f"print('LAVENDER_REPORT '+json.dumps({report!r}))\n")
    monkeypatch.setattr(worker_runner, "MAX_RETRIES", 0)
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    monkeypatch.setenv("LAVENDER_EXTERNAL_CLIS", external_cli_config("fixture", sys.executable, str(stub)))
    task = repo.add(Task(conversation_id="chat", goal="fixture"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal="fixture",
                          context={"worker": {"kind": "external", "cli": "fixture"}}))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id))
    runner = WorkerRunner(repo, tmp_path / "workspace")
    assert (await runner.run(run)).status == status
    persisted = json.dumps([e.model_dump(mode="json") for e in repo.events()])
    persisted += "".join(p.read_text(encoding="utf-8") for p in
                         (runner.workspace / ".lavender/runs" / run.id).glob("*.txt"))
    if status == "delivered":
        result, = repo.list(Result, task_id=task.id)
        persisted += result.summary
    assert all(secret not in persisted for secret in secrets)
    assert "[REDACTED]" in persisted
    stdout = (runner.workspace / ".lavender/runs" / run.id / "stdout.txt").read_text(encoding="utf-8")
    assert all(isinstance(json.loads(line), dict) for line in stdout.splitlines())


def test_redaction_preserves_json_and_is_idempotent():
    raw = json.dumps({"access_token": "fixture-access", "nested": {"Authorization": "Bearer fixture"},
                      "summary": 'Bearer fixture access_token="fixture-access" sk-fixture0123456789'})
    cleaned = redact_line(raw)
    assert redact_line(cleaned) == cleaned
    assert "fixture" not in cleaned
    assert json.loads(cleaned)["access_token"] == "[REDACTED]"


async def test_real_memory_git_revert_commits_only_profile(repo, tmp_path):
    # Explicitly authorized real Git fixture; all commits are in this temp repo.
    assert shutil.which("git"), "real Git required for rv7 acceptance"
    memory = MemoryStore(tmp_path / "memory-git")
    memory.ensure()
    def git(*args):
        return subprocess.run(["git", "-C", str(memory.root), "-c", "user.name=Lavender Test",
                               "-c", "user.email=test@localhost", "-c", "commit.gpgsign=false", *args],
                              check=True, capture_output=True, text=True).stdout
    (memory.root / "PROFILE.md").write_text("after\n")
    (memory.root / "staged.md").write_text("original staged\n")
    (memory.root / "unstaged.md").write_text("original unstaged\n")
    git("add", "-A")
    git("commit", "-qm", "fixture")
    (memory.root / "staged.md").write_text("user staging\n")
    git("add", "staged.md")
    (memory.root / "staged.md").write_text("user working copy\n")
    (memory.root / "unstaged.md").write_text("user unstaged\n")
    (memory.root / "new.md").write_text("user untracked\n")
    staged, unstaged, status = git("diff", "--cached"), git("diff"), git("status", "--porcelain")
    change = repo.append_event("dreaming", "memory.profile_changed", {"before": "before\n", "after": "after\n"})
    dreamer = Dreamer(repo, FakeModelClient([]), memory)
    event = await dreamer.revert_profile(change.id)
    assert event.payload["commit"]
    assert git("show", "--format=", "--name-only", "HEAD").strip() == "PROFILE.md"
    assert git("show", "HEAD:PROFILE.md") == "before\n"
    assert git("diff", "--cached") == staged
    assert git("diff") == unstaged
    assert git("status", "--porcelain") == status
    with pytest.raises(ValueError):
        await dreamer.revert_profile(change.id)
    assert git("diff", "--cached") == staged
