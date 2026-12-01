"""Exercise the registered Claude thread through Core and a stream-json subprocess."""

import json
import sys

import pytest

from lavender.tasks import WorkerRunner
from lavender.tasks.thread_backends import CLAUDE
from test_v5_3b import api, create, roots, run_next
from test_v5_4a_readiness import approvals, assert_duplicate_is_noop, paths
from test_v5_5a_codex import drain, events, wait_until


BRIDGE = '''
import asyncio
import os
from pathlib import Path
import sys
from lavender.worker import claude_cli
stub, config = sys.argv[1:3]
os.environ["CLAUDE_CONFIG_DIR"] = config
del sys.argv[1:3]
build = claude_cli.build_cli_argv
claude_cli.cli_path = lambda *_: Path(sys.executable)
claude_cli.build_cli_argv = lambda *args: [sys.executable, "-I", stub, *build(*args)[1:]]
claude_cli.TRANSCRIPT_WAIT_S = 0
asyncio.run(claude_cli.main())
'''

CLI = '''
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

config = Path(os.environ["CLAUDE_CONFIG_DIR"])
def arg(name):
    return sys.argv[sys.argv.index(name) + 1]
def emit(**frame):
    print(json.dumps(frame), flush=True)
assert arg("--tools") == "Read"
assert arg("--input-format") == arg("--output-format") == "stream-json"
resume = "--resume" in sys.argv
session = arg("--resume" if resume else "--session-id")
transcript = config / "projects" / "stub" / (session + ".jsonl")
if resume and not transcript.is_file():
    sys.exit("No conversation found with session ID: " + session)
message = json.loads(sys.stdin.readline())
assert message["type"] == "user"
with (config / "turns.jsonl").open("a", encoding="utf-8") as out:
    out.write(json.dumps({"session": session, "resume": resume, "prompt": message["message"]["content"], "cwd": str(Path.cwd())}) + "\\n")
emit(type="system", subtype="init", session_id=session)
if not resume:
    settings = json.loads(arg("--settings"))
    hook = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    result = subprocess.run(shlex.split(hook), input=json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Read",
        "session_id": session, "tool_input": {"file_path": str(Path.cwd() / "README.md")}}),
        capture_output=True, text=True, timeout=15, check=True)
    decision = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"]
else:
    decision = chr(0x7EED) + " resumed"
emit(type="stream_event", session_id=session, event={"delta": {"type": "text_delta", "text": decision}})
emit(type="result", subtype="success", is_error=False, session_id=session, result=decision)
transcript.parent.mkdir(parents=True, exist_ok=True)
transcript.write_text(json.dumps({"sessionId": session, "type": "user", "message": message["message"]}) + "\\n", encoding="utf-8")
'''


def configure(core, monkeypatch):
    bridge, cli, config = (core.parent / name for name in ("bridge.py", "cli.py", "claude-home"))
    bridge.write_text(BRIDGE, encoding="utf-8")
    cli.write_text(CLI, encoding="utf-8")
    config.mkdir()
    original = WorkerRunner._worker_argv

    def argv(runner, brief=None):
        if brief and brief.context.get("worker", {}).get("kind") == CLAUDE:
            return [sys.executable, "-I", str(bridge), str(cli), str(config)]
        return original(runner, brief)

    monkeypatch.setattr(WorkerRunner, "_worker_argv", argv)
    return config


@pytest.mark.parametrize(("action", "decision"), [("approve", "allow"), ("reject", "deny")])
def test_official_cli_protocol_approval_binding_and_resume(api, monkeypatch, action, decision):
    app, client, core, folder = api
    config = configure(core, monkeypatch)
    (folder / "README.md").touch()
    thread = create(client, folder, adapter=CLAUDE)
    path = f"/threads/{thread['id']}"
    scheduler = app.state.scheduler
    client.portal.call(scheduler.tick)
    wait_until(client, lambda: app.state.repo.thread_statuses(thread["id"])[0]["pending_approvals"] == 1)
    pending, = approvals(client, thread)
    assert not client.get(path).json()["has_session"]
    assert client.post(paths(thread, pending)[1], json={"action": action}).status_code == 200
    drain(client, scheduler)
    assert_duplicate_is_noop(app, client, thread, pending)
    detail = client.get(path).json()
    assert detail["latest_run"]["status"] == "delivered", events(client, path, "run.failed")
    assert detail["generation"] == 1 and detail["has_session"]
    assert [event["summary"] for event in events(client, path, "thread.turn_summary")] == [decision]
    assert client.post(path + "/prompt", json={"text": "next turn"}).status_code == 200
    run_next(client, app)
    assert client.get(path).json()["latest_run"]["status"] == "delivered"
    assert [event["summary"] for event in events(client, path, "thread.turn_summary")][-1] == chr(0x7EED) + " resumed"
    first, second = map(json.loads, (config / "turns.jsonl").read_text(encoding="utf-8").splitlines())
    assert first["cwd"] == str(folder.resolve())
    assert not first["resume"] and second["resume"] and first["session"] == second["session"]
    assert "next turn" in second["prompt"] and "next turn" not in first["prompt"]
