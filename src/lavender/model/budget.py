"""Core-only ledger and optional USD admission, one ID per transport attempt."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, ConfigDict, StringConstraints, TypeAdapter, field_validator

from lavender.constants import DEFAULT_DAILY_USD_LIMIT, DEFAULT_WEEKLY_USD_LIMIT, USAGE_TIMEZONE
from lavender.db import Repository
from lavender.models.common import BillingMode, Model, RequestUsage, UsdAmount, UsageSource, utcnow

Period = Literal["day", "week"]
GroupBy = Literal["provider_model", "provider", "global"]
NonBlank = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
_NANOS_PER_USD = 10**9
_AWARE = TypeAdapter(AwareDatetime)
_SOURCE = TypeAdapter(UsageSource)


def _nanos(amount: Decimal | None) -> int | None:
    if amount is None:
        return None
    numerator, denominator = amount.as_integer_ratio()
    return numerator * _NANOS_PER_USD // denominator


def _usd(nanos: int | None) -> Decimal | None:
    return None if nanos is None else Decimal(f"{nanos}e-9")


def _utc_iso(value: datetime) -> str:
    return _AWARE.validate_python(value).astimezone(UTC).isoformat(timespec="microseconds")


def period_window(period: Period, at: datetime) -> tuple[datetime, datetime]:
    """Half-open Shanghai calendar window, including Monday as the week start."""
    start = _AWARE.validate_python(at).astimezone(ZoneInfo(USAGE_TIMEZONE)).replace(
        hour=0, minute=0, second=0, microsecond=0,
    )
    if period == "day":
        return start, start + timedelta(days=1)
    if period == "week":
        start -= timedelta(days=start.weekday())
        return start, start + timedelta(days=7)
    raise ValueError(f"Unsupported usage period: {period!r}")


class UsageRequest(Model):
    """Trusted attempt identity and attribution; aliases must be resolved by the caller."""

    model_config = ConfigDict(frozen=True)

    request_id: NonBlank
    provider: NonBlank | None = None
    model: NonBlank | None = None  # Supplier model IDs can be case sensitive.
    billing: BillingMode | None = None  # Unknown for receipts, not a metered admission route.
    conversation_id: NonBlank | None = None
    task_id: NonBlank | None = None
    run_id: NonBlank | None = None
    session_id: NonBlank | None = None
    background: bool | None = None

    @field_validator("provider")
    @classmethod
    def _canonical_provider(cls, provider: str | None) -> str | None:
        return None if provider is None else provider.casefold()


class UsdLimits(Model):
    model_config = ConfigDict(frozen=True)

    daily_usd: UsdAmount | None = DEFAULT_DAILY_USD_LIMIT
    weekly_usd: UsdAmount | None = DEFAULT_WEEKLY_USD_LIMIT

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> UsdLimits:
        raw = (os.environ if env is None else env).get("LAVENDER_USD_LIMITS", "").strip()
        try:
            return cls.model_validate_json(raw) if raw else cls()
        except ValueError:
            raise ValueError("Invalid LAVENDER_USD_LIMITS: expected daily_usd and/or weekly_usd") from None


class UsdUpperBound(Model):
    """Trusted caller's verified maximum charge, including all billing components."""

    model_config = ConfigDict(frozen=True)

    amount_usd: UsdAmount
    evidence: NonBlank  # Auditable reference to the quote or tariff and enforced caps.


class BudgetBlocked(RuntimeError):
    code = "budget_blocked"
    retryable = False

    def __init__(self, reason: str, *, periods: tuple[Period, ...], reset_at: datetime | None = None):
        super().__init__(reason)
        self.periods = periods
        self.reset_at = reset_at

    def details(self) -> dict:
        return {"code": self.code, "retryable": self.retryable, "reason": str(self), "periods": list(self.periods),
                **({"reset_at": self.reset_at.isoformat()} if self.reset_at is not None else {})}


class UsageTotals(Model):
    provider: str | None = None
    model: str | None = None
    requests: int
    input_tokens: int | None
    cached_tokens: int | None
    output_tokens: int | None
    unknown_input_requests: int
    unknown_cache_requests: int
    unknown_output_requests: int
    cost_usd: Decimal | None  # Observed API cost subtotal, not necessarily complete.
    unknown_cost_requests: int

    @property
    def observed_tokens(self) -> int | None:
        counts = [n for n in (self.input_tokens, self.output_tokens) if n is not None]
        return sum(counts) if counts else None


def _new_row(request: UsageRequest, started_at: str) -> dict:
    return {
        **request.model_dump(), "started_at": started_at, "sent": 0, "released": 0,
        "input_tokens": None, "cached_tokens": None, "output_tokens": None,
        "cost_nanos": None, "prices": None, "price_version": None, "reserved_nanos": None,
    }


def _enrich(row: dict, facts: dict) -> None:
    for field, value in facts.items():
        if value is None:
            continue
        if row[field] is not None and row[field] != value:
            raise ValueError(f"Conflicting {field} for request {row['request_id']!r}")
        row[field] = value


class UsageLedger:
    def __init__(self, repo: Repository, limits: UsdLimits | None = None, *,
                 clock: Callable[[], datetime] = utcnow,
                 on_record: Callable[[str | None, datetime], Callable[[], None] | None] | None = None):
        self.repo = repo
        self.limits = UsdLimits() if limits is None else limits
        self.clock = clock
        # The observer writes with the receipt; wake waiters only after commit.
        self._on_record = on_record

    def reserve(self, request: UsageRequest, *, bound: UsdUpperBound | None = None) -> datetime:
        """Call at dispatch, before sending. Never reuse an ID for a new transport attempt."""
        enabled = [(period, _nanos(limit)) for period, limit in (
            ("day", self.limits.daily_usd), ("week", self.limits.weekly_usd),
        ) if limit is not None]
        if not enabled:
            return self.clock()
        if request.billing is None:
            raise ValueError("USD admission requires a known billing mode at dispatch")
        if request.billing != "metered":
            return self.clock()

        with self.repo.model_usage_transaction():
            now = self.clock()
            if self.repo.model_usage_request(request.request_id) is not None:
                raise ValueError(f"Request ID already used: {request.request_id!r}")
            if bound is None:
                raise BudgetBlocked("No verified USD upper bound", periods=tuple(p for p, _ in enabled))
            amount = _nanos(bound.amount_usd)
            blocked = []
            for period, limit in enabled:
                start, end = period_window(period, now)
                committed, unknown = self.repo.model_usage_commitments(_utc_iso(start), _utc_iso(end))
                if unknown or committed + amount > limit:
                    blocked.append((period, end, unknown))
            if blocked:
                raise BudgetBlocked(
                    "Unbounded metered cost in current period" if any(item[2] for item in blocked)
                    else "USD hard limit would be exceeded",
                    periods=tuple(p for p, _, _ in blocked),
                    reset_at=max(end for _, end, _ in blocked),
                )
            started_at = _utc_iso(now)
            row = _new_row(request, started_at)
            row["reserved_nanos"] = amount
            self.repo.save_model_usage(row, "reserved", "transport", {
                "request": request.model_dump(mode="json"),
                "bound": bound.model_dump(mode="json"),
                "limits": self.limits.model_dump(mode="json"),
            }, created_at=started_at)
        return now

    def record(self, request: UsageRequest, *, source: UsageSource,
               usage: RequestUsage | None = None, started_at: datetime | None = None) -> None:
        """Record a sent attempt, even after a failure or without usage. Cost must be final.

        Replays use the original ID, not session totals. Pass the original start time
        for late/first reports; omit it to reuse the stored start of a recorded/reserved ID.
        """
        source = _SOURCE.validate_python(source)
        usage = RequestUsage() if usage is None else usage
        after_commit = None
        with self.repo.model_usage_transaction():
            observed_at = self.clock()
            now = _utc_iso(observed_at)
            row = self.repo.model_usage_request(request.request_id)
            at = _utc_iso(started_at) if started_at is not None else None
            if row is None:
                row = _new_row(request, at if at is not None else now)
            if row["released"]:
                raise ValueError(f"Request {request.request_id!r} was released as unsent")
            if at is not None and row["started_at"] != at:
                raise ValueError(f"Conflicting started_at for request {request.request_id!r}")
            _enrich(row, request.model_dump())
            # Subscription, free or unclassified receipts cannot claim API spend.
            if row["billing"] != "metered":
                usage = usage.model_copy(update={"cost_usd": None, "price_version": None, "prices": None})
            values = usage.model_dump(exclude_none=True)
            if "prices" in values:
                values["prices"] = json.dumps({key: str(_usd(_nanos(rate))) for key, rate in
                                                values["prices"].items()}, sort_keys=True)
            if "cost_usd" in values:
                values["cost_nanos"] = _nanos(values.pop("cost_usd"))
            _enrich(row, values)
            if (row["cached_tokens"] is not None and row["input_tokens"] is not None
                    and row["cached_tokens"] > row["input_tokens"]):
                raise ValueError("cached_tokens must be a subset of input_tokens")
            row["sent"] = 1
            self.repo.save_model_usage(row, "receipt", source, {
                "request": request.model_dump(mode="json", exclude_none=True),
                "started_at": row["started_at"],
                "usage": usage.model_dump(mode="json", exclude_none=True),
            }, created_at=now)
            if self._on_record is not None:
                after_commit = self._on_record(row["task_id"], observed_at)
        if after_commit is not None:
            after_commit()

    def release_unsent(self, request_id: str) -> None:
        """Release only with proof of no send; cancellation/timeout is not proof."""
        request_id = request_id.strip()
        with self.repo.model_usage_transaction():
            row = self.repo.model_usage_request(request_id)
            if row is None or row["released"]:
                return
            if row["sent"]:
                raise ValueError(f"Cannot release sent request {request_id!r}")
            row["released"] = 1
            self.repo.save_model_usage(row, "released_unsent", "transport", {},
                                       created_at=_utc_iso(self.clock()))

    def totals(self, period: Period, *, at: datetime | None = None,
               group_by: GroupBy = "provider_model") -> list[UsageTotals]:
        start, end = period_window(period, self.clock() if at is None else at)
        rows = self.repo.model_usage_totals(_utc_iso(start), _utc_iso(end), group_by=group_by)
        return [UsageTotals(cost_usd=_usd(row.pop("cost_nanos")), **row) for row in rows]
