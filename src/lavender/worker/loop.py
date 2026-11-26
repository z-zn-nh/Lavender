"""Built-in LLM Worker: ModelClient act loop with four workspace tools."""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import time
from typing import Callable

from pydantic import JsonValue, ValidationError

from lavender.constants import TOOL_OUTPUT_LIMIT, TURN_OUTPUT_LIMIT
from lavender.model import ChatRequest, ChatResponse, ModelClient, ToolCall, ToolDescription, ToolExchange, ToolResult
from lavender.model.openai_compat import ModelError, RetryableModelError
from lavender.models import (
    Budget, DeliveredReport, FailedReport, Message, ProgressEvent, SideEffectEvent,
    StuckReport, Ticket, UsageEvent, WorkerEvent,
)
from lavender.models.worker import WorkerModelCall, WorkerModelReply
from lavender.worker.watchdog import Watchdog, WatchdogBreach


def _safe_task_path():
    from lavender.tasks.snapshots import safe_task_path
    return safe_task_path

TOOLS = [
    ToolDescription(
        name="read_file",
        description="Read a UTF-8 text file inside the working directory. Use for requested read-back; "
                    "if the content matches and the work is complete, call finish next.",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    ),
    ToolDescription(
        name="write_file",
        description="Write a UTF-8 text file inside the working directory. A success result confirms "
                    "the write; do not rewrite unchanged content to verify it. Use read_file for read-back.",
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["path", "content"],
        },
    ),
    ToolDescription(
        name="list_dir",
        description="List files and directories inside the working directory.",
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}},
        },
    ),
    ToolDescription(
        name="finish",
        description="Finish the Run with delivered, stuck, or failed.",
        parameters={
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": ["delivered", "stuck", "failed"]},
                "summary": {"type": "string"},
                "artifacts": {"type": "array", "items": {"type": "string"}},
                "question": {"type": "string"},
                "need": {"type": "string", "enum": ["answer", "approval", "blocked", "permission"],
                         "description": "Use permission when asking for access; approval in an outline Run is for the outline."},
                "reason": {"type": "string"},
                "handoff_ref": {"type": "string"},
            },
            "required": ["status"],
        },
    ),
]


def emit_event(event: WorkerEvent) -> None:
    print(event.model_dump_json(), flush=True)


def _optional_string(arguments: dict[str, JsonValue], name: str) -> str | None:
    value = arguments.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    return value


def _normalize_display_text(text: str) -> str:
    """Repair double-escaped lists only in built-in Worker display fields."""
    if "\n" in text or "\r" in text or r"\n" not in text:
        return text
    # Preserve code (including inline/indented code), drive paths and UNC paths.
    # Skip the whole message when ambiguous rather than decoding embedded data.
    if ("`" in text or "~~~" in text or text.startswith(("    ", "\t", r"\t"))
            or re.search(r"(?<![A-Za-z0-9_])[A-Za-z]:\\|\\\\", text)):
        return text
    # An escaped newline followed by a list marker is evidence of formatting;
    # ordinary prose such as a literal escape explanation is left untouched.
    if not re.search(r"\\n(?:[ \t]|\\t)*(?:\d+[.)、]|[-*+•])(?:[ \t]|\\t)", text):
        return text
    return text.replace(r"\r\n", "\r\n").replace(r"\n", "\n").replace(r"\t", "\t")


def _report_from_arguments(arguments: dict[str, JsonValue]) -> DeliveredReport | StuckReport | FailedReport:
    status = arguments.get("status")
    if status == "delivered":
        summary = arguments.get("summary", "")
        if not isinstance(summary, str):
            raise ValueError("summary must be a string")
        artifacts = arguments.get("artifacts", [])
        if not isinstance(artifacts, list) or any(not isinstance(item, str) for item in artifacts):
            raise ValueError("artifacts must be a list of strings")
        return DeliveredReport(summary=_normalize_display_text(summary), artifacts=artifacts,
                               handoff_ref=_optional_string(arguments, "handoff_ref"))
    if status == "stuck":
        question = arguments.get("question")
        if not isinstance(question, str) or not question.strip():
            raise ValueError("stuck requires a question")
        return StuckReport(question=question, need=arguments.get("need", "answer"),
                           handoff_ref=_optional_string(arguments, "handoff_ref"))
    if status == "failed":
        reason = arguments.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("failed requires a reason")
        return FailedReport(reason=reason,
                            handoff_ref=_optional_string(arguments, "handoff_ref"))
    raise ValueError(f"invalid finish status: {status!r}")


def _as_text(value: JsonValue) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


class CoreWorkerModel:
    """One outstanding model call over the private runner pipes. No HTTP or DB here."""

    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.turn = 0
        self.waited_s = 0.0

    def active_time(self) -> float:
        return time.monotonic() - self.waited_s

    async def chat(self, request: ChatRequest) -> ChatResponse:
        self.turn += 1
        call = WorkerModelCall(run_id=self.run_id, turn=self.turn, request=request.model_dump(
            mode="json", include={"messages", "tool_history"},
        ))
        print(call.model_dump_json(), flush=True)
        line = sys.stdin.buffer.readline()
        if not line:
            raise ModelError("core closed the Worker model channel")
        reply = WorkerModelReply.model_validate_json(line)
        if (reply.run_id, reply.turn) != (self.run_id, self.turn):
            raise ModelError("mismatched Worker model reply")
        self.waited_s += reply.waited_s
        if reply.error is not None:
            error = RetryableModelError if reply.retryable else ModelError
            raise error(reply.error)
        return ChatResponse.model_validate(reply.response)


class Worker:
    def __init__(self, ticket: Ticket, workdir: str | Path, model: ModelClient,
                 emit: Callable[[WorkerEvent], None] | None = None) -> None:
        self.ticket = ticket
        self.workdir = Path(workdir).resolve()
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.model = model
        self.emit = emit if emit is not None else emit_event
        self.watchdog = (Watchdog(self.workdir, now=model.active_time)
                         if isinstance(model, CoreWorkerModel) else Watchdog(self.workdir))
        self._turns = 0
        self._last_results: list[ToolResult] = []
        self._history: list[ToolExchange] = []
        outline = ""
        if ticket.context.get("outline_policy") == "required":
            outline = ("This Run is for planning only. Do not write files. Call finish with status=stuck, "
                       "need=approval, and a 3-5 line outline in question. Use need=permission instead "
                       "if missing access prevents planning.\n")
        if error := ticket.context.get("outline_error"):
            outline += f"Correct the previous outline submission: {error}\n"
        self._message = Message(
            conversation_id="worker",
            content=(
                f"{outline}Working directory: {self.workdir}\n"
                f"Ticket:\n{json.dumps(ticket.model_dump(mode='json'), ensure_ascii=False, indent=2)}"
            ),
        )

    def _emit(self, event: WorkerEvent) -> None:
        if isinstance(event, ProgressEvent):
            event = event.model_copy(update={"message": _normalize_display_text(event.message)})
        self.emit(event)

    def _request(self, results: list[ToolResult]) -> ChatRequest:
        return ChatRequest(
            phase="act",
            role="worker",
            conversation_id="worker",
            messages=[self._message],
            tools=TOOLS,
            tool_results=results,
            tool_history=list(self._history),
            context={
                "ticket": self.ticket.model_dump(mode="json"),
                "working_directory": str(self.workdir),
                "turn": self._turns,
            },
        )

    def _shared_mount(self) -> Path | None:
        shared_cfg = self.ticket.context.get("shared") if isinstance(self.ticket.context, dict) else None
        if not isinstance(shared_cfg, dict):
            return None
        raw = shared_cfg.get("path")
        if not isinstance(raw, str) or not raw:
            return None
        safe_task_path = _safe_task_path()
        try:
            candidate = Path(raw)
            if not candidate.is_absolute():
                candidate = self.workdir / candidate
            resolved = candidate.resolve()
            if not resolved.exists() and not candidate.is_symlink():
                return None
            safe_task_path(resolved, resolved)
        except (OSError, RuntimeError, ValueError):
            return None
        return resolved

    def _attachments_mount(self) -> Path | None:
        att_cfg = self.ticket.context.get("attachments_mount") if isinstance(self.ticket.context, dict) else None
        raw = att_cfg.get("path") if isinstance(att_cfg, dict) else None
        if not isinstance(raw, str) or not raw:
            default_att = self.workdir / "attachments"
            has_atts = isinstance(self.ticket.context, dict) and bool(self.ticket.context.get("attachments"))
            if not has_atts or not default_att.exists():
                return None
            raw = "attachments"
        safe_task_path = _safe_task_path()
        try:
            candidate = Path(raw)
            if not candidate.is_absolute():
                candidate = self.workdir / candidate
            resolved = candidate.resolve()
            if not resolved.exists() and not candidate.is_symlink():
                return None
            safe_task_path(resolved, resolved)
        except (OSError, RuntimeError, ValueError):
            return None
        return resolved

    @staticmethod
    def _normalize_subpath(value: str) -> str:
        normalized = value.replace("\\", "/")
        while normalized.startswith("./"):
            normalized = normalized[2:]
        return normalized.rstrip("/")

    @classmethod
    def _is_mount_subpath(cls, value: str, mount_name: str) -> bool:
        normalized = cls._normalize_subpath(value)
        return (normalized == mount_name or normalized.startswith(mount_name + "/")) and ".." not in Path(normalized).parts

    def _resolve_mount_alias(self, value: str, mount_name: str, mount_root: Path) -> Path | None:
        normalized = self._normalize_subpath(value)
        if not ((normalized == mount_name or normalized.startswith(mount_name + "/")) and ".." not in Path(normalized).parts):
            return None
        sub = normalized[len(mount_name):].lstrip("/")
        alias = mount_root / sub if sub else mount_root
        safe_task_path = _safe_task_path()
        try:
            alias_resolved = alias.resolve()
            if alias_resolved == mount_root or alias_resolved.is_relative_to(mount_root):
                safe_task_path(mount_root, alias, allow_missing=False, expect_file=False)
                return alias_resolved
        except (OSError, RuntimeError, ValueError):
            return None
        return None

    def _resolve(self, value: str, *, allow_shared: bool = False) -> Path | None:
        shared_root = self._shared_mount()
        attachments_root = self._attachments_mount()
        safe_task_path = _safe_task_path()
        for mount_name, mount_root in (("shared", shared_root), ("attachments", attachments_root)):
            if mount_root is not None and self._is_mount_subpath(value, mount_name):
                if not allow_shared:
                    return None
                return self._resolve_mount_alias(value, mount_name, mount_root)
        try:
            raw_path = Path(value)
            candidate = raw_path if raw_path.is_absolute() else self.workdir / raw_path
            resolved = candidate.resolve()
        except (OSError, RuntimeError, ValueError):
            return None
        if resolved.is_relative_to(self.workdir):
            for ro_root in (shared_root, attachments_root):
                if ro_root is not None and (resolved == ro_root or resolved.is_relative_to(ro_root)):
                    if not allow_shared:
                        return None
                    try:
                        safe_task_path(self.workdir, candidate, allow_missing=False, expect_file=False)
                        rel_ro = resolved.relative_to(ro_root)
                        safe_task_path(ro_root, ro_root / rel_ro, allow_missing=False, expect_file=False)
                    except ValueError:
                        return None
                    return resolved
            try:
                safe_task_path(self.workdir, candidate, allow_missing=not allow_shared, expect_file=False)
            except ValueError:
                return None
            return resolved
        if allow_shared:
            for ro_root in (shared_root, attachments_root):
                if ro_root is not None and (resolved == ro_root or resolved.is_relative_to(ro_root)):
                    try:
                        safe_task_path(ro_root, resolved, allow_missing=False, expect_file=False)
                    except ValueError:
                        return None
                    return resolved
        return None

    async def _execute(self, call: ToolCall):
        arguments = call.arguments
        if call.name == "finish":
            try:
                report = _report_from_arguments(arguments)
            except (ValidationError, ValueError, TypeError) as exc:
                return ToolResult(name=call.name, error=str(exc)), None, None
            return ToolResult(name=call.name, value={"status": report.status}), report, None

        if call.name not in {"read_file", "write_file", "list_dir"}:
            return ToolResult(name=call.name, error=f"Unknown tool: {call.name}"), None, None
        if call.name == "write_file" and self.ticket.permissions.tools \
                and "write_file" not in self.ticket.permissions.tools:
            return ToolResult(name=call.name, error="This Run has no file write authorization"), None, None

        value = arguments.get("path", "." if call.name == "list_dir" else None)
        if not isinstance(value, str) or not value:
            return ToolResult(name=call.name, error="path is required"), None, None
        attachments_root = self._attachments_mount()
        if call.name == "write_file" and (
            self._is_mount_subpath(value, "attachments")
            or (attachments_root is not None and (
                (self.workdir / Path(value)).resolve() == attachments_root
                or (self.workdir / Path(value)).resolve().is_relative_to(attachments_root)
            ))
        ):
            self.watchdog.overreach(call.name, value)
            return ToolResult(name=call.name, error=f"attachments/ is read-only: {value}"), None, None
        allow_shared = call.name in {"read_file", "list_dir"}
        path = self._resolve(value, allow_shared=allow_shared)
        if path is None:
            self.watchdog.overreach(call.name, value)
            return ToolResult(name=call.name,
                              error=f"path outside working directory: {value}"), None, None

        try:
            if call.name == "read_file":
                if not path.is_file():
                    raise FileNotFoundError(f"not a file: {value}")
                return ToolResult(name=call.name,
                                  value=path.read_text(encoding="utf-8", errors="replace")), None, None
            if call.name == "list_dir":
                if not path.is_dir():
                    raise NotADirectoryError(f"not a directory: {value}")
                entries = sorted(entry.name + ("/" if entry.is_dir() else "")
                                 for entry in path.iterdir())
                return ToolResult(name=call.name, value="\n".join(entries)), None, None

            shared_root = self._shared_mount()
            if shared_root is not None and (path == shared_root or path.is_relative_to(shared_root)):
                self.watchdog.overreach(call.name, value)
                return ToolResult(name=call.name, error=f"shared/ is read-only: {value}"), None, None
            if attachments_root is not None and (path == attachments_root or path.is_relative_to(attachments_root)):
                self.watchdog.overreach(call.name, value)
                return ToolResult(name=call.name, error=f"attachments/ is read-only: {value}"), None, None
            content = arguments.get("content")
            if not isinstance(content, str):
                raise ValueError("content must be a string")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8", newline="")
            relative = path.relative_to(self.workdir).as_posix()
            effect = SideEffectEvent(
                action="write",
                resource_key=f"file:{relative}",
                details={"path": relative, "characters": len(content)},
            )
            return ToolResult(name=call.name,
                              value=f"wrote {len(content)} characters to {relative}"), None, effect
        except Exception as exc:
            return ToolResult(name=call.name, error=str(exc)), None, None

    def _truncate_turn(self, results: list[ToolResult]) -> list[ToolResult]:
        remaining = TURN_OUTPUT_LIMIT
        truncated: list[ToolResult] = []
        for result in results:
            if result.error is not None:
                text = result.error[:TOOL_OUTPUT_LIMIT][:remaining]
                remaining -= len(text)
                truncated.append(ToolResult(name=result.name, value=None, error=text))
            else:
                text = _as_text(result.value)[:TOOL_OUTPUT_LIMIT][:remaining]
                remaining -= len(text)
                truncated.append(ToolResult(name=result.name, value=text))
        return truncated

    async def run(self) -> DeliveredReport | StuckReport | FailedReport:
        try:
            while True:
                self.watchdog.check_budget(self.ticket.budget)
                self._turns += 1
                self._emit(ProgressEvent(message=f"turn {self._turns}"))
                response = await self.model.chat(self._request(self._last_results))
                self._emit(UsageEvent(usage=response.usage, request_id=response.request_id))
                self.watchdog.check_budget(self.ticket.budget)

                if not response.tool_calls:
                    report = FailedReport(reason="model returned no tool calls")
                    self._emit(report)
                    return report

                results: list[ToolResult] = []
                errors: list[str] = []
                for call in response.tool_calls:
                    self.watchdog.before_call(call.name, call.arguments)
                    result, report, effect = await self._execute(call)
                    if effect is not None:
                        self._emit(effect)
                    self.watchdog.after_result(result.error)
                    if result.error:
                        errors.append(result.error)
                    if report is not None:
                        self._emit(report)
                        return report
                    results.append(result)

                self._last_results = self._truncate_turn(results)
                self._history.extend(
                    ToolExchange(call=call, result=result)
                    for call, result in zip(response.tool_calls, self._last_results, strict=True)
                )
                self.watchdog.after_turn(errors)
        except WatchdogBreach as breach:
            self._emit(breach.report)
            return breach.report
        except ModelError as exc:
            report = FailedReport(reason=f"model error: {exc}", retryable=exc.retryable)
            self._emit(report)
            return report
        except Exception as exc:
            report = FailedReport(reason=f"worker error: {exc}")
            self._emit(report)
            return report
