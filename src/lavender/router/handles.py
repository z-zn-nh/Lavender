import asyncio
from collections.abc import Callable, Iterable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import stat
from uuid import uuid4
from weakref import WeakKeyDictionary

from lavender.models import Brief, Event, Handle, Mandate, Message, Run, SideEffect, Task
from lavender.models.common import Permissions, utcnow
from lavender.redaction import redact, redact_output
from lavender.tasks.snapshots import (
    _lstat_if_present,
    is_link_or_reparse,
    rmtree_writable,
    safe_task_path,
    set_readonly,
    validate_relative_subpath,
)

from .activity import Activity, short_result, summarize
from .security import OUTBOUND_TOOL_RE, find_protected
from .tools import NON_RETRYABLE_BUDGET_ERRORS, PermissionRevoked, Tool, ToolContext, TurnState
from .watchdog import HandleClock, HandleStop, HandleStopped, HandleWatchdog
from .workspace import safe_workspace_path


_STOP_NOTICES = {
    HandleStop.REVOKED.value: "这一步的权限已撤回，已停止，不会自动重试。",
    HandleStop.REPEATED.value: "这项操作反复执行但没有进展，已停止，不会自动重试。",
    HandleStop.STEP_BUDGET.value: "这项操作已达到执行预算，已停止，不会自动重试。",
    HandleStop.TIME_BUDGET.value: "这项操作已达到时间预算，已停止后续操作，不会自动重试。",
    HandleStop.BUDGET_BLOCKED.value: "这项操作受预算限制，已停止，不会自动重试。",
    HandleStop.HEARTBEAT.value: "这项操作未按约定报告心跳，已停止后续操作，不会自动重试。",
}

_ABORT_CANCEL_NOTICE = "这项操作已停止，不会自动重试。"
_PROMOTED_NOTICE = "已将当前操作转入后台任务继续处理，不会重复执行已完成步骤。"

PROMOTABLE_HANDLE_TOOLS = frozenset({"run_command"})
_AUTO_WRITE_DECISIONS = frozenset({"auto", "log"})
_SAFE_HANDLE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
_MAX_CAPTURE_CHARS = 256 * 1024

_UNSAFE_EFFECT_ACTIONS = frozenset({
    "send",
    "spend",
    "delete",
    "write_outside_workspace",
    "outbound",
    "ws_delete",
    "web_fetch",
    "web_search",
})


def _validate_handle_id(handle_id: str) -> str:
    if (
        not isinstance(handle_id, str)
        or not _SAFE_HANDLE_ID_RE.fullmatch(handle_id)
        or ".." in handle_id
    ):
        raise ValueError(f"Unsafe handle id {handle_id!r}")
    return handle_id


def _redact_value(value):
    if isinstance(value, str):
        return redact_output(redact(value))
    if isinstance(value, dict):
        return {str(k): _redact_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redact_value(item) for item in value]
    return value


@dataclass
class _PromoteLockEntry:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0


@dataclass
class _Execution:
    handle: Handle
    tool: Tool | None = None
    approved_tiers: frozenset[str] = frozenset()
    activity: Activity | None = None
    watchdog: HandleWatchdog | None = None
    status: str = "failed"
    result: object = None
    error: str | None = None
    summary: str | None = None
    finished: bool = False
    stdout_chunks: list[str] = field(default_factory=list)
    stderr_chunks: list[str] = field(default_factory=list)
    stdout_chars: int = 0
    stderr_chars: int = 0
    performed_steps: list[dict] = field(default_factory=list)
    pending_side_effects: list[SideEffect] = field(default_factory=list)
    partial_result: object = None
    adopted_operation: asyncio.Task | None = None
    active_processes: int = 0
    in_flight_fast: int = 0
    unconfirmed_external: bool = False
    unsafe_effect_reason: str | None = None
    promoting: bool = False
    defer_db_transition: bool = False


@dataclass
class _LockWaiter:
    seq: int
    owner_id: str
    keys: frozenset[str]
    future: asyncio.Future[None]


class ResourceLocks:
    """Atomic FIFO multi-key resource lock shared across Handles and core ops."""

    def __init__(self) -> None:
        self._locks: dict[str, str] = {}
        self._waiters: list[_LockWaiter] = []
        self._seq = 0
        self._on_release: Callable[[], None] | None = None

    def next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def is_locked(self, key: str) -> bool:
        return key in self._locks

    def owner(self, key: str) -> str | None:
        return self._locks.get(key)

    def try_acquire(
        self,
        owner_id: str,
        keys: Iterable[str],
        *,
        blocked_keys: Iterable[str] = (),
    ) -> bool:
        key_set = frozenset(keys)
        if not key_set:
            return True
        reserved = set(self._locks)
        reserved.update(blocked_keys)
        for waiter in self._waiters:
            if not waiter.future.done():
                reserved.update(waiter.keys)
        if key_set & reserved:
            return False
        for key in key_set:
            self._locks[key] = owner_id
        return True

    def notify_waiters(self, reserved: set[str] | None = None, *, max_seq: int | None = None) -> set[str]:
        held = set(self._locks) if reserved is None else reserved
        remaining: list[_LockWaiter] = []
        for waiter in self._waiters:
            if waiter.future.done():
                continue
            if max_seq is not None and waiter.seq > max_seq:
                remaining.append(waiter)
                continue
            if waiter.keys & held:
                held.update(waiter.keys)
                remaining.append(waiter)
                continue
            held.update(waiter.keys)
            for key in waiter.keys:
                self._locks[key] = waiter.owner_id
            waiter.future.set_result(None)
        self._waiters = remaining
        return held

    def release(self, owner_id: str, keys: Iterable[str] | None = None) -> None:
        if keys is None:
            for key in [k for k, v in self._locks.items() if v == owner_id]:
                del self._locks[key]
        else:
            for key in keys:
                if self._locks.get(key) == owner_id:
                    del self._locks[key]
        if self._on_release is not None:
            self._on_release()
        else:
            self.notify_waiters()

    def clear(self) -> None:
        self._locks.clear()
        for waiter in self._waiters:
            if not waiter.future.done():
                waiter.future.cancel()
        self._waiters.clear()

    @asynccontextmanager
    async def acquire(
        self,
        keys: Iterable[str],
        *,
        owner_id: str | None = None,
        blocked_keys_fn: Callable[[], Iterable[str]] | None = None,
    ):
        key_set = frozenset(keys)
        if not key_set:
            yield None
            return
        suffix = uuid4().hex
        token = f"{owner_id}:{suffix}" if owner_id else f"lock:{suffix}"
        seq = self.next_seq()
        blocked = blocked_keys_fn() if blocked_keys_fn is not None else ()
        if not self.try_acquire(token, key_set, blocked_keys=blocked):
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[None] = loop.create_future()
            waiter = _LockWaiter(seq=seq, owner_id=token, keys=key_set, future=fut)
            self._waiters.append(waiter)
            try:
                await fut
            except BaseException:
                self._waiters = [item for item in self._waiters if item is not waiter]
                if fut.done() and not fut.cancelled():
                    self.release(token, key_set)
                raise
        try:
            yield token
        finally:
            self.release(token, key_set)


_DEFAULT_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, ResourceLocks] = WeakKeyDictionary()


def default_resource_locks() -> ResourceLocks:
    """Return the per-event-loop ResourceLocks when no HandleManager is supplied."""
    loop = asyncio.get_running_loop()
    locks = _DEFAULT_LOCKS.get(loop)
    if locks is None:
        locks = ResourceLocks()
        _DEFAULT_LOCKS[loop] = locks
    return locks


def _write_json_atomic(target: Path, payload: dict) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


class HandleManager:
    """One core owns all locks; acquire every resource together or wait FIFO."""

    def __init__(self, router, *, clock: HandleClock | None = None, stop_timeout_s: float = 2.0) -> None:
        self.router = router
        self.repo = router.repo
        self._clock = clock
        self._stop_timeout_s = stop_timeout_s
        self._running: dict[str, asyncio.Task] = {}
        self._executions: dict[str, _Execution] = {}
        self._promote_locks: dict[str, _PromoteLockEntry] = {}
        self._resource_locks = ResourceLocks()
        self._resource_locks._on_release = self._drain
        self._locks = self._resource_locks._locks
        self._handle_seq: dict[str, int] = {}
        self._closing = False

    def _queued_keys(self) -> set[str]:
        keys: set[str] = set()
        for handle in self.repo.list(Handle, status="queued"):
            if handle.id in self._handle_seq:
                keys.update(handle.resource_keys)
        return keys

    @asynccontextmanager
    async def acquire(self, keys: Iterable[str], *, owner_id: str | None = None):
        async with self._resource_locks.acquire(
            keys, owner_id=owner_id, blocked_keys_fn=self._queued_keys,
        ) as token:
            yield token

    def recover(self) -> None:
        # Callbacks live in this process. Never silently rerun an interrupted action.
        for handle in self.repo.list(Handle):
            owned = handle.id in self._running or handle.id in self._handle_seq
            if not owned and handle.status in {"queued", "running"}:
                self.repo.transition_handle(handle.id, "failed", error="Core restarted; tool execution was interrupted")

    def _is_protected_workspace_rel(self, rel: str) -> str | None:
        if not rel or rel == ".":
            return None
        router_root = self.router.router_workspace.resolve()
        return find_protected(self.router.security.policy, rel, str(router_root / rel))

    def _write_decisions(self) -> frozenset[str]:
        # A Worker write grant covers both creating and replacing files.
        guard = self.router.security
        return frozenset({guard.decision("write"), guard.decision("overwrite")})

    def _promotable_kind_for(self, handle: Handle, tool: Tool | None = None) -> str | None:
        from lavender.tasks.tools import PROMOTED_HANDLE_KIND

        if handle.tool_name not in PROMOTABLE_HANDLE_TOOLS:
            return None
        if "_pi_stop_run_id" in handle.arguments or not handle.message_ids:
            return None
        if self.router._plugins.owner(handle.tool_name) is not None:
            return None
        resolved = tool or self.router.tools.get(handle.tool_name)
        if (
            resolved is None
            or not resolved.slow
            or resolved.network
            or resolved.action_tiers
            or getattr(resolved, "external", False)
            or OUTBOUND_TOOL_RE.match(resolved.name)
        ):
            return None
        for key in handle.resource_keys:
            if not isinstance(key, str) or not self._is_workspace_resource_key(key):
                return None
            if key.startswith("file:"):
                try:
                    rel = self._resolve_handle_resource_rel(key, handle, resolved)
                except (ValueError, OSError, RuntimeError):
                    return None
                if self._is_protected_workspace_rel(rel) is not None:
                    return None
        if resolved.read_path_arg and isinstance(handle.arguments.get(resolved.read_path_arg), str):
            try:
                rel = self._resolve_file_resource_rel(handle.arguments[resolved.read_path_arg])
            except (ValueError, OSError, RuntimeError):
                return None
            if self._is_protected_workspace_rel(rel) is not None:
                return None
        if resolved.write_path_arg and isinstance(handle.arguments.get(resolved.write_path_arg), str):
            try:
                rel = self._resolve_file_resource_rel(handle.arguments[resolved.write_path_arg])
            except (ValueError, OSError, RuntimeError):
                return None
            if self._is_protected_workspace_rel(rel) is not None:
                return None
            if "deny" in self._write_decisions():
                return None
        return PROMOTED_HANDLE_KIND

    def submit(self, handle: Handle, *, tool: Tool | None = None,
               approved_tiers: frozenset[str] = frozenset(),
               adopted_operation: asyncio.Task | None = None) -> Handle:
        if self._closing:
            raise RuntimeError("Handle manager is closing")
        self.repo.start_handle(handle)
        if not approved_tiers:
            kind = self._promotable_kind_for(handle, tool)
            if kind is not None:
                self.repo.append_event(
                    handle.conversation_id,
                    "handle.promotable",
                    {
                        "handle_id": handle.id,
                        "tool_name": handle.tool_name,
                        "promotable": True,
                        "promotable_kind": kind,
                    },
                    "core",
                )
        if adopted_operation is not None:
            # A queued operation may fail before any Handle can await it.
            adopted_operation.add_done_callback(self._consume_operation_error)
        self._executions[handle.id] = _Execution(
            handle, tool=tool, approved_tiers=approved_tiers, adopted_operation=adopted_operation)
        self._handle_seq[handle.id] = self._resource_locks.next_seq()
        self._drain()
        return self.repo.get(Handle, handle.id)

    @staticmethod
    def _consume_operation_error(task: asyncio.Task) -> None:
        if not task.cancelled():
            task.exception()

    @staticmethod
    def _cancel_adopted(execution: _Execution) -> None:
        task = execution.adopted_operation
        if task is not None and not task.done() and not task.cancelling():
            task.cancel()

    def bind_context(self, context: ToolContext) -> None:
        """Hook output and subprocess lifecycle on a handle or fast sub-action context."""
        if context.handle_id is None or getattr(context, "_w5w_bound", False):
            return
        execution = self._executions.get(context.handle_id)
        if execution is None:
            return
        setattr(context, "_w5w_bound", True)
        base_output = context.activity_output
        base_owned_process = context.owned_process

        def tracked_output(stream: str, chunk) -> None:
            if chunk:
                text = (chunk.decode("utf-8", "replace")
                        if isinstance(chunk, (bytes, bytearray)) else str(chunk))
                clean = redact_output(redact(text))
                if stream == "stderr":
                    remaining = max(0, _MAX_CAPTURE_CHARS - execution.stderr_chars)
                    if remaining > 0:
                        clipped = clean[:remaining]
                        execution.stderr_chunks.append(clipped)
                        execution.stderr_chars += len(clipped)
                else:
                    remaining = max(0, _MAX_CAPTURE_CHARS - execution.stdout_chars)
                    if remaining > 0:
                        clipped = clean[:remaining]
                        execution.stdout_chunks.append(clipped)
                        execution.stdout_chars += len(clipped)
            base_output(stream, chunk)

        @asynccontextmanager
        async def tracked_owned_process(spawn, cleanup):
            execution.active_processes += 1
            process = None
            try:
                async with base_owned_process(spawn, cleanup) as proc:
                    process = proc
                    yield proc
            except BaseException:
                if process is not None and getattr(process, "returncode", 0) is None:
                    execution.unconfirmed_external = True
                raise
            finally:
                if process is not None and getattr(process, "returncode", 0) is None:
                    execution.unconfirmed_external = True
                else:
                    execution.active_processes = max(0, execution.active_processes - 1)

        context.activity_output = tracked_output
        context.owned_process = tracked_owned_process

    def before_fast_step(self, context: ToolContext) -> None:
        if context.handle_id is None:
            return
        execution = self._executions.get(context.handle_id)
        if execution is None:
            return
        self.bind_context(context)
        tool = context.tool
        write_arg = tool.write_path_arg or ("path" if tool.name in {"ws_write", "ws_edit"} else None)
        if (tool.network or tool.action_tiers or OUTBOUND_TOOL_RE.match(tool.name)
                or tool.name not in {"ws_read", "ws_list", "ws_write", "ws_edit", "run_command"}
                or self.router._plugins.owner(tool.name) is not None):
            execution.unsafe_effect_reason = f"Handle performed non-promotable sub-action {tool.name!r}"
        elif write_arg and isinstance(context.arguments.get(write_arg), str):
            try:
                rel = self._resolve_file_resource_rel(context.arguments[write_arg])
                if self._is_protected_workspace_rel(rel) is not None:
                    execution.unsafe_effect_reason = f"Handle sub-action {tool.name!r} targets protected path {rel!r}"
            except (ValueError, OSError, RuntimeError):
                execution.unsafe_effect_reason = f"Handle sub-action {tool.name!r} targets path outside workspace"
        execution.in_flight_fast += 1

    def after_fast_step(self, context: ToolContext, result: object) -> None:
        if context.handle_id is None:
            return
        execution = self._executions.get(context.handle_id)
        if execution is None:
            return
        execution.in_flight_fast = max(0, execution.in_flight_fast - 1)
        redacted_result = _redact_value(result)
        execution.partial_result = redacted_result
        step_record = {
            "tool_name": context.tool.name,
            "arguments": _redact_value(dict(context.arguments)),
            "result": redacted_result,
        }
        execution.performed_steps.append(step_record)
        write_arg = context.tool.write_path_arg or ("path" if context.tool.name in {"ws_write", "ws_edit"} else None)
        if write_arg and isinstance(context.arguments.get(write_arg), str):
            try:
                rel = self._resolve_file_resource_rel(context.arguments[write_arg])
                if self._is_protected_workspace_rel(rel) is not None:
                    execution.unsafe_effect_reason = (
                        f"Handle sub-action {context.tool.name!r} touched protected path {rel!r}"
                    )
                    return
                resource_key = f"file:{rel}"
                existing = [
                    eff for eff in execution.pending_side_effects
                    if eff.action == context.tool.name and eff.resource_key == resource_key
                ]
                if not existing:
                    execution.pending_side_effects.append(SideEffect(
                        conversation_id=context.conversation_id,
                        handle_id=context.handle_id,
                        action=context.tool.name,
                        resource_key=resource_key,
                        details={"tool_name": context.tool.name, "path": rel, "confirmed": True},
                    ))
            except (ValueError, OSError, RuntimeError):
                execution.unsafe_effect_reason = f"Handle sub-action {context.tool.name!r} wrote outside workspace"

    def fail_fast_step(self, context: ToolContext, exc: BaseException) -> None:
        if context.handle_id is None:
            return
        execution = self._executions.get(context.handle_id)
        if execution is None:
            return
        execution.in_flight_fast = max(0, execution.in_flight_fast - 1)
        tool = context.tool
        if (tool.write_path_arg or tool.network or tool.action_tiers
                or OUTBOUND_TOOL_RE.match(tool.name)
                or tool.name in {"run_command", "ws_delete", "ws_write", "ws_edit"}):
            execution.unconfirmed_external = True

    def _is_promoted_handle_id(self, conversation_id: str, handle_id: object) -> bool:
        if not isinstance(handle_id, str) or not handle_id:
            return False
        return any(
            event.kind == "handle.promoted"
            and event.trust == "core"
            and event.payload.get("handle_id") == handle_id
            for event in self.repo.events(conversation_id=conversation_id)
        )

    def notify_stopped(self, completions: Iterable[Event]) -> set[int]:
        """Answer the original request before the model can replay a stopped action."""
        stopped = set()
        for event in completions:
            if event.kind not in {"handle.failed", "handle.cancelled"}:
                continue
            if event.kind == "handle.cancelled" and self._is_promoted_handle_id(
                event.conversation_id, event.payload.get("id")
            ):
                stopped.add(event.id)
                continue
            notice = _STOP_NOTICES.get(event.payload.get("error"))
            if notice is None:
                continue
            stopped.add(event.id)
            ids = [mid for mid in event.payload["message_ids"]
                   if self.repo.get(Message, mid).state == "open"]
            if ids:
                # reply() changes message state with the notice atomically. If
                # interrupted before consuming the completion, do not reply twice.
                self.repo.reply(event.conversation_id, notice, ids, trust="core")
        return stopped

    def _existing_promotion(self, handle: Handle) -> dict | None:
        for event in reversed(self.repo.events(conversation_id=handle.conversation_id)):
            if (event.kind == "handle.promoted" and event.trust == "core"
                    and event.payload.get("handle_id") == handle.id):
                payload = event.payload
                return {
                    "handle_id": handle.id,
                    "promoted": True,
                    "status": "promoted",
                    "task_id": payload.get("task_id"),
                    "brief_id": payload.get("brief_id"),
                    "run_id": payload.get("run_id"),
                    "handoff_path": payload.get("handoff_path"),
                    "shared_handoff_path": payload.get("shared_handoff_path"),
                }
        return None

    @staticmethod
    def _is_workspace_resource_key(key: str) -> bool:
        return key == "workspace" or key.startswith(("workspace:", "file:", "cmd:"))

    def _resolve_file_resource_rel(self, raw_path: str) -> str:
        """Resolve a workspace file reference or file: resource key relative to router_workspace."""
        if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
            raise ValueError(f"Invalid workspace file path {raw_path!r}")
        router_root = self.router.router_workspace.resolve()
        candidate = Path(raw_path)
        if candidate.is_absolute() and not candidate.is_relative_to(router_root):
            raise ValueError(f"Path {raw_path!r} escapes the Router workspace")
        # Check the original path for links/reparse points before resolving it.
        target = safe_workspace_path(router_root, raw_path)
        rel = target.relative_to(router_root).as_posix()
        if rel in {"", "."}:
            return "."
        _, clean_rel = validate_relative_subpath(
            router_root, rel, allow_missing=True, expect_file=False, reject_internal=True,
        )
        return clean_rel

    def _resolve_handle_resource_rel(self, key: str, handle: Handle, tool: Tool) -> str:
        raw = key.removeprefix("file:")
        candidate = Path(raw)
        router_root = self.router.router_workspace.resolve()
        core_root = self.router.workspace.resolve()
        if (candidate.is_absolute() and not candidate.is_relative_to(router_root)
                and candidate.is_relative_to(core_root)):
            # Only remap a key that Router.resource_keys() derives from a declared relative argument.
            for arg in (tool.read_path_arg, tool.write_path_arg):
                value = handle.arguments.get(arg) if arg else None
                if not isinstance(value, str) or not value.strip() or "\x00" in value:
                    continue
                relative = Path(value)
                if (not relative.anchor and core_root / relative == candidate
                        and (not relative.parts or relative.parts[0].casefold() != "tasks")):
                    safe_workspace_path(core_root, value)
                    return self._resolve_file_resource_rel(value)
        return self._resolve_file_resource_rel(raw)

    def _validate_promotable_handle(
        self,
        handle: Handle,
        execution: _Execution | None,
    ) -> tuple[Tool, list[str], str]:
        _validate_handle_id(handle.id)
        if handle.tool_name not in PROMOTABLE_HANDLE_TOOLS or "_pi_stop_run_id" in handle.arguments:
            raise ValueError(f"Handle tool {handle.tool_name!r} is not in the promotable workspace handle whitelist")
        tool = (execution.tool if execution is not None else None) or self.router.tools.get(handle.tool_name)
        if tool is None or tool.name not in PROMOTABLE_HANDLE_TOOLS or not tool.slow:
            raise ValueError(f"Handle tool {handle.tool_name!r} is not available for promotion")
        if self.router._plugins.owner(handle.tool_name) is not None:
            raise ValueError(f"Plugin handle {handle.tool_name!r} cannot be promoted")
        if tool.network or tool.action_tiers or getattr(tool, "external", False) or OUTBOUND_TOOL_RE.match(tool.name):
            raise ValueError(f"Handle tool {handle.tool_name!r} has non-replayable external side effects")
        if execution is not None and execution.approved_tiers:
            raise ValueError("Handle with approved external action tiers cannot be promoted")
        for key in handle.resource_keys:
            if not isinstance(key, str) or not self._is_workspace_resource_key(key):
                raise ValueError(f"Handle resource key {key!r} is not promotable")
            if key.startswith("file:"):
                rel = self._resolve_handle_resource_rel(key, handle, tool)
                if (hit := self._is_protected_workspace_rel(rel)) is not None:
                    raise ValueError(f"Handle resource targets protected workspace path ({hit}): {rel}")
        if tool.read_path_arg and isinstance(handle.arguments.get(tool.read_path_arg), str):
            rel = self._resolve_file_resource_rel(handle.arguments[tool.read_path_arg])
            if (hit := self._is_protected_workspace_rel(rel)) is not None:
                raise ValueError(f"Handle read argument targets protected workspace path ({hit}): {rel}")
        if tool.write_path_arg and isinstance(handle.arguments.get(tool.write_path_arg), str):
            rel = self._resolve_file_resource_rel(handle.arguments[tool.write_path_arg])
            if (hit := self._is_protected_workspace_rel(rel)) is not None:
                raise ValueError(f"Handle write argument targets protected workspace path ({hit}): {rel}")
            if "deny" in self._write_decisions():
                raise ValueError("Workspace write/overwrite is denied by current security policy")
        verified_ids, verified_quote = self.repo.verify_user_messages(
            handle.conversation_id, handle.message_ids,
        )
        revoked = self.repo.revoked_scopes(handle.conversation_id)
        scopes = {"*", handle.tool_name, *tool.action_tiers, *handle.resource_keys}
        if revoked & scopes:
            raise ValueError("Permission revoked for handle")
        return tool, verified_ids, verified_quote

    def _collect_handle_effects(self, handle: Handle, execution: _Execution) -> list[SideEffect]:
        db_effects = [
            eff for eff in self.repo.list(SideEffect, conversation_id=handle.conversation_id)
            if eff.handle_id == handle.id
        ]
        combined = list(db_effects)
        seen = {(eff.action, eff.resource_key) for eff in combined}
        for eff in execution.pending_side_effects:
            key = (eff.action, eff.resource_key)
            if key not in seen:
                combined.append(eff)
                seen.add(key)
        return combined

    def _validate_handle_effects(
        self,
        handle: Handle,
        execution: _Execution,
        *,
        allow_in_flight: bool,
    ) -> list[SideEffect]:
        if execution.unsafe_effect_reason:
            raise ValueError(execution.unsafe_effect_reason)
        if execution.unconfirmed_external:
            raise ValueError("Handle external execution termination is unconfirmed")
        if not allow_in_flight and (execution.active_processes > 0 or execution.in_flight_fast > 0):
            raise ValueError("Handle still has active or unconfirmed in-flight execution")
        effects = self._collect_handle_effects(handle, execution)
        for effect in effects:
            details = effect.details if isinstance(effect.details, dict) else {}
            if (details.get("confirmed") is False
                    or details.get("unconfirmed") is True
                    or details.get("status") in {"pending", "in_flight", "unknown", "unconfirmed"}):
                raise ValueError(f"Side effect {effect.id} ({effect.action}) is unconfirmed")
            if details.get("external") is True or details.get("non_replayable") is True:
                raise ValueError(f"Side effect {effect.id} ({effect.action}) is external or non-replayable")
            if effect.action in _UNSAFE_EFFECT_ACTIONS or OUTBOUND_TOOL_RE.match(effect.action):
                raise ValueError(f"Side effect action {effect.action!r} cannot be promoted")
            if not effect.resource_key or not self._is_workspace_resource_key(effect.resource_key):
                raise ValueError(
                    f"Side effect resource {effect.resource_key!r} is outside promotable workspace scope"
                )
            if effect.resource_key.startswith("file:"):
                rel = self._resolve_file_resource_rel(effect.resource_key.removeprefix("file:"))
                if (hit := self._is_protected_workspace_rel(rel)) is not None:
                    raise ValueError(f"Side effect targets protected workspace path ({hit}): {rel}")
                if (effect.action not in {"ws_read", "ws_list", "read", "read_file", "list_dir"}
                        and "deny" in self._write_decisions()):
                    raise ValueError("Handle write/overwrite side effect is denied by current security policy")
        return effects

    def _norm_workspace_rel(self, raw_path: str) -> str:
        return self._resolve_file_resource_rel(raw_path)

    def _handle_permissions(
        self,
        handle: Handle,
        tool: Tool,
        execution: _Execution,
        effects: list[SideEffect],
    ) -> Permissions:
        read_paths: list[str] = []
        write_paths: list[str] = []

        def add_read(raw: str) -> None:
            rel = self._norm_workspace_rel(raw)
            if (hit := self._is_protected_workspace_rel(rel)) is not None:
                raise ValueError(f"Refusing protected workspace path ({hit}): {rel}")
            if rel not in read_paths:
                read_paths.append(rel)

        def add_write(raw: str) -> None:
            rel = self._norm_workspace_rel(raw)
            if (hit := self._is_protected_workspace_rel(rel)) is not None:
                raise ValueError(f"Refusing write permission on protected workspace path ({hit}): {rel}")
            if rel not in write_paths:
                write_paths.append(rel)

        if tool.read_path_arg and isinstance(handle.arguments.get(tool.read_path_arg), str):
            add_read(handle.arguments[tool.read_path_arg])
        if tool.write_path_arg and isinstance(handle.arguments.get(tool.write_path_arg), str):
            add_write(handle.arguments[tool.write_path_arg])
        for step in execution.performed_steps:
            step_tool = self.router.tools.get(step.get("tool_name", ""))
            step_args = step.get("arguments") if isinstance(step.get("arguments"), dict) else {}
            if step_tool is not None:
                if step_tool.read_path_arg and isinstance(step_args.get(step_tool.read_path_arg), str):
                    add_read(step_args[step_tool.read_path_arg])
                write_arg = step_tool.write_path_arg or (
                    "path" if step_tool.name in {"ws_write", "ws_edit"} else None
                )
                if write_arg and isinstance(step_args.get(write_arg), str):
                    add_write(step_args[write_arg])
        for effect in effects:
            if effect.resource_key.startswith("file:"):
                raw = effect.resource_key.removeprefix("file:")
                if effect.action in {"ws_read", "ws_list", "read", "read_file", "list_dir"}:
                    add_read(raw)
                else:
                    add_write(raw)
        for key in handle.resource_keys:
            if key.startswith("file:"):
                rel = self._resolve_handle_resource_rel(key, handle, tool)
                if rel not in write_paths:
                    add_read(rel)

        tools = ["read_file", "list_dir"]
        decisions = self._write_decisions()
        if write_paths and "deny" in decisions:
            raise ValueError("Workspace write/overwrite policy denies promoting a write handle")
        if write_paths and "." not in write_paths and decisions <= _AUTO_WRITE_DECISIONS:
            tools.append("write_file")
        else:
            read_paths.extend(rel for rel in write_paths if rel not in read_paths)
            write_paths = []
        return Permissions(tools=tools, read_paths=read_paths, write_paths=write_paths, actions=[])

    def _abort_deferred_cancel(self, handle: Handle, error_code: str) -> None:
        now = utcnow()
        notice = _STOP_NOTICES.get(error_code, _ABORT_CANCEL_NOTICE)
        with self.repo.connection:
            self.repo.connection.execute("BEGIN IMMEDIATE")
            current = self.repo.get(Handle, handle.id)
            if current.status in {"queued", "running"}:
                cancelled = Handle.model_validate({
                    **current.model_dump(),
                    "status": "cancelled",
                    "result": None,
                    "error": error_code,
                    "finished_at": now,
                })
                self.repo._update(cancelled)
                self.repo._event(
                    handle.conversation_id,
                    "handle.cancelled",
                    cancelled.model_dump(mode="json"),
                    "core",
                )
                for message in self.repo.list(Message, waiting_handle_id=handle.id):
                    self.repo._message_update(message, state="open", waiting_handle_id=None)
            reply_targets = [
                self.repo.get(Message, mid)
                for mid in dict.fromkeys(handle.message_ids)
                if self.repo.get(Message, mid).state in {"open", "waiting_handle"}
            ]
            if reply_targets:
                reply_event = self.repo._event(
                    handle.conversation_id,
                    "reply.created",
                    {
                        "text": notice,
                        "message_ids": [m.id for m in reply_targets],
                        "waiting_user": False,
                    },
                    "core",
                )
                for message in reply_targets:
                    self.repo._message_update(
                        message,
                        covered_by=reply_event.id,
                        state="answered",
                        waiting_handle_id=None,
                    )
        self.repo._notify()

    def _seed_promoted_task_files(
        self,
        task: Task,
        run: Run,
        handle: Handle,
        handoff_payload: dict,
        permissions: Permissions,
        effects: list[SideEffect],
    ) -> str:
        from lavender.tasks.worker_runner import _stream_nofollow_to_temp

        _validate_handle_id(handle.id)
        core_ws = self.router.workspace.resolve()
        task_dir = safe_task_path(core_ws, core_ws / "tasks" / task.id, allow_missing=True, expect_file=False)
        shared_dir = safe_task_path(task_dir, task_dir / "shared", allow_missing=True, expect_file=False)
        shared_dir.mkdir(parents=True, exist_ok=True)
        shared_file = safe_task_path(
            shared_dir, shared_dir / f"handle-{handle.id}.json", allow_missing=True, expect_file=False,
        )
        if _lstat_if_present(shared_file) is not None:
            try:
                os.chmod(shared_file, 0o600)
            except OSError:
                pass
        _write_json_atomic(shared_file, handoff_payload)
        set_readonly(shared_file)

        # Seed any existing workspace files touched or referenced by the handle into
        # tasks/<task_id>/drafts/<run_id>/<rel> (and tasks/<task_id>/<rel> so retries also
        # inherit the baseline via _seed_draft_from_task) so WorkerRunner starts from the
        # stopped local state instead of replaying from scratch.
        candidate_rels: list[str] = []
        for rel in (*permissions.read_paths, *permissions.write_paths):
            if rel and rel != "." and rel not in candidate_rels:
                candidate_rels.append(rel)
        for effect in effects:
            if effect.resource_key.startswith("file:"):
                rel = self._norm_workspace_rel(effect.resource_key.removeprefix("file:"))
                if rel != "." and rel not in candidate_rels:
                    candidate_rels.append(rel)
        if candidate_rels:
            draft_dir = safe_task_path(
                task_dir, task_dir / "drafts" / run.id, allow_missing=True, expect_file=False,
            )
            draft_dir.mkdir(parents=True, exist_ok=True)
            router_ws = self.router.router_workspace.resolve()
            for rel in candidate_rels:
                src, clean_rel = validate_relative_subpath(
                    router_ws, rel, allow_missing=True, expect_file=False, reject_internal=True,
                )
                if (hit := self._is_protected_workspace_rel(clean_rel)) is not None:
                    raise ValueError(f"Refusing to seed protected workspace file ({hit}): {clean_rel}")
                info = _lstat_if_present(src)
                if info is None:
                    continue
                if is_link_or_reparse(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError(f"Refusing to seed linked or non-regular workspace file: {clean_rel}")
                validate_relative_subpath(
                    router_ws, clean_rel, allow_missing=False, expect_file=True, reject_internal=True,
                )
                _, dest_rel = validate_relative_subpath(
                    draft_dir, clean_rel, allow_missing=True, expect_file=False, reject_internal=True,
                )
                dest = safe_task_path(draft_dir, draft_dir / dest_rel, allow_missing=True, expect_file=False)
                dest.parent.mkdir(parents=True, exist_ok=True)
                _stream_nofollow_to_temp(src, info, dest)
                # Retry Runs inherit the exact same stopped baseline.
                _, task_dest_rel = validate_relative_subpath(
                    task_dir, clean_rel, allow_missing=True, expect_file=False, reject_internal=True,
                )
                task_dest = safe_task_path(
                    task_dir, task_dir / task_dest_rel, allow_missing=True, expect_file=False,
                )
                task_dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(dest, task_dest, follow_symlinks=False)
        return f"shared/handle-{handle.id}.json"

    async def promote(self, handle_id: str, *, conversation_id: str = "default") -> dict:
        """Stop a promotable handle first, persist its handoff state, and create a single-step dossier."""
        from lavender.tasks.tools import PROMOTED_HANDLE_KIND, promoted_handle_dossier

        if not isinstance(conversation_id, str) or not conversation_id.strip():
            raise ValueError("conversation_id is required to promote a handle")
        entry = self._promote_locks.get(handle_id)
        if entry is None:
            entry = _PromoteLockEntry()
            self._promote_locks[handle_id] = entry
        # Count holders and queued requests: release() can wake a waiter before it acquires.
        entry.users += 1
        try:
            async with entry.lock:
                handle = self.repo.get(Handle, handle_id)
                if handle.conversation_id != conversation_id:
                    raise ValueError(f"Handle {handle.id} does not belong to conversation {conversation_id!r}")
                _validate_handle_id(handle.id)
                existing = self._existing_promotion(handle)
                if existing is not None:
                    return existing
                if handle.status == "completed":
                    return {
                        "handle_id": handle.id,
                        "promoted": False,
                        "status": "completed",
                        "task_id": None,
                        "brief_id": None,
                        "run_id": None,
                        "handoff_path": None,
                        "shared_handoff_path": None,
                    }
                if handle.status in {"cancelled", "failed"}:
                    raise ValueError(f"Handle {handle.id} is already {handle.status}")
                if self._closing:
                    raise ValueError("Handle manager is closing")

                execution = self._executions.get(handle.id)
                if execution is None or (handle.id not in self._running and handle.id not in self._handle_seq):
                    raise ValueError(f"Handle {handle.id} has no active execution to stop safely")
                if execution.promoting:
                    raise ValueError(f"Handle {handle.id} is still stopping after an earlier promotion request")

                tool, verified_ids, verified_quote = self._validate_promotable_handle(handle, execution)
                self._validate_handle_effects(handle, execution, allow_in_flight=True)

                # 1. Stop the old handle action first so handle and task never execute concurrently.
                if handle.id in self._handle_seq and handle.id not in self._running:
                    self._handle_seq.pop(handle.id, None)
                    self._executions.pop(handle.id, None)
                    execution.promoting = True
                    execution.defer_db_transition = True
                    execution.finished = True
                    execution.status = "cancelled"
                    execution.error = HandleStop.CANCELLED.value
                else:
                    running_task = self._running.get(handle.id)
                    execution.promoting = True
                    execution.defer_db_transition = True
                    if running_task is not None:
                        if not running_task.done():
                            running_task.cancel()
                            try:
                                _, pending = await asyncio.wait({running_task}, timeout=self._stop_timeout_s)
                            except asyncio.CancelledError:
                                self._settle_abandoned_promotion(execution, running_task)
                                raise
                            if pending:
                                execution.unconfirmed_external = True
                                self._settle_abandoned_promotion(execution, running_task)
                                raise ValueError(
                                    "Timed out waiting for handle to stop after cancellation request; "
                                    "external execution termination is unconfirmed"
                                )
                        self._finish(execution, running_task)

                # 2. Check completion/cancellation race and post-stop safety.
                stored = self.repo.get(Handle, handle.id)
                if execution.status == "completed" or stored.status == "completed":
                    if stored.status != "completed":
                        self.repo.transition_handle(
                            handle.id, "completed", result=execution.result, error=None,
                        )
                    return {
                        "handle_id": handle.id,
                        "promoted": False,
                        "status": "completed",
                        "task_id": None,
                        "brief_id": None,
                        "run_id": None,
                        "handoff_path": None,
                        "shared_handoff_path": None,
                    }

                if execution.error == HandleStop.REVOKED.value:
                    self._abort_deferred_cancel(handle, HandleStop.REVOKED.value)
                    raise ValueError("Permission revoked for handle")

                if execution.status == "failed" or stored.status in {"cancelled", "failed"}:
                    if stored.status in {"queued", "running"}:
                        self.repo.transition_handle(
                            handle.id, execution.status, result=None, error=execution.error,
                        )
                    raise ValueError(f"Handle stopped with status {execution.status}: {execution.error}")

                if any(self._resource_locks.owner(key) == handle.id for key in handle.resource_keys):
                    self._abort_deferred_cancel(handle, HandleStop.CANCELLED.value)
                    raise ValueError("Handle resource lock release is unconfirmed")

                created_paths: list[Path] = []
                try:
                    tool, verified_ids, verified_quote = self._validate_promotable_handle(handle, execution)
                    effects = self._validate_handle_effects(handle, execution, allow_in_flight=False)
                    permissions = self._handle_permissions(handle, tool, execution, effects)

                    # 3. Persist the stopped handle output and side effects to a stable on-disk path first.
                    handoff_rel = f".lavender/handles/{handle.id}/handoff.json"
                    shared_rel = f"shared/handle-{handle.id}.json"
                    stdout_text = redact_output(redact("".join(execution.stdout_chunks)))
                    stderr_text = redact_output(redact("".join(execution.stderr_chunks)))
                    serialized_effects = [
                        {
                            "id": eff.id,
                            "handle_id": eff.handle_id,
                            "action": eff.action,
                            "resource_key": eff.resource_key,
                            "details": _redact_value(eff.details),
                        }
                        for eff in effects
                    ]
                    handoff_note_parts = [
                        f"Promoted from stopped handle {handle.id} ({handle.tool_name}).",
                        f"Read persisted handoff state at {shared_rel} (workspace copy: {handoff_rel}).",
                        "Continue from the stopped state and do not replay already completed side effects.",
                    ]
                    if serialized_effects:
                        effect_desc = ", ".join(
                            f"{item['action']}@{item['resource_key']}" for item in serialized_effects
                        )
                        handoff_note_parts.append(f"Completed side effects: {effect_desc}.")
                    if stdout_text.strip() or stderr_text.strip():
                        preview = (stdout_text.strip() or stderr_text.strip())[:500]
                        handoff_note_parts.append(f"Partial output before stop: {preview}")
                    handoff_note = redact_output(redact(" ".join(handoff_note_parts)))

                    handoff_payload = {
                        "handle_id": handle.id,
                        "conversation_id": handle.conversation_id,
                        "kind": PROMOTED_HANDLE_KIND,
                        "tool_name": handle.tool_name,
                        "arguments": _redact_value(dict(handle.arguments)),
                        "resource_keys": list(handle.resource_keys),
                        "source_message_ids": list(verified_ids),
                        "original_quote": verified_quote,
                        "status": "promoted",
                        "handoff_path": handoff_rel,
                        "shared_handoff_path": shared_rel,
                        "partial_output": {
                            "stdout": stdout_text,
                            "stderr": stderr_text,
                        },
                        "partial_result": _redact_value(execution.partial_result),
                        "performed_steps": _redact_value(list(execution.performed_steps)),
                        "side_effects": serialized_effects,
                        "permissions": permissions.model_dump(mode="json"),
                        "instruction": (
                            "Continue from the stopped handle state and on-disk handoff record. "
                            "Do not replay completed side effects."
                        ),
                    }

                    core_ws = self.router.workspace.resolve()
                    core_handle_dir = safe_task_path(
                        core_ws, core_ws / ".lavender" / "handles" / handle.id,
                        allow_missing=True, expect_file=False,
                    )
                    core_handoff_file = safe_task_path(
                        core_ws, core_handle_dir / "handoff.json",
                        allow_missing=True, expect_file=False,
                    )
                    created_paths.append(core_handle_dir)
                    _write_json_atomic(core_handoff_file, handoff_payload)

                    router_ws = self.router.router_workspace.resolve()
                    if router_ws != core_ws:
                        router_handle_dir = safe_task_path(
                            router_ws, router_ws / ".lavender" / "handles" / handle.id,
                            allow_missing=True, expect_file=False,
                        )
                        router_handoff_file = safe_task_path(
                            router_ws, router_handle_dir / "handoff.json",
                            allow_missing=True, expect_file=False,
                        )
                        created_paths.append(router_handle_dir)
                        _write_json_atomic(router_handoff_file, handoff_payload)
                    if not core_handoff_file.is_file():
                        raise ValueError("Failed to persist handle handoff file on disk")

                    # 4. Build the dossier from the verified user quote and persisted handoff path (0 model calls).
                    task, brief, mandate, run = promoted_handle_dossier(
                        handle,
                        verified_ids,
                        verified_quote,
                        permissions=permissions,
                        handoff_path=handoff_rel,
                        shared_handoff_path=shared_rel,
                        handoff_note=handoff_note,
                        handoff_payload=handoff_payload,
                        side_effects=serialized_effects,
                    )
                    task_dir = safe_task_path(
                        core_ws, core_ws / "tasks" / task.id, allow_missing=True, expect_file=False,
                    )
                    created_paths.append(task_dir)
                    self._seed_promoted_task_files(task, run, handle, handoff_payload, permissions, effects)

                    # 5. Commit handle cancellation, message settlement, dossier, side-effect links, and event atomically.
                    now = utcnow()
                    persisted_effect_ids = {
                        eff.id for eff in self.repo.list(SideEffect, conversation_id=handle.conversation_id)
                        if eff.handle_id == handle.id
                    }
                    with self.repo.connection:
                        self.repo.connection.execute("BEGIN IMMEDIATE")
                        current = self.repo.get(Handle, handle.id)
                        if current.status in {"queued", "running"}:
                            cancelled = Handle.model_validate({
                                **current.model_dump(),
                                "status": "cancelled",
                                "result": None,
                                "error": HandleStop.CANCELLED.value,
                                "finished_at": now,
                            })
                            self.repo._update(cancelled)
                            self.repo._event(
                                handle.conversation_id,
                                "handle.cancelled",
                                cancelled.model_dump(mode="json"),
                                "core",
                            )
                            for message in self.repo.list(Message, waiting_handle_id=handle.id):
                                self.repo._message_update(message, state="open", waiting_handle_id=None)

                        reply_targets = [
                            self.repo.get(Message, mid)
                            for mid in verified_ids
                            if self.repo.get(Message, mid).state in {"open", "waiting_handle"}
                        ]
                        if reply_targets:
                            reply_event = self.repo._event(
                                handle.conversation_id,
                                "reply.created",
                                {
                                    "text": _PROMOTED_NOTICE,
                                    "message_ids": [m.id for m in reply_targets],
                                    "waiting_user": False,
                                },
                                "core",
                            )
                            for message in reply_targets:
                                self.repo._message_update(
                                    message,
                                    covered_by=reply_event.id,
                                    state="answered",
                                    waiting_handle_id=None,
                                )

                        self.repo._insert(task)
                        self.repo._event(handle.conversation_id, "tasks.created", task.model_dump(mode="json"))
                        self.repo._insert_mandate(mandate)
                        self.repo._event(
                            handle.conversation_id,
                            "mandates.created",
                            mandate.model_dump(mode="json"),
                            "user_typed",
                        )
                        self.repo._insert(brief)
                        self.repo._event(handle.conversation_id, "briefs.created", brief.model_dump(mode="json"))
                        self.repo._insert(run)
                        self.repo._event(handle.conversation_id, "runs.created", run.model_dump(mode="json"))

                        for effect in effects:
                            linked = effect.model_copy(update={"run_id": run.id})
                            if effect.id in persisted_effect_ids:
                                self.repo._update(linked)
                            else:
                                self.repo._insert(linked)
                                self.repo._event(
                                    handle.conversation_id,
                                    "side_effects.created",
                                    linked.model_dump(mode="json"),
                                )

                        self.repo._event(
                            handle.conversation_id,
                            "handle.promoted",
                            {
                                "handle_id": handle.id,
                                "task_id": task.id,
                                "brief_id": brief.id,
                                "run_id": run.id,
                                "kind": PROMOTED_HANDLE_KIND,
                                "tool_name": handle.tool_name,
                                "handoff_path": handoff_rel,
                                "shared_handoff_path": shared_rel,
                                "source_message_ids": list(verified_ids),
                                "side_effect_ids": [eff.id for eff in effects],
                            },
                            "core",
                        )
                    self.repo._notify()
                    return {
                        "handle_id": handle.id,
                        "promoted": True,
                        "status": "promoted",
                        "task_id": task.id,
                        "brief_id": brief.id,
                        "run_id": run.id,
                        "handoff_path": handoff_rel,
                        "shared_handoff_path": shared_rel,
                    }
                except BaseException:
                    for path in reversed(created_paths):
                        with suppress(Exception):
                            rmtree_writable(path)
                    with suppress(Exception):
                        self._abort_deferred_cancel(handle, HandleStop.CANCELLED.value)
                    raise
        finally:
            entry.users -= 1
            if entry.users == 0:
                del self._promote_locks[handle_id]

    def _settle_abandoned_promotion(self, execution: _Execution, task: asyncio.Task) -> None:
        def settle(done: asyncio.Task) -> None:
            self._finish(execution, done)
            if execution.status == "cancelled":
                self._abort_deferred_cancel(execution.handle, execution.error or HandleStop.CANCELLED.value)

        if task.done():
            settle(task)
        else:
            task.add_done_callback(settle)

    def _drain(self) -> None:
        if self._closing:
            return
        # Queued rows left by a previous process have no live execution owner.
        queued = [handle for handle in self.repo.list(Handle, status="queued")
                  if handle.id in self._handle_seq]
        reserved = set(self._locks)
        # Interleave queued Handles and in-process ResourceLocks waiters in strict FIFO order.
        handle_idx = 0
        while handle_idx < len(queued):
            handle = queued[handle_idx]
            h_seq = self._handle_seq[handle.id]
            reserved = self._resource_locks.notify_waiters(reserved, max_seq=h_seq - 1)
            handle_idx += 1
            keys = set(handle.resource_keys)
            if keys & reserved:
                reserved.update(keys)
                continue
            self.repo.transition_handle(handle.id, "running")
            self._handle_seq.pop(handle.id, None)
            reserved.update(keys)
            self._locks.update({key: handle.id for key in keys})
            execution = self._executions[handle.id]
            callback = self._execute(execution)
            try:
                task = asyncio.create_task(callback, name=f"handle:{handle.id}")
            except Exception:
                callback.close()
                self._cancel_adopted(execution)
                self._executions.pop(handle.id)
                for key in keys:
                    del self._locks[key]
                reserved.difference_update(keys)
                self.repo.transition_handle(handle.id, "failed", error="Could not start tool execution")
                continue
            self._running[handle.id] = task
            task.add_done_callback(lambda done, run=execution: self._finish(run, done))
        self._resource_locks.notify_waiters(reserved)

    async def _execute(self, execution: _Execution) -> None:
        handle = execution.handle
        context = None
        watchdog = None
        try:
            tool = execution.tool or self.router.tools[handle.tool_name]
            watchdog = execution.watchdog = HandleWatchdog(
                tool.handle_policy, self._clock or asyncio.get_running_loop(), asyncio.current_task())
            context = ToolContext(self.router, handle.conversation_id, tool, handle.arguments,
                                  handle.message_ids, TurnState(), handle.id, watchdog=watchdog,
                                  approved_tiers=execution.approved_tiers)
            self.bind_context(context)
            execution.activity = self.router.activity.start(
                conversation_id=handle.conversation_id, tool=tool.name,
                summary=summarize(tool.name, handle.arguments),
                message_ids=list(handle.message_ids), arguments=handle.arguments)
            context.activity = execution.activity
            adopted = execution.adopted_operation
            if adopted is None:
                # Recheck when queued work actually starts, not only when submitted.
                await self.router.gate(context)
            else:
                # The foreground already gated the request before starting I/O.
                await self.router.check_revocations(context)
            watchdog.check()
            watchdog.start()
            raw = await tool.execute(context, handle.arguments) if adopted is None else await adopted
            if adopted is not None:
                await self.router.check_revocations(context)
            watchdog.check()
            result = self.router._tool_output(raw, context)
            if adopted is not None:
                self.router.security.after(context, raw)
            execution.summary = short_result(tool.name, result)
            execution.result = result
            execution.status = "completed"
        except asyncio.CancelledError:
            execution.status, execution.error = "cancelled", HandleStop.CANCELLED.value
        except PermissionRevoked:
            execution.status, execution.error = "cancelled", HandleStop.REVOKED.value
        except NON_RETRYABLE_BUDGET_ERRORS:
            execution.error = HandleStop.BUDGET_BLOCKED.value
        except HandleStopped as exc:
            execution.error = exc.reason.value
        except Exception as exc:
            execution.error = str(exc)
        finally:
            self._cancel_adopted(execution)
            if watchdog is not None:
                if watchdog.reason is not None:
                    reason = watchdog.reason
                    execution.status = ("cancelled" if reason in {HandleStop.REVOKED, HandleStop.CANCELLED}
                                        else "failed")
                    execution.result = None
                    execution.error = reason.value
                watchdog.close()
            if context is not None:
                context.activity = None

    def _finish(self, execution: _Execution, task: asyncio.Task) -> None:
        # Shutdown may finalize a done task before its queued callback runs.
        if execution.finished:
            return
        execution.finished = True
        self._cancel_adopted(execution)
        handle = execution.handle
        try:
            if task.cancelled():
                execution.status, execution.error = "cancelled", HandleStop.CANCELLED.value
            elif (error := task.exception()) is not None:
                execution.status, execution.error = "failed", str(error)
            if not (execution.defer_db_transition and execution.status == "cancelled"):
                self.repo.transition_handle(handle.id, execution.status,
                                            result=execution.result if execution.status == "completed" else None,
                                            error=execution.error)
        finally:
            try:
                if execution.activity is not None:
                    ok = execution.status == "completed"
                    short = "已取消" if execution.status == "cancelled" else execution.summary if ok else None
                    self.router.activity.finish(execution.activity, ok, short)
            finally:
                self._running.pop(handle.id, None)
                self._executions.pop(handle.id, None)
                self._resource_locks.release(handle.id, handle.resource_keys)

    async def close(self) -> None:
        tasks = list(self._running.items())
        operations = []
        for execution in self._executions.values():
            if execution.adopted_operation is not None:
                self._cancel_adopted(execution)
                operations.append(execution.adopted_operation)
        if not self._closing:
            self._closing = True
            for handle_id, task in tasks:
                if task.done():
                    continue
                watchdog = self._executions[handle_id].watchdog
                if watchdog is not None:
                    watchdog.stop(HandleStop.CANCELLED)
                task.cancel()
        await asyncio.gather(*(task for _, task in tasks), *operations, return_exceptions=True)
        for handle_id, task in list(self._running.items()):
            self._finish(self._executions[handle_id], task)
        for handle in self.repo.list(Handle, status="queued"):
            self.repo.transition_handle(handle.id, "cancelled", error=HandleStop.CANCELLED.value)
        self._handle_seq.clear()
        self._executions.clear()
        self._resource_locks.clear()
