"""W5t integration with fake HTTP transports and deterministic clocks."""

import asyncio
from collections import deque
from datetime import UTC, datetime, timedelta
import io
import json
from threading import Event
from types import SimpleNamespace
from urllib.error import HTTPError
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from lavender.events import FlashJudge, ingest
from lavender.events.sources.rss import MIN_POLL_INTERVAL
from lavender.memory import MemoryStore, dreaming
from lavender.memory.dreaming import Dreamer
from lavender.model import ChatRequest
from lavender.model import openai_compat as compat
from lavender.model.budget import BudgetBlocked, UsdLimits, UsdUpperBound
from lavender.model.rate_limit import ProviderLimits, ProviderRateLimiter, ProviderWaitCancelled
from lavender.model.usage_guard import TaskUsageGuard, UsageGuardLimits
from lavender.models import Approval, Brief, Task
from lavender.router import Router
from lavender.router.text import format_router_error
from lavender.server import create_app

from conftest import until
from test_provider_rate_limit import FakeClock
from test_task28_d import RSS_SAMPLE, _event, _event_automation
from test_task_usage_guard import WallClock

HOST = "https://ai.chatflowsai.com/v1"
BOUND = UsdUpperBound(amount_usd="1", evidence="test tariff and enforced caps")
USAGE = {"prompt_tokens": 6, "completion_tokens": 2, "prompt_tokens_details": {"cached_tokens": 5}}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected HTTP transport")

    monkeypatch.setattr(compat.urllib.request, "urlopen", unexpected)
    monkeypatch.setattr(compat.OpenAICompatClient, "_backoff", staticmethod(lambda _: 0))
    monkeypatch.setattr("lavender.memory.store.shutil.which", lambda _: None)
    for name in ("LAVENDER_FLASH_MODEL", "LAVENDER_USD_LIMITS", "LAVENDER_MODEL_PROVIDER", "LAVENDER_MODEL_BILLING"):
        monkeypatch.delenv(name, raising=False)


def sse(*chunks, done=True):
    data = b"".join(b"data: " + json.dumps(chunk).encode() + b"\n\n" for chunk in chunks)
    return io.BytesIO(data + (b"data: [DONE]\n\n" if done else b""))


def reply(text="ok", *, call=None, usage=USAGE):
    delta = {"content": text} if call is None else {"tool_calls": [{"function": {
        "name": call[0], "arguments": json.dumps(call[1]),
    }}]}
    return sse({"choices": [{"delta": delta, "finish_reason": "tool_calls" if call else "stop"}], "usage": usage})


def wire(monkeypatch, *outputs):
    pending, bodies = deque(outputs), []

    def send(req, **kwargs):
        bodies.append(json.loads(req.data))
        output = pending.popleft()
        return output(req) if callable(output) else output

    monkeypatch.setattr(compat.urllib.request, "urlopen", send)
    return bodies


def managed(repo, *, caps=None, limits=None, usd=None):
    rate_clock, wall_clock = FakeClock(), WallClock()
    limiter = rate_clock.limiter(**(caps or {}))
    guard = TaskUsageGuard(repo, limiter, limits or UsageGuardLimits(daily_tokens=None),
                           clock=wall_clock, usd_limits=usd)
    return guard, rate_clock, wall_clock


def client(guard, model="main", **kwargs):
    return compat.OpenAICompatClient(HOST, "test-key", model, usage_guard=guard, **kwargs)


def request(conversation="chat", **kwargs):
    return ChatRequest(phase="act", conversation_id=conversation, messages=[], **kwargs)


def rows(repo):
    return list(repo.connection.execute("SELECT * FROM model_usage_requests ORDER BY rowid"))


async def wait_for_queue(limiter, predicate):
    changed = limiter.subscribe()
    try:
        async with asyncio.timeout(5):
            while True:
                changed.clear()
                if predicate(limiter.waits()):
                    return limiter.waits()
                await changed.wait()
    finally:
        limiter.unsubscribe(changed)


async def test_router_phases_dreaming_and_flash_use_same_default_no_price_ledger(repo, tmp_path, monkeypatch):
    guard, _, wall = managed(repo)
    main, flash = client(guard), client(guard, "flash")
    # A model-only string inside the prompt cannot assign the call to a task.
    msg, _ = repo.receive_message("chat", "I like tea")
    bodies = wire(monkeypatch,
                  reply(call=(compat.CLASSIFY_TOOL, {"classifications": [{"message_id": msg.id, "kind": "question"}]})),
                  reply("answer"), reply("epoch summary"),
                  reply(call=("submit_memory", {"profile": None, "topics": []})), reply("HANDLE relevant"))
    router = Router(repo, main, workspace=tmp_path)
    try:
        await router.classify_unread("chat")
        assert await router.run_turn("chat")
        router.epoch_high_water_tokens = 0
        assert await router.maybe_roll_epoch("chat")
        memory = MemoryStore(tmp_path / "dream")
        dream = await Dreamer(repo, main, memory).run()
        assert memory.watermark()["last_event_id"] == dream["watermark"]
        repo.add_automation(_event_automation())
        assert (await ingest(repo, _event(), judge=FlashJudge(flash, "flash"), now=wall())).stage == "routed"
    finally:
        await router.close()
    a, b, c, d, e = rows(repo)
    assert [(r["conversation_id"], r["model"], r["background"]) for r in (a, b, c, d, e)] == [
        ("chat", "main", 0), ("chat", "main", 0), ("chat", "main", 0),
        ("dreaming", "main", 1), ("events", "flash", 1),
    ]
    assert all(r["provider"] == "chatflowsai" and r["cost_nanos"] is None for r in rows(repo))
    assert d["run_id"] == dream["run_id"]
    assert len({r["request_id"] for r in rows(repo)}) == 5
    assert [ev.payload["request_id"] for ev in repo.events() if ev.kind == "model.usage"] == [
        r["request_id"] for r in (a, b, c)]
    assert bodies[0]["tool_choice"]["function"]["name"] == compat.CLASSIFY_TOOL
    assert "tool_choice" not in bodies[2] and "tool_choice" not in bodies[4]
    assert len(bodies[4]["messages"]) == 1 and "<untrusted>" in bodies[4]["messages"][0]["content"]
    assert sum(t.observed_tokens for t in guard.ledger.totals("day")) == 40


async def test_real_429_attempt_requeues_at_shared_rpm_boundary(repo, monkeypatch):
    guard, clock, _ = managed(repo, caps={"chatflowsai": ProviderLimits(rpm=1)})

    def limited(req):
        raise HTTPError(req.full_url, 429, "real retry", {}, io.BytesIO(b'{"error":{"message":"quota"}}'))

    sends = wire(monkeypatch, limited, limited)
    call = asyncio.create_task(client(guard, retries=1).chat(request()))
    try:
        waits = await wait_for_queue(guard.limiter, lambda waits: bool(waits))
        assert waits[0].source == "router" and waits[0].reasons == ("rpm",)
        assert len(sends) == len(rows(repo)) == 1
        clock.advance_to(59)
        assert not call.done() and len(sends) == 1
        clock.advance_to(60)
        with pytest.raises(compat.RetryableModelError) as caught:
            await asyncio.wait_for(call, 5)
        assert caught.value.status == 429
        assert "模型额度已用完" in format_router_error(caught.value)
        a, b = rows(repo)
        assert a["request_id"] != b["request_id"]
        assert a["input_tokens"] is None and b["input_tokens"] is None
    finally:
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)


async def test_shared_queue_cancel_and_late_transport_keep_concurrency_and_usd_reservation(repo, monkeypatch):
    guard, _, _ = managed(repo, usd=UsdLimits(daily_usd=1))
    main, flash = client(guard, usd_bound=BOUND), client(guard, "flash", billing="subscription")
    started, release = asyncio.Event(), Event()
    loop = asyncio.get_running_loop()

    def slow(req):
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        return reply()

    sends = wire(monkeypatch, slow, reply("IGNORE after release"))
    first = asyncio.create_task(main.chat(request()))
    waiting = None
    try:
        await asyncio.wait_for(started.wait(), 5)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        judge = FlashJudge(flash, "flash")
        waiting = asyncio.create_task(judge.judge(_event(), "ctx"))
        wait, = await wait_for_queue(guard.limiter, lambda waits: bool(waits))
        assert (wait.provider, wait.source, wait.reasons) == ("chatflowsai", "flash", ("concurrency",))
        assert guard.limiter.cancel_wait(wait.id)
        with pytest.raises(ProviderWaitCancelled):
            await waiting
        queued, = rows(repo)
        assert queued["sent"] == 0 and queued["reserved_nanos"] == 10**9 and queued["released"] == 0
        other = compat.OpenAICompatClient("https://other.test/v1", "test-key", "other",
                                          usage_guard=guard, usd_bound=BOUND)
        with pytest.raises(BudgetBlocked) as caught:
            await other.chat(request())
        assert caught.value.reset_at is not None and len(sends) == 1
        waiting = asyncio.create_task(judge.judge(_event(), "ctx"))
        await wait_for_queue(guard.limiter, lambda waits: bool(waits))
        release.set()
        assert await asyncio.wait_for(waiting, 5) == (False, "after release")
        first_row, second_row = rows(repo)
        assert first_row["request_id"] == queued["request_id"] and first_row["sent"] == 1
        assert first_row["input_tokens"] == 6 and first_row["reserved_nanos"] == 10**9
        assert second_row["billing"] == "subscription" and second_row["reserved_nanos"] is None
    finally:
        release.set()
        for waiter in (first, waiting):
            if waiter is not None:
                waiter.cancel()
                await asyncio.gather(waiter, return_exceptions=True)
        await main.drain()
        await flash.drain()


async def test_task_pause_parks_next_attempt_only_for_attributed_task(repo, monkeypatch):
    guard, _, clock = managed(repo, limits=UsageGuardLimits(task_tokens=7, task_requests=None, daily_tokens=None))
    model = client(guard)
    first, second = (repo.add(Task(conversation_id="chat", goal=goal)) for goal in ("first", "second"))
    sends = wire(monkeypatch, reply(), reply(usage=None), reply(usage=None), reply())
    one = request(task_id=first.id, run_id="first-run")
    await model.chat(one)
    episode = guard.active_episode(first.id)
    assert episode is not None
    waiting = asyncio.create_task(model.chat(one.model_copy(update={"run_id": "second-run"})))
    try:
        # Two other calls complete even with the parked attempt ahead of them on the same provider.
        await asyncio.wait_for(model.chat(request(task_id=second.id)), 5)
        await model.chat(request(context={"task_id": first.id}))  # untrusted prompt context is not attribution
        assert not waiting.done() and not guard.limiter.waits() and len(sends) == 3
        clock.advance()
        assert guard.decide(first, episode, "continue", trust="user_typed")
        clock.advance()
        await asyncio.wait_for(waiting, 5)
        assert guard.active_episode(first.id) not in {episode, None}
        assert [r["task_id"] for r in rows(repo)] == [first.id, second.id, None, first.id]
        assert [r["run_id"] for r in rows(repo)] == ["first-run", None, None, "second-run"]
    finally:
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        await model.drain()


@pytest.mark.parametrize("api,output,known", [
    ("chat", lambda: sse({"usage": USAGE}, done=False), (6, 5, 2)),
    ("responses", lambda: sse({"type": "response.incomplete", "response": {
        "usage": {"input_tokens": 5}}}, done=False), (5, None, None)),
    ("chat", lambda: sse({"usage": USAGE, "choices": [{"finish_reason": "tool_calls", "delta": {
        "tool_calls": [{"function": {"name": "test", "arguments": "{invalid"}}]}}]}), (6, 5, 2)),
])
async def test_invalid_stream_and_tool_payload_settle_available_usage(repo, monkeypatch, api, output, known):
    guard, _, _ = managed(repo)
    wire(monkeypatch, output())
    with pytest.raises(compat.ModelError):
        await client(guard, api=api, retries=0).chat(request())
    row, = rows(repo)
    assert row["sent"] == 1
    assert (row["input_tokens"], row["cached_tokens"], row["output_tokens"]) == known


async def test_flash_finishes_judging_before_event_or_action_progress(repo, monkeypatch):
    guard, _, wall = managed(repo, usd=UsdLimits(daily_usd=1))
    model = client(guard, usd_bound=BOUND)
    first = repo.add_automation(_event_automation())
    second = repo.add_automation(_event_automation(name="second"))
    sends = wire(monkeypatch, reply("HANDLE yes"), reply("HANDLE again"))
    with pytest.raises(BudgetBlocked) as caught:
        await ingest(repo, _event(), judge=FlashJudge(model, "main"), now=wall())
    assert caught.value.reset_at is not None and len(sends) == 1
    assert repo.source_events() == [] and not [e for e in repo.events() if e.kind == "reply.created"]
    assert all(repo.get_automation(a.id).last_fired_at is None for a in (first, second))

    wall.at = caught.value.reset_at
    record = await ingest(repo, _event(), judge=FlashJudge(model, "main"), now=wall())
    assert record.stage == "routed" and record.automation_id == first.id
    assert len(sends) == len(rows(repo)) == 2
    assert all(repo.get_automation(a.id).last_fired_at == wall() for a in (first, second))
    assert [e.kind for e in repo.events()] == ["reply.created", "reply.created"]


async def test_flash_admission_after_sent_transport_retry_is_not_replayed(repo, monkeypatch):
    guard, _, wall = managed(repo, usd=UsdLimits(daily_usd=1))
    repo.add_automation(_event_automation())

    def retryable(req):
        raise HTTPError(req.full_url, 429, "retry requested", {}, io.BytesIO(b'{"error":{"message":"quota"}}'))

    sends = wire(monkeypatch, retryable)
    judge = FlashJudge(client(guard, usd_bound=BOUND, retries=1), "main")
    with pytest.raises(BudgetBlocked) as caught:
        await ingest(repo, _event(), judge=judge, now=wall())
    assert caught.value.reset_at is not None and len(sends) == len(rows(repo)) == 1
    assert repo.source_events() == repo.events() == []

    wall.at = caught.value.reset_at
    record = await ingest(repo, _event(), judge=judge, now=wall())
    assert record.stage == "ignored" and "uncertain judge outcome" in record.verdict
    assert len(sends) == 1 and repo.events() == []


async def test_invalid_flash_verdict_is_settled_without_consuming_event(repo, monkeypatch):
    guard, _, _ = managed(repo)
    repo.add_automation(_event_automation())
    wire(monkeypatch, reply("HANDLEBARS is not a verdict"))
    with pytest.raises(compat.ModelError, match="Flash verdict"):
        await ingest(repo, _event(), judge=FlashJudge(client(guard), "main"))
    assert repo.source_events() == [] and rows(repo)[0]["output_tokens"] == 2


def test_server_exposes_budget_blocked_for_flash_dreaming_and_router_without_advancing(tmp_path, monkeypatch):
    monkeypatch.setenv("LAVENDER_USD_LIMITS", '{"daily_usd":"0"}')
    monkeypatch.setenv("LAVENDER_MODEL_API_KEY", "test-key")
    monkeypatch.setenv("LAVENDER_MODEL_BASE_URL", HOST)
    monkeypatch.setenv("LAVENDER_FLASH_MODEL", "flash")
    clock = WallClock()
    monkeypatch.setattr("lavender.server.utcnow", clock)
    # Leave this feed unbound and unscheduled so a matching new item reaches Flash.
    feed = "https://blog.example.com/feed"
    new_id = "https://blog.example.com/post-3"
    feed_xml = RSS_SAMPLE
    app = create_app(tmp_path / "core.db", workspace=tmp_path)
    app.state.rss_fetch = lambda url: feed_xml
    sends = wire(monkeypatch)
    with TestClient(app) as api:
        async def prepare():
            guard = app.state.usage_guard
            guard.clock = guard.ledger.clock = clock
            app.state.flash_judge.client.usd_bound = BOUND
            repo = app.state.repo
            rule = repo.add_automation(_event_automation())
            repo.receive_message("chat", "input")
            await until(repo, lambda: any(e.kind == "router.error" for e in repo.events()))
            return rule

        rule = api.portal.call(prepare)
        blocked = api.post("/memory/dream")
        assert blocked.status_code == 409
        details = blocked.json()["detail"]
        assert details["code"] == "budget_blocked" and not details["retryable"] and "reset_at" not in details

        judge = AsyncMock(wraps=app.state.flash_judge.judge)
        monkeypatch.setattr(app.state.flash_judge, "judge", judge)
        repo = app.state.repo
        before = api.portal.call(repo.events)
        first = api.post("/sources/rss/poll", params={"url": feed})
        assert first.status_code == 200 and first.json() == {"polled": feed, "events": []}
        judge.assert_not_awaited()
        assert not sends

        def check_baseline():
            assert repo.connection.execute("SELECT COUNT(*) FROM source_events").fetchone()[0] == 0
            assert repo.events() == before and rows(repo) == []
            state = dict(repo.rss_poll_state(feed))
            assert state["status"] == "baseline" and state["attempted_at"] == clock().isoformat()
            assert json.loads(state["baseline"]) == [
                "https://blog.example.com/post-1", "https://blog.example.com/post-2",
            ]
            return state

        baseline = api.portal.call(check_baseline)
        feed_xml = RSS_SAMPLE.replace("</channel>",
            f"<item><guid>{new_id}</guid><title>Lavender v3</title></item></channel>")
        clock.advance(MIN_POLL_INTERVAL.total_seconds())
        local = clock().astimezone(ZoneInfo("Asia/Shanghai"))
        next_midnight = local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        blocked = api.post("/sources/rss/poll", params={"url": feed})
        assert blocked.status_code == 409
        details = blocked.json()["detail"]
        assert details["code"] == "budget_blocked" and not details["retryable"]
        assert details["reset_at"] == next_midnight.isoformat()
        assert judge.await_count == 1 and judge.await_args.args[0].external_id == new_id

        async def check():
            assert repo.source_events() == [] and rows(repo) == []
            # Admission can leave a retryable receipt, but no judgment, plan or delivery.
            receipt, = repo.connection.execute(
                "SELECT e.id, e.external_id, e.rss_feed, p.state, p.plan FROM source_events e"
                " LEFT JOIN source_event_pending p ON p.source_event_id = e.id"
            )
            assert tuple(receipt)[1:] == (new_id, feed, "rules", None)
            assert repo.source_event_judgments(receipt["id"]) == {}
            assert dict(repo.rss_poll_state(feed)) == {
                **baseline, "status": "failed", "attempted_at": clock().isoformat(),
            }
            assert repo.get_automation(rule.id).last_fired_at is None and repo.events() == before
            assert app.state.dreamer.memory.watermark() == {}
            router_error, = [e for e in repo.events() if e.kind == "router.error"]
            deferred, = [e for e in repo.events() if e.kind == "dream.deferred"]
            assert router_error.payload["code"] == deferred.payload["code"] == "budget_blocked"
            assert app.state.flash_judge.client is not None


        api.portal.call(check)
        assert not sends


def test_w5n_legacy_owner_and_rss_binding_are_zero_token_flash_is_exactly_once(tmp_path, monkeypatch):
    from datetime import UTC, datetime

    monkeypatch.setenv("LAVENDER_MODEL_API_KEY", "test-key")
    monkeypatch.setenv("LAVENDER_MODEL_BASE_URL", HOST)
    monkeypatch.setenv("LAVENDER_FLASH_MODEL", "flash-test-model")
    clock = datetime(2026, 2, 1, tzinfo=UTC)
    monkeypatch.setattr("lavender.server.utcnow", lambda: clock)
    app = create_app(tmp_path / "core.db", compat.OpenAICompatClient(HOST, "test-key", "main"),
                     workspace=tmp_path)
    feed_a, feed_b = "https://feed.test/legacy", "https://feed.test/flash"
    xml_a = '<rss><channel><item><guid>old</guid><title>Old</title><author>old@example.test</author></item></channel></rss>'
    xml_b = '<rss><channel><item><guid>base</guid><title>Baseline</title></item></channel></rss>'
    app.state.rss_fetch = lambda url: xml_a if url == feed_a else xml_b
    sent = wire(monkeypatch, reply("HANDLE release"), reply("HANDLE second"))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 8001)) as api:
        for background in (app.state.router, app.state.scheduler, app.state.dreamer):
            api.portal.call(background.close)
        assert not hasattr(app.state, "coordinator")
        repo = app.state.repo
        guard = app.state.usage_guard
        guard.clock = guard.ledger.clock = WallClock()
        task = api.portal.call(lambda: repo.add(Task(
            conversation_id="default", goal="Legacy feed", coordinator_enabled=True)))
        api.portal.call(lambda: repo.add(Brief(task_id=task.id, version=1, goal=task.goal)))
        api.portal.call(lambda: repo.register_event_owner(task.id, "rss", "old@example.test"))

        # Baseline has no calls. Install an explicit W5m feed binding via HTTP.
        assert api.post("/sources/rss/poll", params={"url": feed_a}).status_code == 200
        rebound = api.post("/sources/rss/bindings", json={
            "feed_url": feed_a, "scope": "item", "item_id": "fresh", "task_id": task.id,
        })
        assert rebound.status_code == 200
        xml_a = '<rss><channel><item><guid>fresh</guid><title>Fresh</title><author>old@example.test</author></item></channel></rss>'
        clock += MIN_POLL_INTERVAL
        response = api.post("/sources/rss/poll", params={"url": feed_a})
        assert response.status_code == 200 and response.json()["events"][0]["owner_task_id"] == task.id
        assert api.portal.call(lambda: rows(repo)) == [] and sent == []

        # An unbound manual feed still uses the independent Flash judge. Every
        # actual fake HTTP request has exactly one sent ledger projection.
        api.portal.call(lambda: repo.add_automation(_event_automation()))
        assert api.post("/sources/rss/poll", params={"url": feed_b}).status_code == 200
        xml_b = '<rss><channel><item><guid>first</guid><title>Lavender first</title></item></channel></rss>'
        clock += MIN_POLL_INTERVAL
        first = api.post("/sources/rss/poll", params={"url": feed_b})
        assert first.status_code == 200
        assert len(api.portal.call(lambda: rows(repo))) == len(sent) == 1
        xml_b = '<rss><channel><item><guid>second</guid><title>Lavender second</title></item></channel></rss>'
        clock += MIN_POLL_INTERVAL
        second = api.post("/sources/rss/poll", params={"url": feed_b})
        assert second.status_code == 200
        assert len(api.portal.call(lambda: rows(repo))) == len(sent) == 2
        assert all(row["sent"] == 1 for row in api.portal.call(lambda: rows(repo)))


async def test_parked_router_turn_does_not_hold_other_conversations(repo, tmp_path, monkeypatch):
    guard, _, _ = managed(repo)
    parked_model = client(guard)
    other = compat.OpenAICompatClient("https://other.test/v1", "test-key", "other", usage_guard=guard)
    revocation = "Don't send anything else."

    class SplitModel:
        async def chat(self, request):
            target = parked_model if request.conversation_id == "parked" else other
            return await target.chat(request)

    router = Router(repo, SplitModel(), workspace=tmp_path)
    holder = await guard.acquire("chatflowsai", source="dreaming")
    holder.mark_sent()
    router.start()
    try:
        repo.receive_message("parked", "Hello")
        parked, = await wait_for_queue(guard.limiter, lambda waits: bool(waits))
        existing, _ = repo.receive_message("other", revocation)
        # The core generated the message ID; ensure the fake classifier uses that exact ID.
        wire(monkeypatch, reply(call=(compat.CLASSIFY_TOOL, {"classifications": [
            {"message_id": existing.id, "kind": "revoke", "revoke_scope": "send"},
        ]})))
        await until(repo, lambda: repo.revoked_scopes("other") == {"send"})
        assert guard.limiter.waits() == [parked]
        assert guard.limiter.cancel_wait(parked.id)
        await until(repo, lambda: any(e.payload.get("code") == "provider_wait_cancelled" for e in repo.events()))
        assert len(rows(repo)) == 1 and rows(repo)[0]["provider"] == "other.test"
    finally:
        await router.close()
        holder.settle()


async def test_dreaming_does_not_retry_budget_block_at_each_background_tick(repo, tmp_path, monkeypatch):
    guard, _, _ = managed(repo, usd=UsdLimits(daily_usd=0))
    memory = MemoryStore(tmp_path / "dream")
    dreamer = Dreamer(repo, client(guard), memory)
    repo.receive_message("chat", "input")
    monkeypatch.setattr(dreamer, "due", lambda _now: "threshold")
    ticks = 0

    async def fake_sleep(_):
        nonlocal ticks
        ticks += 1
        if ticks == 4:
            raise asyncio.CancelledError

    monkeypatch.setattr(dreaming, "asyncio", SimpleNamespace(sleep=fake_sleep))
    with pytest.raises(asyncio.CancelledError):
        await dreamer._serve()
    assert memory.watermark() == {} and rows(repo) == []
    assert len([e for e in repo.events() if e.kind == "dream.deferred"]) == 1


async def test_dreaming_wait_cancel_skips_current_cycle_and_resumes_next_night(repo, tmp_path, monkeypatch):
    guard, _, _ = managed(repo)
    memory = MemoryStore(tmp_path / "dream")
    dream = Dreamer(repo, client(guard), memory)
    repo.receive_message("chat", "input to digest")
    # 10:00 UTC is 18:00 in Shanghai, the nightly window under this test config.
    monkeypatch.setattr(dreaming.constants, "DREAM_NIGHT_HOUR", 18)
    now = datetime(2026, 11, 22, 10, tzinfo=UTC)
    monkeypatch.setattr(dreaming, "utcnow", lambda: now)
    sends = wire(monkeypatch, reply(call=("submit_memory", {"profile": None, "topics": []})))
    permit = await guard.acquire("chatflowsai")
    permit.mark_sent()
    call = asyncio.create_task(dream.run("nightly"))
    try:
        wait, = await wait_for_queue(guard.limiter, lambda waits: bool(waits))
        assert guard.limiter.cancel_wait(wait.id)
        with pytest.raises(ProviderWaitCancelled):
            await call
    finally:
        permit.settle()
        call.cancel()
        await asyncio.gather(call, return_exceptions=True)
    assert dream._auto_block is None and memory.watermark() == {}

    ticks = iter((timedelta(minutes=10), timedelta(hours=23), timedelta(days=1)))
    start = now

    async def fake_sleep(_):
        nonlocal now
        step = next(ticks, None)
        if step is None:
            raise asyncio.CancelledError
        if step < timedelta(days=1):
            assert not sends and memory.watermark() == {}
        now = start + step

    monkeypatch.setattr(dreaming, "asyncio", SimpleNamespace(sleep=fake_sleep))
    with pytest.raises(asyncio.CancelledError):
        await dream._serve()
    assert len(sends) == 1 and memory.watermark()["last_nightly"] == "2026-11-23"


def test_router_budget_reset_is_formatted_in_shanghai_from_utc():
    blocked = BudgetBlocked("USD cap", periods=("day",), reset_at=datetime(2026, 11, 22, 16, tzinfo=UTC))
    assert "11 月 23 日 00:00（北京时间）" in format_router_error(blocked)


def test_approval_and_task_stop_do_not_wait_for_router_model_permit(tmp_path, monkeypatch):
    limiter = FakeClock().limiter()
    monkeypatch.setattr(ProviderRateLimiter, "from_env", lambda: limiter)
    app = create_app(tmp_path / "core.db", compat.OpenAICompatClient(HOST, "test-key", "model"),
                     workspace=tmp_path)
    with TestClient(app) as api:
        async def park_router():
            holder = await limiter.acquire("chatflowsai", source="dreaming")
            holder.mark_sent()
            repo = app.state.repo
            task = repo.add(Task(conversation_id="chat", goal="test task"))
            approval = repo.add(Approval(conversation_id="chat", tool_name="test", action_tiers=["send"]))
            repo.receive_message("chat", "Hello")
            wait, = await wait_for_queue(limiter, lambda waits: bool(waits))
            return holder, task.id, approval.id, wait

        holder, task_id, approval_id, wait = api.portal.call(park_router)
        try:
            assert wait.source == "router"
            approval = api.post(f"/conversations/chat/approvals/{approval_id}/actions", json={"action": "reject"})
            assert approval.status_code == 200 and approval.json()["status"] == "denied"
            assert api.post(f"/inbox/{task_id}/actions", json={"action": "cancel"}).status_code == 200
            assert api.get(f"/tasks/{task_id}").json()["task"]["status"] == "cancelled"
            assert api.portal.call(limiter.waits) == [wait]
            assert api.post(f"/model/rate-limit/waits/{wait.id}/cancel").json() == {"cancelled": True}
        finally:
            api.portal.call(holder.settle)
