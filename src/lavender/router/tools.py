"""Trusted tool registrations and the cooperative async-handle execution contract."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import JsonValue

from lavender.model import ToolDescription
from lavender.models import Message
from lavender.models.common import ActionTier

if TYPE_CHECKING:
    from .core import Router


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


class ToolContext:
    def __init__(self, router: "Router", conversation_id: str, tool: Tool, arguments: dict,
                 message_ids: list[str], turn: TurnState, handle_id: str | None = None) -> None:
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

    def activity_output(self, stream: str, chunk) -> None:
        """Stream a command's output to the client activity feed (transient)."""
        activity = getattr(self, "activity", None)
        if activity is None or chunk is None:
            return
        if isinstance(chunk, (bytes, bytearray)):
            chunk = bytes(chunk).decode("utf-8", "replace")
        if isinstance(chunk, str):
            self.router.activity.output(activity, stream, chunk)

    async def checkpoint(self) -> None:
        """Call immediately before each repeated action inside a slow tool."""
        await self.router.check_revocations(self)

    async def perform(self, tool_name: str, arguments: dict) -> JsonValue:
        """Run a registered fast sub-action through the same permission/approval gate."""
        tool = self.router.tools[tool_name]
        if tool.slow:
            raise ValueError("Nested actions must be fast tools")
        context = ToolContext(self.router, self.conversation_id, tool, arguments,
                              self.message_ids, self.turn, self.handle_id)
        return await self.router.execute_fast(context)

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
