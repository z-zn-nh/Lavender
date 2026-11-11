from typing import Literal, Self

from pydantic import AwareDatetime, Field, JsonValue, model_validator

from .common import ActionTier, Budget, Model, Permissions, Trust, Usage, new_id, utcnow

MessageState = Literal["open", "waiting_handle", "waiting_user", "answered"]
MessageKind = Literal["new_work", "question", "correction", "revoke", "ambiguous"]
HandleState = Literal["queued", "running", "completed", "failed", "cancelled"]


class Event(Model):
    id: int = Field(gt=0)
    conversation_id: str
    kind: str
    trust: Trust
    payload: dict[str, JsonValue] = Field(default_factory=dict)
    created_at: AwareDatetime = Field(default_factory=utcnow)


class Row(Model):
    id: str = Field(default_factory=new_id)
    created_at: AwareDatetime = Field(default_factory=utcnow)


class Task(Row):
    conversation_id: str
    goal: str
    kind: Literal["script", "single_step", "multi_step", "background"] = "single_step"
    status: Literal["open", "running", "waiting_user", "completed", "failed", "cancelled"] = "open"
    one_shot: bool = False
    parent_task_id: str | None = None
    step_id: str | None = None


class Brief(Row):
    task_id: str
    version: int = Field(ge=1)
    goal: str
    verify: list[list[str]] = Field(default_factory=list)
    permissions: Permissions = Field(default_factory=Permissions)
    budget: Budget = Field(default_factory=Budget)
    context: dict[str, JsonValue] = Field(default_factory=dict)
    created_by: Trust = "core"
    reason: str | None = None
    parent_version: int | None = None


class Feedback(Row):
    task_id: str
    text: str
    trust: Trust = "core"
    mode: Literal["next_run", "immediate"] = "next_run"
    consumed_by_run_id: str | None = None
    goal: str | None = None
    verify: list[list[str]] | None = None
    budget: Budget | None = None


class Run(Row):
    task_id: str
    brief_id: str
    status: Literal["pending", "running", "delivered", "stuck", "failed", "cancelled"] = "pending"
    lease_until: AwareDatetime | None = None
    usage: Usage = Field(default_factory=Usage)
    snapshot_ref: str | None = None
    retry_count: int = Field(default=0, ge=0)


class Schedule(Model):
    task_id: str
    next_fire_at: AwareDatetime | None = None
    last_fire_at: AwareDatetime | None = None
    enabled: bool = True


class Approval(Row):
    conversation_id: str
    tool_name: str
    arguments: dict[str, JsonValue] = Field(default_factory=dict)
    action_tiers: list[ActionTier]
    message_ids: list[str] = Field(default_factory=list)
    handle_id: str | None = None
    task_id: str | None = None
    status: Literal["pending", "approved", "denied"] = "pending"


class SideEffect(Row):
    conversation_id: str
    run_id: str | None = None
    handle_id: str | None = None
    action: str
    resource_key: str
    details: dict[str, JsonValue] = Field(default_factory=dict)


class Result(Row):
    task_id: str
    run_id: str | None = None
    summary: str = Field(max_length=4000)
    artifacts: list[str] = Field(default_factory=list)


class Message(Row):
    conversation_id: str
    content: str
    state: MessageState = "open"
    covered_by: int | None = None
    waiting_handle_id: str | None = None
    classification: MessageKind | None = None
    target_handle_id: str | None = None
    revoke_scope: str | None = None

    @model_validator(mode="after")
    def check_state(self) -> Self:
        if (self.state == "waiting_handle") != (self.waiting_handle_id is not None):
            raise ValueError("waiting_handle requires exactly one handle reference")
        if self.state in {"answered", "waiting_user"} and self.covered_by is None:
            raise ValueError("answered/waiting_user requires a reply event")
        return self


class Handle(Row):
    conversation_id: str
    tool_name: str
    arguments: dict[str, JsonValue] = Field(default_factory=dict)
    message_ids: list[str] = Field(default_factory=list)
    resource_keys: list[str] = Field(default_factory=list)
    status: HandleState = "queued"
    result: JsonValue = None
    error: str | None = None
    finished_at: AwareDatetime | None = None
