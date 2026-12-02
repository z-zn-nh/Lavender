"""Bridge the user's installed Claude Code CLI to Lavender's thread protocol.

Claude opens the file after the bridge revalidates it. Do not use a registered
folder that another untrusted process can change concurrently.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
from contextlib import suppress
from pathlib import Path
import shlex
import signal
import stat
import sys
import time
from types import MappingProxyType
from uuid import UUID, uuid4

from lavender.models import DeliveredReport, FailedReport, ProgressEvent, Ticket
from lavender.models.common import Usage
from lavender.models.worker import UsageEvent
from lavender.redaction import redact_line
from lavender.worker.control_file import CONTROL_PATH, ControlFile

CAPABILITIES = MappingProxyType({
    "supports_resume": True,
    "supports_steer": "queue_only",
    "supports_usage": True,
    "supports_pre_tool_hook": True,
})
POLL_S = 0.05
MAX_FRAME = 4 * 1024 * 1024
MAX_TEXT = 16_000
MAX_PENDING = 32
TRANSCRIPT_WAIT_S = 3.0


def emit(value):
    print(json.dumps(value if isinstance(value, dict) else value.model_dump(mode="json")), flush=True)


def cli_path(cwd: Path, path: str | None = None) -> Path:
    """Resolve only the user's official claude binary from absolute host PATH entries."""
    name = "claude.exe" if os.name == "nt" else "claude"
    for entry in (os.environ.get("PATH", "") if path is None else path).split(os.pathsep):
        directory = Path(entry.strip('"'))
        if not directory.is_absolute():
            continue
        try:
            directory = directory.resolve(strict=True)
            binary = (directory / name).resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            continue
        if binary.is_relative_to(cwd) or not binary.is_file():
            continue
        if os.name == "nt" and binary.suffix.casefold() != ".exe":
            continue
        if os.access(binary, os.X_OK):
            return binary
    raise ValueError(f"Claude CLI executable ({name}) not found on PATH; install Claude Code")


def _safe_cli_env(source: dict[str, str] | None = None) -> dict[str, str]:
    """Do not pass subscription/OAuth tokens. Only an explicitly supplied API key is allowed."""
    source = dict(os.environ if source is None else source)
    blocked = {"ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"}
    values = {key: value for key, value in source.items() if key.upper() not in blocked}
    values["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    values["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    return values


def build_cli_argv(binary: Path, session_id: str, resume: str | None, mailbox: Path) -> list[str]:
    hook_args = [Path(sys.executable).as_posix(), "-I", "-m",
                 "lavender.worker.claude_permission_hook", mailbox.as_posix()]
    command = shlex.join(hook_args)
    settings = {
        "permissions": {"allow": [],
                        "deny": ["Bash", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch"]},
        "hooks": {"PreToolUse": [{"matcher": "Read", "hooks": [{
            "type": "command", "command": command, "timeout": 600,
        }]}]},
    }
    argv = [
        str(binary), "--print", "--input-format", "stream-json", "--output-format", "stream-json",
        "--verbose", "--include-partial-messages", "--permission-mode", "dontAsk",
        "--disable-slash-commands", "--no-chrome",
        "--tools", "Read", "--settings", json.dumps(settings, separators=(",", ":")),
        "--setting-sources", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
    ]
    if resume is None:
        argv.extend(("--session-id", session_id))
    else:
        argv.extend(("--resume", resume))
    return argv

def _read_path(cwd: Path, root_stat: os.stat_result, arguments: dict) -> tuple[Path, os.stat_result] | None:
    raw = arguments.get("file_path")
    if not isinstance(raw, str) or not raw or len(raw) > 1000:
        return None
    candidate = Path(raw)
    if not candidate.is_absolute() or ".." in candidate.parts:
        return None
    if os.name == "nt" and (len(candidate.drive) != 2 or candidate.drive.casefold() != cwd.drive.casefold()
                             or any(":" in part for part in candidate.parts[1:])):
        return None
    try:
        resolved = candidate.resolve(strict=True)
        info = resolved.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_dev != root_stat.st_dev:
            return None
        for parent in resolved.parents:
            if os.path.samestat(parent.stat(), root_stat):
                return resolved, info
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def _transcript_exists(session_id: str, env: dict[str, str]) -> bool:
    root = Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    try:
        for project in root.iterdir():
            if project.is_symlink() or not project.is_dir():
                continue
            transcript = project / f"{session_id}.jsonl"
            try:
                info = transcript.lstat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                return True
    except OSError:
        pass
    return False


def _result_usage(frame: dict) -> Usage | None:
    usage = frame.get("usage")
    if not isinstance(usage, dict):
        return None
    keys = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
    inp, write, cached, out = (usage.get(key, 0 if "cache_" in key else None) for key in keys)
    if not all(type(n) is int and 0 <= n <= 2**63 - 1 for n in (inp, write, cached, out)):
        return None
    cost = frame.get("total_cost_usd")
    cost = cost if type(cost) in (float, int) and 0 <= cost <= 1e9 and math.isfinite(cost) else 0
    return Usage(input_tokens=inp + write + cached, cached_tokens=cached, output_tokens=out, cost_usd=cost)


class Bridge:
    def __init__(self, ticket: Ticket, control_root: Path):
        self.ticket = ticket
        self.cwd = Path.cwd().resolve(strict=True)
        self.root_stat = self.cwd.stat()
        self.control_root = control_root
        self.control = ControlFile(lambda: control_root / CONTROL_PATH)
        self.resume = ticket.context.get("claude_session_id")
        self.session_id = str(UUID(self.resume)) if self.resume is not None else str(uuid4())
        self.session_confirmed = False
        self.stopping = False
        self.submitted = asyncio.Event()
        self.pending: dict[str, tuple[Path, os.stat_result]] = {}
        self.inbox = control_root / ".lavender-cli-tmp" / "claude-approval" / "inbox"
        self.outbox = control_root / ".lavender-cli-tmp" / "claude-approval" / "outbox"

    def _prepare_mailbox(self) -> Path:
        root = self.control_root / ".lavender-cli-tmp" / "claude-approval"
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if root.is_symlink() or not root.is_dir():
            raise ValueError("Claude permission mailbox must be a private directory")
        self.inbox.mkdir(mode=0o700, exist_ok=True)
        self.outbox.mkdir(mode=0o700, exist_ok=True)
        if self.inbox.is_symlink() or self.outbox.is_symlink():
            raise ValueError("Claude permission mailbox must not contain links")
        return root
    @staticmethod
    def _write_response(path: Path, value: dict) -> None:
        temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
        temp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, path)

    def _deny_pending(self) -> None:
        for token in list(self.pending):
            self._write_response(self.outbox / f"{token}.json", {"behavior": "deny", "message": "Claude turn stopped"})
            emit({"type": "claude_approval_resolved", "token": token})
            self.pending.pop(token, None)

    def _handle_control(self) -> None:
        for command in self.control.commands():
            if command.get("cmd") == "submitted":
                self.submitted.set()
            elif command.get("cmd") == "stop":
                self.stopping = True
                self._deny_pending()
            elif command.get("cmd") == "approval":
                token = command.get("token")
                request = self.pending.pop(token, None) if isinstance(token, str) else None
                if request is None:
                    continue
                approved = command.get("approved") is True
                path, approved_stat = request
                target = _read_path(self.cwd, self.root_stat, {"file_path": str(path)})
                if approved and target is not None and os.path.samestat(target[1], approved_stat):
                    self._write_response(self.outbox / f"{token}.json", {
                        "behavior": "allow", "updatedInput": {"file_path": str(target[0])},
                    })
                else:
                    self._write_response(self.outbox / f"{token}.json", {
                        "behavior": "deny", "message": "Denied or approved file changed",
                    })
                emit({"type": "claude_approval_resolved", "token": token})

    def _drain_requests(self) -> None:
        for request in sorted(self.inbox.glob("*.json")):
            try:
                info = request.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 16_384:
                    request.unlink(missing_ok=True)
                    continue
                data = json.loads(request.read_text(encoding="utf-8"))
                token = request.stem
                if (not isinstance(data, dict) or data.get("token") != token or len(token) != 32
                        or any(ch not in "0123456789abcdef" for ch in token) or token in self.pending
                        or len(self.pending) >= MAX_PENDING):
                    request.unlink(missing_ok=True)
                    continue
                raw_path = data.get("file_path")
                target = _read_path(self.cwd, self.root_stat, {"file_path": raw_path})
                if self.stopping or not self.session_confirmed or target is None or data.get("session_id") != self.session_id:
                    self._write_response(self.outbox / f"{token}.json", {
                        "behavior": "deny", "message": "Only regular files in the registered folder may be read",
                    })
                    request.unlink(missing_ok=True)
                    continue
                request.unlink(missing_ok=True)
                self.pending[token] = (target[0], target[1])
                emit({"type": "claude_approval", "token": token,
                      "question": "Allow Claude to read this file for this turn?",
                      "tool_name": "read_file", "arguments": {"path": str(target[0])}})
            except (OSError, RuntimeError, TypeError, ValueError):
                with suppress(OSError):
                    request.unlink()

    def _confirm_session(self, session: str) -> None:
        if session != self.session_id:
            raise ValueError("Claude confirmed an unexpected session ID")
        if not self.session_confirmed:
            self.session_confirmed = True
            emit({"type": "claude_live_session", "session_id": session})

    async def run(self) -> DeliveredReport | FailedReport:
        env = _safe_cli_env()
        binary = cli_path(self.cwd, env.get("PATH", ""))
        mailbox = self._prepare_mailbox()
        emit({"type": "claude_ready"})
        emit({"type": "claude_submit", "session_id": self.session_id})
        while not self.submitted.is_set() and not self.stopping:
            self._handle_control()
            await asyncio.sleep(POLL_S)
        if self.stopping:
            return FailedReport(reason="Claude turn interrupted before submission", retryable=False)
        argv = build_cli_argv(binary, self.session_id, self.resume, mailbox)
        settings = self.ticket.context.get("thread_settings", {})
        for flag, key in (("--model", "model"), ("--effort", "reasoning_effort")):
            if settings.get(key) is not None:
                argv.extend((flag, settings[key]))
        try:
            process = await asyncio.create_subprocess_exec(
                *argv, cwd=self.cwd, env=env, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, limit=MAX_FRAME,
            )
        except OSError as exc:
            return FailedReport(reason=f"Claude CLI could not start: {redact_line(str(exc))[:500]}", retryable=False)
        stderr_task = asyncio.create_task(process.stderr.read())
        full_text = partial_text = ""
        streamed = False
        final = None
        try:
            prompt = self.ticket.context["claude_prompt"]
            try:
                process.stdin.write((json.dumps({"type": "user", "message": {"role": "user", "content": prompt}},
                                                ensure_ascii=False) + "\n").encode("utf-8"))
                await process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                pass  # The CLI's result or stderr explains early exit.
            finally:
                process.stdin.close()
            while True:
                self._handle_control()
                self._drain_requests()
                if self.pending:
                    emit({"type": "claude_poll"})
                if self.stopping:
                    with suppress(ProcessLookupError):
                        if os.name == "nt":
                            process.terminate()
                        else:
                            process.send_signal(signal.SIGINT)
                    try:
                        await asyncio.wait_for(process.wait(), 2)
                    except TimeoutError:
                        process.kill()
                        await process.wait()
                    return FailedReport(reason="Claude turn interrupted", retryable=False)
                try:
                    line = await asyncio.wait_for(process.stdout.readline(), POLL_S)
                except TimeoutError:
                    continue
                if not line:
                    break
                if len(line) > MAX_FRAME:
                    raise ValueError("Claude CLI output frame exceeded size limit")
                frame = json.loads(line)
                if not isinstance(frame, dict):
                    continue
                kind = frame.get("type")
                if kind == "system" and frame.get("subtype") == "init":
                    self._confirm_session(frame.get("session_id"))
                elif frame.get("session_id") not in (None, self.session_id):
                    continue
                elif kind == "stream_event":
                    delta = (frame.get("event") or {}).get("delta") or {}
                    text = delta.get("text")
                    if (delta.get("type") == "text_delta" and isinstance(text, str) and text):
                        partial_text = (partial_text + text)[:MAX_TEXT]
                        streamed = True
                        emit(ProgressEvent(message=text[:MAX_TEXT]))
                elif kind == "assistant":
                    message = frame.get("message") or {}
                    blocks = message.get("content") or []
                    text = "".join(block.get("text", "") for block in blocks
                                   if isinstance(block, dict) and block.get("type") == "text")
                    if text:
                        full_text = (full_text + text)[:MAX_TEXT]
                        if not streamed:
                            emit(ProgressEvent(message=text[:MAX_TEXT]))
                        streamed = False
                elif kind == "result":
                    final = frame
            returncode = await process.wait()
            stderr = (await stderr_task).decode("utf-8", "replace")[-4000:]
            if final is not None and (usage := _result_usage(final)) is not None:
                emit(UsageEvent(usage=usage))
            errors = final.get("errors") if isinstance(final, dict) else []
            reason = " ".join(str(error) for error in errors) if isinstance(errors, list) else ""
            reason = reason or (str(final.get("result") or "") if isinstance(final, dict) else "") or stderr
            if self.resume and not self.session_confirmed and f"No conversation found with session ID: {self.resume}" in reason:
                emit({"type": "claude_session_missing", "session_id": self.resume})
            if returncode != 0 or final is None or final.get("is_error") is True or final.get("subtype") != "success":
                fallback = f"exit code: {returncode}" if returncode else "stream ended without a result"
                return FailedReport(reason=f"Claude CLI failed: {redact_line(reason or fallback)[:1000]}",
                                    retryable=False)
            if not self.session_confirmed:
                return FailedReport(reason="Claude CLI completed without confirming its session ID", retryable=False)
            if self.resume is None:
                deadline = time.monotonic() + TRANSCRIPT_WAIT_S
                while time.monotonic() < deadline and not _transcript_exists(self.session_id, env):
                    await asyncio.sleep(0.05)
                if _transcript_exists(self.session_id, env):
                    emit({"type": "claude_session_persisted", "session_id": self.session_id})
            result_text = full_text or (final.get("result") if isinstance(final.get("result"), str) else "") or partial_text
            return DeliveredReport(summary=(result_text or "Claude turn completed.")[:MAX_TEXT])
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
            if not stderr_task.done():
                stderr_task.cancel()
                await asyncio.gather(stderr_task, return_exceptions=True)
            self._deny_pending()


async def main():
    try:
        path = Path(sys.argv[1]).resolve(strict=True)
        ticket = Ticket.model_validate_json(path.read_bytes())
        report = await Bridge(ticket, path.parent).run()
    except Exception as exc:
        report = FailedReport(reason=f"Claude CLI adapter: {redact_line(str(exc) or type(exc).__name__)[:1000]}",
                              retryable=False)
    emit(report)


if __name__ == "__main__":
    asyncio.run(main())
