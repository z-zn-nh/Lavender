"""Gemini ACP lifecycle through Core using a deterministic fake stdio agent."""

import json
import os
from pathlib import Path
import sys

import pytest

from lavender.models import Approval
from lavender.worker import gemini_acp
from test_v5_3b import api, create, roots, run_next
from test_v5_3d import paths
from test_v5_4a_readiness import approvals
from test_v5_5a_codex import drain, events, wait_until


FAKE_ACP = r'''
import json
from pathlib import Path
import os
import sys
mode, log = sys.argv[1:3]
log = Path(log)
(log.with_suffix(".started")).write_text(f"started pid={os.getpid()} argv={sys.argv!r}\n", encoding="utf-8")
session = "session-1"
def send(frame): print(json.dumps(frame), flush=True)
def record(frame):
    with log.open("a", encoding="utf-8") as f: f.write(json.dumps(frame) + "\n")
for line in sys.stdin:
    frame = json.loads(line)
    record(frame)
    method, key, params = frame.get("method"), frame.get("id"), frame.get("params", {})
    if method == "initialize":
        send({"jsonrpc":"2.0","id":key,"result":{"protocolVersion":1,
            "agentInfo":{"name":"fake-gemini","version":"1"},
            "authMethods":[{"id":"fake-oauth"}] if mode == "authenticate_error" else []}})
    elif method == "authenticate":
        send({"jsonrpc":"2.0","id":key,"error":{"code":-32000,"message":"authentication required"}})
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
        elif mode == "persist_missing" and params["sessionId"] == session:
            send({"jsonrpc":"2.0","id":key,"error":{"code":-32001,"message":"session not found"}})
        else:
            send({"jsonrpc":"2.0","id":key,"result":{"sessionId":params["sessionId"]}})
    elif method == "session/prompt":
        if mode == "crash": sys.exit(17)
        assert params["sessionId"] == session
        if mode in {"approval", "unknown_permission"}:
            title = "read_file" if mode == "approval" else "write_file"
            request = {"jsonrpc":"2.0","method":"session/request_permission","id":"permission-1",
                "params":{"sessionId":session,"toolCall":{"toolCallId":"call-1","title":title,
                    "kind":"read" if title == "read_file" else "edit",
                    "rawInput":{"file_path":str(Path.cwd()/"README.md")}},
                    "options":[{"optionId":"allow-once","name":"Allow once","kind":"allow_once"},
                              {"optionId":"reject-once","name":"Reject once","kind":"reject_once"}]}}
            send(request)
            while True:
                reply = json.loads(sys.stdin.readline())
                record(reply)
                if reply.get("id") == "permission-1":
                    expected = {"allow-once","reject-once"} if mode == "approval" else {"reject-once"}
                    assert reply["result"]["optionId"] in expected
                    break
        send({"jsonrpc":"2.0","method":"session/update","params":{"sessionId":session,
            "update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"Gemini response."}}}})
        send({"jsonrpc":"2.0","id":key,"result":{"stopReason":"end_turn"}})
    elif method == "session/cancel":
        pass
    else:
        raise AssertionError(frame)
'''

def configure(core, monkeypatch, mode):
    fake, log = core.parent / "fake_gemini_acp.py", core.parent / "gemini.jsonl"
    fake.write_text(FAKE_ACP, encoding="utf-8")
    monkeypatch.setenv(gemini_acp.ARGV_ENV, json.dumps([sys.executable, str(fake), mode, str(log)]))
    return lambda: [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def test_gemini_normal_run_records_fence_before_prompt(api, monkeypatch):
    app, client, core, folder = api
    records = configure(core, monkeypatch, "ok")
    thread = create(client, folder, adapter="gemini_acp")
    path = f"/threads/{thread['id']}"
    run_next(client, app)
    detail = client.get(path).json()
    assert detail["latest_run"]["status"] == "delivered", events(client, path, "run.failed")
    assert detail["has_session"] and detail["generation"] == 1
    frames = records()
    methods = [frame.get("method") for frame in frames]
    assert methods.index("session/new") < methods.index("session/prompt") < methods.index("session/load")
    assert events(client, path, "worker.progress")[0]["message"] == "Gemini response."


def test_gemini_resume_loads_before_next_prompt(api, monkeypatch):
    app, client, core, folder = api
    records = configure(core, monkeypatch, "ok")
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
    records = configure(core, monkeypatch, "ok")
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


@pytest.mark.parametrize("mode", ["authenticate_error", "first_request_auth"])
def test_gemini_authentication_failure_is_terminal(api, monkeypatch, mode):
    app, client, core, folder = api
    records = configure(core, monkeypatch, mode)
    thread = create(client, folder, adapter="gemini_acp")
    path = f"/threads/{thread['id']}"
    run_next(client, app)
    failed, = events(client, path, "run.failed")
    assert client.get(path).json()["latest_run"]["status"] == "failed"
    assert "authentication failed" in failed["reason"].casefold() and not failed["will_retry"]
    assert not [frame for frame in records() if frame.get("method") == "session/prompt"]


def test_gemini_permission_uses_existing_approval_chain(api, monkeypatch):
    app, client, core, folder = api
    (folder / "README.md").touch()
    records = configure(core, monkeypatch, "approval")
    thread = create(client, folder, adapter="gemini_acp", conversation_id="main")
    scheduler = app.state.scheduler
    client.portal.call(scheduler.tick)
    wait_until(client, lambda: len(app.state.repo.list(Approval, task_id=thread["task_id"], status="pending")) == 1)
    approval, = approvals(client, thread)
    assert approval["tool_name"] == "read_file"
    response = client.post(paths(thread, approval)[1], json={"action": "approve"})
    assert response.status_code == 200
    drain(client, scheduler)
    assert client.get(f"/threads/{thread['id']}").json()["latest_run"]["status"] == "delivered"
    assert [frame["result"]["optionId"] for frame in records() if frame.get("id") == "permission-1"] == ["allow-once"]


def test_gemini_unknown_permission_defaults_to_deny(api, monkeypatch):
    app, client, core, folder = api
    records = configure(core, monkeypatch, "unknown_permission")
    thread = create(client, folder, adapter="gemini_acp")
    path = f"/threads/{thread['id']}"
    run_next(client, app)
    assert not approvals(client, thread)
    assert client.get(path).json()["latest_run"]["status"] == "delivered"
    assert [frame["result"]["optionId"] for frame in records() if frame.get("id") == "permission-1"] == ["reject-once"]


def test_gemini_crash_has_nonretryable_run_termination(api, monkeypatch):
    app, client, core, folder = api
    configure(core, monkeypatch, "crash")
    thread = create(client, folder, adapter="gemini_acp")
    path = f"/threads/{thread['id']}"
    run_next(client, app)
    failed, = events(client, path, "run.failed")
    assert client.get(path).json()["latest_run"]["status"] == "failed"
    assert not failed["will_retry"] and "disconnected" in failed["reason"].casefold()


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
    monkeypatch.setenv(gemini_acp.ARGV_ENV, json.dumps([str(tmp_path / "missing-node-entry")]))
    thread = create(client, folder, adapter="gemini_acp")
    path = f"/threads/{thread['id']}"
    run_next(client, app)
    failed, = events(client, path, "run.failed")
    assert client.get(path).json()["latest_run"]["status"] == "failed"
    assert not failed["will_retry"] and "not found" in failed["reason"].casefold()
