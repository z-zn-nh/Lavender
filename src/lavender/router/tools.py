"""Trusted tool registrations and the cooperative async-handle execution contract."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
import os
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import JsonValue

from lavender.model import ToolDescription
from lavender.model.budget import BudgetBlocked
from lavender.model.rate_limit import TaskUsagePaused
from lavender.models import Message
from lavender.models.common import ActionTier

from .watchdog import HandlePolicy, HandleStop, HandleStopped, HandleWatchdog, Observation, fingerprint

if TYPE_CHECKING:
    from .core import Router


NON_RETRYABLE_BUDGET_ERRORS = (BudgetBlocked, TaskUsagePaused)


@dataclass(frozen=True)
class Tool:
    name: str
    execute: Callable[["ToolContext", dict[str, JsonValue]], Awaitable[JsonValue]]
    description: str = ""
    parameters: dict = field(default_factory=dict)
    slow: bool = False
    action_tiers: frozenset[ActionTier] = frozenset()
    network: bool = False
    read_path_arg: str | None = None
    write_path_arg: str | None = None
    resources: Callable[[dict], list[str]] = lambda _: []
    # Tier-1 inline tools do not append tool.completed to the Ledger (TASK-19).
    ledger: bool = True
    handle_policy: HandlePolicy = field(default_factory=HandlePolicy)
    # Multiplexed tools can declare outbound actions without tagging every result as fetched content.
    network_actions: frozenset[str] = frozenset()
    approval_preview: Callable[["ToolContext"], Awaitable[dict]] | None = None
    # Opaque code execution cannot prove a bounded set of effects from argv.
    opaque_execution: bool = False

    def describe(self) -> ToolDescription:
        return ToolDescription(name=self.name, description=self.description,
                               parameters=self.parameters, slow=self.slow)


def resource_key(key: str, workspace: Path) -> str:
    """Account keys are opaque; file and repo keys resolve against the workspace."""
    for prefix in ("file:", "repo:"):
        if key.startswith(prefix):
            path = Path(key[len(prefix):])
            if not path.is_absolute():
                path = workspace / path
            resolved = str(path.resolve())
            return prefix + (resolved.casefold() if os.name == "nt" else resolved)
    return key


class PermissionRevoked(Exception):
    pass


class ApprovalRequired(Exception):
    """Raised when the security layer needs the user to confirm one action.

    ``notice`` is an optional, already-localized chat line explaining why (used
    by the breaker and the destructive-command heuristics).
    """

    def __init__(self, message: str = "", notice: str | None = None) -> None:
        super().__init__(message)
        self.notice = notice


class SecurityDenied(Exception):
    """A hard security denial; only the trusted gate marks severe categories."""

    def __init__(self, message: str = "", *, severe_kind: str | None = None) -> None:
        super().__init__(message)
        self.severe_kind = severe_kind


@dataclass
class TurnState:
    read_outside_workspace: bool = False
    # Cumulative JSON characters produced, including results saved only to disk.
    output_chars: int = 0
    output_exhausted: bool = False
    # TASK-22: untrusted content entered this turn; later mutations need approval.
    tainted: bool = False
    loaded_plugins: set[str] = field(default_factory=set)


class ToolContext:
    def __init__(self, router: "Router", conversation_id: str, tool: Tool, arguments: dict,
                 message_ids: list[str], turn: TurnState, handle_id: str | None = None, *,
                 watchdog: HandleWatchdog | None = None,
                 approved_tiers: frozenset[str] = frozenset()) -> None:
        self.router = router
        self.conversation_id = conversation_id
        self.tool = tool
        self.arguments = arguments
        self.message_ids = message_ids
        self.turn = turn
        self.handle_id = handle_id
        self.activity = None  # set by the Router while an activity is live (TASK-20)
        # TASK-22: filled in by ``SecurityGuard.inspect`` before execution.
        self.security: dict | None = None
        # W5h: fingerprint the unclipped result only for observed Router calls.
        self.observe_result = False
        self.result_fingerprint: bytes | None = None
        self._correction_cursor = 0
        self._watchdog = watchdog
        # Internal continuation state, never taken from tool-call arguments.
        self.approved_tiers = approved_tiers
        self.approved_preview: dict | None = None

    @property
    def network(self) -> bool:
        action = self.arguments.get("action")
        return self.tool.network or (isinstance(action, str) and action in self.tool.network_actions)

    def activity_output(self, stream: str, chunk) -> None:
        """Stream transient output; only nonempty output counts as a heartbeat."""
        if not chunk or (self._watchdog is not None and not self._watchdog.output()):
            return
        activity = getattr(self, "activity", None)
        if activity is None:
            return
        if isinstance(chunk, (bytes, bytearray)):
            chunk = bytes(chunk).decode("utf-8", "replace")
        if isinstance(chunk, str):
            self.router.activity.output(activity, stream, chunk)

    def heartbeat(self) -> None:
        """Report liveness, not progress, for a tool with a heartbeat contract."""
        if self._watchdog is not None:
            self._watchdog.output()

    def _check_active(self) -> None:
        if self._watchdog is not None:
            if asyncio.current_task() is not self._watchdog.task:
                raise RuntimeError("Handle actions must run in the owning task")
            self._watchdog.check()

    async def _before_step(self) -> None:
        self._check_active()
        if self._watchdog is not None:
            # A loop of otherwise synchronous checkpoints must still let the core run.
            await asyncio.sleep(0)
            self._check_active()
        try:
            await self.router.check_revocations(self)
        except PermissionRevoked:
            if self._watchdog is not None:
                self._watchdog.stop(HandleStop.REVOKED)
            raise
        except NON_RETRYABLE_BUDGET_ERRORS:
            if self._watchdog is not None:
                self._watchdog.stop(HandleStop.BUDGET_BLOCKED)
            raise
        if self._watchdog is not None:
            self._watchdog.before_step()

    async def checkpoint(self, *, progress: JsonValue = None) -> None:
        """Call before a repeated action; pass a changed state token for real progress."""
        await self._before_step()
        if self._watchdog is not None:
            self._watchdog.checkpoint(progress)

    async def perform(self, tool_name: str, arguments: dict) -> JsonValue:
        """Run a registered fast sub-action through the same permission/approval gate."""
        self._check_active()
        tool = self.router.tools[tool_name]
        if tool.slow:
            raise ValueError("Nested actions must be fast tools")
        watchdog = self._watchdog
        if watchdog is not None:
            await self._before_step()
            call = fingerprint([tool_name, arguments])

            async def guarded_execute(context, args):
                # The nested gate can await. Recheck before allowing the actual effect.
                self._check_active()
                return await tool.execute(context, args)

            registered_tool = replace(tool, execute=guarded_execute)
        else:
            registered_tool = tool
        context = ToolContext(self.router, self.conversation_id, registered_tool, arguments,
                              self.message_ids, self.turn, self.handle_id, watchdog=watchdog)
        context.observe_result = watchdog is not None
        try:
            result = await self.router.execute_fast(context)
        except PermissionRevoked:
            if watchdog is not None:
                watchdog.stop(HandleStop.REVOKED)
            raise
        except NON_RETRYABLE_BUDGET_ERRORS:
            if watchdog is not None:
                watchdog.stop(HandleStop.BUDGET_BLOCKED)
            raise
        except (ApprovalRequired, SecurityDenied, HandleStopped):
            raise
        except Exception:
            if watchdog is not None:
                watchdog.observe_action(Observation(call, error=call))
            raise
        if watchdog is not None:
            # execute_fast already recorded the effect; never pass a late result back.
            watchdog.observe_action(Observation(call, state=context.result_fingerprint))
        return result

    def command_budget_exhausted(self) -> None:
        """An inline command keeps its existing timeout result; handles stop here."""
        if self._watchdog is not None:
            self._watchdog.stop(HandleStop.TIME_BUDGET)
            self._watchdog.check()

    @asynccontextmanager
    async def owned_process(self, spawn: Callable[[], Awaitable], cleanup: Callable[..., Awaitable[None]]):
        """Own a spawn from initiation through tree exit, even across cancellation."""
        self._check_active()
        spawning = asyncio.ensure_future(spawn())

        async def reap() -> None:
            try:
                process = await spawning
            except (Exception, asyncio.CancelledError):
                return  # No process was returned; spawn owns its own setup failure.
            await cleanup(process)

        try:
            process = await asyncio.shield(spawning)
            self._check_active()
            yield process
        finally:
            reaping = asyncio.create_task(reap())
            cancelled = None
            while not reaping.done():
                try:
                    await asyncio.shield(reaping)
                except asyncio.CancelledError as exc:
                    cancelled = exc
            reaping.result()
            if cancelled is not None:
                raise cancelled

    def corrections(self) -> list[Message]:
        """Read the handle's durable inbox once per correction, in arrival order."""
        events = self.router.repo.events(self._correction_cursor, self.conversation_id)
        if events:
            self._correction_cursor = events[-1].id
        return [self.router.repo.get(Message, event.payload["message_id"])
                for event in events if event.kind == "handle.correction"
                and event.payload["handle_id"] == self.handle_id]

    async def next_correction(self) -> list[Message]:
        listener = self.router.repo.subscribe()
        try:
            while True:
                listener.clear()
                messages = self.corrections()
                if messages:
                    return messages
                await listener.wait()
        finally:
            self.router.repo.unsubscribe(listener)
