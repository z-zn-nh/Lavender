import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from lavender.db import Repository
from lavender.model import FakeModelClient
from lavender.model.budget import UsageRequest, UsdLimits, UsdUpperBound
from lavender.model.rate_limit import ProviderWaitCancelled, TaskUsagePaused
from lavender.model.usage_guard import DECIDED, PAUSED, TaskUsageGuard, UsageGuardLimits
from lavender.models import Brief, Run, SideEffect, Task
from lavender.models.common import RequestUsage
from lavender.server import create_app
from lavender.tasks import Scheduler

from test_provider_rate_limit import FakeClock


class WallClock:
    def __init__(self):
        self.at = datetime(2026, 11, 22, 15, 59, 50, tzinfo=UTC)

    def __call__(self):
        return self.at

    def advance(self, seconds=1):
        self.at += timedelta(seconds=seconds)


def guard_for(repo, clock, **overrides):
    return TaskUsageGuard(repo, FakeClock().limiter(), UsageGuardLimits(**overrides), clock=clock)


def task_in(repo, conversation="one", **kwargs):
    return repo.add(Task(conversation_id=conversation, goal="Test task", **kwargs))


def run_for(repo, task):
    brief = repo.current_brief(task.id) or repo.add(Brief(task_id=task.id, version=1, goal=task.goal))
    return repo.add(Run(task_id=task.id, brief_id=brief.id))


def receipt(guard, request_id, *, task=None, run=None, conversation="one", usage=None, started_at=None,
            source="worker.usage"):
    request = UsageRequest(request_id=request_id, provider="shared", model="test-model", billing="subscription",
                           task_id=task.id if task else None, run_id=run.id if run else None,
                           conversation_id=conversation)
    guard.ledger.record(request, source=source, usage=usage, started_at=started_at)


def events_of(repo, kind):
    return [event for event in repo.events() if event.kind == kind]


async def queued(guard, provider, task=None):
    wait = asyncio.create_task(guard.acquire(provider, task_id=task.id if task else None))
    await asyncio.sleep(0)
    return wait


def test_token_window_crosses_runs_without_double_counting_cache_or_replays(repo):
    clock = WallClock()
    guard = guard_for(repo, clock, task_token_window_s=60, task_tokens=10, task_requests=None, daily_tokens=None)
    task, other = task_in(repo), task_in(repo)
    old, first, second = (run_for(repo, task) for _ in range(3))
    receipt(guard, "expires", task=task, run=old, usage=RequestUsage(input_tokens=10))
    clock.advance(60)
    usage = RequestUsage(input_tokens=6, cached_tokens=5, output_tokens=2)
    receipt(guard, "a", task=task, run=first, usage=usage)
    receipt(guard, "a", task=task, run=first, usage=usage, source="model.usage")
    receipt(guard, "elsewhere", task=other, usage=RequestUsage(input_tokens=10))
    receipt(guard, "no-task", usage=RequestUsage(input_tokens=100))
    receipt(guard, "b", task=task, run=second, usage=RequestUsage(output_tokens=2))
    assert events_of(repo, PAUSED) == []  # Strictly greater, and the left window boundary is excluded.
    clock.advance()
    receipt(guard, "c", task=task, run=second, usage=RequestUsage(output_tokens=1))
    card, = events_of(repo, PAUSED)
    assert card.payload["task_id"] == task.id and card.trust == "core"
    assert card.payload["reasons"] == [{"metric": "tokens", "observed": 11, "limit": 10, "window_s": 60}]
    assert guard.is_paused(task.id) and not guard.is_paused(other.id)


def test_request_window_counts_only_sent_even_without_usage_or_price(repo):
    clock = WallClock()
    guard = TaskUsageGuard(repo, FakeClock().limiter(),
                           UsageGuardLimits(task_requests=2, task_request_window_s=10, task_tokens=100, daily_tokens=None),
                           clock=clock, usd_limits=UsdLimits(daily_usd=10))
    task = task_in(repo)
    receipt(guard, "expired", task=task)
    clock.advance(10)
    guard.ledger.reserve(UsageRequest(request_id="unsent", task_id=task.id, billing="metered"),
                         bound=UsdUpperBound(amount_usd=10, evidence="test hold"))
    receipt(guard, "req", task=task)
    receipt(guard, "req", task=task, source="model.usage")
    receipt(guard, "real-retry", task=task)
    assert not guard.is_paused(task.id)
    receipt(guard, "another-send", task=task)
    card, = events_of(repo, PAUSED)
    assert card.payload["reasons"] == [{"metric": "requests", "observed": 3, "limit": 2, "window_s": 10}]
    assert guard.ledger.totals("day", group_by="global")[0].observed_tokens is None


@pytest.mark.parametrize("already_woken", [False, True])
async def test_provider_queue_parks_only_the_paused_task(repo, already_woken):
    clock = WallClock()
    guard = guard_for(repo, clock, task_tokens=1, daily_tokens=None)
    task, other = task_in(repo), task_in(repo)
    holder = await guard.acquire("chatflowsai", task_id=task.id)
    holder.mark_sent()
    parked = await queued(guard, "chatflowsai", task)
    unrelated = await queued(guard, "chatflowsai", other)
    assert len(guard.limiter.waits()) == 2
    if already_woken:
        holder.settle()
    receipt(guard, "sent", task=task, usage=RequestUsage(input_tokens=2))
    also_parked = await queued(guard, "unlimited", task)
    if not already_woken:
        assert not unrelated.done()  # The already sent attempt still owns concurrency.
        holder.settle()
    other_permit = await asyncio.wait_for(unrelated, 1)
    other_permit.mark_sent()
    other_permit.settle()
    assert not parked.done() and not also_parked.done()
    assert guard.limiter.waits() == []
    assert guard.ledger.totals("day", group_by="global")[0].requests == 1
    assert guard.decide(task, guard.active_episode(task.id), "continue", trust="user_typed")
    for wait in (parked, also_parked):
        permit = await asyncio.wait_for(wait, 1)
        permit.mark_sent()
        permit.settle()


async def test_permit_reserved_before_pause_cannot_leak_a_send(repo):
    clock = WallClock()
    guard = guard_for(repo, clock, task_tokens=1, daily_tokens=None)
    task = task_in(repo)
    reserved = await guard.acquire("chatflowsai", task_id=task.id)
    receipt(guard, "late", task=task, usage=RequestUsage(input_tokens=2))
    with pytest.raises(TaskUsagePaused):
        reserved.mark_sent()
    permit = await asyncio.wait_for(guard.acquire("chatflowsai"), 1)
    assert permit.release_unsent()


def test_continue_resets_only_task_observation_and_can_trigger_again_after_restart(tmp_path):
    path = tmp_path / "reopen.db"
    clock = WallClock()
    repo = Repository(path)
    guard = guard_for(repo, clock, task_tokens=2, daily_tokens=None)
    task = task_in(repo)
    first_send = clock()
    receipt(guard, "first", task=task, usage=RequestUsage(input_tokens=3))
    episode = guard.active_episode(task.id)
    clock.advance()
    assert guard.decide(task, episode, "continue", trust="user_typed")
    repo.close()
    repo = Repository(path)
    try:
        guard = guard_for(repo, clock, task_tokens=2, daily_tokens=None)
        receipt(guard, "in-flight-before-continue", task=task, started_at=first_send,
                usage=RequestUsage(input_tokens=100))
        clock.advance()
        receipt(guard, "new-1", task=task, usage=RequestUsage(output_tokens=2))
        assert not guard.is_paused(task.id)
        clock.advance()
        receipt(guard, "new-2", task=task, usage=RequestUsage(output_tokens=1))
        assert guard.active_episode(task.id) not in {None, episode}
        assert not guard.decide(task, episode, "stop", trust="user_typed")
        assert len(events_of(repo, PAUSED)) == 2 and len(events_of(repo, DECIDED)) == 1
        assert guard.ledger.totals("day", group_by="global")[0].observed_tokens == 106
    finally:
        repo.close()


async def test_scheduler_keeps_parked_run_and_resumes_without_enqueuing_retry(repo, tmp_path):
    clock = WallClock()
    guard = guard_for(repo, clock, task_tokens=1, daily_tokens=None)
    task, other = task_in(repo, kind="script"), task_in(repo, kind="script")
    parked = run_for(repo, task)
    ready = run_for(repo, other)
    ran = []

    class LocalRunner:
        async def run(self, run):
            ran.append(run.id)
            repo.start_run(run.id)
            repo.finish_run(run.id, "delivered")

    scheduler = Scheduler(repo, tmp_path, runner=LocalRunner(), now=clock)
    scheduler.usage_guard = guard
    receipt(guard, "over", task=task, usage=RequestUsage(input_tokens=2))
    scheduler._spawn_pending()
    await scheduler.drain()
    assert ran == [ready.id] and repo.get(Run, parked.id).status == "pending"
    await scheduler.close()
    assert repo.list(Run, task_id=task.id) == [parked]
    scheduler = Scheduler(repo, tmp_path, runner=LocalRunner(), now=clock)
    scheduler.usage_guard = guard
    assert await scheduler.decide_usage_pause(task, guard.active_episode(task.id), "continue", trust="user_typed")
    await scheduler.drain()
    assert ran == [ready.id, parked.id] and len(repo.list(Run, task_id=task.id)) == 1


async def test_stop_uses_cancel_cleanup_and_late_receipts_still_settle(repo, tmp_path):
    clock = WallClock()
    guard = guard_for(repo, clock, task_tokens=1, daily_tokens=None)
    task, other = task_in(repo), task_in(repo)
    run = run_for(repo, task)
    effect = repo.add(SideEffect(conversation_id=task.conversation_id, run_id=run.id, action="send", resource_key="mail"))
    scheduler = Scheduler(repo, tmp_path, now=clock)
    scheduler.usage_guard = guard
    permit = await guard.acquire("chatflowsai", task_id=task.id)
    permit.mark_sent()
    receipt(guard, "first", task=task, usage=RequestUsage(input_tokens=2))
    episode = guard.active_episode(task.id)
    wait = await queued(guard, "chatflowsai", task)
    with pytest.raises(PermissionError):
        await scheduler.decide_usage_pause(task, episode, "stop", trust="untrusted")
    assert await scheduler.decide_usage_pause(task, episode, "stop", trust="user_typed")
    assert not await scheduler.decide_usage_pause(task, episode, "stop", trust="user_typed")
    with pytest.raises(ProviderWaitCancelled):
        await wait
    with pytest.raises(ProviderWaitCancelled):
        await guard.acquire("unlimited", task_id=task.id)
    assert repo.get(Task, task.id).status == repo.get(Run, run.id).status == "cancelled"
    assert repo.get(Task, other.id).status == "open" and repo.get(SideEffect, effect.id) == effect
    receipt(guard, "late", task=task, run=run, usage=RequestUsage(output_tokens=30))
    assert permit.settle() and guard.ledger.totals("day", group_by="global")[0].observed_tokens == 32
    assert len(events_of(repo, PAUSED)) == len(events_of(repo, DECIDED)) == len(events_of(repo, "task.cancelled")) == 1


async def test_daily_warning_crosses_sessions_and_restart_but_never_blocks(tmp_path):
    path = tmp_path / "daily.db"
    clock = WallClock()
    with_repo = Repository(path)
    try:
        guard = guard_for(with_repo, clock, daily_tokens=10)
        receipt(guard, "one", conversation="one", usage=RequestUsage(input_tokens=10, cached_tokens=10))
        assert not events_of(with_repo, "usage_guard.daily_warning")
        receipt(guard, "two", conversation="two", usage=RequestUsage(output_tokens=1))
        receipt(guard, "three", conversation="two", usage=RequestUsage(output_tokens=99))
    finally:
        with_repo.close()
    repo = Repository(path)
    try:
        guard = guard_for(repo, clock, daily_tokens=10)
        receipt(guard, "after-restart", conversation="four", usage=RequestUsage(input_tokens=99))
        assert len(events_of(repo, "usage_guard.daily_warning")) == 1
        clock.advance(10)  # Shanghai midnight.
        receipt(guard, "tomorrow", usage=RequestUsage(input_tokens=11))
        assert [(event.payload["day"], event.payload["tokens"]) for event in events_of(repo, "usage_guard.daily_warning")] == [
            ("2026-11-22", 11), ("2026-11-23", 11),
        ]
        permit = await guard.acquire("chatflowsai")
        permit.mark_sent()
        assert permit.settle()
        assert not events_of(repo, PAUSED)
    finally:
        repo.close()


def test_http_pause_replay_and_trusted_control(tmp_path, monkeypatch):
    clock = WallClock()
    path = tmp_path / "api.db"
    monkeypatch.setenv("LAVENDER_USAGE_GUARD", '{"task_tokens":1,"daily_tokens":null}')
    client_kw = {"base_url": "http://127.0.0.1:8000", "client": ("127.0.0.1", 50000)}
    app = create_app(path, FakeModelClient([]), workspace=tmp_path)
    with TestClient(app, **client_kw) as client:
        async def seed():
            guard = app.state.usage_guard
            guard.clock = guard.ledger.clock = clock
            task = task_in(guard.repo, kind="background")
            receipt(guard, "fake", task=task, usage=RequestUsage(input_tokens=2))
            return task.id, guard.active_episode(task.id), run_for(guard.repo, task).id

        task_id, episode, run_id = client.portal.call(seed)
        first_card, = client.get(f"/inbox/{task_id}").json()["cards"]
        assert first_card["payload"]["episode"] == episode
    with TestClient(create_app(path, FakeModelClient([]), workspace=tmp_path), **client_kw) as client:
        assert client.get(f"/inbox/{task_id}").json()["cards"] == [first_card]
        assert client.get("/inbox").json()["tasks"][0]["needs_user"]
        action = f"/inbox/{task_id}/actions"
        stop = {"action": "usage_stop", "episode": episode}
        assert client.post(action, json=stop, headers={"Origin": "https://untrusted.invalid"}).status_code == 403
        assert client.post(action, json=stop, headers={"Host": "not-local.invalid"}).status_code == 403
        assert client.post(action, json=stop, headers={"Origin": "http://tauri.localhost"}).json()["result"] == {"applied": True}
        assert client.post(action, json=stop).json()["result"] == {"applied": False}
        detail = client.get(f"/inbox/{task_id}").json()
        assert detail["cards"] == [] and detail["task"]["status"] == "cancelled"
        assert [(run["id"], run["status"]) for run in detail["runs"]] == [(run_id, "cancelled")]
        state = client.get(f"/tasks/{task_id}").json()["dossier_state"]
        assert state["state"] == state["reason"] == "cancelled"
        assert all(item["task_id"] != task_id for item in client.get("/inbox").json()["tasks"])


def test_startup_recovers_durable_stop_before_pending_dispatch(tmp_path):
    path = tmp_path / "recover.db"
    repo = Repository(path)
    try:
        task = task_in(repo, kind="background")
        run = run_for(repo, task)
        guard = guard_for(repo, WallClock(), task_tokens=1, daily_tokens=None)
        receipt(guard, "over", task=task, usage=RequestUsage(input_tokens=2))
        assert guard.decide(task, guard.active_episode(task.id), "stop", trust="user_typed")
    finally:
        repo.close()
    with TestClient(create_app(path, FakeModelClient([]), workspace=tmp_path)) as client:
        detail = client.get(f"/inbox/{task.id}").json()
        assert detail["task"]["status"] == "cancelled"
        assert [(item["id"], item["status"]) for item in detail["runs"]] == [(run.id, "cancelled")]
        assert len([item for item in detail["events"] if item["kind"] == DECIDED]) == 1


def test_failed_task_late_receipt_is_counted_without_emitting_a_pause(repo):
    guard = guard_for(repo, WallClock(), task_tokens=1, daily_tokens=1)
    task = task_in(repo, status="failed")
    receipt(guard, "late", task=task, usage=RequestUsage(input_tokens=2))
    assert guard.ledger.totals("day")[0].input_tokens == 2
    assert not guard.is_paused(task.id) and not events_of(repo, PAUSED)
    assert len(events_of(repo, "usage_guard.daily_warning")) == 1


def test_config_defaults_and_overrides():
    defaults = UsageGuardLimits.from_env({})
    assert defaults.task_tokens == 20_000_000 and defaults.task_token_window_s == 3600
    limits = UsageGuardLimits.from_env({"LAVENDER_USAGE_GUARD": '{"task_requests":null,"daily_tokens":50}'})
    assert limits.task_requests is None and limits.daily_tokens == 50 and limits.task_tokens == 20_000_000
    with pytest.raises(ValueError, match="LAVENDER_USAGE_GUARD"):
        UsageGuardLimits.from_env({"LAVENDER_USAGE_GUARD": '{"task_token_window_s":0}'})
