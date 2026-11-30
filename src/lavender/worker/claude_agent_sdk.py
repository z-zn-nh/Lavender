"""Claude Agent SDK adapter over the shared Worker protocol."""

import asyncio
import json
import os
from pathlib import Path
import stat
import sys
from types import MappingProxyType
from uuid import UUID, uuid4

from lavender.models import DeliveredReport, FailedReport, ProgressEvent, Ticket
from lavender.worker.control_file import CONTROL_PATH, ControlFile

CAPABILITIES = MappingProxyType({
    "supports_resume": True,
    "supports_steer": "queue_only",
    "supports_usage": False,
    "supports_pre_tool_hook": True,
})
CREDENTIAL_ENV = frozenset({"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"})
POLL_S = 0.1
MAX_TEXT = 16_000


def emit(value):
    print(json.dumps(value if isinstance(value, dict) else value.model_dump(mode="json")), flush=True)


def cli_path(cwd: Path) -> Path:
    # Ignore relative PATH entries and executables supplied by the registered folder.
    name = "claude.exe" if os.name == "nt" else "claude"
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        directory = Path(entry.strip('"'))
        if not directory.is_absolute() or directory.is_relative_to(cwd):
            continue
        try:
            binary = (directory / name).resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            continue
        if (not binary.is_relative_to(cwd) and binary.is_file() and os.access(binary, os.X_OK)
                and (os.name != "nt" or binary.suffix.lower() == ".exe")):
            return binary
    raise ValueError(f"Claude CLI executable ({name}) not found on PATH; install Claude Code")


def _sdk():
    # Core must still start and report a failed Run if the SDK is unavailable.
    try:
        import claude_agent_sdk
    except ImportError as exc:
        raise RuntimeError(f"Claude Agent SDK unavailable; install locked dependencies with uv sync ({exc})") from exc
    return claude_agent_sdk


class Bridge:
    def __init__(self, ticket: Ticket, control_root: Path, *, client_factory=None):
        self.ticket = ticket
        self.cwd = Path.cwd().resolve(strict=True)
        self.control = ControlFile(lambda: control_root / CONTROL_PATH)
        self.client_factory = client_factory
        self.resume = ticket.context["claude_session_id"]
        self.session_id = str(UUID(self.resume)) if self.resume is not None else str(uuid4())
        self.pending: dict[str, asyncio.Future[bool]] = {}
        self.submitted = asyncio.Event()
        self.prompt_sent = False
        self.stopping = False

    def _read_path(self, arguments: dict) -> Path | None:
        path = arguments.get("file_path")
        if not isinstance(path, str) or not path or len(path) > 1000:
            return None
        candidate = Path(path)
        if not candidate.is_absolute() or ".." in candidate.parts:
            return None
        if os.name == "nt" and (len(candidate.drive) != 2 or any(":" in part for part in candidate.parts[1:])):
            return None  # No UNC, device namespaces or alternate data streams.
        try:
            resolved = candidate.resolve(strict=True)
            if resolved.is_relative_to(self.cwd):
                info = resolved.stat()
                if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    return resolved
        except (OSError, RuntimeError, ValueError):
            pass
        return None

    async def pre_tool_use(self, hook_input, _tool_use_id, _context):
        arguments = hook_input.get("tool_input")
        allowed = (self.prompt_sent and not self.stopping and hook_input.get("tool_name") == "Read"
                   and hook_input.get("session_id") == self.session_id
                   and isinstance(arguments, dict) and self._read_path(arguments) is not None)
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "ask" if allowed else "deny",
        }}

    async def permission(self, tool_name, arguments, _context):
        from claude_agent_sdk.types import PermissionResultAllow, PermissionResultDeny

        path = self._read_path(arguments) if isinstance(arguments, dict) else None
        if self.stopping or not self.prompt_sent or tool_name != "Read" or path is None or len(self.pending) >= 32:
            return PermissionResultDeny(message="Only regular files in the registered folder may be read")
        token = uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[token] = future
        emit({"type": "claude_approval", "token": token,
              "question": "Allow Claude to read this file for this turn?",
              "tool_name": "read_file", "arguments": {"path": str(path)}})
        try:
            approved = await future
        except asyncio.CancelledError:
            # SDK cancels this callback on control_cancel_request; never answer a withdrawn request.
            emit({"type": "claude_approval_resolved", "token": token})
            raise
        finally:
            self.pending.pop(token, None)
        if not approved or self.stopping:
            return PermissionResultDeny(message="Denied by user or Lavender policy")
        if self._read_path({"file_path": str(path)}) != path:
            return PermissionResultDeny(message="Approved path is no longer a regular file in the registered folder")
        return PermissionResultAllow(updated_input={**arguments, "file_path": str(path)})

    async def controls(self, client):
        while True:
            for command in self.control.commands():
                if command.get("cmd") == "stop":
                    self.stopping = True
                    if self.prompt_sent:
                        await asyncio.wait_for(client.interrupt(), 3)
                    return FailedReport(reason="Claude turn interrupted", retryable=False)
                if command.get("cmd") == "submitted":
                    self.submitted.set()
                elif command.get("cmd") == "approval":
                    future = self.pending.get(command.get("token"))
                    if future is not None and not future.done():
                        future.set_result(command.get("approved") is True)
            if self.pending:
                emit({"type": "claude_poll"})
            await asyncio.sleep(POLL_S)

    async def turn(self, client, sdk):
        await self.submitted.wait()
        if self.stopping:
            return FailedReport(reason="Claude turn interrupted before submission", retryable=False)
        self.prompt_sent = True
        await client.query(self.ticket.context["claude_prompt"], session_id=self.session_id)
        full_text = partial_text = ""
        streamed = False
        async for message in client.receive_messages():
            if isinstance(message, sdk.ResultMessage):
                if message.is_error or message.subtype != "success":
                    reason = message.result or "; ".join(message.errors or ()) or message.subtype
                    return FailedReport(reason=f"Claude turn failed: {reason}"[:1000], retryable=False)
                if message.session_id != self.session_id:
                    raise ValueError("Claude returned a result for an unexpected session")
                return DeliveredReport(summary=(full_text or message.result or partial_text or "Claude turn completed.")[:MAX_TEXT])
            if getattr(message, "session_id", None) not in (None, self.session_id):
                continue
            if isinstance(message, sdk.StreamEvent) and not message.parent_tool_use_id:
                delta = message.event.get("delta") or {}
                if (message.event.get("type") == "content_block_delta" and delta.get("type") == "text_delta"
                        and isinstance(text := delta.get("text"), str) and text):
                    partial_text = (partial_text + text)[:MAX_TEXT]
                    streamed = True
                    emit(ProgressEvent(message=text[:MAX_TEXT]))
            elif isinstance(message, sdk.AssistantMessage) and not message.parent_tool_use_id:
                text = "".join(block.text for block in message.content if isinstance(block, sdk.TextBlock))
                if text:
                    full_text = (full_text + text)[:MAX_TEXT]
                    if not streamed:
                        emit(ProgressEvent(message=text[:MAX_TEXT]))
                    streamed = False
        raise ValueError("Claude SDK stream ended without a result")

    def options(self, sdk):
        return sdk.ClaudeAgentOptions(
            cwd=self.cwd, cli_path=cli_path(self.cwd), resume=self.resume,
            session_id=None if self.resume is not None else self.session_id,
            setting_sources=[], permission_mode="default", tools=["Read"],
            strict_mcp_config=True, include_partial_messages=True,
            # Explicit ask also covers a missing or failed hook on older CLIs.
            settings=json.dumps({"permissions": {"ask": ["Read"]}}),
            hooks={"PreToolUse": [sdk.HookMatcher(hooks=[self.pre_tool_use])]},
            can_use_tool=self.permission,
            env={"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"},
            extra_args={"disable-slash-commands": None, "no-chrome": None},
        )

    async def run(self):
        sdk = _sdk()
        client_factory = self.client_factory or sdk.ClaudeSDKClient
        emit({"type": "claude_ready"})
        async with client_factory(options=self.options(sdk)) as client:
            # SDK initialization uses no prompt. Core persists the binding and inbox fence first.
            emit({"type": "claude_submit", "session_id": self.session_id})
            controls = asyncio.create_task(self.controls(client))
            turn = asyncio.create_task(self.turn(client, sdk))
            try:
                await asyncio.wait({controls, turn}, return_when=asyncio.FIRST_COMPLETED)
                return await (controls if controls.done() or self.stopping else turn)
            finally:
                for task in (turn, controls):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(turn, controls, return_exceptions=True)


async def main(*, client_factory=None):
    try:
        path = Path(sys.argv[1]).resolve(strict=True)
        ticket = Ticket.model_validate_json(path.read_bytes())
        report = await Bridge(ticket, path.parent, client_factory=client_factory).run()
    except Exception as exc:
        report = FailedReport(reason=f"Claude Agent SDK adapter: {str(exc) or type(exc).__name__}"[:1000], retryable=False)
    emit(report)


if __name__ == "__main__":
    asyncio.run(main())
