"""Exercise Claude threads through Core and the installed SDK's control protocol."""

from datetime import timedelta
import json
import os
import sys
from unittest.mock import patch
from uuid import UUID

import pytest

from lavender.models import Run
from lavender.models.common import utcnow
from lavender.tasks import Scheduler, WorkerRunner
from lavender.tasks.thread_backends import CLAUDE
from test_v5_3b import api, create, local_app, roots, run_next
from test_v5_3d import propose, submit
from test_v5_4a_readiness import approvals, assert_duplicate_is_noop, assert_receipt, paths, post, run_ids
from test_v5_5a_codex import drain, events, wait_until


FAKE_TRANSPORT = r'''
import asyncio
import json
from pathlib import Path
import sys

from lavender.worker import claude_agent_sdk as bridge

mode, log = sys.argv[1:3]
log = Path(log)
del sys.argv[1:3]
if mode == "missing_sdk":
    sys.modules["claude_agent_sdk"] = None
    asyncio.run(bridge.main())
    sys.exit(0)

from claude_agent_sdk import ClaudeSDKClient, ProcessError, Transport

class FakeTransport(Transport):
    def __init__(self, options):
        self.options = options
        self.session = options.session_id or options.resume
        self.inbox = asyncio.Queue()
        self.requests = {}
        self.done = False

    def record(self, frame):
        with log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(frame) + "\n")

    async def connect(self):
        opt = self.options
        assert opt.tools == ["Read"] and not opt.allowed_tools
        assert opt.permission_mode == "default" and opt.strict_mcp_config and opt.setting_sources == []
        assert json.loads(opt.settings) == {"permissions": {"ask": ["Read"]}}
        assert bool(opt.session_id) != bool(opt.resume)
        assert opt.cwd == Path.cwd().resolve()
        self.record({"type": "connect", "new": opt.session_id, "resume": opt.resume, "cwd": str(opt.cwd)})

    def send(self, **frame):
        self.inbox.put_nowait(frame)

    def result(self, *, error=False):
        if not error:
            self.send(type="assistant", session_id=self.session,
                      message={"model": "fake", "content": [{"type": "text", "text": "Claude response."}]})
        self.send(type="result", subtype="success" if not error else "error_during_execution",
                  duration_ms=1, duration_api_ms=1, is_error=error, num_turns=1, session_id=self.session,
                  errors=["model unavailable"] if error else [])

    def control_reply(self, key, **payload):
        self.send(type="control_response", response={"subtype": "success", "request_id": key, "response": payload})

    def hook_request(self, key, tool, path):
        self.requests[key] = (tool, {"file_path": str(path)})
        self.send(type="control_request", request_id="hook-" + key, request={
            "subtype": "hook_callback", "callback_id": self.hook, "tool_use_id": key,
            "input": {"hook_event_name": "PreToolUse", "cwd": str(self.options.cwd), "session_id": self.session,
                      "tool_name": tool, "tool_input": self.requests[key][1]},
        })

    def permission(self, key, tool, arguments):
        self.send(type="control_request", request_id=key, request={
            "subtype": "can_use_tool", "tool_use_id": key, "tool_name": tool, "input": arguments,
        })

    async def write(self, data):
        frame = json.loads(data)
        self.record(frame)
        if frame["type"] == "control_request":
            request = frame["request"]
            if request["subtype"] == "initialize":
                self.hook, = request["hooks"]["PreToolUse"][0]["hookCallbackIds"]
                self.control_reply(frame["request_id"], commands=[])
            elif request["subtype"] == "interrupt":
                self.send(type="control_cancel_request", request_id="read")
                self.control_reply(frame["request_id"])
            else:
                raise AssertionError(frame)
        elif frame["type"] == "user":
            assert frame["session_id"] == self.session
            if mode == "disconnect":
                self.inbox.put_nowait(None)
                return
            if mode == "abnormal":
                self.inbox.put_nowait(ProcessError("Claude CLI failed", exit_code=17))
                return
            if mode == "result_error":
                self.result(error=True)
                return
            self.send(type="stream_event", uuid="fake", session_id=self.session,
                      event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Claude response."}})
            if mode == "ok":
                self.result()
            elif mode in {"approval", "withdraw"}:
                self.hook_request("read", "Read", self.options.cwd / "README.md")
                if mode == "withdraw":
                    self.hook_request("other", "Read", self.options.cwd / "other.txt")
            elif mode == "policy":
                self.hook_request("outside", "Read", self.options.cwd.parent / "outside.txt")
                self.hook_request("network", "WebFetch", self.options.cwd / "README.md")
                self.hook_request("write", "Write", self.options.cwd / "README.md")
                # Also exercise the permission callback directly, without the pre-tool hook.
                self.permission("outside-fallback", "Read", {"file_path": str(self.options.cwd.parent / "outside.txt")})
            else:
                raise AssertionError(mode)
        elif frame["type"] == "control_response":
            response = frame["response"]
            assert response["subtype"] == "success", response
            key, output = response["request_id"], response["response"]
            if key.startswith("hook-"):
                key = key.removeprefix("hook-")
                value = output["hookSpecificOutput"]["permissionDecision"]
                assert value == ("deny" if mode == "policy" else "ask")
                if value == "ask":
                    self.permission(key, *self.requests[key])
            elif mode != "policy":
                assert key == ("other" if mode == "withdraw" else "read")
                self.result()
            else:
                assert key == "outside-fallback" and output["behavior"] == "deny"
                self.result()
        else:
            raise AssertionError(frame)

    async def read_messages(self):
        while True:
            try:
                frame = await asyncio.wait_for(self.inbox.get(), 0.05)
            except TimeoutError:
                if mode == "withdraw" and not self.done and log.with_suffix(".withdraw").exists():
                    self.done = True
                    yield {"type": "control_cancel_request", "request_id": "read"}
                continue
            if frame is None:
                return
            if isinstance(frame, Exception):
                raise frame
            yield frame

    async def close(self):
        pass

    async def end_input(self):
        pass

    def is_ready(self):
        return True

bridge.cli_path = lambda _cwd: Path(sys.executable)
asyncio.run(bridge.main(client_factory=lambda options: ClaudeSDKClient(options, transport=FakeTransport(options))))
'''


def configure(core, monkeypatch, mode):
    fake, log = core.parent / "fake_claude.py", core.parent / "claude.jsonl"
    fake.write_text(FAKE_TRANSPORT, encoding="utf-8")
    original = WorkerRunner._worker_argv

    def worker_argv(runner, brief=None):
        if brief and brief.context.get("worker", {}).get("kind") == CLAUDE:
            return [sys.executable, "-I", str(fake), mode, str(log)]
        return original(runner, brief)

    monkeypatch.setattr(WorkerRunner, "_worker_argv", worker_argv)
    return lambda: [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def start_approval(app, client, thread, count=1):
    scheduler = app.state.scheduler
    client.portal.call(scheduler.tick)
    path = f"/threads/{thread['id']}"
    wait_until(client, lambda: app.state.repo.thread_statuses(thread["id"])[0]["pending_approvals"] == count)
    return scheduler, path, approvals(client, thread)


def responses(records, request_id):
    return [r["response"]["response"] for r in records() if r["type"] == "control_response"
            and r["response"]["request_id"] == request_id]


def test_claude_turn_streams_at_registered_git_root(api, monkeypatch):
    app, client, core, folder = api
    (folder / ".git").mkdir()  # must not enter the worktree code path
    records = configure(core, monkeypatch, "ok")
    thread = create(client, folder, adapter=CLAUDE)
    path = f"/threads/{thread['id']}"
    assert thread["capabilities"] == {"supports_resume": True, "supports_steer": "queue_only",
                                       "supports_usage": False, "supports_pre_tool_hook": True}
    run_next(client, app)
    detail = client.get(path).json()
    assert detail["latest_run"]["status"] == "delivered", events(client, path, "run.failed")
    assert detail["generation"] == 1 and detail["has_session"] and not detail["active"]
    connect, initialize, prompt = records()
    assert connect["cwd"] == str(folder) and connect["resume"] is None
    assert str(UUID(connect["new"])) == prompt["session_id"]
    assert initialize["request"]["subtype"] == "initialize" and prompt["message"]["content"] == "inspect files"
    progress, = events(client, path, "worker.progress")
    summary, = events(client, path, "thread.turn_summary")
    assert progress["message"] == summary["summary"] == "Claude response."


@pytest.mark.parametrize("action", ["approve", "reject", "proxy"])
def test_claude_permission_decision_at_most_once(api, monkeypatch, action):
    app, client, core, folder = api
    (folder / "README.md").touch()
    records = configure(core, monkeypatch, "approval")
    thread = create(client, folder, adapter=CLAUDE, conversation_id="main")
    scheduler, path, (pending,) = start_approval(app, client, thread)
    quote = confirmation = None
    if action == "proxy":
        assert propose(app, client, pending)["proposed"]
        quote = "好"
        confirmation = post(client, quote, "main")
        assert submit(app, client, pending)["submitted"]
    else:
        reply = client.post(paths(thread, pending)[1], json={"action": action})
        assert reply.status_code == 200, reply.text
    drain(client, scheduler)
    assert_duplicate_is_noop(app, client, thread, pending)
    receipt, = responses(records, "read")
    if action == "reject":
        assert receipt["behavior"] == "deny"
    else:
        assert receipt == {"behavior": "allow", "updatedInput": {"file_path": str(folder / "README.md")}}
    assert_receipt(client, thread, pending, who="router_on_behalf" if action == "proxy" else "user",
                   status="denied" if action == "reject" else "approved", quote=quote,
                   confirmation=confirmation, resume=False)
    assert run_ids(app, client, thread["task_id"]) == [thread["latest_run"]["id"]]
    assert client.get(path).json()["latest_run"]["status"] == "delivered"


def test_claude_withdraw_closes_only_matching_live_approval(api, monkeypatch):
    app, client, core, folder = api
    for name in ("README.md", "other.txt"):
        (folder / name).touch()
    records = configure(core, monkeypatch, "withdraw")
    thread = create(client, folder, adapter=CLAUDE)
    scheduler, path, pending = start_approval(app, client, thread, count=2)
    withdrawn, = [a for a in pending if a["arguments"]["path"].endswith("README.md")]
    other, = [a for a in pending if a != withdrawn]
    (core.parent / "claude.withdraw").touch()
    wait_until(client, lambda: app.state.repo.thread_statuses(thread["id"])[0]["pending_approvals"] == 1)
    closed = {a["id"]: a for a in approvals(client, thread)}[withdrawn["id"]]
    assert closed["status"] == "denied" and closed["decided_by"] is None and closed["resume_run_id"] is None
    assert client.post(paths(thread, withdrawn)[1], json={"action": "approve"}).status_code == 409
    assert client.post(paths(thread, other)[1], json={"action": "approve"}).status_code == 200
    drain(client, scheduler)
    assert not responses(records, "read")
    assert [r["behavior"] for r in responses(records, "other")] == ["allow"]
    assert client.get(path).json()["latest_run"]["status"] == "delivered"


def test_claude_cancel_interrupts_while_awaiting_permission(api, monkeypatch):
    app, client, core, folder = api
    (folder / "README.md").touch()
    records = configure(core, monkeypatch, "approval")
    thread = create(client, folder, adapter=CLAUDE)
    _, path, (pending,) = start_approval(app, client, thread)
    response = client.post(path + "/cancel")
    assert response.status_code == 200 and response.json()["cancelled"]
    assert client.get(path).json()["latest_run"]["status"] == "cancelled"
    assert client.post(paths(thread, pending)[1], json={"action": "approve"}).status_code == 409
    closed, = approvals(client, thread)
    assert closed["status"] == "denied" and closed["resume_run_id"] is None
    assert sum(r.get("request", {}).get("subtype") == "interrupt" for r in records()) == 1
    assert not responses(records, "read")


def test_claude_busy_prompt_queues_separate_run(api, monkeypatch):
    app, client, core, folder = api
    (folder / "README.md").touch()
    records = configure(core, monkeypatch, "approval")
    thread = create(client, folder, adapter=CLAUDE)
    scheduler, path, (pending,) = start_approval(app, client, thread)
    reply = client.post(path + "/prompt", json={"text": "send only next turn"})
    assert reply.status_code == 200, reply.text
    assert reply.json()["mode"] == "queued_run" and reply.json()["run_id"] != thread["latest_run"]["id"]
    assert client.post(path + "/prompt", json={"text": "already queued"}).status_code == 409
    assert len([r for r in records() if r["type"] == "user"]) == 1
    configure(core, monkeypatch, "ok")
    assert client.post(paths(thread, pending)[1], json={"action": "approve"}).status_code == 200
    drain(client, scheduler)
    run_next(client, app)
    assert client.get(path).json()["latest_run"]["status"] == "delivered"
    first, next_turn = [r for r in records() if r["type"] == "user"]
    assert first["session_id"] == next_turn["session_id"]
    assert "send only next turn" not in first["message"]["content"]
    assert "send only next turn" in next_turn["message"]["content"]


def test_claude_disconnect_restart_without_replay(roots, monkeypatch):
    core, folder = roots
    records = configure(core, monkeypatch, "ok")
    app, client = local_app(core)
    with patch.object(Scheduler, "start"), client:
        thread = create(client, folder, adapter=CLAUDE)
        path = f"/threads/{thread['id']}"
        run_next(client, app)
        configure(core, monkeypatch, "disconnect")
        lost = client.post(path + "/prompt", json={"text": "accepted, no result"}).json()["run_id"]
        run_next(client, app)
        failed, = events(client, path, "run.failed")
        assert failed["run_id"] == lost and not failed["will_retry"]
        assert "ended without a result" in failed["reason"]
    configure(core, monkeypatch, "ok")
    app, client = local_app(core)
    with patch.object(Scheduler, "start"), client:
        run_next(client, app)
        assert run_ids(app, client, thread["task_id"]) == [thread["latest_run"]["id"], lost]
        assert client.post(path + "/prompt", json={"text": "new explicit prompt"}).status_code == 200
        run_next(client, app)
        detail = client.get(path).json()
        assert detail["generation"] == 1 and detail["latest_run"]["status"] == "delivered"
    first, lost, later = [r for r in records() if r["type"] == "user"]
    assert "accepted, no result" in lost["message"]["content"]
    assert "new explicit prompt" in later["message"]["content"] and "accepted, no result" not in later["message"]["content"]
    assert [r["resume"] for r in records() if r["type"] == "connect"] == [None, first["session_id"], first["session_id"]]


def test_claude_restart_with_unknown_owner_fails_closed(roots, monkeypatch):
    core, folder = roots
    configure(core, monkeypatch, "ok")
    app, client = local_app(core)
    with patch.object(Scheduler, "start"), client:
        thread = create(client, folder, adapter=CLAUDE)
        run = thread["latest_run"]["id"]
        client.portal.call(app.state.repo.start_run, run, utcnow() - timedelta(seconds=1))
    app, client = local_app(core)
    with patch.object(Scheduler, "start"), client:
        run_next(client, app)
        path = f"/threads/{thread['id']}"
        failed, = events(client, path, "run.failed")
        assert "Claude process ownership unconfirmed" in failed["reason"]
        assert client.post(path + "/prompt", json={"text": "must not start"}).status_code == 409
        assert client.portal.call(app.state.repo.get, Run, run).status == "failed"
        assert not (core.parent / "claude.jsonl").exists()


@pytest.mark.parametrize("mode, reason", [
    ("abnormal", "exit code: 17"), ("result_error", "model unavailable"),
    ("missing_sdk", "Claude Agent SDK unavailable"), ("missing_cli", "not found on PATH"),
])
def test_claude_failure_reports_reason_without_retry(api, monkeypatch, mode, reason):
    app, client, core, folder = api
    if mode == "missing_cli":
        binary = folder / ("claude.exe" if os.name == "nt" else "claude")
        binary.touch(mode=0o755)
        monkeypatch.setenv("PATH", os.pathsep.join((".", str(folder))))
    else:
        configure(core, monkeypatch, mode)
    thread = create(client, folder, adapter=CLAUDE)
    path = f"/threads/{thread['id']}"
    run_next(client, app)
    failed, = events(client, path, "run.failed")
    summary, = events(client, path, "thread.turn_summary")
    assert reason in failed["reason"] and not failed["will_retry"], failed
    assert client.get(path).json()["latest_run"]["status"] == "failed"
    assert summary["run_id"] == failed["run_id"] and reason in summary["summary"]


def test_claude_denies_network_write_and_out_of_root_reads(api, monkeypatch):
    app, client, core, folder = api
    (folder / "README.md").touch()
    (core.parent / "outside.txt").touch()
    records = configure(core, monkeypatch, "policy")
    thread = create(client, folder, adapter=CLAUDE)
    path = f"/threads/{thread['id']}"
    run_next(client, app)
    assert client.get(path).json()["latest_run"]["status"] == "delivered", events(client, path, "run.failed")
    assert not approvals(client, thread)
    for key in ("outside", "network", "write"):
        denied, = responses(records, "hook-" + key)
        assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    denied, = responses(records, "outside-fallback")
    assert denied["behavior"] == "deny"
