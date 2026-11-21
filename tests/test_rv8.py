"""Handle deletion races, delayed descendants, and preservation of protocol paths."""

import asyncio
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from conftest import external_cli_config
from pydantic import ValidationError

from lavender.artifacts import internal_path, public_artifacts
from lavender.models import Brief, DeliveredReport, Result, Run, Task
from lavender.redaction import redact, redact_line
from lavender.tasks import runtime_state, processes, worker_runner
from lavender.tasks.snapshots import rollback_directory, snapshot_directory
from lavender.tasks.worker_runner import WorkerRunner
from lavender.worker import external
from test_external import ticket


@pytest.mark.parametrize("path", ["D:.lavender-cli-tmp/codex/auth.json", r"D:.failed_runs\old\out.txt",
                                  "d:normal.txt", r"D:\task\.lavender-cli-tmp\auth.json"])
def test_drive_relative_artifacts_are_rejected(path):
    assert internal_path(path)
    assert public_artifacts([path, "ok.txt"]) == ["ok.txt"]
    with pytest.raises(ValidationError):
        DeliveredReport(summary="done", artifacts=[path])


def test_nested_state_never_moves_to_failed_runs(tmp_path):
    task, snapshot = tmp_path / "task", tmp_path / "snapshot"
    (task / "src/deep").mkdir(parents=True)
    (task / "src/deep/output.txt").write_text("original")
    snapshot_directory(task, snapshot)
    hidden = ["src/.lavender-cli-tmp/auth.json", "src/deep/.LAVENDER-CLI-TMP/private.txt"]
    for rel in hidden:
        path = task / rel
        path.parent.mkdir()
        path.write_text("private fixture")
    (task / "src/deep/output.txt").write_text("dirty")
    failed = task / ".failed_runs/run"
    assert rollback_directory(task, snapshot, failed)
    assert (failed / "src/deep/output.txt").read_text() == "dirty"
    assert (task / "src/deep/output.txt").read_text() == "original"
    assert all(not (failed / rel).exists() for rel in hidden)
    assert all(not (task / rel).exists() for rel in hidden)


@pytest.mark.skipif(os.name != "nt", reason="native Windows handle cleanup")
@pytest.mark.parametrize("where", ["root", "nested", "ancestor"])
def test_cleanup_reparse_links_do_not_delete_external_target(tmp_path, where):
    task, outside = tmp_path / "task", tmp_path / "outside"
    task.mkdir()
    outside.mkdir()
    (outside / "keep").write_text("untouched")
    if where == "ancestor":
        (outside / "child/.lavender-cli-tmp").mkdir(parents=True)
        (outside / "child/.lavender-cli-tmp/keep").write_text("untouched")
        link = task / "alias"
    else:
        link = task / ".lavender-cli-tmp"
        if where == "nested":
            link.mkdir()
            link = link / "alias"
    subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(outside)],
                   check=True, capture_output=True)
    if where == "ancestor":
        assert not runtime_state.cleanup_cli_state(link / "child")
        assert (outside / "child/.lavender-cli-tmp/keep").read_text() == "untouched"
    else:
        assert runtime_state.cleanup_cli_state(task)
        assert not (task / ".lavender-cli-tmp").exists()
    assert (outside / "keep").read_text() == "untouched"


@pytest.mark.skipif(os.name != "nt", reason="native Windows metadata race")
@pytest.mark.parametrize("phase", ["before_open", "after_inspect"])
def test_cleanup_junction_swap_never_redirects_delete(tmp_path, monkeypatch, phase):
    from lavender.tasks.sandbox import c, w
    task, outside = tmp_path / "task", tmp_path / "outside"
    target = task / ".lavender-cli-tmp/empty"
    target.mkdir(parents=True)
    outside.mkdir()
    (outside / "sentinel").write_text("untouched")
    remover = runtime_state._WindowsStateRemover()
    kernel = remover.api.kernel
    kernel.DeviceIoControl.argtypes = [w.HANDLE, w.DWORD, c.c_void_p, w.DWORD,
                                      c.c_void_p, w.DWORD, c.c_void_p, c.c_void_p]
    kernel.DeviceIoControl.restype = w.BOOL
    changed, deleted = [], []

    def swap():
        writer = kernel.CreateFileW(str(target), 0x100, 7, None, 3, 0x02200000, None)
        assert writer != w.HANDLE(-1).value, c.WinError(c.get_last_error())
        try:
            sub, name = ("\\??\\" + str(outside)).encode("utf-16-le"), str(outside).encode("utf-16-le")
            paths = sub + b"\0\0" + name + b"\0\0"
            data = struct.pack("<IHHHHHH", 0xA0000003, 8 + len(paths), 0,
                               0, len(sub), len(sub) + 2, len(name)) + paths
            buffer, count = c.create_string_buffer(data), w.DWORD()
            assert kernel.DeviceIoControl(writer, 0x900A4, buffer, len(data),
                                          None, 0, c.byref(count), None), c.WinError(c.get_last_error())
            changed.append(True)
        finally:
            kernel.CloseHandle(writer)

    open_child, info, delete = remover.open_child, remover.info, remover.delete
    def racing_open(parent, name, **kwargs):
        if phase == "before_open" and name == "empty":
            swap()
        return open_child(parent, name, **kwargs)
    def racing_inspect(handle):
        result = info(handle)
        if phase == "after_inspect" and remover.final_path(handle) == target and not changed:
            swap()
        return result
    def record_delete(handle, workspace, state_root):
        deleted.append(remover.final_path(handle))
        return delete(handle, workspace, state_root)
    monkeypatch.setattr(remover, "open_child", racing_open)
    monkeypatch.setattr(remover, "info", racing_inspect)
    monkeypatch.setattr(remover, "delete", record_delete)
    monkeypatch.setattr(runtime_state, "_WindowsStateRemover", lambda: remover)
    assert runtime_state.cleanup_cli_state(task)
    assert changed and deleted
    assert all(p.is_relative_to(task) for p in deleted)
    assert (outside / "sentinel").read_text() == "untouched"
    assert not (task / ".lavender-cli-tmp").exists()


@pytest.mark.skipif(os.name != "nt", reason="native Windows handle scope")
def test_delete_checks_final_handle_path_before_disposition(tmp_path, monkeypatch):
    task = tmp_path / "task"
    state = task / ".lavender-cli-tmp"
    state.mkdir(parents=True)
    keep = state / "keep"
    keep.write_text("keep")
    remover = runtime_state._WindowsStateRemover()
    original = remover.delete
    def changed_path(handle, workspace, state_root):
        with monkeypatch.context() as m:
            m.setattr(remover, "final_path", lambda _: tmp_path / "outside")
            return original(handle, workspace, state_root)
    monkeypatch.setattr(remover, "delete", changed_path)
    monkeypatch.setattr(runtime_state, "_WindowsStateRemover", lambda: remover)
    assert not runtime_state.cleanup_cli_state(task)
    assert keep.read_text() == "keep"


@pytest.mark.skipif(os.name != "nt", reason="Windows sandbox validation")
@pytest.mark.parametrize("root_kind", ["missing", "equal", "outside"])
async def test_failed_sandbox_validation_never_cleans_cwd(tmp_path, monkeypatch, root_kind):
    task = tmp_path / "task"
    state = task / ".lavender-cli-tmp"
    state.mkdir(parents=True)
    (state / "keep").write_text("keep")
    path = tmp_path / "ticket.json"
    path.write_text(ticket().model_dump_json())
    monkeypatch.chdir(task)
    env = {"LAVENDER_EXTERNAL_SANDBOX": "1", "LAVENDER_EXTERNAL_CLIS":
           json.dumps({"codex": [sys.executable, "-I", "-c", "raise AssertionError('not launched')"]})}
    if root_kind != "missing":
        env["LAVENDER_TASKS_ROOT"] = str(task if root_kind == "equal" else tmp_path / "other")
    cleanup = Mock()
    monkeypatch.setattr(external, "cleanup_cli_state", cleanup)
    report = await external.external_main(["codex", str(path)], write=lambda _: None, env=env)
    assert report.status == "failed" and "sandbox setup failed" in report.reason
    cleanup.assert_not_called()
    assert (state / "keep").read_text() == "keep"


@pytest.mark.skipif(os.name != "nt", reason="real Windows descendants and Job drain")
async def test_codex_state_lives_until_descendant_report_and_job_drain(tmp_path, monkeypatch):
    seed, task = tmp_path / "seed", tmp_path / "task"
    seed.mkdir()
    task.mkdir()
    (seed / "auth.json").write_text('{"fixture":true}')
    path = tmp_path / "ticket.json"
    path.write_text(ticket().model_dump_json())
    child = (
        "import os,pathlib,sys,time\n"
        "state=pathlib.Path(os.environ['CODEX_HOME'])\n"
        "deadline=time.monotonic()+60\n"
        "while not pathlib.Path('release-descendant').exists():\n"
        " assert time.monotonic()<deadline, 'test did not release descendant'\n"
        " assert (state/'auth.json').exists(), 'state removed before descendants finished'\n"
        " (state/'live').write_text('working')\n"
        " pathlib.Path('descendant-started').write_text('started')\n"
        " print('working',flush=True)\n"
        " time.sleep(.08)\n"
        "assert (state/'auth.json').exists(), 'state removed before final report'\n"
        "(state/'live').write_text('finished')\n"
        "pathlib.Path('descendant-finished').write_text('done')\n"
        "print('LAVENDER_REPORT {\"status\":\"delivered\",\"summary\":\"descendant finished\"}',flush=True)\n"
    )
    stub = tmp_path / "stub.py"
    stub.write_text("import pathlib,subprocess,sys,time\nsys.stdin.read()\n"
                    f"subprocess.Popen([sys.executable,'-I','-c',{child!r}])\n"
                    "deadline=time.monotonic()+30\n"
                    "while not pathlib.Path('descendant-started').exists():\n"
                    " assert time.monotonic()<deadline, 'descendant did not start'\n"
                    " time.sleep(.01)\n")
    monkeypatch.chdir(task)
    monkeypatch.setenv("LAVENDER_CODEX_SEED_HOME", str(seed))
    # Avoid venv launcher's Job ending the descendant when the CLI parent exits.
    monkeypatch.setattr(external, "sys", SimpleNamespace(executable=sys._base_executable))
    monkeypatch.setattr(processes, "sys", SimpleNamespace(executable=sys._base_executable))
    original_spawn, original_cleanup = external.spawn_process, external.cleanup_cli_state
    spawned, jobs, observed, cleaned = [], [], [], []
    async def record_spawn(*args, **kwargs):
        process = await original_spawn(*args, **kwargs)
        spawned.append(process)
        jobs.append(process._lavender_job)
        query = jobs[-1].active_processes
        def record_count():
            count = query()
            observed.append(count)
            return count
        jobs[-1].active_processes = record_count
        return process
    def cleanup(workspace):
        assert observed[-1] == 0
        assert (task / "descendant-finished").exists()
        cleaned.append(True)
        return original_cleanup(workspace)
    monkeypatch.setattr(external, "spawn_process", record_spawn)
    monkeypatch.setattr(external, "cleanup_cli_state", cleanup)
    running = asyncio.create_task(external.external_main(["codex", str(path)], write=lambda _: None, env={
        "LAVENDER_EXTERNAL_SANDBOX": "1", "LAVENDER_TASKS_ROOT": str(tmp_path),
        "LAVENDER_EXTERNAL_EXIT_IDLE_S": "30", "LAVENDER_EXTERNAL_CLIS":
        json.dumps({"codex": [sys._base_executable, "-I", str(stub)]}),
    }))
    try:
        # The descendant cannot finish before these observations, even if the
        # full suite delays the test coroutine. Idle timing is tested elsewhere.
        async with asyncio.timeout(45):
            while (not spawned or spawned[0].returncode is None
                   or not (task / "descendant-started").exists()):
                assert not running.done()
                await asyncio.sleep(.01)
        assert not running.done() and not cleaned
        assert spawned[0].returncode == 0
        assert jobs[0].active_processes() > 0
        assert (task / ".lavender-cli-tmp/codex/auth.json").exists()
        (task / "release-descendant").touch()
        report = await asyncio.wait_for(running, 30)
    finally:
        if not running.done():
            running.cancel()
        await asyncio.gather(running, return_exceptions=True)
    assert report.status == "delivered" and report.summary == "descendant finished", report
    assert cleaned and not (task / ".lavender-cli-tmp").exists()


async def test_core_does_not_clean_state_when_job_drain_fails(repo, tmp_path, monkeypatch):
    task = repo.add(Task(conversation_id="chat", goal="fixture"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal="fixture"))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id))
    runner = WorkerRunner(repo, tmp_path / "workspace")
    process = Mock()
    monkeypatch.setattr(worker_runner, "spawn_process", AsyncMock(return_value=process))
    monkeypatch.setattr(runner, "_read_process", AsyncMock(return_value=worker_runner._Outcome()))
    monkeypatch.setattr(runner, "_kill_tree", AsyncMock(side_effect=RuntimeError("Job drain failed")))
    cleanup = Mock()
    monkeypatch.setattr(worker_runner, "cleanup_cli_state", cleanup)
    with pytest.raises(RuntimeError, match="Job drain failed"):
        await runner._attempt(run, task, brief)
    cleanup.assert_not_called()


def test_redaction_preserves_protocol_fields_and_source_filenames():
    key = "sk-" + "a1" * 15
    raw = {"type": "report", "status": "delivered", "summary": f"sk-utils.py {key}",
           "artifacts": ["sk-utils.py", key + ".py", "Bearer fixture.txt"], "handoff_ref": key}
    result = json.loads(redact_line(json.dumps(raw)))
    assert result == {**raw, "summary": "sk-utils.py [REDACTED]"}
    assert redact("src/sk-utils.py and sk-utils.py") == "src/sk-utils.py and sk-utils.py"
    effect = {"type": "side_effect", "action": key, "resource_key": key, "details": {"token": key}}
    assert json.loads(redact_line(json.dumps(effect))) == {**effect, "details": {"token": "[REDACTED]"}}


async def test_artifact_filename_survives_cli_report_logs_and_card(repo, tmp_path, monkeypatch):
    stub = tmp_path / "cli.py"
    stub.write_text("import pathlib,sys,json\nsys.stdin.read()\n"
                    "pathlib.Path('sk-utils.py').write_text('fixture')\n"
                    "print('LAVENDER_REPORT '+json.dumps({'status':'delivered',"
                    "'summary':'Created sk-utils.py','artifacts':['sk-utils.py']}))\n")
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    monkeypatch.setenv("LAVENDER_EXTERNAL_CLIS", external_cli_config("fixture", sys.executable, str(stub)))
    task = repo.add(Task(conversation_id="chat", goal="fixture"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal="fixture",
                          context={"worker": {"kind": "external", "cli": "fixture"}}))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id))
    runner = WorkerRunner(repo, tmp_path / "workspace")
    assert (await runner.run(run)).status == "delivered"
    result, = repo.list(Result, task_id=task.id)
    assert result.artifacts == ["sk-utils.py"] and result.summary == "Created sk-utils.py"
    assert (runner.workspace / "tasks" / task.id / "drafts" / run.id / result.artifacts[0]).exists()
    card = next(e.payload["card"] for e in repo.events() if e.kind == "result.created")
    assert card["artifacts"] == result.artifacts
    log = runner.workspace / ".lavender/runs" / run.id / "stdout.txt"
    report = json.loads(log.read_text().splitlines()[-1])
    assert report["artifacts"] == result.artifacts
