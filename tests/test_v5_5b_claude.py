import asyncio
import io
import json
import os
from pathlib import Path
from uuid import UUID

import pytest

from lavender.models import Budget, Ticket
from lavender.models.common import Permissions
from lavender.worker import claude_cli, claude_permission_hook
from lavender.worker.control_file import CONTROL_PATH


def _ticket(session=None):
    return Ticket(goal="Reply ok", verify=[], budget=Budget(), permissions=Permissions(),
                  context={"claude_prompt": "Reply ok", "claude_session_id": session})


class _Writer:
    def __init__(self):
        self.data = bytearray()
        self.closed = False

    def write(self, data):
        self.data.extend(data)

    async def drain(self):
        pass

    def close(self):
        self.closed = True


class _Reader(asyncio.StreamReader):
    def __init__(self, chunks):
        super().__init__()
        for chunk in chunks:
            self.feed_data((json.dumps(chunk) + "\n").encode())
        self.feed_eof()


class _FakeProcess:
    def __init__(self, frames):
        self.stdin = _Writer()
        self.stdout = _Reader(frames)
        self.stderr = _Reader([])
        self.returncode = None

    async def wait(self):
        self.returncode = 0
        return 0

    def send_signal(self, _signal):
        self.returncode = 130

    def kill(self):
        self.returncode = 137


def _frames(session):
    return [
        {"type": "system", "subtype": "init", "session_id": session},
        {"type": "stream_event", "session_id": session,
         "event": {"delta": {"type": "text_delta", "text": "ok"}}},
        {"type": "assistant", "session_id": session,
         "message": {"content": [{"type": "text", "text": "ok"}]}},
        {"type": "result", "subtype": "success", "is_error": False, "result": "ok"},
    ]


def _bridge(tmp_path, monkeypatch, *, session=None, transcript=True):
    folder = tmp_path / "registered"
    folder.mkdir()
    monkeypatch.chdir(folder)
    monkeypatch.setattr(claude_cli, "cli_path", lambda cwd, path=None: Path("/official/claude"))
    session_id = session or "803aa778-6958-4385-9f62-970d36510807"
    monkeypatch.setattr(claude_cli, "uuid4", lambda: UUID(session_id))
    process = _FakeProcess(_frames(session_id))
    captured = {}

    async def spawn(*argv, **kwargs):
        captured["argv"], captured["kwargs"] = argv, kwargs
        return process

    monkeypatch.setattr(claude_cli.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(claude_cli, "_transcript_exists", lambda *_: transcript)
    monkeypatch.setattr(claude_cli, "TRANSCRIPT_WAIT_S", 0)
    emitted = []
    monkeypatch.setattr(claude_cli, "emit", emitted.append)
    bridge = claude_cli.Bridge(_ticket(session), tmp_path / "run")
    control_path = tmp_path / "run" / CONTROL_PATH
    control_path.parent.mkdir(parents=True)
    control_path.write_text('{"cmd":"submitted"}\n', encoding="utf-8")
    return bridge, process, captured, emitted


def test_claude_cli_argv_uses_official_stream_protocol_and_existing_session():
    binary = Path("/official/claude")
    new = claude_cli.build_cli_argv(binary, "803aa778-6958-4385-9f62-970d36510807", None,
                                    Path("/private/mailbox"))
    resumed = claude_cli.build_cli_argv(binary, "ignored", "old-session", Path("/private/mailbox"))
    assert new[0] == str(binary) and "--input-format" in new and "stream-json" in new
    assert "--session-id" in new and "803aa778-6958-4385-9f62-970d36510807" in new
    assert "--resume" in resumed and "old-session" in resumed
    assert "--permission-prompt-tool" not in new
    settings = json.loads(new[new.index("--settings") + 1])
    assert "Read" not in settings["permissions"].get("allow", [])
    assert settings["hooks"]["PreToolUse"][0]["matcher"] == "Read"
    assert new[new.index("--permission-mode") + 1] == "dontAsk"


def test_claude_env_drops_oauth_but_keeps_only_explicit_api_key():
    values = claude_cli._safe_cli_env({
        "PATH": "C:/bin", "ANTHROPIC_API_KEY": "user-key", "ANTHROPIC_AUTH_TOKEN": "oauth",
        "CLAUDE_CODE_OAUTH_TOKEN": "subscription", "CLAUDE_CONFIG_DIR": "C:/Users/u/.claude",
    })
    assert values["ANTHROPIC_API_KEY"] == "user-key"
    assert values["CLAUDE_CONFIG_DIR"] == "C:/Users/u/.claude"
    assert "ANTHROPIC_AUTH_TOKEN" not in values and "CLAUDE_CODE_OAUTH_TOKEN" not in values


def test_claude_cli_is_resolved_only_from_absolute_host_path(tmp_path, monkeypatch):
    cwd = tmp_path / "registered"
    cwd.mkdir()
    fake_path = tmp_path / "bin"
    fake_path.mkdir()
    executable = fake_path / ("claude.exe" if os.name == "nt" else "claude")
    executable.write_text("official cli placeholder", encoding="utf-8")
    monkeypatch.setattr(claude_cli.os, "access", lambda *_: True)
    resolved = claude_cli.cli_path(cwd, str(fake_path))
    assert resolved == executable.resolve()
    with pytest.raises(ValueError, match="not found on PATH"):
        claude_cli.cli_path(cwd, "." + os.pathsep + str(cwd))


async def test_claude_bridge_submits_streams_confirms_then_persists_transcript(tmp_path, monkeypatch):
    bridge, process, captured, emitted = _bridge(tmp_path, monkeypatch)
    report = await bridge.run()
    assert report.status == "delivered" and report.summary == "ok"
    assert captured["argv"][0] == str(Path("/official/claude"))
    assert captured["kwargs"]["cwd"] == (tmp_path / "registered").resolve()
    assert json.loads(process.stdin.data.splitlines()[0])["message"]["content"] == "Reply ok"
    kinds = [event.get("type") for event in emitted if isinstance(event, dict)]
    assert kinds.index("claude_submit") < kinds.index("claude_live_session") < kinds.index("claude_session_persisted")


async def test_claude_does_not_bind_before_transcript_is_persisted(tmp_path, monkeypatch):
    bridge, _process, _captured, emitted = _bridge(tmp_path, monkeypatch, transcript=False)
    report = await bridge.run()
    assert report.status == "delivered"
    assert any(event.get("type") == "claude_live_session" for event in emitted if isinstance(event, dict))
    assert not any(event.get("type") == "claude_session_persisted" for event in emitted if isinstance(event, dict))


def test_permission_hook_denies_non_read_without_forwarding(tmp_path, monkeypatch, capsys):
    for name in ("inbox", "outbox"):
        (tmp_path / name).mkdir()
    result = claude_permission_hook.run(tmp_path, stdin=io.StringIO(json.dumps({
        "hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "id"},
    }) + "\n"))
    response = json.loads(capsys.readouterr().out)
    assert result == 0
    assert response["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert list((tmp_path / "inbox").iterdir()) == []


def test_permission_hook_waits_for_core_decision_and_returns_revalidated_path(tmp_path, monkeypatch, capsys):
    (tmp_path / "inbox").mkdir()
    (tmp_path / "outbox").mkdir()
    target = str((tmp_path / "file.txt").resolve())
    calls = 0

    def sleep(_delay):
        nonlocal calls
        calls += 1
        request, = (tmp_path / "inbox").glob("*.json")
        data = json.loads(request.read_text(encoding="utf-8"))
        (tmp_path / "outbox" / f"{data['token']}.json").write_text(json.dumps({
            "behavior": "allow", "updatedInput": {"file_path": target},
        }), encoding="utf-8")

    monkeypatch.setattr(claude_permission_hook.time, "sleep", sleep)
    output = io.StringIO()
    monkeypatch.setattr(claude_permission_hook.sys, "stdout", output)
    result = claude_permission_hook.run(tmp_path, stdin=io.StringIO(json.dumps({
        "hook_event_name": "PreToolUse", "tool_name": "Read",
        "tool_input": {"file_path": target},
    }) + "\n"))
    response = json.loads(output.getvalue())
    assert result == 0 and calls == 1
    assert response["hookSpecificOutput"]["permissionDecision"] == "allow"
    assert response["hookSpecificOutput"]["updatedInput"]["file_path"] == target
