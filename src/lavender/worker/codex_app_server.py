"""Codex app-server v2 over stdio, projected onto the shared Worker protocol.

Wire reference: codex-cli 0.167.0 `app-server generate-json-schema --experimental`.
Only this module knows the Codex wire methods and approval response variants.
"""

import asyncio
from collections import deque
from contextlib import suppress
import json
import os
from pathlib import Path
from types import MappingProxyType
import platform
import shutil
import stat
import sys
from uuid import uuid4

from lavender.artifacts import internal_path
from lavender.models import DeliveredReport, FailedReport, ProgressEvent, Ticket
from lavender.models.common import Usage
from lavender.models.worker import UsageEvent
from lavender.tasks.snapshots import safe_task_path
from lavender.worker.pi_rpc import _ControlFile

APPROVAL_POLICY = {"granular": {"rules": True, "sandbox_approval": False,
                               "mcp_elicitations": False, "request_permissions": True,
                               "skill_approval": False}}
SANDBOX_POLICY = {"type": "readOnly", "networkAccess": False}
COMMAND_APPROVAL = "item/commandExecution/requestApproval"
FILE_APPROVAL = "item/fileChange/requestApproval"
PERMISSION_APPROVAL = "item/permissions/requestApproval"
POLL_S = 0.1
MAX_FRAME = 4 * 1024 * 1024
MAX_TEXT = 16_000
CAPABILITIES = MappingProxyType({"supports_resume": True, "supports_steer": "live",
                                 "supports_usage": True, "supports_pre_tool_hook": True})


def emit(value):
    print(json.dumps(value if isinstance(value, dict) else value.model_dump(mode="json")), flush=True)


def windows_executable(path: str, machine: str) -> str:
    """Use only explicit host PATH entries, never execute or parse a batch shim."""
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(machine.lower())
    cwd = Path.cwd().resolve()
    for entry in path.split(os.pathsep):
        directory = Path(entry.strip('"'))
        if not directory.is_absolute() or (directory := directory.resolve()).is_relative_to(cwd):
            continue
        native = (directory / "codex.exe").resolve()
        if native.is_file() and native.suffix.lower() == ".exe" and not native.is_relative_to(cwd):
            return str(native)
        scope = directory / "node_modules" / "@openai"
        package = scope / "codex"
        if not arch or not (directory / "codex.cmd").is_file() or not (package / "bin" / "codex.js").is_file():
            continue
        dependency = f"codex-win32-{arch}"
        target = f"{'x86_64' if arch == 'x64' else 'aarch64'}-pc-windows-msvc"
        for root in (package / "node_modules" / "@openai" / dependency, scope / dependency, package):
            native = (root / "vendor" / target / "bin" / "codex.exe").resolve()
            if native.is_file() and native.suffix.lower() == ".exe" and not native.is_relative_to(cwd):
                return str(native)
    raise ValueError("Codex executable not found: expected codex.exe on PATH or in the @openai/codex npm package")


def executable(path: str | None = None) -> str:
    path = os.environ.get("PATH", "") if path is None else path
    if os.name == "nt":
        return windows_executable(path, platform.machine())
    cwd = Path.cwd().resolve()
    for entry in path.split(os.pathsep):
        directory = Path(entry)
        if directory.is_absolute() and not directory.resolve().is_relative_to(cwd):
            found = shutil.which(str(directory / "codex"))
            if found and not Path(found).resolve().is_relative_to(cwd):
                return str(Path(found).resolve())
    raise ValueError("Codex executable not found: expected codex on PATH")


def argv() -> list[str]:
    return [executable(), "app-server", "--listen", "stdio://"]


def read_grant(params, cwd):
    """Never treat shell commandActions as proof of read-only behavior."""
    permissions = params.get("permissions")
    if not isinstance(permissions, dict) or set(permissions) - {"fileSystem", "network"} or permissions.get("network") is not None:
        return None
    fs = permissions.get("fileSystem")
    if (not isinstance(fs, dict) or set(fs) - {"read", "write", "entries", "globScanMaxDepth"}
            or any(fs.get(key) is not None for key in ("write", "entries", "globScanMaxDepth"))):
        return None
    paths = fs.get("read")
    if not isinstance(paths, list) or len(paths) != 1 or not isinstance(paths[0], str):
        return None
    try:
        path = Path(paths[0])
        if not path.is_absolute() or ".." in path.parts or Path(params.get("cwd", "")).resolve() != cwd:
            return None
        relative = path.relative_to(cwd).as_posix()
        if internal_path(relative) or ".git" in relative.casefold().split("/"):
            return None
        safe_task_path(cwd, path, expect_file=True)
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return None
    except (OSError, RuntimeError, TypeError, ValueError):
        return None
    return relative, {"fileSystem": {"read": [str(path)]}}


def _turn_usage(params: dict) -> Usage | None:
    usage = params.get("tokenUsage")
    last = usage.get("last") if isinstance(usage, dict) else None
    if not isinstance(last, dict):
        return None
    inp, cached, out = (last.get(name) for name in ("inputTokens", "cachedInputTokens", "outputTokens"))
    if not all(type(n) is int and 0 <= n <= 2**63 - 1 for n in (inp, cached, out)) or cached > inp:
        return None
    return Usage(input_tokens=inp, cached_tokens=cached, output_tokens=out)


class Bridge:
    def __init__(self, process, ticket, control_root):
        self.process = process
        self.ticket = ticket
        self.cwd = Path.cwd().resolve()
        self.control = _ControlFile(control_root)
        self.seq = 0
        self.deferred = deque()
        self.approvals = {}
        self.stopping = False
        self.submitted = False
        self.thread_id = self.turn_id = None
        self.text = {}
        self.final = {}
        self.last_poll = 0.0
        self.steers = {}

    async def send(self, **frame):
        self.process.stdin.write(json.dumps(frame, separators=(",", ":")).encode() + b"\n")
        await self.process.stdin.drain()

    async def request(self, method, params):
        self.seq += 1
        await self.send(id=self.seq, method=method, params=params)
        return self.seq

    async def read(self):
        try:
            raw = await asyncio.wait_for(self.process.stdout.readline(), POLL_S)
        except TimeoutError:
            return None
        if not raw:
            with suppress(TimeoutError):
                await asyncio.wait_for(self.process.wait(), 1)
            code = self.process.returncode
            raise ValueError(f"Codex app-server disconnected (exit {code if code is not None else 'unknown'})")
        frame = json.loads(raw)
        if not isinstance(frame, dict):
            raise ValueError("Invalid Codex JSON-RPC frame")
        return frame

    async def controls(self):
        commands = list(self.control.commands())
        if any(cmd.get("cmd") == "stop" for cmd in commands) and not self.stopping:
            self.stopping = True
            if self.turn_id is not None:
                await self.interrupt()
        for cmd in commands:
            if cmd.get("cmd") == "submitted":
                self.submitted = True
            elif cmd.get("cmd") == "steer" and not self.stopping:
                steer_id, text = cmd.get("steer_id"), cmd.get("text")
                if self.turn_id is None or not isinstance(steer_id, str) or not isinstance(text, str):
                    raise ValueError("Invalid Codex steer control")
                request_id = await self.request("turn/steer", {
                    "threadId": self.thread_id, "expectedTurnId": self.turn_id,
                    "input": [{"type": "text", "text": text}],
                })
                self.steers[request_id] = steer_id
            elif cmd.get("cmd") == "approval" and not self.stopping:
                pending = self.approvals.pop(cmd.get("token"), None)
                if pending is not None:
                    request_id, method, approve, deny, params = pending
                    allowed = cmd.get("approved") is True
                    if allowed and method == PERMISSION_APPROVAL:
                        allowed = (grant := read_grant(params, self.cwd)) is not None and grant[1] == approve["permissions"]
                    await self.send(id=request_id, result=approve if allowed else deny)
        now = asyncio.get_running_loop().time()
        if self.approvals and now - self.last_poll >= 0.25:
            emit({"type": "codex_poll"})
            self.last_poll = now

    async def interrupt(self):
        await self.request("turn/interrupt", {"threadId": self.thread_id, "turnId": self.turn_id})

    async def rpc(self, method, params):
        request_id = await self.request(method, params)
        while True:
            await self.controls()
            if self.stopping and method != "turn/start":
                raise ValueError("Codex turn interrupted before submission")
            frame = await self.read()
            if frame is None:
                continue
            if frame.get("id") == request_id and "method" not in frame:
                if isinstance(frame.get("result"), dict) and "error" not in frame:
                    return frame["result"]
                # Error details can contain provider private data. Do not persist them.
                raise ValueError(f"Codex {method} rejected")
            if method == "turn/start":
                if len(self.deferred) >= 128:
                    raise ValueError("Too many Codex frames before turn/start response")
                self.deferred.append(frame)
            elif "id" in frame and "method" in frame:
                await self.reject(frame["id"])

    async def reject(self, request_id):
        await self.send(id=request_id, error={"code": -32601, "message": "Unsupported approval request"})

    async def approval(self, request_id, method, params):
        if method not in {COMMAND_APPROVAL, FILE_APPROVAL, PERMISSION_APPROVAL}:
            await self.reject(request_id)
            return
        if any(request_id == pending[0] for pending in self.approvals.values()):
            raise ValueError("Duplicate live Codex approval request ID")
        deny = {"decision": "decline"}
        approve = None
        arguments = {}
        if method == COMMAND_APPROVAL:
            choices = params.get("availableDecisions")
            if choices is not None and "decline" not in choices:
                if "cancel" not in choices:
                    await self.reject(request_id)
                    return
                deny = {"decision": "cancel"}
            if (params.get("kind", "command") == "command" and params.get("command")
                    and not any(params.get(key) is not None for key in (
                        "networkApprovalContext", "additionalPermissions", "proposedExecpolicyAmendment",
                        "proposedNetworkPolicyAmendments")) and (choices is None or "accept" in choices)):
                approve = {"decision": "accept"}
            name = "run_command"
            question = "Allow this Codex command once under the current sandbox and approval policy?"
            arguments = {"command": str(params.get("command") or "")[:MAX_TEXT]}
        elif method == PERMISSION_APPROVAL:
            deny = {"permissions": {}, "scope": "turn"}
            name = "read_file"
            question = "Allow Codex to read this file for this turn?"
            if grant := read_grant(params, self.cwd):
                relative, permissions = grant
                arguments = {"path": relative}
                approve = {"permissions": permissions, "scope": "turn"}
        if (approve is None or self.stopping or params.get("threadId") != self.thread_id
                or params.get("turnId") != self.turn_id or len(self.approvals) >= 32):
            # File changes, persistent approvals and privilege expansion are not exposed.
            await self.send(id=request_id, result=deny)
            return
        token = uuid4().hex
        self.approvals[token] = (request_id, method, approve, deny, params)
        emit({"type": "codex_approval", "token": token, "question": question, "tool_name": name,
              "arguments": arguments})

    async def run(self):
        emit({"type": "codex_ready"})
        await self.rpc("initialize", {"clientInfo": {"name": "lavender", "version": "0.1.0"},
                                      "capabilities": {"experimentalApi": True}})
        await self.send(method="initialized")
        context = self.ticket.context
        session = context["codex_session_id"]
        policy = {"approvalPolicy": APPROVAL_POLICY, "approvalsReviewer": "user"}
        params = {**policy, "cwd": str(self.cwd), "sandbox": "read-only"}
        if session is not None:
            params.update(threadId=session, excludeTurns=True)
        opened = await self.rpc("thread/resume" if session else "thread/start", params)
        if (opened.get("approvalPolicy") != APPROVAL_POLICY or opened.get("approvalsReviewer") != "user"
                or opened.get("sandbox", {}).get("type") != "readOnly"
                or opened["sandbox"].get("networkAccess", False) is not False
                or not isinstance(opened.get("cwd"), str) or not Path(opened["cwd"]).is_absolute()
                or Path(opened["cwd"]).resolve() != self.cwd):
            raise ValueError("Codex did not confirm the required sandbox, approval policy and cwd")
        self.thread_id = opened["thread"]["id"]
        if not isinstance(self.thread_id, str) or not self.thread_id or (session and self.thread_id != session):
            raise ValueError("Invalid Codex session identity")
        emit({"type": "codex_submit", "session_id": self.thread_id})
        while not self.submitted and not self.stopping:
            await self.controls()
            if not self.submitted:
                await asyncio.sleep(POLL_S)
        if self.stopping:
            raise ValueError("Codex turn interrupted before submission")
        input_text = context["codex_prompt"]
        turn_settings = context.get("thread_settings", {})
        overrides = {key: turn_settings[field] for key, field in (("model", "model"), ("effort", "reasoning_effort"))
                     if turn_settings.get(field) is not None}
        response = await self.rpc("turn/start", {**policy, **overrides, "threadId": self.thread_id, "cwd": str(self.cwd),
                                                 "sandboxPolicy": SANDBOX_POLICY,
                                                 "input": [{"type": "text", "text": input_text}]})
        self.turn_id = response["turn"]["id"]
        if not isinstance(self.turn_id, str) or not self.turn_id:
            raise ValueError("Invalid Codex turn identity")
        if self.stopping:
            await self.interrupt()
        else:
            emit({"type": "codex_steer_ready"})
        usage = None
        while True:
            deferred = bool(self.deferred)
            frame = self.deferred.popleft() if deferred else await self.read()
            if frame is None:
                await self.controls()
                continue
            if frame.get("method") == "serverRequest/resolved" and "id" not in frame:
                params = frame.get("params") or {}
                request_id = params.get("requestId")
                if params.get("threadId") == self.thread_id and type(request_id) in (str, int):
                    for token, pending in self.approvals.items():
                        if request_id == pending[0]:
                            del self.approvals[token]
                            emit({"type": "codex_approval_resolved", "token": token})
                            break
                continue
            if not deferred:
                await self.controls()
            method, params = frame.get("method"), frame.get("params") or {}
            if method is None and type(frame.get("id")) is int and frame["id"] in self.steers:
                steer_id = self.steers.pop(frame["id"])
                result = frame.get("result")
                accepted = "error" not in frame and isinstance(result, dict) and result.get("turnId") == self.turn_id
                emit({"type": "codex_steer_result", "steer_id": steer_id, "accepted": accepted})
                continue
            if method is not None and "id" in frame:
                await self.approval(frame["id"], method, params)
                continue
            if params.get("threadId") != self.thread_id:
                continue
            if method == "turn/completed":
                turn = params["turn"]
                if turn["id"] != self.turn_id:
                    continue
                for steer_id in self.steers.values():
                    emit({"type": "codex_steer_result", "steer_id": steer_id, "accepted": False})
                self.steers.clear()
                if usage is not None:
                    emit(UsageEvent(usage=usage))
                if turn["status"] != "completed" or self.stopping:
                    error = turn.get("error") or {}
                    return FailedReport(reason=f"Codex turn {turn['status']}: {str(error.get('message') or 'no further detail')[:1000]}",
                                        retryable=False)
                for item in turn.get("items", []):
                    self.finish_item(item)
                candidates = list(self.final.values()) or list(self.text.values())
                summary = next((text for text in reversed(candidates) if text.strip()), "Codex turn completed.")
                return DeliveredReport(summary=summary)
            if params.get("turnId") != self.turn_id:
                continue
            if method == "thread/tokenUsage/updated":
                usage = _turn_usage(params) or usage
            elif method == "item/agentMessage/delta":
                delta, item_id = params["delta"], params["itemId"]
                self.text[item_id] = (self.text.get(item_id, "") + delta)[:MAX_TEXT]
                if delta:
                    emit(ProgressEvent(message=delta[:MAX_TEXT]))
            elif method == "item/completed":
                self.finish_item(params["item"])

    def finish_item(self, item):
        if item.get("type") == "agentMessage" and item.get("text"):
            self.final[item["id"]] = item["text"][:MAX_TEXT]


async def main():
    process = None
    try:
        path = Path(sys.argv[1]).resolve(strict=True)
        ticket = Ticket.model_validate_json(path.read_bytes())
        bridge_argv = argv()
        try:
            process = await asyncio.create_subprocess_exec(*bridge_argv, stdin=asyncio.subprocess.PIPE,
                                                           stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                                                           limit=MAX_FRAME)
        except FileNotFoundError:
            raise ValueError("Codex app-server executable not found; check PATH") from None
        report = await Bridge(process, ticket, path.parent).run()
    except (OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        report = FailedReport(reason=f"Codex adapter: {reason[:1000]}", retryable=False)
    finally:
        if process is not None:
            process.stdin.close()
            # Drain output while allowing the server to shut down on stdin EOF.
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
