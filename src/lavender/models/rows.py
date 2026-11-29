from typing import Literal, Self

from pydantic import AwareDatetime, Field, JsonValue, model_validator

from .common import ApprovalActionTier, Budget, Model, Permissions, Trust, Usage, new_id, utcnow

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


# TASK-28 F / TASK-30: columns added by migrations 10/13/14, with their defaults.
# Dumps omit them while at the default so INSERT column lists keep working on
# databases migrated only to earlier versions; UPDATEs re-add them explicitly
# when the column exists (see Repository._update).
LATE_TASK_COLUMN_DEFAULTS = {
    "archived_at": None,
    "viewed_at": None,
    "coordinator_enabled": False,
    "unarchived_at": None,
}


class Task(Row):
    conversation_id: str
    goal: str
    kind: Literal["script", "single_step", "multi_step", "background"] = "single_step"
    status: Literal["open", "running", "waiting_user", "completed", "failed", "cancelled"] = "open"
    one_shot: bool = False
    parent_task_id: str | None = None
    step_id: str | None = None
    archived_at: AwareDatetime | None = None
    viewed_at: AwareDatetime | None = None
    unarchived_at: AwareDatetime | None = None
    # TASK-28 E: opt in a Coordinator as the long-lived owner of event threads.
    coordinator_enabled: bool = False

    def model_dump(self, **kwargs):
        data = super().model_dump(**kwargs)
        for key, default in LATE_TASK_COLUMN_DEFAULTS.items():
            if key in data and data[key] == default:
                del data[key]
        return data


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


class Mandate(Model):
    task_id: str
    version: int = Field(default=1, ge=1)
    created_at: AwareDatetime = Field(default_factory=utcnow)
    source_message_ids: list[str] = Field(default_factory=list)
    original_quote: str = ""
    goal: str = ""
    goal_summary: str = ""
    read_paths: list[str] = Field(default_factory=list)
    write_paths: list[str] = Field(default_factory=list)
    proposed_write_paths: list[str] = Field(default_factory=list)
    account_bounds: list[str] = Field(default_factory=list)
    security_level: str = Field(default="standard", min_length=1)
    field_trust: dict[str, Trust] = Field(default_factory=lambda: {
        "original_quote": "user_typed",
        "goal": "user_typed",
        "read_paths": "core",
        "write_paths": "core",
        "account_bounds": "core",
        "security_level": "core",
        "goal_summary": "untrusted",
        "proposed_write_paths": "untrusted",
    })
    created_by: Literal["user_typed"] = "user_typed"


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


class Automation(Row):
    """TASK-28 C: a named time- or event-triggered rule.

    ``trigger`` holds a ScheduleSpec dict for time triggers, or
    {source, include, exclude, from} for event triggers; ``action`` holds
    {text} for remind and {prompt} for router_work. Kept out of the
    repository's generic TABLES map (no conversation, no ledger event).
    """

    name: str
    enabled: bool = True
    trigger_kind: Literal["time", "event"]
    trigger: dict[str, JsonValue] = Field(default_factory=dict)
    action_kind: Literal["remind", "router_work", "rss_watch"]
    action: dict[str, JsonValue] = Field(default_factory=dict)
    output_kind: Literal["line", "result"] = "line"
    next_fire_at: AwareDatetime | None = None
    last_fired_at: AwareDatetime | None = None
    archived_at: AwareDatetime | None = None


class Approval(Row):
    conversation_id: str
    tool_name: str
    arguments: dict[str, JsonValue] = Field(default_factory=dict)
    action_tiers: list[ApprovalActionTier]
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


class Attachment(Row):
    conversation_id: str = "default"
    filename: str
    mime: str
    size: int = Field(ge=0)
    sha256: str
    storage_path: str
    last_touched: AwareDatetime | None = None


class Message(Row):
    conversation_id: str
    content: str
    attachments: list[dict[str, JsonValue]] = Field(default_factory=list)
    state: MessageState = "open"
    covered_by: int | None = None
    waiting_handle_id: str | None = None
    classification: MessageKind | None = None
    target_handle_id: str | None = None
    revoke_scope: str | None = None

    def model_dump(self, **kwargs):
        data = super().model_dump(**kwargs)
        if not data.get("attachments"):
            data.pop("attachments", None)
        return data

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
