"""The ticket.json and one-JSON-object-per-stdout-line contracts (no runner)."""

from typing import Annotated, Literal

from pydantic import Field, JsonValue, TypeAdapter, field_validator

from lavender.artifacts import internal_path

from .common import ApprovalActionTier, Budget, Model, Permissions, RequestUsage, Usage


class Ticket(Model):
    goal: str
    verify: list[list[str]]
    permissions: Permissions
    budget: Budget
    context: dict[str, JsonValue]


class ProgressEvent(Model):
    type: Literal["progress"] = "progress"
    message: str
    fraction: float | None = Field(default=None, ge=0, le=1)


class UsageEvent(Model):
    type: Literal["usage"] = "usage"
    usage: Usage
    request_id: str | None = Field(default=None, exclude_if=lambda value: value is None)


class WorkerModelCall(Model):
    """Private to core-launched built-ins; not a legacy WorkerEvent."""

    type: Literal["model_call"] = "model_call"
    run_id: str
    turn: int = Field(ge=1)
    request: dict[str, JsonValue]


class WorkerModelReply(Model):
    run_id: str
    turn: int
    waited_s: float = Field(default=0, ge=0)
    response: dict[str, JsonValue] | None = None
    error: str | None = None
    retryable: bool = False


class AdapterAttempt(Model):
    """Private transport frame, never parsed out of model text."""

    type: Literal["adapter_attempt", "adapter_started", "adapter_settled", "adapter_unsent", "adapter_observed"]
    attempt_id: str = Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9_.:/-]+$")
    provider: str | None = Field(default=None, min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")
    model: str | None = Field(default=None, min_length=1, max_length=256, pattern=r"^\S+$")
    usage: RequestUsage | None = None


class PiSessionEvent(Model):
    type: Literal["pi_session"] = "pi_session"
    context_tokens: int | None = Field(default=None, ge=0)
    rotate: Literal["compact_timeout", "compact_rejected", "compact_ineffective"] | None = None


class SideEffectEvent(Model):
    type: Literal["side_effect"] = "side_effect"
    action: str
    resource_key: str
    details: dict[str, JsonValue] = Field(default_factory=dict)


class DeliveredReport(Model):
    type: Literal["report"] = "report"
    status: Literal["delivered"] = "delivered"
    summary: str
    artifacts: list[str] = Field(default_factory=list)
    handoff_ref: str | None = None

    @field_validator("artifacts")
    @classmethod
    def reject_internal_artifacts(cls, paths):
        if any(internal_path(path) for path in paths):
            raise ValueError("internal task state cannot be an artifact")
        return paths


class StuckReport(Model):
    type: Literal["report"] = "report"
    status: Literal["stuck"] = "stuck"
    question: str = Field(min_length=1)
    need: Literal["answer", "approval", "blocked", "permission"] = "answer"
    handoff_ref: str | None = None
    # Optional structured details for a registered thread's approval request.
    tool_name: str | None = Field(default=None, max_length=200, pattern=r"^[A-Za-z0-9_.:/-]+$",
                                  exclude_if=lambda value: value is None)
    action_tiers: list[ApprovalActionTier] = Field(default_factory=list, exclude_if=lambda value: not value)
    arguments: dict[str, JsonValue] = Field(default_factory=dict, exclude_if=lambda value: not value)


class PiSubscriptionEvent(Model):
    type: Literal["pi_subscription"] = "pi_subscription"
    attempt: Literal["assistant", "compaction"]
    observable: bool = True


class PiProviderFailure(Model):
    reason: Literal["401", "402", "403", "429", "insufficient_quota"]
    reset_at: str | None = None


class PiProviderEvent(Model):
    type: Literal["pi_provider_failure"] = "pi_provider_failure"
    failure: PiProviderFailure


class FailedReport(Model):
    type: Literal["report"] = "report"
    status: Literal["failed"] = "failed"
    reason: str = Field(min_length=1)
    retryable: bool = True
    handoff_ref: str | None = None
    provider_failure: PiProviderFailure | None = Field(default=None, exclude_if=lambda value: value is None)


class DelegateChildSpec(Model):
    goal: str = Field(min_length=1)
    key: str | None = None
    verify: list[list[str]] = Field(default_factory=list)
    budget: Budget | None = None
    handoff_note: str | None = None
    worker_cli: str | None = Field(default=None, min_length=1, max_length=64, exclude_if=lambda value: value is None)

    @field_validator("goal")
    @classmethod
    def reject_blank_goal(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("delegate child goal must not be empty")
        return stripped


class DelegateEvent(Model):
    type: Literal["delegate"] = "delegate"
    request_id: str | None = None
    children: list[DelegateChildSpec] = Field(default_factory=list)


ReportEvent = Annotated[DeliveredReport | StuckReport | FailedReport, Field(discriminator="status")]
WorkerEvent = Annotated[
    ProgressEvent | UsageEvent | SideEffectEvent | PiSessionEvent | PiSubscriptionEvent | PiProviderEvent | DelegateEvent | ReportEvent, Field(discriminator="type")
]
worker_event_adapter = TypeAdapter(WorkerEvent)

