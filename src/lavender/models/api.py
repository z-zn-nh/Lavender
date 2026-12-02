import os
from typing import Literal, Self

from pydantic import AwareDatetime, Field, JsonValue, ValidationInfo, field_validator, model_validator

from .common import ApprovalActionTier, Budget, Model
from .rows import (
    Approval, Brief, Event, Feedback, Message, Result, Run, Schedule, SideEffect, Task,
)
from .script import ScheduleSpec


class FolderRegistrationRequest(Model):
    root_path: str = Field(min_length=1, max_length=32767)


class FolderView(Model):
    id: str
    root_path: str


class FoldersResponse(Model):
    folders: list[FolderView]


class WorkerRunView(Model):
    id: str
    status: Literal["pending", "running", "delivered", "stuck", "failed", "cancelled"]
    created_at: AwareDatetime


ThreadState = Literal["working", "needs_you", "done_unread", "idle"]
ThreadSpeaker = Literal["user", "R"]


class ThreadView(Model):
    id: str
    folder_id: str
    task_id: str
    adapter: str
    role: Literal["writer", "reviewer"]
    generation: int = Field(ge=0)
    goal: str
    status: str = Field(description="Legacy backing Task status; use state for thread status.")
    state: ThreadState
    archived: bool
    active: bool
    pending_approvals: int = Field(ge=0)
    created_at: AwareDatetime
    latest_run: WorkerRunView | None


class ThreadRuntimeView(Model):
    adapter: str
    label: str
    available: bool
    version: str | None
    reason: str | None


class ThreadRuntimesResponse(Model):
    runtimes: list[ThreadRuntimeView]


class ThreadsResponse(Model):
    threads: list[ThreadView]

class ThreadSettings(Model):
    model: str | None = Field(default=None, min_length=1, max_length=200,
                              pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.:/@-]*$")
    reasoning_effort: str | None = Field(default=None, max_length=32)


class ThreadCreateRequest(ThreadSettings):
    folder_id: str
    goal: str | None = Field(default=None, max_length=100_000)
    message: str | None = Field(default=None, max_length=100_000)
    adapter: str = "pi_rpc"
    role: Literal["writer", "reviewer"] = "writer"
    conversation_id: str = Field(default="default", min_length=1, max_length=200)
    directory_mode: Literal["shared", "worktree", "auto"] = "auto"

    @field_validator("adapter")
    @classmethod
    def registered_runtime(cls, value: str) -> str:
        allowed = {"pi_rpc", "codex_app_server", "claude_agent_sdk"}
        if value == "gemini_acp" and os.environ.get("LAVENDER_ENABLE_GEMINI_THREADS") == "1":
            return value
        if value not in allowed:
            raise ValueError("Unsupported thread runtime")
        return value

    @field_validator("goal", "conversation_id", "message")
    @classmethod
    def nonblank(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None:
            return None
        if not value.strip():
            raise ValueError(f"{info.field_name} must not be blank")
        return value.strip()

    @model_validator(mode="after")
    def initial_input(self) -> Self:
        if self.goal is None and self.message is None:
            raise ValueError("goal or message is required")
        return self


class LocalDirectoryWatchRequest(Model):
    folder_id: str = Field(min_length=1, max_length=128)
    alias: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    enabled: bool
    interval_seconds: int = Field(default=30, ge=10, le=86400)

class LocalDirectoryWatchView(Model):
    id: str
    folder_id: str
    alias: str
    enabled: bool
    interval_seconds: int
    generation: int
class ThreadPromptRequest(Model):
    text: str = Field(max_length=100_000)
    mode: Literal["auto", "queue", "steer"] = "auto"

    @field_validator("text")
    @classmethod
    def nonblank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text must not be blank")
        return value.strip()


class ThreadPromptResponse(Model):
    mode: Literal["queued_run", "queued_steer"]
    run_id: str


class ThreadCancelRequest(Model):
    cancel_thread: bool = False


class ThreadCancelResponse(Model):
    cancelled: bool
    cancel_thread: bool


class ThreadCapabilities(Model):
    supports_resume: bool
    supports_steer: Literal["queue_only", "live"]
    supports_usage: bool
    supports_pre_tool_hook: bool


class ThreadApprovalView(Model):
    id: str
    conversation_id: str
    task_id: str
    thread_id: str
    folder_id: str
    role: Literal["writer", "reviewer"]
    generation: int
    tool_name: str
    action_tiers: list[ApprovalActionTier]
    arguments: dict[str, JsonValue]
    status: Literal["pending", "approved", "denied"]
    user_only: bool
    decided_by: Literal["user", "router_on_behalf"] | None
    authorizing_message_id: str | None = None
    authorizing_quote: str | None = Field(default=None, description="Redacted confirmation, shown only on a proxy receipt.")
    consumed_at: str | None = None
    proposal_id: str | None = None
    created_at: AwareDatetime
    decided_at: AwareDatetime | None
    resume_run_id: str | None = Field(description="Reserved continuation Run, if the decision could safely queue one.")


class ThreadApprovalsResponse(Model):
    approvals: list[ThreadApprovalView]


class ThreadApprovalActionRequest(Model):
    action: Literal["approve", "reject"]


class ThreadDetail(ThreadView):
    root_path: str
    has_session: bool
    capabilities: ThreadCapabilities | None
    directory_mode: Literal["shared", "worktree", "auto"] = "auto"
    approvals: list[ThreadApprovalView]
    settings: ThreadSettings = Field(default_factory=ThreadSettings)
    supported_reasoning_efforts: list[str] = Field(default_factory=list)
    supports_model_selection: bool = False


class ThreadHistoryRequest(Model):
    limit: int = Field(default=20, ge=1, le=200)
    final_only: bool = False
    mark_read: bool = True


class ThreadHistoryEntry(Model):
    event_id: int
    run_id: str | None
    kind: Literal["message", "result", "error", "question"]
    speaker: Literal["user", "R", "adapter"]
    text: str
    created_at: AwareDatetime


class ThreadHistoryResponse(Model):
    entries: list[ThreadHistoryEntry]
    state: ThreadState


class ThreadUsageView(Model):
    input_tokens: int | None = None
    cached_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    observed_runs: int
    unobserved_runs: int
    unpriced_runs: int


class ThreadDiffFile(Model):
    path: str
    change: Literal["added", "deleted", "modified", "untracked"]
    content: Literal["text", "binary", "omitted", "metadata"]
    patch: str | None = None


class ThreadDiffResponse(Model):
    thread_id: str
    scope: Literal["worktree", "shared"]
    state: Literal["ready", "not_ready", "unavailable"] = "ready"
    reason: Literal["no_git", "no_baseline", "worktree_missing"] | None = None
    base_commit: str | None = None
    files: list[ThreadDiffFile] = Field(default_factory=list)
    truncated: bool = False



class WorkerStatusView(Model):
    id: str
    kind: Literal["async", "schedule", "subscribe"]
    executor: str
    status: str = Field(description="Persisted Worker registration status, separate from Run status.")
    output_target: str
    active: bool = Field(description="Has at least one pending or running Run, including an unconfirmed owner.")
    latest_run: WorkerRunView | None


class WorkersResponse(Model):
    workers: list[WorkerStatusView]
    active_count: int = Field(ge=0, description="Number of listed Workers with active=true.")


class RssPanelItem(Model):
    source_event_id: int
    received_at: AwareDatetime
    title: str
    trust: Literal["untrusted"]


class RssPanelResponse(Model):
    id: str
    worker_id: str
    kind: Literal["rss"]
    enabled: bool
    items: list[RssPanelItem]


class PanelsResponse(Model):
    panels: list[RssPanelResponse]


class AttachmentResponse(Model):
    id: str
    conversation_id: str
    filename: str
    mime: str
    size: int = Field(ge=0)
    sha256: str
    created_at: AwareDatetime
    url: str


class PostMessageRequest(Model):
    conversation_id: str = Field(default="default", min_length=1, max_length=200)
    content: str = Field(default="", max_length=100_000)
    attachments: list[str] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def require_content_or_attachments(self) -> Self:
        if not self.content and not self.attachments:
            raise ValueError("content or attachments must not both be empty")
        return self


class CreateTaskRequest(Model):
    """Hand Lavender an explicit task from the client (TASK-23 "创建订阅")."""

    conversation_id: str = Field(default="default", min_length=1, max_length=200)
    goal: str = Field(min_length=1, max_length=4_000)
    instructions: str | None = Field(default=None, max_length=20_000)
    schedule: ScheduleSpec | None = None
    # Legacy compatibility field; POST /tasks rejects true before any writes.
    coordinator: bool = False


class AutomationRequest(Model):
    """Create a named automation (TASK-28 C).

    ``trigger`` is a ScheduleSpec document (time) or {source, include, exclude,
    from} (event); ``action`` is {text} (remind) or {prompt} (router_work). The
    kinds are derived from the documents unless given explicitly.
    """

    name: str = Field(min_length=1, max_length=200)
    enabled: bool = True
    trigger: dict[str, JsonValue]
    action: dict[str, JsonValue]
    output: Literal["line", "result"] = "line"
    trigger_kind: Literal["time", "event"] | None = None
    action_kind: Literal["remind", "router_work"] | None = None


class RssWatchRequest(Model):
    feed_url: str = Field(min_length=1, max_length=2048)
    enabled: bool
    interval_minutes: int | None = Field(default=None, ge=5, le=1440)


class AutomationPatch(Model):
    """Partial update of an automation (TASK-28 C); all fields optional."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    enabled: bool | None = None
    trigger: dict[str, JsonValue] | None = None
    action: dict[str, JsonValue] | None = None
    output: Literal["line", "result"] | None = None


class AutomationReanchorRequest(Model):
    source_message_id: str = Field(min_length=1, max_length=200)


class PostMessageResponse(Model):
    message: Message
    event_id: int


class EventsResponse(Model):
    events: list[Event]
    last_event_id: int


class WebSocketEvent(Model):
    type: Literal["event"] = "event"
    event: Event


DossierState = Literal[
    "working",
    "waiting",
    "ready",
    "need_answer",
    "need_approval",
    "blocked",
    "failed",
    "cancelled",
]


class DossierCell(Model):
    state: DossierState
    question: str | None = None
    approval_id: str | None = None
    reason: str | None = None


class TaskView(Model):
    task: Task
    brief: Brief | None = None
    schedule: Schedule | None = None
    runs: list[Run] = Field(default_factory=list)
    results: list[Result] = Field(default_factory=list)
    archived_at: AwareDatetime | None = None
    viewed_at: AwareDatetime | None = None
    unarchived_at: AwareDatetime | None = None
    dossier_state: DossierCell | None = None
    dossier_stage: Literal["hot", "warm", "cold"] | None = None


class TasksResponse(Model):
    tasks: list[TaskView] = Field(default_factory=list)


class InboxItem(Model):
    task_id: str
    name: str
    kind: str
    status: str
    conversation_id: str
    last_step: Event | None = None
    needs_user: bool = False


class ExternalInboxItem(Model):
    source_event_id: int
    source: str
    received_at: AwareDatetime
    title: str
    author: str
    body: str
    url: str = ""
    thread_key: str | None = None
    retryable: bool = False


class InboxResponse(Model):
    tasks: list[InboxItem] = Field(default_factory=list)
    external_events: list[ExternalInboxItem] = Field(default_factory=list)


class EventScreeningSettings(Model):
    allow_main_model: bool = Field(strict=True)


class ProfileRevertRequest(Model):
    event_id: int = Field(gt=0)


class VersionRestoreRequest(Model):
    path: str = Field(min_length=1, max_length=4000)
    version: str | None = None


class InboxDetail(Model):
    task: Task
    briefs: list[Brief] = Field(default_factory=list)
    schedule: Schedule | None = None
    events: list[Event] = Field(default_factory=list)
    runs: list[Run] = Field(default_factory=list)
    results: list[Result] = Field(default_factory=list)
    feedback: list[Feedback] = Field(default_factory=list)
    cards: list[Event] = Field(default_factory=list)
    side_effects: list[SideEffect] = Field(default_factory=list)
    approvals: list[Approval] = Field(default_factory=list)


class InboxActionRequest(Model):
    action: Literal["retry", "answer", "cancel", "feedback", "approve", "reject",
                    "cooldown_wait", "cooldown_switch", "cooldown_api", "usage_continue", "usage_stop"]
    episode: str | None = None
    adapter: str | None = None
    answer: str | None = None
    text: str | None = None
    mode: Literal["next_run", "immediate"] = "next_run"
    goal: str | None = None
    verify: list[list[str]] | None = None
    budget: Budget | None = None
    approval_id: str | None = None
    reason: str | None = None


class InboxActionResponse(Model):
    task_id: str
    action: str
    result: dict[str, JsonValue] = Field(default_factory=dict)
