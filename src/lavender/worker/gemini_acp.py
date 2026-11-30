"""Gemini CLI ACP adapter over the shared Worker protocol.

Gemini is always started with its sandbox enabled and default approval policy.
Authentication uses the CLI's existing configuration; failures are terminal and
are never retried or repaired by Lavender.
"""

import asyncio
from contextlib import suppress
import json
import os
from pathlib import Path
import shutil
import sys
from types import MappingProxyType
from uuid import uuid4

from lavender.models import DeliveredReport, FailedReport, ProgressEvent, Ticket
from lavender.tasks.snapshots import safe_task_path
from lavender.worker.pi_rpc import _ControlFile

CREDENTIAL_ENV = frozenset({"GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_CLOUD_PROJECT",
                            "GOOGLE_GENAI_USE_VERTEXAI"})
CAPABILITIES = MappingProxyType({"supports_resume": True, "supports_steer": "queue_only",
                                 "supports_usage": False, "supports_pre_tool_hook": True})
POLL_S = 0.1
MAX_FRAME = 4 * 1024 * 1024
MAX_TEXT = 16_000
PERMISSION_TIMEOUT_S = 300.0
AUTH_WORDS = ("auth", "login", "credential", "unauthorized", "unauthenticated", "token expired")


class SessionMissing(ValueError):
    """The requested persisted session does not exist; safe to create a new one."""


def emit(value):
    print(json.dumps(value if isinstance(value, dict) else value.model_dump(mode="json")), flush=True)


def _package_entry(prefix: Path) -> Path | None:
    """Resolve the npm package's declared Node entry without executing a batch shim."""
    package = prefix / "node_modules" / "@google" / "gemini-cli"
    try:
        metadata = json.loads((package / "package.json").read_text(encoding="utf-8"))
        binary = metadata.get("bin", "gemini")
        if isinstance(binary, dict):
            binary = binary.get("gemini")
        if isinstance(binary, str):
            candidate = (package / binary).resolve(strict=True)
            if candidate.is_file() and candidate.suffix.lower() in {".js", ".cjs", ".mjs"}:
                return candidate
    except (OSError, ValueError, TypeError):
        pass
    for relative in ("dist/index.js", "dist/src/index.js", "gemini.js"):
        try:
            candidate = (package / relative).resolve(strict=True)
            if candidate.is_file():
                return candidate
        except (OSError, RuntimeError, ValueError):
            continue
    return None


def windows_node_entry(path: str | None = None, *, cwd: Path | None = None) -> Path:
    """Find a trusted npm prefix's Gemini JS entry; relative/task PATH is ignored."""
    cwd = (cwd or Path.cwd()).resolve()
    for raw in (path if path is not None else os.environ.get("PATH", "")).split(os.pathsep):
        entry = Path(raw.strip('"'))
        if not entry.is_absolute():
            continue
        try:
            directory = entry.resolve(strict=True)
            if directory == cwd or directory.is_relative_to(cwd):
                continue
        except (OSError, RuntimeError, ValueError):
            continue
        result = _package_entry(directory)
        if result is not None and not result.is_relative_to(cwd):
            return result
    raise ValueError("Gemini CLI Node entry not found: expected @google/gemini-cli on PATH; install Gemini CLI")


def launcher() -> list[str]:
    """Return only the trusted executable/script prefix; never consult user argv env."""
    if os.name == "nt":
        node = shutil.which("node")
        if not node:
            raise ValueError("Gemini ACP requires node.exe on PATH")
        return [node, str(windows_node_entry())]
    executable = shutil.which("gemini")
    if not executable:
        raise ValueError("Gemini CLI executable not found on PATH")
    return [executable]


def launch_argv() -> list[str]:
    """Keep ACP, sandbox and approval policy fixed regardless of launcher injection."""
    return [*launcher(), "--acp", "--sandbox", "--approval-mode", "default"]


def _auth_error(value) -> bool:
    text = json.dumps(value, ensure_ascii=False).casefold()
    return any(word in text for word in AUTH_WORDS)


class Bridge:
    def __init__(self, process, ticket: Ticket, control_root: Path):
        self.process = process
        self.ticket = ticket
        self.cwd = Path.cwd().resolve(strict=True)
        self.control = _ControlFile(control_root)
        self.seq = 0
        self.session_id = None
        self.pending = {}
        self.submitted = False
        self.stopping = False
        self.text = ""

    async def send(self, value):
        self.process.stdin.write(json.dumps(value, separators=(",", ":")).encode() + b"\n")
        await self.process.stdin.drain()

    async def read(self):
        try:
            raw = await asyncio.wait_for(self.process.stdout.readline(), POLL_S)
        except TimeoutError:
            return None
        if not raw:
            with suppress(TimeoutError):
                await asyncio.wait_for(self.process.wait(), 1)
            code = self.process.returncode if self.process.returncode is not None else "unknown"
            raise ValueError(f"Gemini ACP disconnected (exit {code})")
        frame = json.loads(raw)
        if not isinstance(frame, dict):
            raise ValueError("Invalid Gemini ACP JSON-RPC frame")
        return frame

    async def _resolve_permission(self, token, *, approved: bool) -> None:
        pending = self.pending.pop(token, None)
        if pending is None:
            return
        request_id, allow_option, deny_option, _deadline = pending
        option = allow_option if approved else deny_option
        await self.send({"jsonrpc": "2.0", "id": request_id, "result": {
            "outcome": "selected", "optionId": option}})
        emit({"type": "gemini_approval_resolved", "token": token})

    async def controls(self):
        for command in self.control.commands():
            if command.get("cmd") == "stop" and not self.stopping:
                self.stopping = True
                for token in list(self.pending):
                    await self._resolve_permission(token, approved=False)
                if self.session_id:
                    await self.send({"jsonrpc": "2.0", "method": "session/cancel",
                                     "params": {"sessionId": self.session_id}})
            elif command.get("cmd") == "submitted":
                self.submitted = True
            elif command.get("cmd") == "approval":
                await self._resolve_permission(command.get("token"), approved=command.get("approved") is True)
        now = asyncio.get_running_loop().time()
        for token, pending in list(self.pending.items()):
            if now >= pending[3]:
                await self._resolve_permission(token, approved=False)
        if self.pending:
            emit({"type": "gemini_poll"})

    async def rpc(self, method, params):
        self.seq += 1
        request_id = self.seq
        await self.send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        while True:
            await self.controls()
            if self.stopping:
                raise ValueError("Gemini turn interrupted")
            frame = await self.read()
            if frame is None:
                continue
            if frame.get("id") == request_id and "method" not in frame:
                if "error" in frame:
                    error_text = json.dumps(frame["error"], ensure_ascii=False).casefold()
                    if _auth_error(frame["error"]):
                        raise ValueError("Gemini authentication failed; sign in to Gemini CLI outside Lavender")
                    if method == "session/load" and ("not found" in error_text or "unknown session" in error_text):
                        raise SessionMissing("Gemini session not found")
                    raise ValueError(f"Gemini ACP {method} rejected")
                result = frame.get("result")
                if not isinstance(result, dict):
                    raise ValueError(f"Invalid Gemini ACP {method} response")
                return result
            await self.frame(frame)

    @staticmethod
    def _permission_options(params):
        options = params.get("options")
        if not isinstance(options, list):
            return None
        deny = next((item.get("optionId") for item in options if isinstance(item, dict)
                     and item.get("kind") in {"reject_once", "reject_always"}), None)
        allow = next((item.get("optionId") for item in options if isinstance(item, dict)
                      and item.get("kind") == "allow_once"), None)
        return (allow, deny) if isinstance(allow, str) and isinstance(deny, str) else None

    def _safe_read(self, raw):
        if not isinstance(raw, dict):
            return None
        value = next((raw.get(key) for key in ("file_path", "path") if isinstance(raw.get(key), str)), None)
        if not value:
            return None
        try:
            path = Path(value)
            if not path.is_absolute() or ".." in path.parts:
                return None
            safe_task_path(self.cwd, path, expect_file=True)
            return path.resolve(strict=True)
        except (OSError, RuntimeError, TypeError, ValueError):
            return None

    async def frame(self, frame):
        method, params = frame.get("method"), frame.get("params") or {}
        if method == "session/request_permission" and "id" in frame:
            call = params.get("toolCall")
            call = call if isinstance(call, dict) else {}
            title = str(call.get("title") or "").casefold().replace(" ", "_")
            raw = call.get("rawInput")
            options = self._permission_options(params)
            name, arguments, question = None, {}, ""
            if title in {"read_file", "readfile"} and (path := self._safe_read(raw)) is not None:
                name, arguments, question = "read_file", {"path": str(path)}, "Allow Gemini to read this file for this turn?"
            elif title in {"run_shell_command", "run_shell_command_tool", "execute"} and isinstance(raw, dict):
                command = raw.get("command")
                if isinstance(command, str) and command.strip() and len(command) <= MAX_TEXT:
                    name, arguments, question = "run_command", {"command": command}, \
                        "Allow this Gemini command once under the current sandbox?"
            if (not self.submitted or self.stopping or name is None or options is None or len(self.pending) >= 32):
                response = ({"outcome": "selected", "optionId": options[1]} if options is not None
                            else {"outcome": "cancelled"})
                await self.send({"jsonrpc": "2.0", "id": frame["id"], "result": response})
                return
            token = uuid4().hex
            deadline = asyncio.get_running_loop().time() + PERMISSION_TIMEOUT_S
            self.pending[token] = (frame["id"], *options, deadline)
            emit({"type": "gemini_approval", "token": token, "question": question,
                  "tool_name": name, "arguments": arguments})
            return
        if method == "session/update":
            update = params.get("update") or {}
            if update.get("sessionId") not in (None, self.session_id):
                return
            if update.get("sessionUpdate") in {"agent_message_chunk", "agent_message"}:
                content = update.get("content") or {}
                chunk = content.get("text") if isinstance(content, dict) else None
                if isinstance(chunk, str) and chunk:
                    self.text = (self.text + chunk)[:MAX_TEXT]
                    emit(ProgressEvent(message=chunk[:MAX_TEXT]))
            return
        if "id" in frame and method:
            await self.send({"jsonrpc": "2.0", "id": frame["id"], "error": {
                "code": -32601, "message": "Unsupported ACP request"}})

    async def prompt_result(self, request_id):
        while True:
            await self.controls()
            if self.stopping:
                raise ValueError("Gemini turn interrupted")
            frame = await self.read()
            if frame is None:
                continue
            if frame.get("id") == request_id and "method" not in frame:
                if "error" in frame:
                    if _auth_error(frame["error"]):
                        raise ValueError("Gemini authentication failed; sign in to Gemini CLI outside Lavender")
                    raise ValueError("Gemini ACP session/prompt rejected")
                result = frame.get("result")
                if not isinstance(result, dict):
                    raise ValueError("Invalid Gemini ACP session/prompt response")
                return result
            await self.frame(frame)

    async def run(self):
        emit({"type": "gemini_ready"})
        initialized = await self.rpc("initialize", {
            "protocolVersion": 1, "clientCapabilities": {},
            "clientInfo": {"name": "lavender", "version": "0.1.0"},
        })
        auth_methods = initialized.get("authMethods") or []
        if auth_methods:
            method = auth_methods[0]
            method_id = method.get("id") if isinstance(method, dict) else None
            if isinstance(method_id, str) and method_id:
                await self.rpc("authenticate", {"methodId": method_id})
        await self.send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
        old = self.ticket.context.get("gemini_session_id")
        session = None
        if isinstance(old, str) and old:
            try:
                loaded = await self.rpc("session/load", {"sessionId": old, "cwd": str(self.cwd), "mcpServers": []})
                session = loaded.get("sessionId", old)
                if session != old:
                    raise ValueError("Gemini ACP loaded an unexpected session ID")
            except SessionMissing:
                emit({"type": "gemini_session_missing", "session_id": old})
        resumed = session is not None
        if session is None:
            created = await self.rpc("session/new", {"cwd": str(self.cwd), "mcpServers": []})
            session = created.get("sessionId")
            if not isinstance(session, str) or not session:
                raise ValueError("Gemini ACP returned an invalid session ID")
        self.session_id = session
        emit({"type": "gemini_submit", "session_id": session, "session_confirmed": True})
        while not self.submitted and not self.stopping:
            await self.controls()
            if not self.submitted:
                await asyncio.sleep(POLL_S)
        if self.stopping:
            raise ValueError("Gemini turn interrupted before submission")
        self.seq += 1
        prompt_id = self.seq
        await self.send({"jsonrpc": "2.0", "id": prompt_id, "method": "session/prompt",
                         "params": {"sessionId": session, "prompt": [{"type": "text",
                                                                           "text": self.ticket.context["gemini_prompt"]}]}})
        result = await self.prompt_result(prompt_id)
        stop = result.get("stopReason")
        if stop in {"cancelled", "error"} or self.stopping:
            raise ValueError(f"Gemini turn {stop or 'interrupted'}")
        if not resumed:
            # Verify persistence only after consumption; never replay this prompt.
            loaded = await self.rpc("session/load", {"sessionId": session, "cwd": str(self.cwd), "mcpServers": []})
            if loaded.get("sessionId", session) != session:
                raise ValueError("Gemini ACP persisted an unexpected session ID")
            emit({"type": "gemini_session_persisted", "session_id": session})
        return DeliveredReport(summary=(self.text or "Gemini turn completed.")[:MAX_TEXT])


async def main():
    process = None
    try:
        path = Path(sys.argv[1]).resolve(strict=True)
        ticket = Ticket.model_validate_json(path.read_bytes())
        command = launch_argv()
        env = {key: value for key, value in os.environ.items()
               if key.upper() != "LAVENDER_GEMINI_ACP_ARGV"}
        try:
            process = await asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=MAX_FRAME, env=env)
        except FileNotFoundError:
            raise ValueError(f"Gemini ACP executable not found: {command[0]}") from None
        report = await Bridge(process, ticket, path.parent).run()
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        report = FailedReport(reason=f"Gemini ACP adapter: {reason[:1000]}", retryable=False)
    finally:
        if process is not None:
            process.stdin.close()
            drain = asyncio.create_task(process.stdout.read())
            try:
                await asyncio.wait_for(process.wait(), 1)
            except TimeoutError:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
            finally:
                drain.cancel()
                with suppress(asyncio.CancelledError):
                    await drain
    emit(report)


if __name__ == "__main__":
    asyncio.run(main())
