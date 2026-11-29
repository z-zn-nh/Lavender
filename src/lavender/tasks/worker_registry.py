"""Admission metadata for Tasks explicitly registered as v5 Workers."""

from dataclasses import dataclass
from math import isfinite

from lavender.db import Repository
from lavender.models import Brief, Budget, Task


@dataclass(frozen=True)
class WorkerRegistration:
    id: str
    kind: str
    executor: str
    status: str
    trigger_ref: str | None
    budget: str

    def allows(self, task: Task, brief: Brief) -> bool:
        if self.status not in {"open", "running", "active"} or task.parent_task_id is not None:
            return False
        if task.kind == "script":
            return self.executor == "script"
        if task.kind not in {"single_step", "background"}:
            return False
        worker = brief.context.get("worker")
        kind = worker.get("kind") if isinstance(worker, dict) else None
        if kind == "pi_rpc" or kind == "external":
            return self.executor == kind
        return self.executor == "builtin" and (worker is None or kind == "builtin_api")


def worker_for_task(repo: Repository, task_id: str) -> WorkerRegistration | None:
    row = repo.connection.execute(
        "SELECT id, kind, executor, status, trigger_ref, budget FROM workers WHERE task_id = ?", (task_id,),
    ).fetchone()
    return WorkerRegistration(**dict(row)) if row is not None else None


def worker_budget(worker: WorkerRegistration, legacy: Budget) -> Budget:
    registered = Budget.model_validate_json(worker.budget)
    if any(not isfinite(value) for value in (registered.max_seconds, registered.max_cost_usd) if value is not None):
        raise ValueError("Worker budget limits must be finite")
    limits = {}
    for field in Budget.model_fields:
        values = (getattr(registered, field), getattr(legacy, field))
        limits[field] = min((value for value in values if value is not None), default=None)
    return Budget(**limits)
