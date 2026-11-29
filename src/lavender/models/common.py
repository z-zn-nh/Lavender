from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

Trust = Literal["user_typed", "core", "untrusted"]
ActionTier = Literal["spend", "delete", "send", "write_outside_workspace"]
# Approval classification is not a grant of additional Brief permissions.
ApprovalActionTier = Literal[ActionTier, "outbound", "push", "replace_running_binary"]


def new_id() -> str:
    return uuid4().hex


def utcnow() -> datetime:
    return datetime.now(UTC)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class Usage(Model):
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    cost_usd: float = Field(default=0, ge=0)


# Per-transport accounting is separate from the legacy Run/JSONL Usage totals.
UsdAmount = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=9, allow_inf_nan=False)]
TokenCount = Annotated[int, Field(ge=0, le=2**63 - 1, strict=True)]
BillingMode = Literal["metered", "subscription", "free"]
UsageSource = Literal["transport", "model.usage", "worker.usage", "pi"]


class RequestUsage(Model):
    input_tokens: TokenCount | None = None  # Includes cached_tokens.
    cached_tokens: TokenCount | None = None
    output_tokens: TokenCount | None = None
    cost_usd: UsdAmount | None = None
    price_version: str | None = None
    # Optional supplier tariff snapshot, in USD per million tokens. A
    # snapshot need not describe every billing component and is not a quote.
    prices: dict[str, UsdAmount] | None = None

    @model_validator(mode="after")
    def _check_cache_subset(self) -> "RequestUsage":
        if (self.cached_tokens is not None and self.input_tokens is not None
                and self.cached_tokens > self.input_tokens):
            raise ValueError("cached_tokens must be a subset of input_tokens")
        return self


class Budget(Model):
    max_tokens: int | None = Field(default=None, gt=0)
    max_cost_usd: float | None = Field(default=None, gt=0)
    max_seconds: float | None = Field(default=None, gt=0)


class Permissions(Model):
    tools: list[str] = Field(default_factory=list)
    read_paths: list[str] = Field(default_factory=list)
    write_paths: list[str] = Field(default_factory=list)
    actions: list[ActionTier] = Field(default_factory=list)


def lowest_trust(*values: Trust) -> Trust:
    return min(values or ("core",), key={"untrusted": 0, "core": 1, "user_typed": 2}.__getitem__)
