"""W5y: durable W5o windowing, priority dispatch and admission boundaries."""

import asyncio
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest

from lavender.db import Repository
from lavender.events import FlashJudge, ingest
from lavender.model import ChatResponse, FakeModelClient
from lavender.model.budget import BudgetBlocked, UsageRequest, UsdLimits
from lavender.model.rate_limit import ProviderLimits
from lavender.model.usage_guard import UsageGuardLimits
from lavender.models import Approval, Handle, Task
from lavender.models.common import RequestUsage
from lavender.router import Router

from conftest import classify, until
from test_core_budget import BOUND, client, managed, reply, rows, wait_for_queue, wire
from test_task28_d import _event, _event_automation


class Clock:
    start = datetime(2026, 11, 22, tzinfo=UTC)

    def __init__(self):
        self.now = self.start
        self.timer = None
        self.waits = []

    def at(self, seconds):
        return self.start + timedelta(seconds=seconds)

    def advance(self, seconds):
        self.now = self.at(seconds)
        if self.timer and self.timer[0] <= self.now:
            self.timer[1].set()

    async def wait(self, listener, deadline):
        self.waits.append(deadline)
        self.timer = (deadline, listener) if deadline is not None else None
        try:
            if deadline is None or self.now < deadline:
                await listener.wait()
        finally:
            self.timer = None


@pytest.fixture
def clock(monkeypatch):
    fake = Clock()
    monkeypatch.setattr("lavender.db.repository.utcnow", lambda: fake.now)
    monkeypatch.setattr("lavender.router.core.utcnow", lambda: fake.now)
    return fake


def make_router(repo, tmp_path, clock, script=()):
    router = Router(repo, FakeModelClient(script), workspace=tmp_path)
    router._wait_for_work = clock.wait
    return router


def rule(repo, name="normal", *, conversation="default", deterministic=True, **action):
    message, _ = repo.receive_message(conversation, f"Read-only summary: {name}")
    repo.classify(message.id, "question")
    repo.reply(conversation, "Setting recorded", [message.id])
    return repo.add_automation(_event_automation(
        name, trigger={"source": "rss", "include": [name], "deterministic": deterministic},
        action_kind="router_work", action={"prompt": name, "conversation_id": conversation,
                                            "source_message_ids": [message.id], **action},
    ), user_configured=True)


async def send(repo, serial, name="normal", **kwargs):
    record = await ingest(repo, _event(external_id=f"item-{serial}", title=name), **kwargs)
    queued, = [e for e in repo.events() if e.kind == "automation.queued"
               and e.payload["source_event_id"] == record.id]
    return queued


async def drain():
    for _ in range(15):
        await asyncio.sleep(0)


def capture_batches(repo, monkeypatch):
    calls = []
    settle = repo.settle_automation_batch

    def capture(events):
        calls.append(tuple(events))
        return settle(events)

    monkeypatch.setattr(repo, "settle_automation_batch", capture)
    return calls


async def test_five_second_quiet_and_same_group_across_ticks(repo, tmp_path, clock, monkeypatch):
    rule(repo)
    first = await send(repo, 1)
    batches = capture_batches(repo, monkeypatch)
    router = make_router(repo, tmp_path, clock)
    router.start()
    try:
        await drain()
        assert clock.waits == [clock.at(5)] and not router.has_work("default")
        clock.advance(4)
        second = await send(repo, 2)
        await drain()
        assert clock.waits[-1] == clock.at(9)
        clock.advance(8.999)
        await drain()
        assert not router.has_work("default") and not batches and not repo.list(Approval)
        clock.advance(9)
        assert router.has_work("default")
        await drain()
        assert batches == [(first, second)]  # one wake; original IDs and trust
        assert first.trust == second.trust == "untrusted"
        assert all(repo.automation_approval(e).status == "pending" for e in (first, second))
        assert not router.has_work("default") and not router.model.requests and not repo.list(Task)
    finally:
        await router.close()


async def test_fifteen_second_cap_despite_continuous_arrivals(repo, tmp_path, clock, monkeypatch):
    rule(repo)
    facts = [await send(repo, 0)]
    batches = capture_batches(repo, monkeypatch)
    router = make_router(repo, tmp_path, clock)
    router.start()
    try:
        for second in (4, 8, 12, 14):
            clock.advance(second)
            facts.append(await send(repo, second))
            await drain()
            assert not batches and not router.has_work("default")
        clock.advance(14.999)
        assert clock.waits[-1] == clock.at(15) and not router.has_work("default")
        clock.advance(15)
        assert router.has_work("default")
        await drain()
        assert batches == [tuple(facts)] and not router.model.requests
        assert len(repo.list(Approval)) == len(facts)
    finally:
        await router.close()


async def test_independent_groups_and_conversations_use_earliest_deadline(repo, tmp_path, clock, monkeypatch):
    rule(repo, "alpha", batch_group="a")
    rule(repo, "beta", batch_group="b")
    rule(repo, "gamma", conversation="other", batch_group="a")
    alpha = await send(repo, 1, "alpha")
    clock.advance(1)
    beta = await send(repo, 2, "beta")
    gamma = await send(repo, 3, "gamma")
    batches = capture_batches(repo, monkeypatch)
    router = make_router(repo, tmp_path, clock)
    router.start()
    try:
        await drain()
        assert clock.waits == [clock.at(5)]
        clock.advance(5)
        await drain()
        assert batches == [(alpha,)] and clock.waits[-1] == clock.at(6)
        assert repo.automation_approval(beta) is repo.automation_approval(gamma) is None
        clock.advance(6)
        await drain()
        assert batches == [(alpha,), (beta,), (gamma,)]
        assert not router.model.requests
    finally:
        await router.close()


async def test_restart_after_window_does_not_merge_later_arrival(tmp_path, clock, monkeypatch):
    path = tmp_path / "events.db"
    with closing(Repository(path)) as repo:
        rule(repo)
        first = await send(repo, 1)
        clock.advance(4)
        second = await send(repo, 2)
        router = make_router(repo, tmp_path, clock)
        router.start()
        await drain()
        await router.close()
        assert not repo.list(Approval)
    with closing(Repository(path)) as repo:
        clock.advance(9)  # Arrival at the previous boundary begins a new batch.
        late = await send(repo, 3)
        batches = capture_batches(repo, monkeypatch)
        router = make_router(repo, tmp_path, clock)
        router.start()
        try:
            await drain()
            assert batches == [(first, second)] and clock.waits[-1] == clock.at(14)
            assert repo.automation_approval(late) is None
            clock.advance(14)
            await drain()
            assert batches == [(first, second), (late,)]
            assert not router.model.requests
        finally:
            await router.close()


async def test_foreground_approval_stop_and_immediate_overtake_pending_window(repo, tmp_path, clock):
    rule(repo, "normal")
    rule(repo, "direct", immediate=True)
    rule(repo, "private", sensitive=True)
    decided = await send(repo, 0)
    # A pre-existing approval from an earlier dispatch is not part of any new batch.
    assert repo.settle_automation_work(decided, launch=False)
    pending = await send(repo, 1)
    direct = await send(repo, 2, "direct")
    private = await send(repo, 3, "private")
    repo.decide_approval(repo.automation_approval(decided).id, "approved", trust="user_typed")
    message, _ = repo.receive_message("default", "Question A")
    second, _ = repo.receive_message("default", "Question B")
    stopped_message, _ = repo.receive_message("default", "Stopped operation")
    handle = repo.start_handle(Handle(conversation_id="default", tool_name="unused", arguments={},
                                      message_ids=[stopped_message.id]))
    repo.transition_handle(handle.id, "failed", error="permission_revoked")
    completion, = repo.pending_completions("default")
    revocation, _ = repo.receive_message("default", "Stop using the network")

    def classify_priority(request):
        assert {m.id for m in request.messages} == {message.id, second.id, stopped_message.id, revocation.id}
        result = classify("question")(request)
        for item in result.classifications:
            if item.message_id == revocation.id:
                item.kind = "revoke"
                item.revoke_scope = "send"
        return result

    def act(request):
        assert {m.id for m in request.messages} == {message.id, second.id}
        assert pending.id not in {e.id for e in request.events}
        assert completion.id in {e.id for e in request.events}
        return ChatResponse(text="Answered")

    router = make_router(repo, tmp_path, clock, [classify_priority, act])
    router.start()
    try:
        await until(repo, lambda: any(e.kind == "turn.finished" for e in repo.events()))
        assert repo.revoked_scopes("default") == {"send"}
        assert not repo.pending_completions("default")
        assert repo.automation_approval(direct).status == repo.automation_approval(private).status == "pending"
        assert repo.automation_approval(pending) is None and repo.automation_work("default") == pending
        expected_task, = repo.list(Task)
        facts = [e for e in repo.events() if e.payload.get("task_id") == expected_task.id
                 and e.payload.get("source_event_id") == decided.payload["source_event_id"]]
        assert facts and all(e.trust == "untrusted" for e in facts)
        assert all("source_event_ids" not in e.payload for e in repo.events() if e.kind == "turn.finished")
        assert len(router.model.requests) == 2
        clock.advance(5)
        await drain()
        assert repo.automation_approval(pending).status == "pending"
    finally:
        await router.close()


async def test_failed_group_transaction_keeps_all_original_facts(repo, tmp_path, clock, monkeypatch):
    rule(repo)
    first, second = await send(repo, 1), await send(repo, 2)
    router = make_router(repo, tmp_path, clock)
    clock.advance(5)
    original = repo._settle_automation_occurrence

    def fail_second(event, *, launch):
        if event == second:
            raise OSError("simulated interrupted DB write")
        return original(event, launch=launch)

    try:
        _, (batch,), _ = router._automation_plan("default", clock.now)
        with monkeypatch.context() as patch:
            patch.setattr(repo, "_settle_automation_occurrence", fail_second)
            with pytest.raises(OSError):
                repo.settle_automation_batch(batch)
        assert not repo.list(Approval) and batch == [first, second]
        assert [e for e, _ in repo.automation_occurrences("default")] == batch
        assert repo.settle_automation_batch(batch)
        assert not repo.automation_work("default")
    finally:
        await router.close()


@pytest.mark.parametrize("blocked", ["provider", "task_pause", "usd"])
async def test_admission_wait_keeps_source_fact_without_router_retry(repo, tmp_path, clock, monkeypatch, blocked):
    rule(repo, deterministic=False)
    guard, _, wall = managed(
        repo, caps={"chatflowsai": ProviderLimits(concurrency=1)},
        limits=UsageGuardLimits(task_tokens=1, daily_tokens=None),
        usd=UsdLimits(daily_usd=1) if blocked == "usd" else UsdLimits(),
    )
    model = client(guard, usd_bound=BOUND)
    judge = FlashJudge(model, "main")
    sends = wire(monkeypatch, reply("[1]"))
    event = _event(title="normal")
    task = None
    entered = asyncio.Event()
    if blocked == "task_pause":
        task = repo.add(Task(conversation_id="other", goal="Pause scope"))
        guard.ledger.record(UsageRequest(request_id="prior", task_id=task.id), source="worker.usage",
                            usage=RequestUsage(input_tokens=2))
        # Exercise W5aa with a task-attributed fake caller. Production Flash
        # screening has no task ID; W5o has no model call to pause.
        chat = model.chat

        async def attributed(request, **kwargs):
            entered.set()
            return await chat(request.model_copy(update={"task_id": task.id}), **kwargs)

        monkeypatch.setattr(model, "chat", attributed)
    elif blocked == "usd":
        prior = UsageRequest(request_id="prior", provider="chatflowsai", model="main", billing="metered")
        guard.ledger.reserve(prior, bound=BOUND)
        guard.ledger.record(prior, source="transport", usage=RequestUsage(cost_usd=1))
    router = make_router(repo, tmp_path, clock)
    router.start()
    try:
        if blocked == "provider":
            permit = await guard.acquire("chatflowsai")
            permit.mark_sent()
            job = asyncio.create_task(ingest(repo, event, judge=judge))
            try:
                await wait_for_queue(guard.limiter, bool)
                await drain()
                waits = list(clock.waits)
                clock.advance(30)
                await drain()
                assert clock.waits == waits and not job.done() and not sends
                assert not repo.automation_work("default")
            finally:
                permit.settle()
                record = await job
        elif blocked == "task_pause":
            job = asyncio.create_task(ingest(repo, event, judge=judge))
            try:
                await asyncio.wait_for(entered.wait(), timeout=3)
                await drain()
                waits = list(clock.waits)
                clock.advance(30)
                await drain()
                assert clock.waits == waits and not job.done() and not sends
                assert not repo.automation_work("default")
                episode = guard.active_episode(task.id)
                assert guard.decide(task, episode, "continue", trust="user_typed")
                record = await asyncio.wait_for(job, timeout=5)
            finally:
                if not job.done():
                    job.cancel()
                    await asyncio.gather(job, return_exceptions=True)
        else:
            with pytest.raises(BudgetBlocked):
                await ingest(repo, event, judge=judge)
            await drain()
            waits = list(clock.waits)
            clock.advance(30)
            await drain()
            assert clock.waits == waits and not sends and not repo.automation_work("default")
            deferred, = repo.external_inbox()
            assert deferred[1]
            assert (await ingest(repo, event, judge=judge)).stage == "dropped" and not sends
            wall.advance(10)
            # Recover through the existing explicit W5aa retry path.
            record = await ingest(repo, event, judge=judge, _retry_screening=True)
            assert record.id == deferred[0].id
        queued = repo.automation_work("default")
        assert record.stage == "routed" and queued.payload["source_event_id"] == record.id
        assert len(sends) == len([row for row in rows(repo) if row["request_id"] != "prior"]) == 1
        assert not router.has_work("default") and not router.model.requests
        await drain()
        clock.advance(35)
        await drain()
        assert repo.automation_approval(queued).status == "pending"
        assert not router.model.requests and len(sends) == 1
    finally:
        await router.close()


async def test_idle_service_never_schedules_model_or_timer(repo, tmp_path, clock):
    router = make_router(repo, tmp_path, clock)
    router.start()
    try:
        await drain()
        clock.advance(1000)
        await drain()
        assert clock.waits == [None]
        assert not router.has_work("default") and not router.model.requests and not repo.events()
    finally:
        await router.close()
