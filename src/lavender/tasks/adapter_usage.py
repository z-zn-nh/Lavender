"""Core-owned admission and receipts for adapter transport protocols."""

from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from uuid import uuid4

from lavender.model.budget import BudgetBlocked, UsageRequest
from lavender.model.rate_limit import ProviderPermit
from lavender.model.usage_guard import TaskUsageGuard
from lavender.models import Task, Run, Usage
from lavender.models.common import BillingMode
from lavender.models.worker import AdapterAttempt


@dataclass
class _Attempt:
    local_id: str
    request: UsageRequest
    permit: ProviderPermit
    started_at: datetime
    confirmed: bool = False


@dataclass
class AdapterUsage:
    guard: TaskUsageGuard
    task: Task
    run: Run
    pi: bool
    adapter_name: str
    controlled: bool = False
    billing: BillingMode | None = None
    provider: str | None = None
    waited_s: float = 0
    active: _Attempt | None = None
    observed: int = 0
    coverage_gap: bool = False
    owner_gone: bool = True
    _run_permits: list[ProviderPermit] = field(default_factory=list)
    _seen: set[str] = field(default_factory=set)
    _settled: dict[str, _Attempt] = field(default_factory=dict)

    @property
    def periods(self):
        limits = self.guard.ledger.limits
        return tuple(p for p, value in (("day", limits.daily_usd), ("week", limits.weekly_usd)) if value is not None)

    def check_route(self) -> tuple[str, ...]:
        """Return the concurrency buckets a coarse Run must hold before launch."""
        if self.periods and (self.billing is None or (not self.controlled and self.billing == "metered")):
            raise BudgetBlocked("Adapter cannot verify billing mode or reserve a USD upper bound", periods=self.periods)
        if self.controlled:
            return ()
        limiter = self.guard.limiter
        candidates = (self.provider,) if self.provider else sorted(limiter.limited_providers)
        buckets = []
        for provider in candidates:
            limits = limiter.limits_for(provider)
            if limits is None:
                continue
            if limits.rpm is not None:
                raise AdapterRouteBlocked(f"此适配器无法逐请求执行 {provider} 的 RPM 限额。请使用可受控路径，或检查限流配置。")
            buckets.append(provider)
        return tuple(buckets)

    async def acquire_run(self, providers: tuple[str, ...]) -> None:
        # Unknown routes reserve potential buckets in one consistent order.
        # Only concurrency buckets are allowed here: a Run is not an RPM start.
        for provider in providers:
            self._run_permits.append(await self.guard.acquire(
                provider, source="pi" if self.pi else "worker", task_id=self.task.id,
            ))
        for permit in self._run_permits:
            permit.mark_sent()

    def release_run(self) -> None:
        if not self.owner_gone:
            return
        for permit in self._run_permits:
            if not permit.release_unsent():
                permit.settle()
        self._run_permits.clear()

    def _request(self, frame: AdapterAttempt, request_id: str):
        provider = frame.provider.casefold() if frame.provider else None
        # Stock Pi can report other models/providers (including for summaries).
        # Do not infer billing for a route other than the configured one.
        billing = self.billing if provider is not None and provider == self.provider else None
        return UsageRequest(request_id=request_id, provider=provider, model=frame.model, billing=billing,
                            conversation_id=self.task.conversation_id, task_id=self.task.id, run_id=self.run.id,
                            background=self.task.kind == "background")

    async def acquire(self, frame: AdapterAttempt):
        if (not self.controlled or self.active is not None or frame.attempt_id in self._seen
                or frame.provider is None or frame.model is None or frame.usage is not None):
            raise ValueError("Invalid adapter admission sequence")
        request = self._request(frame, f"pi:{uuid4().hex}")
        if self.periods and request.billing is None:
            raise BudgetBlocked("Adapter route has unknown billing", periods=self.periods)
        permit = await self.guard.acquire(request.provider, source="pi", task_id=self.task.id)
        return request, permit

    def grant(self, frame, request, permit):
        started_at = None

        def reserve():
            nonlocal started_at
            # Never accept a quote from an agent. This call also rejects metered
            # transports under an explicit cap until a core-owned bound exists.
            started_at = self.guard.ledger.reserve(request)

        permit.mark_sent(reserve=reserve)
        self._seen.add(frame.attempt_id)
        self.active = _Attempt(frame.attempt_id, request, permit, started_at)

    def consume(self, frame: AdapterAttempt) -> Usage | None:
        if frame.type == "adapter_observed" and not self.controlled:
            # Transport metadata is namespaced to the trusted adapter and task.
            # The same supplier response reappearing on a resumed Run must not
            # be attributed to that Run or increment the guard twice.
            scope = "pi" if self.pi else "external"
            key = self.task.id, self.adapter_name, frame.provider.casefold() if frame.provider else "", frame.attempt_id
            digest = sha256(repr(key).encode()).hexdigest()
            request = self._request(frame, f"{scope}:observed:{digest}")
            original = self.guard.repo.model_usage_request(request.request_id)
            if original is not None:
                request = request.model_copy(update={"run_id": original["run_id"]})
            self.guard.ledger.record(request, source="pi" if self.pi else "worker.usage", usage=frame.usage)
            self.observed += original is None
            return self._display(frame, request, original) if original is None or request.run_id == self.run.id else None
        attempt = self.active
        if not self.controlled or attempt is None or frame.attempt_id != attempt.local_id:
            # A duplicate close frame cannot charge again or release somebody else's permit.
            if (self.controlled and frame.type == "adapter_settled" and frame.provider is None and frame.model is None
                    and (settled := self._settled.get(frame.attempt_id)) is not None):
                original = self.guard.repo.model_usage_request(settled.request.request_id)
                self.guard.ledger.record(settled.request, source="pi", usage=frame.usage, started_at=settled.started_at)
                return self._display(frame, settled.request, original)
            raise ValueError("Unexpected adapter receipt")
        if frame.provider is not None or frame.model is not None:
            raise ValueError("Adapter receipt cannot change admitted route")
        if frame.type == "adapter_started" and frame.usage is None:
            attempt.confirmed = True
            self.guard.ledger.record(attempt.request, source="pi", started_at=attempt.started_at)
            return None
        if frame.type == "adapter_unsent" and not attempt.confirmed and frame.usage is None:
            attempt.permit.settle()  # RPM grant is conservative; no request is recorded.
            self.active = None
            return None
        if frame.type != "adapter_settled":
            raise ValueError("Invalid adapter receipt sequence")
        attempt.confirmed = True
        self.close(frame.usage, owner_gone=True)
        self._settled[frame.attempt_id] = attempt
        return self._display(frame, attempt.request)

    def close(self, usage=None, *, owner_gone: bool):
        attempt = self.active
        if attempt is None:
            return
        if attempt.confirmed:
            self.guard.ledger.record(attempt.request, source="pi", usage=usage, started_at=attempt.started_at)
            self.observed += 1
        else:
            self.coverage_gap = True
        if owner_gone:
            attempt.permit.settle()
        self.active = None

    @staticmethod
    def _display(frame, request, original=None):
        usage = frame.usage
        if usage is None:
            return None
        counts = {field: getattr(usage, field) for field in ("input_tokens", "output_tokens", "cached_tokens")
                  if (original is None or original[field] is None) and getattr(usage, field) is not None}
        if (request.billing == "metered" and usage.cost_usd is not None
                and (original is None or original["cost_nanos"] is None)):
            counts["cost_usd"] = float(usage.cost_usd)
        return Usage(**counts) if counts else None


class AdapterRouteBlocked(RuntimeError):
    code = "adapter_transport_uncontrolled"
