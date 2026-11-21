"""Rollback uses whole-entry moves after safe cleanup; protocol keys are scrubbed."""

import json
import os
from pathlib import Path
import shutil
import struct
import sys

import pytest

from lavender.models import Brief, Result, Run, SideEffect, Task
from lavender.redaction import redact_line
from lavender.tasks import runtime_state, snapshots
from lavender.tasks.worker_runner import WorkerRunner


@pytest.mark.skipif(os.name != "nt", reason="native Windows junction race")
@pytest.mark.parametrize("phase", ["before_open", "after_inspect", "before_move"])
def test_rollback_junction_swap_never_touches_outside(tmp_path, monkeypatch, phase):
    from lavender.tasks.sandbox import c, w

    task, snapshot, outside = (tmp_path / name for name in ("task", "snapshot", "outside"))
    task.mkdir()
    (task / "original.txt").write_text("original")
    snapshots.snapshot_directory(task, snapshot)
    (task / "original.txt").write_text("dirty")
    target = task / "new-directory"
    target.mkdir()
    (task / "nested/.lavender-cli-tmp").mkdir(parents=True)
    (task / "nested/.lavender-cli-tmp/auth.json").write_text("local fixture")
    (outside / ".lavender-cli-tmp").mkdir(parents=True)
    (outside / ".lavender-cli-tmp/auth.json").write_text("outside fixture")
    (outside / "sentinel.txt").write_text("untouched")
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
    move, iterdir = shutil.move, Path.iterdir

    def racing_open(parent, name, **kwargs):
        if phase == "before_open" and name == target.name and not changed:
            swap()
        return open_child(parent, name, **kwargs)

    def racing_inspect(handle):
        result = info(handle)
        if phase == "after_inspect" and remover.final_path(handle) == target and not changed:
            swap()
        return result

    def racing_move(source, destination):
        if phase == "before_move" and Path(source) == target:
            swap()
        return move(source, destination)

    def record_delete(handle, workspace, state_root):
        deleted.append(remover.final_path(handle))
        return delete(handle, workspace, state_root)

    def no_dirty_path_recursion(path):
        assert path == task or not path.is_relative_to(task), "rollback traversed a dirty path"
        return iterdir(path)

    monkeypatch.setattr(remover, "open_child", racing_open)
    monkeypatch.setattr(remover, "info", racing_inspect)
    monkeypatch.setattr(remover, "delete", record_delete)
    monkeypatch.setattr(runtime_state, "_WindowsStateRemover", lambda: remover)
    monkeypatch.setattr(shutil, "move", racing_move)
    monkeypatch.setattr(Path, "iterdir", no_dirty_path_recursion)
    failed = task / ".failed_runs/run"
    assert snapshots.rollback_directory(task, snapshot, failed)
    assert changed and deleted
    assert all(path.is_relative_to(task) for path in deleted)
    assert (failed / target.name).is_junction()
    assert not (failed / "nested/.lavender-cli-tmp").exists()
    assert (task / "original.txt").read_text() == "original"
    assert (failed / "original.txt").read_text() == "dirty"
    assert (outside / "sentinel.txt").read_text() == "untouched"
    assert (outside / ".lavender-cli-tmp/auth.json").read_text() == "outside fixture"
    assert sorted(p.relative_to(outside).as_posix() for p in outside.rglob("*")) == [
        ".lavender-cli-tmp", ".lavender-cli-tmp/auth.json", "sentinel.txt"]


@pytest.mark.parametrize("relative", ["a", "nested/a"])
@pytest.mark.parametrize("change", ["file_to_dir", "dir_to_file"])
def test_rollback_type_conflict_fails_without_wrong_restore(tmp_path, relative, change):
    task, snapshot = tmp_path / "task", tmp_path / "snapshot"
    path = task / relative
    path.parent.mkdir(parents=True)
    if change == "file_to_dir":
        path.write_text("original")
    else:
        path.mkdir()
    snapshots.snapshot_directory(task, snapshot)
    if change == "file_to_dir":
        path.unlink()
        (path / ".lavender-cli-tmp").mkdir(parents=True)
        (path / ".lavender-cli-tmp/auth.json").write_text("fixture")
    else:
        path.rmdir()
        path.write_text("dirty")
    failed = task / ".failed_runs/run"
    assert not snapshots.rollback_directory(task, snapshot, failed)
    assert not failed.exists()
    if change == "file_to_dir":
        assert path.is_dir() and not list(path.iterdir())
        assert (snapshot / relative).read_text() == "original"
    else:
        assert path.read_text() == "dirty"


def test_rollback_cleanup_failure_stops_before_archive(tmp_path, monkeypatch):
    task, snapshot = tmp_path / "task", tmp_path / "snapshot"
    task.mkdir()
    (task / "a").write_text("original")
    snapshots.snapshot_directory(task, snapshot)
    (task / "a").write_text("dirty")
    monkeypatch.setattr(snapshots, "cleanup_cli_state", lambda _: False)
    failed = task / ".failed_runs/run"
    assert not snapshots.rollback_directory(task, snapshot, failed)
    assert not failed.exists() and (task / "a").read_text() == "dirty"


def test_rollback_restore_conflict_returns_incomplete(tmp_path, monkeypatch):
    task, snapshot = tmp_path / "task", tmp_path / "snapshot"
    task.mkdir()
    (task / "a").write_text("original")
    snapshots.snapshot_directory(task, snapshot)
    move = shutil.move

    def leave_conflict(source, destination):
        result = move(source, destination)
        Path(source).mkdir()
        return result

    monkeypatch.setattr(shutil, "move", leave_conflict)
    assert not snapshots.rollback_directory(task, snapshot, task / ".failed_runs/run")
    assert not (task / "a/a").exists()


def test_rollback_workspace_replaced_by_file_is_incomplete(tmp_path):
    task, snapshot = tmp_path / "task", tmp_path / "snapshot"
    task.mkdir()
    snapshots.snapshot_directory(task, snapshot)
    task.rmdir()
    task.write_text("dirty")
    assert not snapshots.rollback_directory(task, snapshot, task / ".failed_runs/run")
    assert task.read_text() == "dirty"


async def test_core_stops_retry_after_incomplete_rollback(repo, tmp_path):
    stub = tmp_path / "worker.py"
    stub.write_text("import pathlib,json\n"
                    "p=pathlib.Path('a');p.unlink();p.mkdir()\n"
                    "print(json.dumps({'type':'report','status':'failed','reason':'fixture'}))\n")
    task = repo.add(Task(conversation_id="chat", goal="fixture"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal="fixture"))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id))
    runner = WorkerRunner(repo, tmp_path / "workspace", worker_argv=[sys.executable, str(stub)])
    workdir = runner.workspace / "tasks" / task.id
    workdir.mkdir(parents=True)
    (workdir / "a").write_text("original")
    assert (await runner.run(run)).status == "failed"
    assert len(repo.list(Run, task_id=task.id)) == 1
    failure, = [event.payload for event in repo.events() if event.kind == "run.failed"]
    assert "rollback incomplete" in failure["reason"]
    assert not failure["retryable"] and not failure["will_retry"]
    assert repo.get(Task, task.id).status == "waiting_user"


@pytest.mark.parametrize("prefix", ["", "LAVENDER_REPORT "])
def test_nested_credential_keys_preserve_protocol_paths(prefix):
    credentials = {key: "fixture-private" for key in [
        "token", "Access_Token", "REFRESH_TOKEN", "api_key", "apikey", "Secret",
        "PASSWORD", "Authorization", "cOoKiE"]}
    path = "sk-" + "a1" * 15 + ".py"
    value = {"type": "side_effect", "action": "write", "resource_key": path,
             "details": {"path": path, "nested": [credentials], "token_count": 7},
             "artifacts": [path, "sk-utils.py", "Bearer fixture.txt"],
             "summary": "sk-utils.py Bearer fixture-private"}
    output = redact_line(prefix + json.dumps(value))
    assert output.startswith(prefix)
    result = json.loads(output[len(prefix):])
    assert result == {**value, "summary": "sk-utils.py Bearer [REDACTED]",
                      "details": {**value["details"], "nested": [dict.fromkeys(credentials, "[REDACTED]")]}}
    assert "fixture-private" not in output


async def test_side_effect_credentials_redacted_in_storage_logs_and_events(repo, tmp_path):
    artifact = "sk-" + "a1" * 15 + ".py"
    details = {"path": artifact, "access_token": "fixture-private-access",
               "nested": [{"Authorization": "fixture-private-auth", "cookie": "fixture-private-cookie"}]}
    effect = {"type": "side_effect", "action": "write", "resource_key": artifact, "details": details}
    report = {"type": "report", "status": "delivered", "summary": "done", "artifacts": [artifact]}
    stub = tmp_path / "worker.py"
    stub.write_text("import pathlib\n" + f"pathlib.Path({artifact!r}).write_text('fixture')\n"
                    + f"print({json.dumps(effect)!r},flush=True)\nprint({json.dumps(report)!r},flush=True)\n")
    task = repo.add(Task(conversation_id="chat", goal="fixture"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal="fixture"))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id))
    runner = WorkerRunner(repo, tmp_path / "workspace", worker_argv=[sys.executable, str(stub)])
    assert (await runner.run(run)).status == "delivered"
    expected = {"path": artifact, "access_token": "[REDACTED]",
                "nested": [{"Authorization": "[REDACTED]", "cookie": "[REDACTED]"}]}
    stored, = repo.list(SideEffect, run_id=run.id)
    assert stored.details == expected and stored.resource_key == artifact
    events = repo.events()
    event, = [e for e in events if e.kind == "worker.side_effect"]
    assert event.payload["details"] == expected
    assert "fixture-private" not in json.dumps([e.payload for e in events])
    log = (runner.workspace / ".lavender/runs" / run.id / "stdout.txt").read_text()
    assert "fixture-private" not in log
    effect_log, report_log = [json.loads(line) for line in log.splitlines()]
    assert effect_log["details"] == expected and report_log["artifacts"] == [artifact]
    result, = repo.list(Result, task_id=task.id)
    assert result.artifacts == [artifact]
    card = next(e.payload["card"] for e in events if e.kind == "result.created")
    assert card["artifacts"] == [artifact]
    assert (runner.workspace / "tasks" / task.id / "drafts" / run.id / artifact).read_text() == "fixture"
