"""Codex thread lifecycle exercised through real subprocess pipes and Core routes."""

import asyncio
from datetime import timedelta
import json
import os
import sys
from unittest.mock import patch

import pytest

from lavender.models import Approval
from lavender.models.common import utcnow
from lavender.tasks import Scheduler, WorkerRunner, runtime_probe
from lavender.worker import codex_app_server
from test_v5_3b import api, create, local_app, roots, run_next
from test_v5_3d import propose, submit
from test_v5_4a_readiness import approvals, assert_receipt, paths, post, run_ids


FAKE_CODEX = r'''
import json
from pathlib import Path
import sys
import time

mode, log = sys.argv[1:]
cwd = Path.cwd().resolve()
thread, turn = "session-1", "turn-1"
policy = {"granular": {"rules": True, "sandbox_approval": False,
                       "mcp_elicitations": False, "request_permissions": True,
                       "skill_approval": False}}
sandbox = {"type": "readOnly", "networkAccess": False}

def send(**frame):
    print(json.dumps(frame), flush=True)

def done(status="completed"):
    item = {"type": "agentMessage", "id": "item-1", "text": "Final Codex summary"}
    send(method="item/completed", params={"threadId": thread, "turnId": turn, "item": item, "completedAtMs": 0})
    send(method="turn/completed", params={"threadId": thread, "turn": {
        "id": turn, "items": [], "status": status, "error": None}})

for line in sys.stdin:
    frame = json.loads(line)
    with open(log, "a", encoding="utf-8") as stream:
        stream.write(json.dumps(frame) + "\n")
    method, key = frame.get("method"), frame.get("id")
    p = frame.get("params", {})
    if method == "initialize":
        assert p["capabilities"]["experimentalApi"] is True
        send(id=key, result={"userAgent": "fake", "codexHome": str(cwd),
                             "platformFamily": "test", "platformOs": sys.platform})
    elif method == "initialized":
        continue
    elif method in {"thread/start", "thread/resume"}:
        assert p["sandbox"] == "read-only" and Path(p["cwd"]).resolve() == cwd
        assert p["approvalPolicy"] == policy and p["approvalsReviewer"] == "user"
        assert method == "thread/start" or (p["threadId"] == thread and p["excludeTurns"])
        send(id=key, result={"thread": {"id": thread}, "cwd": str(cwd), "sandbox": sandbox,
                             "approvalPolicy": policy, "approvalsReviewer": "user"})
    elif method == "turn/start":
        assert p["threadId"] == thread and p["sandboxPolicy"] == sandbox
        assert p["approvalPolicy"] == policy and p["approvalsReviewer"] == "user"
        if mode == "disconnect":
            sys.exit(0)  # accepted input, but reply never reaches the bridge
        send(id=key, result={"turn": {"id": turn, "items": [], "status": "inProgress", "error": None}})
        if mode == "abnormal":
            sys.exit(17)
        send(method="item/agentMessage/delta", params={"threadId": thread, "turnId": turn,
                                                      "itemId": "item-1", "delta": "Streamed text"})
        if mode in {"ok", "command"}:
            send(method="thread/tokenUsage/updated", params={"threadId": "unrelated", "turnId": turn,
                 "tokenUsage": {"last": {"inputTokens": 999, "cachedInputTokens": 0, "outputTokens": 99}}})
            send(method="thread/tokenUsage/updated", params={"threadId": thread, "turnId": turn,
                 "tokenUsage": {"last": {"inputTokens": 12, "cachedInputTokens": 2, "outputTokens": 3}}})
        if mode in {"command", "resolved"}:
            send(id="ask", method="item/commandExecution/requestApproval", params={
                "threadId": thread, "turnId": turn, "itemId": "cmd-1", "cwd": str(cwd), "startedAtMs": 0,
                "command": "echo hello", "availableDecisions": ["accept", "decline"]})
            if mode == "resolved":
                send(id=77, method="item/commandExecution/requestApproval", params={
                    "threadId": thread, "turnId": turn, "itemId": "cmd-2", "cwd": str(cwd), "startedAtMs": 0,
                    "command": "echo other", "availableDecisions": ["accept", "decline"]})
                gate = Path(log).with_suffix(".resolve")
                deadline = time.monotonic() + 20
                while not gate.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                assert gate.exists()
                send(method="serverRequest/resolved", params={"threadId": "other", "requestId": 77})
                send(method="serverRequest/resolved", params={"threadId": thread, "requestId": "77"})
                send(method="serverRequest/resolved", params={"threadId": thread, "requestId": "ask"})
        elif mode == "permission":
            send(id="ask", method="item/permissions/requestApproval", params={
                "threadId": thread, "turnId": turn, "itemId": "perm-1", "cwd": str(cwd), "startedAtMs": 0,
                "permissions": {"fileSystem": {"read": [str(Path(cwd) / "README.md")]}}})
        elif mode == "ok":
            done()
    elif method == "turn/steer":
        assert p["expectedTurnId"] == turn and p["threadId"] == thread
        if mode == "steer-rejected":
            send(id=key, error={"code": -32601, "message": "unknown method"})
        else:
            send(id=key, result={"turnId": turn})
            done()
    elif method == "turn/interrupt":
        assert p == {"threadId": thread, "turnId": turn}
        send(id=key, result={})
        done("interrupted")
    elif key == 77 or (key == "ask" and mode != "resolved"):
        done()
    else:
        raise AssertionError(frame)
'''


def configure(core, monkeypatch, mode):
    fake, log = core.parent / "fake_codex.py", core.parent / "codex.jsonl"
    fake.write_text(FAKE_CODEX, encoding="utf-8")
    bridge = core.parent / "bridge_codex.py"
    command = [sys.executable, str(fake), mode, str(log)]
    bridge.write_text("import asyncio\nfrom lavender.worker import codex_app_server\n"
                      f"codex_app_server.argv = lambda: {command!r}\n"
                      "asyncio.run(codex_app_server.main())\n", encoding="utf-8")
    original = WorkerRunner._worker_argv

    def argv(runner, brief=None):
        if brief and brief.context.get("worker", {}).get("kind") == "codex_app_server":
            return [sys.executable, "-I", str(bridge)]
        return original(runner, brief)

    monkeypatch.setattr(WorkerRunner, "_worker_argv", argv)
    monkeypatch.setattr(runtime_probe, "runtime_available", lambda _: True)
    return lambda: [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def events(client, path, kind):
    response = client.get(path + "/events")
    assert response.status_code == 200, response.text
    return [e["payload"] for e in response.json()["events"] if e["kind"] == kind]


def wait_until(client, predicate):
    async def wait():
        async with asyncio.timeout(20):
            while not predicate():
                await asyncio.sleep(0.02)
    client.portal.call(wait)


def drain(client, scheduler):
    async def wait():
        await asyncio.wait_for(scheduler.drain(), 20)
    client.portal.call(wait)
    assert scheduler.last_error is None


def test_codex_normal_turn(api, monkeypatch):
    app, client, core, folder = api
    records = configure(core, monkeypatch, "ok")
    thread = create(client, folder, adapter="codex_app_server", model="gpt-fixture", reasoning_effort="medium")
    path = f"/threads/{thread['id']}"
    run_next(client, app)
    detail = client.get(path).json()
    assert detail["adapter"] == "codex_app_server" and detail["generation"] == 1, events(client, path, "run.failed")
    assert detail["latest_run"]["status"] == "delivered" and not detail["active"]
    assert detail["capabilities"]["supports_steer"] == "live" and detail["state"] == "done_unread"
    assert client.get(path + "/usage").json() == {"input_tokens": 12, "cached_tokens": 2, "output_tokens": 3,
                                                   "cost_usd": None, "observed_runs": 1,
                                                   "unobserved_runs": 0, "unpriced_runs": 1}
    assert client.get(path + "/history?final_only=true").json()["state"] == "idle"
    assert [r.get("method") for r in records()] == ["initialize", "initialized", "thread/start", "turn/start"]
    assert records()[-1]["params"]["model"] == "gpt-fixture"
    assert records()[-1]["params"]["effort"] == "medium"
    assert events(client, path, "worker.progress")[0]["message"] == "Streamed text"
    summary, = events(client, path, "thread.turn_summary")
    assert summary["summary"] == "Final Codex summary"


@pytest.mark.parametrize("rejected", [False, True])
def test_codex_live_steer_is_bound_to_turn_and_never_retried(api, monkeypatch, rejected):
    app, client, core, folder = api
    records = configure(core, monkeypatch, "steer-rejected" if rejected else "steer")
    thread = create(client, folder, adapter="codex_app_server")
    path = f"/threads/{thread['id']}"
    runner, scheduler = app.state.scheduler.worker_runner, app.state.scheduler
    client.portal.call(scheduler.tick)
    wait_until(client, lambda: (control := runner._thread_controls.get(thread["task_id"])) is not None
               and control.accepting_steers)
    assert client.get(path).json()["state"] == "working"
    response = client.post(path + "/prompt", json={"text": "Current turn only", "mode": "steer"})
    assert response.json() == {"mode": "queued_steer", "run_id": thread["latest_run"]["id"]}
    wait_until(client, lambda: any(e.kind == "thread.steer_result" for e in app.state.repo.events()))
    if rejected:
        assert client.post(path + "/cancel").json()["cancelled"]
    drain(client, scheduler)
    [steer] = [f["params"] for f in records() if f.get("method") == "turn/steer"]
    assert steer["threadId"] == "session-1" and steer["expectedTurnId"] == "turn-1"
    [item] = steer["input"]
    assert item["type"] == "text"
    assert item["text"].startswith("Direct thread instructions from user or R")
    assert json.loads(item["text"].splitlines()[-1]) == [{"speaker": "user", "text": "Current turn only"}]
    [result] = events(client, path, "thread.steer_result")
    assert result["accepted"] is not rejected
    assert run_ids(app, client, thread["task_id"]) == [thread["latest_run"]["id"]]
    assert any(item["text"] == "Current turn only" and item["speaker"] == "user"
               for item in client.get(path + "/history").json()["entries"])


def test_codex_queued_turn_reads_updated_settings_after_user_approval(api, monkeypatch):
    app, client, core, folder = api
    records = configure(core, monkeypatch, "command")
    thread = create(client, folder, adapter="codex_app_server", model="first", reasoning_effort="low")
    path = f"/threads/{thread['id']}"
    scheduler = app.state.scheduler
    client.portal.call(scheduler.tick)
    wait_until(client, lambda: app.state.repo.thread_statuses(thread["id"])[0]["pending_approvals"])
    first, = approvals(client, thread)
    assert first["user_only"] and client.get(path).json()["state"] == "needs_you"
    queued = client.post(path + "/prompt", json={"text": "Queue this", "mode": "queue"}).json()
    assert queued["mode"] == "queued_run" and queued["run_id"] != thread["latest_run"]["id"]
    assert client.patch(path + "/settings", json={"model": "second", "reasoning_effort": "high"}).status_code == 200
    assert [frame["params"]["model"] for frame in records() if frame.get("method") == "turn/start"] == ["first"]
    assert submit(app, client, first)["refused"]
    assert client.post(paths(thread, first)[0], json={"action": "approve"}).status_code == 200
    async def next_started():
        async with asyncio.timeout(20):
            while sum(approval.status == "pending" for approval in app.state.repo.list(Approval, task_id=thread["task_id"])) == 0:
                scheduler.tick()
                await asyncio.sleep(0.05)
    client.portal.call(next_started)
    second, = [a for a in approvals(client, thread) if a["status"] == "pending"]
    assert client.post(paths(thread, second)[0], json={"action": "approve"}).status_code == 200
    drain(client, scheduler)
    starts = [frame["params"] for frame in records() if frame.get("method") == "turn/start"]
    assert [(start["model"], start["effort"]) for start in starts] == [("first", "low"), ("second", "high")]
    assert "Queue this" not in starts[0]["input"][0]["text"] and "Queue this" in starts[1]["input"][0]["text"]
    assert client.get(path).json()["state"] == "done_unread"
    assert [e["state"] for e in events(client, path, "thread.state_changed")] == ["needs_you", "needs_you", "done_unread"]


@pytest.mark.parametrize("action, decision", [("approve", "accept"), ("reject", "decline"), ("proxy", None)])
def test_codex_decision_reaches_only_owning_turn(api, monkeypatch, action, decision):
    app, client, core, folder = api
    (folder / "README.md").write_text("test", encoding="utf-8")
    records = configure(core, monkeypatch, "permission" if action == "proxy" else "command")
    thread = create(client, folder, adapter="codex_app_server", conversation_id="main")
    scheduler = app.state.scheduler
    client.portal.call(scheduler.tick)
    wait_until(client, lambda: app.state.repo.thread_statuses(thread["id"])[0]["pending_approvals"])
    pending, = approvals(client, thread)
    quote = confirmation = None
    if action == "proxy":
        assert propose(app, client, pending)["proposed"]
        quote = "好"
        confirmation = post(client, quote, "main")
        assert submit(app, client, pending)["submitted"]
        expected = {"permissions": {"fileSystem": {"read": [str(folder / "README.md")]}}, "scope": "turn"}
    else:
        response = client.post(paths(thread, pending)[1], json={"action": action})
        assert response.status_code == 200, response.text
        expected = {"decision": decision}
    drain(client, scheduler)
    assert [r["result"] for r in records() if r.get("id") == "ask"] == [expected]
    assert_receipt(client, thread, pending, who="router_on_behalf" if action == "proxy" else "user",
                   status="denied" if action == "reject" else "approved", quote=quote,
                   confirmation=confirmation, resume=False)
    assert run_ids(app, client, thread["task_id"]) == [thread["latest_run"]["id"]]
    assert client.get(f"/threads/{thread['id']}").json()["latest_run"]["status"] == "delivered"


def test_codex_disconnect_restart_does_not_replay_submission(roots, monkeypatch):
    core, folder = roots
    records = configure(core, monkeypatch, "disconnect")
    app, client = local_app(core)
    with patch.object(Scheduler, "start"), client:
        thread = create(client, folder, adapter="codex_app_server")
        path = f"/threads/{thread['id']}"
        original_run = thread["latest_run"]["id"]
        # First submit a successful turn, then lose the reply to an explicit follow-up.
        configure(core, monkeypatch, "ok")
        run_next(client, app)
        configure(core, monkeypatch, "disconnect")
        reply = client.post(path + "/prompt", json={"text": "do not replay this"})
        assert reply.status_code == 200, reply.text
        lost_run = reply.json()["run_id"]
        run_next(client, app)
        assert client.get(path).json()["latest_run"]["status"] == "failed"
    configure(core, monkeypatch, "ok")
    app, client = local_app(core)
    with patch.object(Scheduler, "start"), client:
        run_next(client, app)
        assert run_ids(app, client, thread["task_id"]) == [original_run, lost_run]
        reply = client.post(path + "/prompt", json={"text": "new explicit continuation"})
        assert reply.status_code == 200, reply.text
        run_next(client, app)
        detail = client.get(path).json()
        assert detail["latest_run"]["status"] == "delivered" and detail["generation"] == 1
        assert len(events(client, path, "thread.turn_summary")) == 3
    frames = records()
    prompts = [r["params"]["input"][0]["text"] for r in frames if r.get("method") == "turn/start"]
    assert len(prompts) == 3 and "do not replay this" in prompts[1]
    assert "new explicit continuation" in prompts[2] and "do not replay this" not in prompts[2]
    assert [r["params"]["threadId"] for r in frames if r.get("method") == "thread/resume"] == ["session-1"] * 2


def test_codex_abnormal_exit_reports_reason(api, monkeypatch):
    app, client, core, folder = api
    configure(core, monkeypatch, "abnormal")
    thread = create(client, folder, adapter="codex_app_server")
    path = f"/threads/{thread['id']}"
    run_next(client, app)
    assert client.get(path).json()["latest_run"]["status"] == "failed"
    failed, = events(client, path, "run.failed")
    assert "Codex app-server disconnected (exit 17)" in failed["reason"]
    assert failed["will_retry"] is False
    summary, = events(client, path, "thread.turn_summary")
    assert summary["run_id"] == failed["run_id"] and "exit 17" in summary["summary"]


def test_codex_interrupt_closes_pending_approval(api, monkeypatch):
    app, client, core, folder = api
    records = configure(core, monkeypatch, "command")
    thread = create(client, folder, adapter="codex_app_server")
    path = f"/threads/{thread['id']}"
    client.portal.call(app.state.scheduler.tick)
    wait_until(client, lambda: app.state.repo.thread_statuses(thread["id"])[0]["pending_approvals"])
    pending, = approvals(client, thread)
    response = client.post(path + "/cancel")
    assert response.status_code == 200 and response.json()["cancelled"]
    assert client.get(path).json()["latest_run"]["status"] == "cancelled"
    closed, = approvals(client, thread)
    assert closed["status"] == "denied" and not closed["resume_run_id"]
    assert client.post(paths(thread, pending)[1], json={"action": "approve"}).status_code == 409
    frames = records()
    assert sum(r.get("method") == "turn/interrupt" for r in frames) == 1
    assert not any(r.get("id") == "ask" for r in frames)


def test_codex_expired_run_with_unknown_owner_blocks_new_prompt(api):
    app, client, _, folder = api
    thread = create(client, folder, adapter="codex_app_server")
    path = f"/threads/{thread['id']}"
    run_id = thread["latest_run"]["id"]
    now = utcnow()
    client.portal.call(app.state.repo.start_run, run_id, now - timedelta(seconds=1))
    client.portal.call(app.state.scheduler.tick, now)
    assert client.get(path).json()["latest_run"]["status"] == "failed"
    summary, = events(client, path, "thread.turn_summary")
    assert "Codex process ownership unconfirmed" in summary["summary"]
    assert client.post(path + "/prompt", json={"text": "do not start"}).status_code == 409
    assert run_ids(app, client, thread["task_id"]) == [run_id]


@pytest.mark.parametrize("nested", [True, False], ids=["nested", "hoisted"])
def test_codex_windows_npm_native_discovery(tmp_path, monkeypatch, nested):
    cwd = tmp_path / "task"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    (cwd / "codex.exe").touch()  # task-local binaries and relative PATH entries are not trusted
    prefix = tmp_path / "npm prefix"
    scope = prefix / "node_modules" / "@openai"
    package = scope / "codex"
    (package / "bin").mkdir(parents=True)
    (package / "bin" / "codex.js").touch()
    (prefix / "codex.cmd").write_text("not executed", encoding="utf-8")
    path = os.pathsep.join((".", str(cwd), f'"{prefix}"'))
    with pytest.raises(ValueError, match="expected codex.exe on PATH or in the @openai/codex"):
        codex_app_server.windows_executable(path, "AMD64")
    root = package / "node_modules" / "@openai" if nested else scope
    binary = root / "codex-win32-x64" / "vendor" / "x86_64-pc-windows-msvc" / "bin" / "codex.exe"
    binary.parent.mkdir(parents=True)
    binary.touch()
    assert codex_app_server.windows_executable(path, "AMD64") == str(binary.resolve())
    if os.name == "nt":
        monkeypatch.setenv("LAVENDER_CODEX_APP_SERVER_ARGV", '["not-codex.exe"]')
        monkeypatch.setenv("PATH", path)
        assert codex_app_server.argv() == [str(binary.resolve()), "app-server", "--listen", "stdio://"]


def test_codex_missing_default_executable_is_rejected_before_thread_creation(api, monkeypatch, tmp_path):
    _, client, _, folder = api
    monkeypatch.setenv("LAVENDER_CODEX_APP_SERVER_ARGV", json.dumps([sys.executable]))
    monkeypatch.setenv("PATH", str(tmp_path / "empty-path"))
    registration = client.post("/folders", json={"root_path": str(folder)})
    assert registration.status_code == 200, registration.text
    response = client.post("/threads", json={
        "folder_id": registration.json()["id"], "goal": "codex unavailable", "adapter": "codex_app_server",
    })
    assert response.status_code == 409
    assert "unavailable" in response.json()["detail"]
    assert client.get("/threads").json()["threads"] == []


def test_codex_server_resolved_withdraws_only_matching_approval(api, monkeypatch):
    app, client, core, folder = api
    records = configure(core, monkeypatch, "resolved")
    thread = create(client, folder, adapter="codex_app_server")
    path = f"/threads/{thread['id']}"
    scheduler = app.state.scheduler
    client.portal.call(scheduler.tick)
    repo = app.state.repo
    wait_until(client, lambda: len(repo.list(Approval, task_id=thread["task_id"], status="pending")) == 2)
    pending = {a["arguments"]["command"]: a for a in approvals(client, thread)}
    assert all(a["status"] == "pending" for a in pending.values())
    withdrawn, other = pending["echo hello"], pending["echo other"]
    (core.parent / "codex.resolve").touch()

    wait_until(client, lambda: repo.get(Approval, withdrawn["id"]).status == "denied")
    after = {a["id"]: a for a in approvals(client, thread)}
    assert after[withdrawn["id"]]["decided_by"] is None and after[withdrawn["id"]]["resume_run_id"] is None
    assert client.get(path).json()["latest_run"]["status"] == "running"
    assert after[other["id"]]["status"] == "pending"
    assert client.post(paths(thread, withdrawn)[1], json={"action": "approve"}).status_code == 409
    assert client.post(paths(thread, other)[1], json={"action": "approve"}).status_code == 200
    drain(client, scheduler)
    assert [r for r in records() if r.get("id") == "ask"] == []
    assert [r["result"] for r in records() if r.get("id") == 77] == [{"decision": "accept"}]
    assert client.get(path).json()["latest_run"]["status"] == "delivered"
