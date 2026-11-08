from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

Trust = Literal["user_typed", "core", "untrusted"]
ActionTier = Literal["spend", "delete", "send", "write_outside_workspace"]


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
