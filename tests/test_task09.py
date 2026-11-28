import asyncio
import json
import os
from pathlib import Path
import shutil
import sys
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest

from lavender.memory import MemoryStore
from lavender.memory.dreaming import Dreamer
from lavender.model import ChatResponse, FakeModelClient, ToolCall
from lavender.models import DeliveredReport
from lavender.server import create_app
from lavender.tasks.snapshots import rollback_directory, snapshot_directory
from lavender.worker import external
from test_external import ticket


@pytest.mark.parametrize("sandbox,override", [(False, False), (True, False), (True, True), (True, "same")])
async def test_codex_bypass_only_with_windows_sandbox(tmp_path, monkeypatch, sandbox, override):
    path = tmp_path / "ticket.json"
    path.write_text(ticket().model_dump_json(), encoding="utf-8")
    monkeypatch.setattr(external, "resolve", lambda argv: list(argv))
    run = AsyncMock(return_value=DeliveredReport(summary="done"))
    monkeypatch.setattr(external, "run_cli", run)
    env = {"LAVENDER_EXTERNAL_SANDBOX": str(int(sandbox))}
    if override:
        custom = external.DEFAULT_CLIS["codex"] if override == "same" else ["custom-codex", "exec", "-"]
        env["LAVENDER_EXTERNAL_CLIS"] = json.dumps({"codex": custom})
    await external.external_main(["codex", str(path)], write=lambda _: None, env=env)
    argv = run.call_args.args[0]
    assert ("--dangerously-bypass-approvals-and-sandbox" in argv) == (
        sandbox and os.name == "nt" and not override)
    if override:
        assert argv[-len(custom):] == custom
    assert run.call_args.kwargs["sandbox"] == sandbox


@pytest.mark.skipif(os.name != "nt", reason="Windows Low IL state helper")
@pytest.mark.parametrize("exit_code", [0, 7])
async def test_codex_seed_copy_runs_inside_sandbox(tmp_path, monkeypatch, exit_code):
    seed = tmp_path / "seed"
    seed.mkdir()
    original = {'config.toml': 'model = "fixture"\n', 'auth.json': '{"fixture": true}'}
    for name, content in original.items():
        (seed / name).write_text(content, encoding="utf-8")
    tasks = tmp_path / "tasks"
    task = tasks / "test"
    task.mkdir(parents=True)
    stub = tmp_path / "stub.py"
    stub.write_text(
        "import os, pathlib, sys\nsys.stdin.read()\n"
        "root=pathlib.Path(os.environ['CODEX_HOME'])\n"
        "assert root == pathlib.Path.cwd()/'.lavender-cli-tmp'/'codex'\n"
        "assert (root/'auth.json').exists()\n"
        "(root/'state').write_text('local')\n"
        f"try: pathlib.Path({str(seed / 'config.toml')!r}).write_text('changed')\n"
        "except PermissionError: pass\n"
        "else: raise AssertionError('seed was writable')\n"
        "pathlib.Path('hello.txt').write_text('hi')\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8")
    path = tmp_path / "ticket.json"
    path.write_text(ticket().model_dump_json(), encoding="utf-8")
    monkeypatch.setenv("LAVENDER_CODEX_SEED_HOME", str(seed))
    monkeypatch.chdir(task)
    report = await asyncio.wait_for(external.external_main(["codex", str(path)], write=lambda _: None, env={
        "LAVENDER_EXTERNAL_SANDBOX": "1", "LAVENDER_TASKS_ROOT": str(tasks),
        "LAVENDER_EXTERNAL_CLIS": json.dumps({"codex": [sys.executable, "-I", str(stub)]}),
    }), 20)
    assert report.status == ("delivered" if exit_code == 0 else "failed"), report
    assert (task / "hello.txt").read_text() == "hi"
    assert not (task / ".lavender-cli-tmp").exists()
    assert {name: (seed / name).read_text() for name in original} == original


def test_cli_state_stays_out_of_snapshot_and_rollback(tmp_path):
    task, snapshot = tmp_path / "task", tmp_path / "snapshot"
    state = task / ".lavender-cli-tmp" / "codex"
    state.mkdir(parents=True)
    (state / "auth.json").write_text("fixture")
    (task / "result.txt").write_text("before")
    snapshot_directory(task, snapshot)
    assert not (snapshot / ".lavender-cli-tmp").exists()
    (task / "result.txt").write_text("after")
    failed = task / ".failed_runs" / "run"
    assert rollback_directory(task, snapshot, failed)
    assert (task / "result.txt").read_text() == "before"
    assert (failed / "result.txt").read_text() == "after"
    assert not state.exists()
    assert not (failed / ".lavender-cli-tmp").exists()


def submit(profile):
    return ChatResponse(tool_calls=[ToolCall(name="submit_memory", arguments={"profile": profile})])


def test_dreaming_and_profile_undo_api_without_inbox_memory(tmp_path, monkeypatch):
    # This suite also runs where git exists; do not create commits for this test.
    original_which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name: None if name == "git" else original_which(name))
    first, second = '- 「I like tea」\n', '- 「I like coffee」\n'
    app = create_app(tmp_path / "db.sqlite", FakeModelClient([submit(first), submit(second)]), workspace=tmp_path)
    with TestClient(app) as client:
        client.portal.call(app.state.router.close)
        assert client.post("/memory/profile/revert").status_code == 422
        assert client.post("/memory/profile/revert", json={}).status_code == 422
        assert client.post("/memory/profile/revert", json={"event_id": 1}).status_code == 409
        memory = app.state.dreamer.memory
        for phrase in ["I like tea", "I like coffee"]:
            assert client.post("/messages", json={"conversation_id": "chat", "content": phrase}).status_code == 202
            assert client.post("/memory/dream").status_code == 200
        inbox = client.get("/inbox").json()
        changes = [e for e in client.get("/events").json()["events"] if e["kind"] == "memory.profile_changed"]
        older, latest = changes
        assert client.portal.call(app.state.dreamer.profile_revert_event_id) == latest["id"]
        assert inbox == {"tasks": [], "external_events": []}  # Memory stays out of both sections.
        watermark = memory.watermark()
        index = memory.index()
        assert client.post("/memory/profile/revert", json={"event_id": older["id"]}).status_code == 409
        response = client.post("/memory/profile/revert", json={"event_id": latest["id"]})
        assert response.status_code == 200
        event = response.json()
        assert event["trust"] == "user_typed" and event["payload"]["change_event_id"] == latest["id"]
        assert memory.profile() == first
        assert memory.watermark() == watermark and memory.index() == index
        assert client.post("/memory/profile/revert", json={"event_id": latest["id"]}).status_code == 409
        assert client.portal.call(app.state.dreamer.profile_revert_event_id) == older["id"]
        assert client.post("/memory/profile/revert", json={"event_id": older["id"]}).status_code == 200
        assert memory.profile() == ""
        assert client.post("/memory/profile/revert", json={"event_id": older["id"]}).status_code == 409
        assert client.get("/inbox").json() == {"tasks": [], "external_events": []}
        assert client.get("/events").json()["events"][-1]["kind"] == "memory.profile_reverted"


@pytest.mark.parametrize("failure", ["external_edit", "write_error"])
async def test_profile_revert_preserves_uncommitted_changes(repo, tmp_path, monkeypatch, failure):
    memory = MemoryStore(tmp_path / "mem")
    memory.root.mkdir()
    path = memory.root / "PROFILE.md"
    path.write_text("after", encoding="utf-8")
    change = repo.append_event("dreaming", "memory.profile_changed", {"before": "before", "after": "after"})
    dreamer = Dreamer(repo, FakeModelClient([]), memory)
    if failure == "external_edit":
        path.write_text("manual", encoding="utf-8")
        assert dreamer.profile_revert_event_id() is None
        with pytest.raises(ValueError, match="edited"):
            await dreamer.revert_profile(change.id)
        assert memory.profile() == "manual"
    else:
        original_replace = Path.replace
        def replace(source, target):
            if source.name.startswith("new-"):
                raise OSError("write denied")
            return original_replace(source, target)
        monkeypatch.setattr(Path, "replace", replace)
        with pytest.raises(OSError, match="write denied"):
            await dreamer.revert_profile(change.id)
        assert memory.profile() == "after"
    assert not any(e.kind == "memory.profile_reverted" for e in repo.events())
