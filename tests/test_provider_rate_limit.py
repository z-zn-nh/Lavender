import asyncio
from collections.abc import Callable
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient

from lavender.model import FakeModelClient
from lavender.model.rate_limit import ENV_VAR, ProviderLimits, ProviderRateLimiter, ProviderWaitCancelled
from lavender.models import Approval, Task
from lavender.server import create_app


@dataclass
class FakeTimer:
    deadline: float
    callback: Callable[[], None]
    cancelled: bool = False

    def cancel(self):
        self.cancelled = True


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.timers = []

    def __call__(self):
        return self.now

    def schedule(self, delay, callback):
        timer = FakeTimer(self.now + delay, callback)
        self.timers.append(timer)
        return timer

    @property
    def deadlines(self):
        return [timer.deadline for timer in self.timers if not timer.cancelled]

    def advance_to(self, now):
        while self.deadlines and min(self.deadlines) <= now:
            deadline = min(self.deadlines)
            timer = next(t for t in self.timers if not t.cancelled and t.deadline == deadline)
            self.now = timer.deadline
            timer.cancelled = True
            timer.callback()
        self.now = now

    def limiter(self, **limits):
        return ProviderRateLimiter(limits or None, clock=self, schedule=self.schedule)


async def start(limiter, provider="chatflowsai", *, source="core"):
    permit = await limiter.acquire(provider, source=source)
    permit.mark_sent()
    return permit


async def test_shared_fifo_ignores_model_and_isolates_provider_buckets():
    clock = FakeClock()
    limiter = clock.limiter(chatflowsai=ProviderLimits(concurrency=1), second=ProviderLimits(concurrency=2))
    dispatched = []

    async def send(source, model, provider="chatflowsai"):
        permit = await start(limiter, provider, source=source)
        dispatched.append((source, model))
        return permit

    first = await send("router", "conversation-model", " ChatFlowsAI ")
    pending = [asyncio.create_task(send(source, model)) for source, model in [
        ("worker", "worker-model"), ("pi", "subscription-model"),
        ("dreaming", "memory-model"), ("flash", "flash-model"),
    ]]
    await asyncio.sleep(0)
    assert [(w.provider, w.source, w.reasons) for w in limiter.waits()] == [
        ("chatflowsai", source, ("concurrency",)) for source in ("worker", "pi", "dreaming", "flash")
    ]
    assert not any(task.done() for task in pending) and not clock.deadlines
    other = [await send("core", "conversation-model", "second") for _ in range(2)]
    (await start(limiter, "unconfigured")).settle()
    first.settle()
    for index, task in enumerate(pending):
        permit = await asyncio.wait_for(task, 1)
        assert not any(follower.done() for follower in pending[index + 1:])
        permit.settle()
    assert [origin for origin, _ in dispatched] == ["router", "core", "core", "worker", "pi", "dreaming", "flash"]
    assert limiter.waits() == []
    for permit in other:
        permit.settle()


async def test_rpm_is_rolling_and_releases_exactly_at_each_start_plus_60():
    clock = FakeClock()
    limiter = clock.limiter(chatflowsai=ProviderLimits(rpm=2))
    (await start(limiter)).settle()
    clock.advance_to(25)
    (await start(limiter)).settle()
    clock.advance_to(26)
    incoming = [asyncio.create_task(start(limiter)) for _ in range(2)]
    await asyncio.sleep(0)
    assert all(wait.reasons == ("rpm",) for wait in limiter.waits())
    assert clock.deadlines == [60]
    clock.advance_to(59.999)
    assert not any(task.done() for task in incoming)
    clock.advance_to(60)
    (await asyncio.wait_for(incoming[0], 1)).settle()
    assert not incoming[1].done() and clock.deadlines == [85]
    clock.advance_to(85)
    (await asyncio.wait_for(incoming[1], 1)).settle()
    assert not limiter.waits() and not clock.deadlines


async def test_actual_transport_retry_queues_again_behind_waiting_worker():
    clock = FakeClock()
    limiter = clock.limiter(chatflowsai=ProviderLimits(concurrency=1, rpm=1))
    sent = []
    fail_first = asyncio.Event()

    async def fake_transport(attempt):
        sent.append(("router", attempt, clock.now))
        if attempt == 1:
            await fail_first.wait()
            raise TimeoutError("fake transport timeout")

    async def retrying_router():
        for attempt in (1, 2):
            permit = await start(limiter, source="router")
            try:
                await fake_transport(attempt)
            except TimeoutError:
                if attempt == 2:
                    raise
            finally:
                permit.settle()

    async def worker():
        permit = await start(limiter, source="worker")
        sent.append(("worker", 1, clock.now))
        permit.settle()

    router = asyncio.create_task(retrying_router())
    await asyncio.sleep(0)
    queued_worker = asyncio.create_task(worker())
    await asyncio.sleep(0)
    assert limiter.waits()[0].reasons == ("concurrency", "rpm")
    fail_first.set()
    await asyncio.sleep(0)
    assert [(w.source, w.reasons) for w in limiter.waits()] == [("worker", ("rpm",)), ("router", ("rpm",))]
    clock.advance_to(60)
    await asyncio.wait_for(queued_worker, 1)
    assert clock.deadlines == [120] and not router.done()
    clock.advance_to(120)
    await asyncio.wait_for(router, 1)
    assert sent == [("router", 1, 0), ("worker", 1, 60), ("router", 2, 120)]


async def test_cancellation_before_dispatch_never_spends_rpm_or_loses_a_permit():
    clock = FakeClock()
    limiter = clock.limiter(chatflowsai=ProviderLimits(concurrency=1, rpm=1))
    unsent = await limiter.acquire("chatflowsai")
    abandoned, dismissed, next_attempt = [asyncio.create_task(start(limiter)) for _ in range(3)]
    await asyncio.sleep(0)
    first_wait, second_wait, _ = limiter.waits()
    # Clearing the reservation wakes the head, but its coroutine has not yet claimed it.
    assert unsent.release_unsent() and not unsent.release_unsent()
    assert limiter.waits()[0].reasons == ("fifo",)
    abandoned.cancel()
    assert limiter.cancel_wait(second_wait.id) and not limiter.cancel_wait(second_wait.id)
    with pytest.raises(asyncio.CancelledError):
        await abandoned
    with pytest.raises(ProviderWaitCancelled) as exc:
        await dismissed
    assert not exc.value.retryable
    permit = await asyncio.wait_for(next_attempt, 1)
    assert not limiter.cancel_wait(first_wait.id)
    assert not permit.release_unsent() and permit.settle()
    pending = asyncio.create_task(start(limiter))
    await asyncio.sleep(0)
    assert [w.reasons for w in limiter.waits()] == [("rpm",)]
    clock.advance_to(60)
    (await asyncio.wait_for(pending, 1)).settle()


async def test_cancelled_caller_keeps_inflight_slot_until_late_transport_settlement():
    clock = FakeClock()
    limiter = clock.limiter(chatflowsai=ProviderLimits(concurrency=1, rpm=1))
    transport_started, finish_transport = asyncio.Event(), asyncio.Event()
    owned_transports = []

    async def transport(permit):
        transport_started.set()
        await finish_transport.wait()
        assert permit.settle() and not permit.settle()

    async def caller():
        permit = await start(limiter, source="router")
        owned_transports.append(asyncio.create_task(transport(permit)))
        await asyncio.shield(owned_transports[-1])

    waiting_for_reply = asyncio.create_task(caller())
    await asyncio.wait_for(transport_started.wait(), 1)
    waiting_for_reply.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting_for_reply
    next_attempt = asyncio.create_task(start(limiter, source="pi"))
    await asyncio.sleep(0)
    assert [w.reasons for w in limiter.waits()] == [("concurrency", "rpm")]
    clock.advance_to(60)
    await asyncio.sleep(0)
    assert not next_attempt.done() and not owned_transports[0].done()
    assert [w.reasons for w in limiter.waits()] == [("concurrency",)]
    assert not clock.deadlines  # No polling while awaiting settlement.
    finish_transport.set()
    await asyncio.wait_for(owned_transports[0], 1)
    (await asyncio.wait_for(next_attempt, 1)).settle()


@pytest.mark.parametrize("raw", ["[]", '{" ":{}}', '{"p":{"rpm":0}}', '{"p":{"rpm":"2"}}',
                                 '{"p":{"concurrency":true}}', '{"p":{"RPM":2}}',
                                 '{"p":{}," P ":{}}', '{"p":{},"p":{}}'])
def test_configuration_rejects_invalid_or_ambiguous_caps(raw):
    with pytest.raises(ValueError, match=ENV_VAR):
        ProviderRateLimiter.from_env({ENV_VAR: raw})


async def test_configuration_merges_defaults_and_supports_explicitly_unlimited():
    clock = FakeClock()
    limiter = ProviderRateLimiter.from_env({ENV_VAR: '{" ChatFlowsAI ":{"rpm":1},"other":{"concurrency":null}}'},
                                           clock=clock, schedule=clock.schedule)
    holder = await start(limiter)
    pending = asyncio.create_task(start(limiter))
    await asyncio.sleep(0)
    assert [w.reasons for w in limiter.waits()] == [("concurrency", "rpm")]
    other = [await start(limiter, "other") for _ in range(2)]
    assert limiter.cancel_wait(limiter.waits()[0].id)
    with pytest.raises(ProviderWaitCancelled):
        await pending
    assert not clock.deadlines
    holder.settle()
    for permit in other:
        permit.settle()
    unlimited = ProviderRateLimiter.from_env({ENV_VAR: '{"chatflowsai":{"concurrency":null}}'},
                                             clock=clock, schedule=clock.schedule)
    both = [await asyncio.wait_for(start(unlimited), 1) for _ in range(2)]
    assert all(permit.settle() for permit in both)


async def test_close_cancels_rpm_timers_and_waits_without_early_settlement():
    clock = FakeClock()
    limiter = clock.limiter(chatflowsai=ProviderLimits(concurrency=1, rpm=1))
    holder = await start(limiter)
    waiting = asyncio.create_task(limiter.acquire("chatflowsai"))
    await asyncio.sleep(0)
    assert clock.deadlines == [60]
    limiter.close()
    limiter.close()
    assert clock.deadlines == [] and limiter.waits() == []
    with pytest.raises(ProviderWaitCancelled):
        await waiting
    with pytest.raises(ProviderWaitCancelled):
        await limiter.acquire("unlimited")
    assert holder.settle()
    clock.advance_to(60)
    assert clock.deadlines == []


def test_core_queue_snapshot_reconnect_and_cancel_with_control_routes(tmp_path, monkeypatch):
    limiter = FakeClock().limiter()  # Default chatflowsai concurrency 1, no assumed RPM.
    monkeypatch.setattr(ProviderRateLimiter, "from_env", lambda: limiter)
    model = FakeModelClient([])
    app = create_app(tmp_path / "core.db", model, workspace=tmp_path)
    with TestClient(app) as client:
        async def seed():
            repo = app.state.repo
            task = repo.add(Task(conversation_id="default", goal="test task", kind="single_step"))
            approval = repo.add(Approval(conversation_id="default", tool_name="test", action_tiers=["send"]))
            return task.id, approval.id, repo.events()[-1].id

        task_id, approval_id, after = client.portal.call(seed)
        core_limiter = app.state.provider_rate_limiter
        holder = client.portal.call(start, core_limiter)
        url = f"/ws?provider_waits=true&after={after}"
        with client.websocket_connect(url) as ws:
            assert ws.receive_json() == {"type": "replay_complete", "cursor": None, "count": 0}
            assert ws.receive_json() == {"type": "provider_waits", "waits": []}
            attempt = client.portal.start_task_soon(core_limiter.acquire, "chatflowsai")
            snapshot = ws.receive_json()
            assert snapshot["type"] == "provider_waits"
            wait, = snapshot["waits"]
            assert wait == {"id": wait["id"], "provider": "chatflowsai", "source": "core", "reasons": ["concurrency"]}
        with client.websocket_connect(url) as ws:
            assert ws.receive_json() == {"type": "replay_complete", "cursor": None, "count": 0}
            assert ws.receive_json() == snapshot
            cancel_path = f"/model/rate-limit/waits/{wait['id']}/cancel"
            assert client.post(cancel_path).json() == {"cancelled": True}
            assert ws.receive_json() == {"type": "provider_waits", "waits": []}
            with pytest.raises(ProviderWaitCancelled):
                attempt.result(timeout=2)
            assert client.post(cancel_path).json() == {"cancelled": False}
        queued = client.portal.start_task_soon(core_limiter.acquire, "chatflowsai")
        try:
            assert client.post(f"/conversations/default/approvals/{approval_id}/actions",
                               json={"action": "reject"}).json()["status"] == "denied"
            assert client.post(f"/inbox/{task_id}/actions", json={"action": "cancel"}).status_code == 200
            assert client.get(f"/tasks/{task_id}").json()["task"]["status"] == "cancelled"
            assert not queued.done() and model.requests == []
        finally:
            queued.cancel()
            client.portal.call(holder.settle)
    with pytest.raises(ProviderWaitCancelled):
        asyncio.run(limiter.acquire("chatflowsai"))
