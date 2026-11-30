"""Exercise Claude threads through Core and the installed SDK's control protocol."""

import asyncio
from datetime import timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
from uuid import UUID

import pytest

from lavender.models import Budget, Feedback, Run, Ticket
from lavender.models.common import Permissions, utcnow
from lavender.tasks import Scheduler, WorkerRunner
from lavender.tasks.thread_backends import CLAUDE
from lavender.worker import claude_agent_sdk
from test_v5_3b import api, create, local_app, roots, run_next
from test_v5_3d import propose, submit
from test_v5_4a_readiness import approvals, assert_duplicate_is_noop, assert_receipt, paths, post, run_ids
from test_v5_5a_codex import drain, events, wait_until


FAKE_TRANSPORT = r'''
import asyncio
import json
import os
from pathlib import Path
import sys

from lavender.worker import claude_agent_sdk as bridge

mode, log = sys.argv[1:3]
log = Path(log)
config = log.parent / "claude-config"
os.environ["CLAUDE_CONFIG_DIR"] = str(config)
del sys.argv[1:3]
if mode == "missing_sdk":
    sys.modules["claude_agent_sdk"] = None
    asyncio.run(bridge.main())
    sys.exit(0)

from claude_agent_sdk import ClaudeSDKClient, ProcessError, ResultError, Transport

class FakeTransport(Transport):
    def __init__(self, options):
        self.options = options
        self.session = options.session_id or options.resume
        self.transcript = config / "projects" / "test-project" / f"{self.session}.jsonl"
        self.completed = False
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
            self.completed = True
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
                if mode == "missing_resume" or (self.options.resume and not self.transcript.is_file()):
                    assert self.options.resume
                    raise ResultError("Cannot resume", data={
                        "errors": [f"No conversation found with session ID: {self.session}"],
                    }, exit_code=1)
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
            self.send(type="system", subtype="init", session_id=self.session if mode != "wrong_id" else "other")
            if mode == "wrong_id":
                return
            if mode == "disconnect_after_init":
                self.inbox.put_nowait(None)
                return
            self.send(type="stream_event", uuid="fake", session_id=self.session,
                      event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Claude response."}})
            if mode in {"ok", "result_no_transcript"}:
                self.result()
            elif mode in {"approval", "withdraw"}:
                self.hook_request("read", "Read", self.options.cwd / "README.md")
                if mode == "withdraw":
                    self.hook_request("other", "Read", self.options.cwd / "other.txt")
            elif mode == "policy":
                self.hook_request("outside", "Read", self.options.cwd.parent / "outside.txt")
                self.hook_request("network", "WebFetch", self.options.cwd / "README.md")
                self.hook_request("bash", "Bash", self.options.cwd / "README.md")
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
        if self.completed and mode != "result_no_transcript":
            self.transcript.parent.mkdir(parents=True, exist_ok=True)
            self.transcript.write_text(json.dumps({
                "type": "user", "message": {"role": "user", "content": "Persisted test turn"},
                "sessionId": self.session, "cwd": str(self.options.cwd),
            }) + "\n", encoding="utf-8")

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
    assert not client.get(path).json()["has_session"]  # live approvals precede transcript persistence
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


def test_claude_denies_network_bash_write_and_out_of_root_reads(api, monkeypatch):
    app, client, core, folder = api
    (folder / "README.md").touch()
    (core.parent / "outside.txt").touch()
    records = configure(core, monkeypatch, "policy")
    thread = create(client, folder, adapter=CLAUDE)
    path = f"/threads/{thread['id']}"
    run_next(client, app)
    assert client.get(path).json()["latest_run"]["status"] == "delivered", events(client, path, "run.failed")
    assert not approvals(client, thread)
    for key in ("outside", "network", "bash", "write"):
        denied, = responses(records, "hook-" + key)
        assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    denied, = responses(records, "outside-fallback")
    assert denied["behavior"] == "deny"


@pytest.mark.parametrize("mode, status", [
    ("disconnect", "failed"), ("disconnect_after_init", "failed"), ("result_no_transcript", "delivered"),
])
def test_claude_turn_without_transcript_is_not_resumed_or_replayed(roots, monkeypatch, mode, status):
    core, folder = roots
    records = configure(core, monkeypatch, mode)
    app, client = local_app(core)
    with patch.object(Scheduler, "start"), client:
        thread = create(client, folder, adapter=CLAUDE)
        path = f"/threads/{thread['id']}"
        run_id = thread["latest_run"]["id"]
        client.portal.call(app.state.repo.add, Feedback(task_id=thread["task_id"], text="first turn only",
                                                       trust="user_typed"))
        run_next(client, app)
        detail = client.get(path).json()
        assert detail["latest_run"]["status"] == status and not detail["has_session"]
        assert detail["generation"] == 0 and not events(client, path, "thread.session_established")

    configure(core, monkeypatch, "ok")
    app, client = local_app(core)
    with patch.object(Scheduler, "start"), client:
        run_next(client, app)
        assert run_ids(app, client, thread["task_id"]) == [run_id]
        assert client.post(path + "/prompt", json={"text": "fresh prompt"}).status_code == 200
        run_next(client, app)
        detail = client.get(path).json()
        assert detail["latest_run"]["status"] == "delivered" and detail["generation"] == 1
        established, = events(client, path, "thread.session_established")
        assert established["run_id"] == detail["latest_run"]["id"]
    old, new = [r for r in records() if r["type"] == "connect"]
    assert old["resume"] is new["resume"] is None and old["new"] != new["new"]
    first, second = [r for r in records() if r["type"] == "user"]
    assert first["session_id"] == old["new"] and second["session_id"] == new["new"]
    assert "first turn only" in first["message"]["content"]
    assert "fresh prompt" in second["message"]["content"] and "first turn only" not in second["message"]["content"]


def test_claude_does_not_bind_mismatched_init(api, monkeypatch):
    app, client, core, folder = api
    configure(core, monkeypatch, "wrong_id")
    thread = create(client, folder, adapter=CLAUDE)
    path = f"/threads/{thread['id']}"
    run_next(client, app)
    assert not client.get(path).json()["has_session"]
    failed, = events(client, path, "run.failed")
    assert "unexpected session ID" in failed["reason"] and not failed["will_retry"]


def test_claude_forgets_cli_rejected_resume_binding(api, monkeypatch):
    app, client, core, folder = api
    records = configure(core, monkeypatch, "ok")
    thread = create(client, folder, adapter=CLAUDE)
    path = f"/threads/{thread['id']}"
    run_next(client, app)
    configure(core, monkeypatch, "missing_resume")
    assert client.post(path + "/prompt", json={"text": "attempt resume"}).status_code == 200
    run_next(client, app)
    detail = client.get(path).json()
    assert detail["latest_run"]["status"] == "failed" and not detail["has_session"]
    lost, = events(client, path, "thread.session_lost")
    assert lost["run_id"] == detail["latest_run"]["id"]
    configure(core, monkeypatch, "ok")
    assert client.post(path + "/prompt", json={"text": "new session"}).status_code == 200
    run_next(client, app)
    detail = client.get(path).json()
    assert detail["latest_run"]["status"] == "delivered" and detail["generation"] == 2
    first, rejected, fresh = [r for r in records() if r["type"] == "connect"]
    assert rejected["resume"] == first["new"] and fresh["resume"] is None and fresh["new"] != first["new"]
    assert [r["session_id"] for r in records() if r["type"] == "user"] == [first["new"], fresh["new"]]


def make_bridge(cwd, monkeypatch):
    monkeypatch.chdir(cwd)
    ticket = Ticket(goal="test", verify=[], budget=Budget(), permissions=Permissions(), context={"claude_session_id": None})
    return claude_agent_sdk.Bridge(ticket, cwd)


@pytest.mark.skipif(os.name != "nt", reason="NTFS per-directory case sensitivity requires Windows")
def test_claude_rejects_case_distinct_ntfs_sibling(tmp_path, monkeypatch):
    try:
        setting = subprocess.run(["fsutil", "file", "setCaseSensitiveInfo", str(tmp_path), "enable"],
                                 capture_output=True, text=True, errors="replace", timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"NTFS case sensitivity setup unavailable: {exc}")
    if setting.returncode:
        pytest.skip(f"fsutil could not enable NTFS case sensitivity: {(setting.stderr or setting.stdout).strip()}")

    registered, sibling = tmp_path / "Registered", tmp_path / "REGISTERED"
    registered.mkdir()
    sibling.mkdir()
    inner, outer = registered / "file.txt", sibling / "file.txt"
    inner.touch()
    outer.touch()
    bridge = make_bridge(registered, monkeypatch)
    assert not registered.samefile(sibling)
    assert outer.resolve(strict=True).is_relative_to(bridge.cwd)  # reproduces pathlib's lexical match
    assert bridge._read_path({"file_path": str(inner)}) is not None
    assert bridge._read_path({"file_path": str(outer)}) is None


def test_claude_does_not_trust_case_folded_path_containment(tmp_path, monkeypatch):
    registered, sibling = tmp_path / "Registered", tmp_path / "Sibling"
    registered.mkdir()
    sibling.mkdir()
    inner, outer = registered / "file.txt", sibling / "file.txt"
    inner.touch()
    outer.touch()
    bridge = make_bridge(registered, monkeypatch)
    original = Path.is_relative_to

    def case_folded(path, other):
        if path == outer.resolve() and other == bridge.cwd:
            return True  # model the old containment test on differently cased NTFS names
        return original(path, other)

    monkeypatch.setattr(Path, "is_relative_to", case_folded)
    assert outer.resolve().is_relative_to(bridge.cwd)
    assert bridge._read_path({"file_path": str(inner)}) is not None
    assert bridge._read_path({"file_path": str(outer)}) is None
    assert bridge._read_path({"file_path": str(registered / ".." / sibling.name / outer.name)}) is None


@pytest.mark.parametrize("link_type", ["symlink", "junction"])
def test_claude_rejects_link_escaping_registered_root(tmp_path, monkeypatch, link_type):
    registered, outside = tmp_path / "registered", tmp_path / "outside"
    registered.mkdir()
    outside.mkdir()
    (outside / "file.txt").touch()
    link = registered / "redirect"
    if link_type == "junction":
        if os.name != "nt":
            pytest.skip("directory junctions require Windows")
        result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(outside)],
                                capture_output=True, text=True, errors="replace", timeout=15)
        if result.returncode:
            pytest.skip(f"cannot create a directory junction: {(result.stderr or result.stdout).strip()}")
    else:
        try:
            link.symlink_to(outside, target_is_directory=True)
        except (NotImplementedError, OSError) as exc:
            pytest.skip(f"cannot create a directory symlink: {exc}")
    escaped = link / "file.txt"
    assert escaped.is_file()
    assert make_bridge(registered, monkeypatch)._read_path({"file_path": str(escaped)}) is None


@pytest.mark.parametrize("replace", ["file", "registered_root"])
def test_claude_revalidates_identity_after_approval(tmp_path, monkeypatch, replace):
    registered = tmp_path / "registered"
    registered.mkdir()
    target = registered / "file.txt"
    target.touch()
    # Keep the old object alive so an inode cannot be reused by the replacement.
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    (replacement / "file.txt").touch()
    bridge = make_bridge(registered, monkeypatch)
    monkeypatch.chdir(tmp_path)  # Windows will not rename the current working directory.

    async def check():
        bridge.prompt_sent = True
        bridge.session_confirmed.set()

        def approve(frame):
            if replace == "registered_root":
                registered.rename(tmp_path / "old_root")
                replacement.rename(registered)
            else:
                target.rename(registered / "old_file.txt")
                (replacement / "file.txt").rename(target)
            bridge.pending[frame["token"]].set_result(True)

        monkeypatch.setattr(claude_agent_sdk, "emit", approve)
        result = await bridge.permission("Read", {"file_path": str(target)}, None)
        assert result.behavior == "deny" and "no longer the same" in result.message

    asyncio.run(check())
