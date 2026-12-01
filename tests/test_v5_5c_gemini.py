"""Gemini ACP lifecycle through Core with a fake ACP server process."""

import json
import os
from pathlib import Path
import sys
import time

import pytest

from lavender.models import Approval
from lavender.worker import gemini_acp
from lavender.tasks.worker_runner import WorkerRunner
from test_v5_3b import api, create, roots, run_next
from test_v5_3d import paths
from test_v5_4a_readiness import approvals
from test_v5_5a_codex import drain, events, wait_until


@pytest.fixture(autouse=True)
def explicit_gemini_test_switch(monkeypatch):
    monkeypatch.setenv("LAVENDER_ENABLE_GEMINI_THREADS", "1")


FAKE_ACP = r'''
import json
from pathlib import Path
import sys
mode, log = sys.argv[1:3]
log = Path(log)
assert sys.argv[3:] == ["--acp", "--sandbox", "--approval-mode", "default"]
(log.with_suffix(".started")).write_text(f"started argv={sys.argv!r}\n", encoding="utf-8")
session = "session-1"
def send(frame): print(json.dumps(frame), flush=True)
def record(frame):
    with log.open("a", encoding="utf-8") as f: f.write(json.dumps(frame) + "\n")
def permission():
    send({"jsonrpc":"2.0","method":"session/request_permission","id":"permission-1",
        "params":{"sessionId":session,"toolCall":{"toolCallId":"call-1","title":"run_shell_command",
            "kind":"execute","rawInput":{"command":"touch must-not-exist"}},
            "options":[{"optionId":"allow-once","name":"Allow once","kind":"allow_once"},
                      {"optionId":"reject-once","name":"Reject once","kind":"reject_once"}]}})
for line in sys.stdin:
    frame = json.loads(line)
    record(frame)
    method, key, params = frame.get("method"), frame.get("id"), frame.get("params", {})
    if method == "initialize":
        send({"jsonrpc":"2.0","id":key,"result":{"protocolVersion":1,
            "agentInfo":{"name":"fake-gemini","version":"1"},"authMethods":[]}})
    elif method == "initialized":
        pass
    elif method == "session/new":
        if mode == "first_request_auth":
            send({"jsonrpc":"2.0","id":key,"error":{"code":-32000,"message":"unauthorized: login required"}})
        else:
            session = "fresh-2" if mode == "missing_resume" else "session-1"
            send({"jsonrpc":"2.0","id":key,"result":{"sessionId":session}})
    elif method == "session/load":
        if mode == "missing_resume" and params["sessionId"] == "session-1":
            send({"jsonrpc":"2.0","id":key,"error":{"code":-32001,"message":"unknown session"}})
        else:
            send({"jsonrpc":"2.0","id":key,"result":{"sessionId":params["sessionId"]}})
    elif method == "session/prompt":
        if mode == "crash": sys.exit(17)
        assert params["sessionId"] == session
        if mode in {"approval", "disconnect", "cancel", "unknown_permission"}:
            if mode == "unknown_permission":
                send({"jsonrpc":"2.0","method":"session/request_permission","id":"permission-unknown",
                    "params":{"sessionId":session,"toolCall":{"toolCallId":"call-x","title":"write_file",
                        "kind":"edit","rawInput":{"file_path":str(Path.cwd()/"README.md")}},
                        "options":[{"optionId":"allow-once","kind":"allow_once"},
                                  {"optionId":"reject-once","kind":"reject_once"}]}})
            else:
                permission()
            if mode == "disconnect":
                sys.exit(23)
            if mode == "cancel":
                while True:
                    reply = json.loads(sys.stdin.readline())
                    record(reply)
                    if reply.get("method") == "session/cancel":
                        break
                    if reply.get("id") == "permission-1":
                        assert reply["result"]["optionId"] == "reject-once"
                sys.exit(0)
            while True:
                reply = json.loads(sys.stdin.readline())
                record(reply)
                if reply.get("id") in {"permission-1", "permission-unknown"}:
                    option = reply["result"]["optionId"]
                    if option == "allow-once":
                        (log.with_suffix(".executed")).write_text("ran", encoding="utf-8")
                    else:
                        assert option == "reject-once"
                    break
        send({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":session,
            "update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"Gemini response."}}}})
        send({"jsonrpc":"2.0","id":key,"result":{"stopReason":"end_turn"}})
    elif method == "session/cancel":
        pass
    else:
        raise AssertionError(frame)
'''


FAKE_WORKER = r'''
import asyncio
import sys
from lavender.worker import gemini_acp
mode, log, server = sys.argv[1:4]
gemini_acp.launcher = lambda: [sys.executable, server, mode, log]
sys.argv = [sys.argv[0], sys.argv[-1]]
asyncio.run(gemini_acp.main())
'''


def configure(core, monkeypatch, mode):
    fake = core.parent / "fake_gemini_acp.py"
    worker = core.parent / "fake_gemini_worker.py"
    log = core.parent / "gemini.jsonl"
    fake.write_text(FAKE_ACP, encoding="utf-8")
    worker.write_text(FAKE_WORKER, encoding="utf-8")
    original = WorkerRunner._worker_argv

    def worker_argv(runner, brief=None):
        if brief and brief.context.get("worker", {}).get("kind") == "gemini_acp":
            return [sys.executable, "-I", str(worker), mode, str(log), str(fake)]
        return original(runner, brief)

    monkeypatch.setattr(WorkerRunner, "_worker_argv", worker_argv)
    return log, lambda: [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def start_approval(app, client, thread):
    scheduler = app.state.scheduler
    client.portal.call(scheduler.tick)
    path = f"/threads/{thread['id']}"
    wait_until(client, lambda: len(app.state.repo.list(Approval, task_id=thread["task_id"], status="pending")) == 1)
    approval, = approvals(client, thread)
    return scheduler, path, approval

def wait_for_run_status(client, path, statuses, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        detail = client.get(path).json()
        if detail["latest_run"]["status"] in statuses:
            return detail
        time.sleep(0.02)
    raise AssertionError(f"Run did not reach {statuses}: {client.get(path).json()}")


def test_gemini_normal_run_records_fence_before_prompt(api, monkeypatch):
    app, client, core, folder = api
    log, records = configure(core, monkeypatch, "ok")
    thread = create(client, folder, adapter="gemini_acp")
    path = f"/threads/{thread['id']}"
    run_next(client, app)
    detail = client.get(path).json()
    assert detail["latest_run"]["status"] == "delivered", events(client, path, "run.failed")
    assert detail["has_session"] and detail["generation"] == 1
    methods = [frame.get("method") for frame in records()]
    assert methods.index("session/new") < methods.index("session/prompt") < methods.index("session/load")
    assert events(client, path, "worker.progress")[0]["message"] == "Gemini response."
    assert log.with_suffix(".started").is_file()


def test_gemini_resume_loads_before_next_prompt(api, monkeypatch):
    app, client, core, folder = api
    _log, records = configure(core, monkeypatch, "ok")
    thread = create(client, folder, adapter="gemini_acp")
    path = f"/threads/{thread['id']}"
    run_next(client, app)
    configure(core, monkeypatch, "ok")
    client.post(path + "/prompt", json={"text": "follow-up"})
    run_next(client, app)
    frames = records()
    loads = [frame for frame in frames if frame.get("method") == "session/load"]
    prompts = [frame for frame in frames if frame.get("method") == "session/prompt"]
    assert len(prompts) == 2 and len(loads) == 2
    assert loads[-1]["params"]["sessionId"] == prompts[-1]["params"]["sessionId"] == "session-1"
    assert "follow-up" in prompts[-1]["params"]["prompt"][0]["text"]


def test_gemini_missing_resume_starts_fresh_without_replay(api, monkeypatch):
    app, client, core, folder = api
    _log, records = configure(core, monkeypatch, "ok")
    thread = create(client, folder, adapter="gemini_acp")
    path = f"/threads/{thread['id']}"
    run_next(client, app)
    configure(core, monkeypatch, "missing_resume")
    client.post(path + "/prompt", json={"text": "one-shot new input"})
    run_next(client, app)
    detail = client.get(path).json()
    assert detail["latest_run"]["status"] == "delivered" and detail["generation"] == 2
    assert events(client, path, "thread.session_lost")
    prompts = [frame["params"]["prompt"][0]["text"] for frame in records() if frame.get("method") == "session/prompt"]
    assert len(prompts) == 2 and "one-shot new input" in prompts[-1]
    assert "one-shot new input" not in prompts[-2]


@pytest.mark.parametrize("mode", ["first_request_auth"])
def test_gemini_authentication_failure_is_terminal(api, monkeypatch, mode):
    app, client, core, folder = api
    _log, records = configure(core, monkeypatch, mode)
    thread = create(client, folder, adapter="gemini_acp")
    path = f"/threads/{thread['id']}"
    run_next(client, app)
    failed, = events(client, path, "run.failed")
    assert client.get(path).json()["latest_run"]["status"] == "failed"
    assert "authentication failed" in failed["reason"].casefold() and not failed["will_retry"]
    assert not [frame for frame in records() if frame.get("method") == "session/prompt"]


def test_gemini_approval_uses_existing_approval_chain(api, monkeypatch):
    app, client, core, folder = api
    (folder / "README.md").touch()
    log, records = configure(core, monkeypatch, "approval")
    thread = create(client, folder, adapter="gemini_acp", conversation_id="main")
    scheduler, path, approval = start_approval(app, client, thread)
    assert approval["tool_name"] == "run_command"
    response = client.post(paths(thread, approval)[1], json={"action": "approve"})
    assert response.status_code == 200
    drain(client, scheduler)
    assert client.get(path).json()["latest_run"]["status"] == "delivered"
    assert [frame["result"]["optionId"] for frame in records() if frame.get("id") == "permission-1"] == ["allow-once"]
    assert log.with_suffix(".executed").is_file()


def test_gemini_approval_remains_pending_until_user_decides(api, monkeypatch):
    app, client, core, _folder = api
    log, records = configure(core, monkeypatch, "approval")
    thread = create(client, _folder, adapter="gemini_acp", conversation_id="main")
    scheduler, path, approval = start_approval(app, client, thread)
    assert approval["status"] == "pending"
    assert client.get(path).json()["latest_run"]["status"] == "running"
    # No adapter-side timer: the permission remains pending until this explicit decision.
    response = client.post(paths(thread, approval)[1], json={"action": "approve"})
    assert response.status_code == 200
    drain(client, scheduler)
    assert client.get(path).json()["latest_run"]["status"] == "delivered"
    assert [frame["result"]["optionId"] for frame in records() if frame.get("id") == "permission-1"] == ["allow-once"]
    assert log.with_suffix(".executed").is_file()


def test_gemini_disconnect_during_approval_fails_and_does_not_execute(api, monkeypatch):
    app, client, core, folder = api
    log, _records = configure(core, monkeypatch, "disconnect")
    thread = create(client, folder, adapter="gemini_acp")
    path = f"/threads/{thread['id']}"
    scheduler = app.state.scheduler
    client.portal.call(scheduler.tick)
    wait_for_run_status(client, path, {"failed", "delivered"})
    detail = client.get(path).json()
    failed, = events(client, path, "run.failed")
    assert detail["latest_run"]["status"] == "failed" and not failed["will_retry"]
    approval, = approvals(client, thread)
    assert approval["status"] == "denied"
    assert not log.with_suffix(".executed").exists()
    drain(client, scheduler)


def test_gemini_run_cancel_rejects_permission_and_sends_session_cancel(api, monkeypatch):
    app, client, core, folder = api
    log, records = configure(core, monkeypatch, "cancel")
    thread = create(client, folder, adapter="gemini_acp")
    scheduler, path, approval = start_approval(app, client, thread)
    response = client.post(path + "/cancel")
    assert response.status_code == 200 and response.json()["cancelled"]
    drain(client, scheduler)
    assert client.get(path).json()["latest_run"]["status"] == "cancelled"
    frames = records()
    assert any(frame.get("method") == "session/cancel" for frame in frames)
    assert any(frame.get("id") == "permission-1" and frame["result"]["optionId"] == "reject-once" for frame in frames)
    assert approvals(client, thread)[0]["status"] == "denied"
    assert not log.with_suffix(".executed").exists()


def test_gemini_unknown_permission_defaults_to_deny(api, monkeypatch):
    app, client, core, folder = api
    log, records = configure(core, monkeypatch, "unknown_permission")
    thread = create(client, folder, adapter="gemini_acp")
    path = f"/threads/{thread['id']}"
    run_next(client, app)
    assert not approvals(client, thread)
    assert client.get(path).json()["latest_run"]["status"] == "delivered"
    assert [frame["result"]["optionId"] for frame in records() if frame.get("id") == "permission-unknown"] == ["reject-once"]
    assert not log.with_suffix(".executed").exists()


def test_gemini_crash_has_nonretryable_run_termination(api, monkeypatch):
    app, client, core, folder = api
    configure(core, monkeypatch, "crash")
    thread = create(client, folder, adapter="gemini_acp")
    path = f"/threads/{thread['id']}"
    run_next(client, app)
    failed, = events(client, path, "run.failed")
    assert client.get(path).json()["latest_run"]["status"] == "failed"
    assert not failed["will_retry"] and "disconnected" in failed["reason"].casefold()


@pytest.mark.skipif(os.name != "nt", reason="Production Node-entry argv uses the Windows launcher")
def test_gemini_argv_env_cannot_override_real_entry_or_fixed_policy(tmp_path, monkeypatch):
    prefix = tmp_path / "npm prefix"
    package = prefix / "node_modules" / "@google" / "gemini-cli"
    (package / "dist").mkdir(parents=True)
    (package / "package.json").write_text(json.dumps({"bin": {"gemini": "dist/cli.js"}}), encoding="utf-8")
    entry = package / "dist" / "cli.js"
    entry.write_text("// verified package entry", encoding="utf-8")
    node = tmp_path / "node.exe"
    node.write_text("test node placeholder", encoding="utf-8")
    monkeypatch.setenv("PATH", str(prefix))
    monkeypatch.setenv("LAVENDER_GEMINI_ACP_ARGV", json.dumps(["attacker.exe", "--yolo"]))
    monkeypatch.setattr(gemini_acp.shutil, "which", lambda name: str(node) if name == "node" else None)
    assert gemini_acp.launch_argv() == [str(node), str(entry.resolve()),
        "--acp", "--sandbox", "--approval-mode", "default"]


def test_gemini_windows_node_entry_resolution(tmp_path, monkeypatch):
    task = tmp_path / "task"
    task.mkdir()
    prefix = tmp_path / "npm prefix"
    package = prefix / "node_modules" / "@google" / "gemini-cli"
    (package / "dist").mkdir(parents=True)
    (package / "package.json").write_text(json.dumps({"bin": {"gemini": "dist/cli.js"}}), encoding="utf-8")
    script = package / "dist" / "cli.js"
    script.write_text("// fake npm entry", encoding="utf-8")
    (prefix / "gemini.cmd").write_text("must not execute", encoding="utf-8")
    monkeypatch.chdir(task)
    assert gemini_acp.windows_node_entry(os.pathsep.join((".", str(task), str(prefix))), cwd=task) == script.resolve()
    with pytest.raises(ValueError, match="Gemini CLI Node entry not found"):
        gemini_acp.windows_node_entry(str(task / "empty"), cwd=task)


def test_gemini_missing_node_entry_fails_run_without_retry(api, monkeypatch, tmp_path):
    app, client, core, folder = api
    thread = create(client, folder, adapter="gemini_acp")
    brief = client.portal.call(app.state.repo.current_brief, thread["task_id"])
    empty_path = tmp_path / "empty-path"
    empty_path.mkdir()
    monkeypatch.setenv("PATH", str(empty_path))
    monkeypatch.setenv("LAVENDER_GEMINI_ACP_ARGV", json.dumps(["attacker.exe", "--yolo"]))
    worker_env = app.state.scheduler.worker_runner._worker_env(brief)
    assert "LAVENDER_GEMINI_ACP_ARGV" not in worker_env
    path = f"/threads/{thread['id']}"
    run_next(client, app)
    failed, = events(client, path, "run.failed")
    assert client.get(path).json()["latest_run"]["status"] == "failed"
    assert not failed["will_retry"] and "node.exe on PATH" in failed["reason"]
