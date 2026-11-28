import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from lavender.models import Brief, Budget, FailedReport, Run, Task
from lavender.models.common import utcnow
from lavender.tasks import Scheduler
from lavender.tasks import runner as script_module, scheduler as scheduler_module
from lavender.tasks.worker_runner import _Outcome


def register(repo, *, executor="builtin", status="open", budget=None, brief_budget=None, script=False):
    task = repo.add(Task(conversation_id="v5", goal="Work", kind="script" if script else "single_step"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal=task.goal, budget=brief_budget or Budget(),
                           context={"script": {"argv": ["job.py"], "timeout_s": 90}} if script else {}))
    with repo.connection:
        repo.connection.execute(
            "INSERT INTO workers VALUES (?, 'async', ?, ?, NULL, ?, 'silent', ?)",
            (task.id, executor, status, budget or "{}", task.id),
        )
    return task, brief, repo.add(Run(task_id=task.id, brief_id=brief.id))


async def test_registered_slots_keep_one_active_per_worker_and_rate_limit_scripts(repo, tmp_path, monkeypatch):
    scheduler = Scheduler(repo, tmp_path)
    clock = 100.0
    monkeypatch.setattr(scheduler_module, "monotonic", lambda: clock)
    m1, brief, first = register(repo)
    second_same = repo.add(Run(task_id=m1.id, brief_id=brief.id))
    m2, _, second = register(repo)
    m3, _, third = register(repo)
    s1, _, script1 = register(repo, script=True, executor="script")
    s2, _, script2 = register(repo, script=True, executor="script")
    _, _, paused = register(repo, status="paused")
    _, _, mismatch = register(repo, executor="script")
    runs = [first, second_same, second, third, script1, script2]
    entered = {run.id: asyncio.Event() for run in runs}
    released = {run.id: asyncio.Event() for run in runs}
    script_reaped = asyncio.Event()

    async def gated(run):
        repo.start_run(run.id, utcnow() + timedelta(minutes=1))
        entered[run.id].set()
        await released[run.id].wait()
        repo.finish_run(run.id, "delivered")
        if run.id == script1.id:
            script_reaped.set()

    monkeypatch.setattr(scheduler.worker_runner, "run", gated)
    monkeypatch.setattr(scheduler.runner, "run", gated)
    try:
        async with asyncio.timeout(10):
            scheduler._spawn_pending()
            await asyncio.gather(*(entered[run.id].wait() for run in (first, second, script1)))
            assert set(scheduler._running) == {m1.id, m2.id, s1.id}
            assert not entered[second_same.id].is_set()
            assert not entered[third.id].is_set() and not entered[script2.id].is_set()
            released[first.id].set()
            await entered[second_same.id].wait()
            assert not entered[third.id].is_set()
            released[second.id].set()
            await entered[third.id].wait()
            released[script1.id].set()
            await script_reaped.wait()
            scheduler._spawn_pending()
            assert s2.id not in scheduler._running
            clock += scheduler_module.REGISTERED_SCRIPT_INTERVAL_S
            scheduler._spawn_pending()
            await entered[script2.id].wait()
            assert set(scheduler._running) == {m1.id, m3.id, s2.id}
            for event in released.values():
                event.set()
            await scheduler.drain()
        assert all(repo.get(Run, run.id).status == "delivered" for run in runs)
        assert all(repo.get(Run, run.id).status == "pending" for run in (paused, mismatch))
    finally:
        await scheduler.close()


async def test_registered_and_legacy_workers_share_machine_process_cap(repo, tmp_path, monkeypatch):
    scheduler = Scheduler(repo, tmp_path, max_active_workers=3)
    legacy = [repo.add(Task(conversation_id="v5", goal=f"Legacy {index}")) for index in range(2)]
    for task in legacy:
        brief = repo.add(Brief(task_id=task.id, version=1, goal=task.goal))
        repo.add(Run(task_id=task.id, brief_id=brief.id))
    first, _, _ = register(repo)
    second, _, run = register(repo)

    async def gated(_):
        await asyncio.Future()

    monkeypatch.setattr(scheduler.worker_runner, "run", gated)
    try:
        scheduler._spawn_pending()
        assert set(scheduler._running) == {legacy[0].id, legacy[1].id, first.id}
        assert second.id not in scheduler._running
        assert repo.get(Run, run.id).status == "pending"
    finally:
        await scheduler.close()


async def test_cold_registered_run_is_not_replaced_on_expiry_or_cancel(repo, tmp_path):
    task, brief, active = register(repo)
    repo.start_run(active.id, utcnow() - timedelta(seconds=1))
    replacement = repo.add(Run(task_id=task.id, brief_id=brief.id))
    scheduler = Scheduler(repo, tmp_path)
    scheduler._expire_leases(utcnow())
    scheduler._spawn_pending()
    assert not scheduler._running
    with pytest.raises(ValueError, match="unconfirmed"):
        await scheduler.cancel_run(task.id)
    await scheduler.close()
    assert repo.get(Run, active.id).status == "running"
    assert repo.get(Run, replacement.id).status == "pending"


async def test_model_worker_uses_stricter_budget_without_rewriting_brief(repo, tmp_path, monkeypatch):
    task, brief, run = register(repo, budget='{"max_tokens":100,"max_cost_usd":2}',
                                brief_budget=Budget(max_tokens=200, max_cost_usd=1, max_seconds=3))
    scheduler = Scheduler(repo, tmp_path)
    attempt = AsyncMock(return_value=_Outcome(report=FailedReport(reason="transport failed"), retryable=True))
    monkeypatch.setattr(scheduler.worker_runner, "_attempt", attempt)
    await scheduler.worker_runner.run(run)
    assert attempt.await_count == 1
    assert attempt.await_args.args[2] == brief
    assert attempt.await_args.kwargs["execution_budget"] == Budget(max_tokens=100, max_cost_usd=1, max_seconds=3)
    assert repo.get(Brief, brief.id) == brief
    assert len(repo.list(Run, task_id=task.id)) == 1


def test_registered_schedule_reuses_v5_occurrence_key(repo, tmp_path):
    task, _, _ = register(repo, script=True, executor="script")
    due = utcnow()
    with repo.connection:
        repo.connection.execute("UPDATE workers SET kind = 'schedule', trigger_ref = task_id WHERE task_id = ?", (task.id,))
    scheduler = Scheduler(repo, tmp_path)
    first = scheduler._queue(task, scheduled_for=due)
    assert scheduler._queue(task, scheduled_for=due) == first
    assert repo.connection.execute("SELECT run_id FROM worker_triggers WHERE worker_id = ?", (task.id,)).fetchone()[0] == first.id


async def test_registered_executor_error_keeps_unconfirmed_owner(repo, tmp_path, monkeypatch):
    task, brief, first = register(repo)
    successor = repo.add(Run(task_id=task.id, brief_id=brief.id))
    scheduler = Scheduler(repo, tmp_path)

    async def fail(run):
        repo.start_run(run.id, utcnow() - timedelta(seconds=1))
        raise RuntimeError("Could not confirm process exit")

    monkeypatch.setattr(scheduler.worker_runner, "run", fail)
    try:
        scheduler._spawn_pending()
        await asyncio.wait_for(scheduler.drain(), 5)
        assert isinstance(scheduler.last_error, RuntimeError)
        scheduler._expire_leases(utcnow())
        scheduler._spawn_pending()
        assert not scheduler._running
        assert repo.get(Run, first.id).status == "running"
        assert repo.get(Run, successor.id).status == "pending"
    finally:
        await scheduler.close()


async def test_script_worker_caps_wall_time_and_lease(repo, tmp_path, monkeypatch):
    _, _, run = register(repo, script=True, executor="script", budget='{"max_seconds":7}',
                          brief_budget=Budget(max_seconds=5))
    (tmp_path / "job.py").touch()
    started = utcnow()
    observed = []

    async def spawn(*args, **kwargs):
        return Process()

    class Process:
        returncode = 0
        _lavender_reaped = True

        async def communicate(self):
            return b"ok", b""

    async def wait_for(awaitable, timeout):
        observed.append(timeout)
        assert repo.get(Run, run.id).lease_until == started + timedelta(seconds=5 + script_module.LEASE_GRACE_S)
        return await awaitable

    monkeypatch.setattr(script_module, "utcnow", lambda: started)
    monkeypatch.setattr(script_module.asyncio, "wait_for", wait_for)
    monkeypatch.setattr(script_module, "spawn_process", spawn)
    assert (await Scheduler(repo, tmp_path).runner.run(run)).status == "delivered"
    assert observed == [5]
