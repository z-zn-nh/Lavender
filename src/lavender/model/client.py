from collections import deque
from collections.abc import Awaitable, Callable, Iterable
import inspect
from typing import Literal, Protocol

from pydantic import Field, JsonValue

from lavender.models import Event, Handle, Message, Model, Usage
from lavender.models.rows import MessageKind


class Classification(Model):
    message_id: str
    kind: MessageKind
    target_handle_id: str | None = None
    revoke_scope: str | None = None  # '*', action tier, tool name, or resource key
    forward_message_id: str | None = None  # original correction after an ambiguous ask
    cancel_task_ids: list[str] = Field(default_factory=list)  # explicit user cancellation requests only


class ToolCall(Model):
    name: str
    arguments: dict[str, JsonValue] = Field(default_factory=dict)
    message_ids: list[str] = Field(default_factory=list)


class ToolDescription(Model):
    name: str
    description: str
    parameters: dict[str, JsonValue] = Field(default_factory=dict)
    slow: bool = False


class ToolResult(Model):
    name: str
    value: JsonValue = None
    error: str | None = None


class ToolExchange(Model):
    call: ToolCall
    result: ToolResult


class ChatRequest(Model):
    phase: Literal["classify", "act", "summarize", "dream", "flash", "review_threads", "accept_threads"]
    role: Literal["router", "worker"] = "router"
    conversation_id: str
    # Trusted attribution supplied by core callers, never inferred from prompt text.
    task_id: str | None = None
    run_id: str | None = None
    background: bool = False
    messages: list[Message]
    handles: list[Handle] = Field(default_factory=list)
    events: list[Event] = Field(default_factory=list)
    tools: list[ToolDescription] = Field(default_factory=list)
    tool_results: list[ToolResult] = Field(default_factory=list)
    tool_history: list[ToolExchange] = Field(default_factory=list)
    revoked_scopes: list[str] = Field(default_factory=list)
    context: dict[str, JsonValue] = Field(default_factory=dict)


class ChatResponse(Model):
    text: str | None = None
    classifications: list[Classification] = Field(default_factory=list)
    tool_calls: list[ToolCall] = Field(default_factory=list)
    message_ids: list[str] = Field(default_factory=list)
    waiting_user: bool = False
    usage: Usage = Field(default_factory=Usage)
    request_id: str | None = None  # Last transport attempt, for legacy model.usage correlation.


class ModelClient(Protocol):
    async def chat(self, request: ChatRequest) -> ChatResponse: ...


ScriptStep = ChatResponse | Callable[[ChatRequest], ChatResponse | Awaitable[ChatResponse]]


class FakeModelClient:
    """Strict ordered script. Callbacks can inspect inputs or coordinate async tests."""

    def __init__(self, script: Iterable[ScriptStep]) -> None:
        self.script = deque(script)
        self.requests: list[ChatRequest] = []

    async def chat(self, request: ChatRequest) -> ChatResponse:
        self.requests.append(request.model_copy(deep=True))
        if not self.script:
            raise RuntimeError("Fake model script exhausted")
        step = self.script.popleft()
        response = step(request) if callable(step) else step
        if inspect.isawaitable(response):
            response = await response
        return ChatResponse.model_validate(response)
