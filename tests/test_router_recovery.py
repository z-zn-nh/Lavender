import asyncio
from types import SimpleNamespace

import httpx
import pytest

from lavender import constants, server
from lavender.db import replay_messages
from lavender.model import ChatResponse, FakeModelClient, ToolCall
from lavender.models import Message
from lavender.router import Tool
from lavender.router import core as router_core
from lavender.router.watchdog import LoopHeartbeat, supervise_service

from conftest import until


class FakeClock:
    def __init__(self):
        self.value = 0.0
        self.timers = []

    def time(self):
        return self.value

    def call_later(self, delay, callback):
        timer = SimpleNamespace(callback=callback, due=self.value + delay, cancelled=False)
        timer.cancel = lambda: setattr(timer, "cancelled", True)
        self.timers.append(timer)
        return timer

    def advance(self, seconds, *, dispatch=True):
        self.value += seconds
        if dispatch:
            for timer in self.timers[:]:
                if not timer.cancelled and timer.due <= self.value:
                    timer.cancel()
                    timer.callback()


def fake_backoff(monkeypatch):
    clock = FakeClock()
    delays = asyncio.Queue()
    resume = asyncio.Event()

    async def sleep(delay):
        delays.put_nowait(delay)
        await resume.wait()
        clock.advance(delay)

    def supervise(serve, report):
        return supervise_service(serve, report, now=clock.time, sleep=sleep)

    monkeypatch.setattr(router_core, "supervise_service", supervise)
    return delays, resume


def finishes(repo, chat="chat"):
    return [event.payload for event in repo.events(conversation_id=chat) if event.kind == "turn.finished"]


async def test_dispatch_recovers_with_same_listener_and_does_not_replay_live_turn(core, repo, monkeypatch):
    delays, resume = fake_backoff(monkeypatch)
    pending, release = asyncio.Event(), asyncio.Event()
    effects = []

    async def write(context, arguments):
        effects.append("written")
        return "done"

    async def slow(request):
        pending.set()
        await release.wait()
        return ChatResponse(text="Finished")

    router = core([ChatResponse(tool_calls=[ToolCall(name="save_test", arguments={})]), slow,
                   ChatResponse(text="New turn")], [Tool("save_test", write)])
    original, _ = repo.receive_message("chat", "Save something")
    completion = repo.append_event("chat", "background.completed", {"summary": "Earlier work"})
    sync = router._sync_task_activities
    failed = False

    def fail_once():
        nonlocal failed
        if pending.is_set() and not failed:
            failed = True
            raise RuntimeError("dispatch fault")
        sync()

    monkeypatch.setattr(router, "_sync_task_activities", fail_once)
    router.start()
    assert await asyncio.wait_for(delays.get(), 2) == constants.ROUTER_SERVICE_BACKOFF_S[0]
    listener, = repo._listeners
    assert router.service_available
    assert effects == ["written"]
    assert not router._turns["chat"].done()
    followup, _ = repo.receive_message("chat", "Are you available?")
    resume.set()
    release.set()
    await until(repo, lambda: repo.get(Message, followup.id).state == "answered")
    assert repo._listeners == {listener}
    assert repo.get(Message, original.id).state == "answered"
    assert effects == ["written"]
    first, second = finishes(repo)
    assert first["completion_event_ids"] == [completion.id] and second["completion_event_ids"] == []
    assert [m.id for m in router.model.requests[-1].messages] == [followup.id]
    await router.close()
    assert not repo._listeners


async def test_persistent_dispatch_failure_is_bounded_and_reported_once(core, repo, monkeypatch, caplog):
    delays, resume = fake_backoff(monkeypatch)
    resume.set()
    attempts = []
    router = core([])

    def broken():
        attempts.append(tuple(repo._listeners))
        raise RuntimeError("private detail")

    monkeypatch.setattr(router, "_sync_task_activities", broken)
    router.start()
    await asyncio.wait_for(asyncio.shield(router._runner), 2)
    assert [delays.get_nowait() for _ in range(delays.qsize())] == list(constants.ROUTER_SERVICE_BACKOFF_S)
    assert len(attempts) == len(constants.ROUTER_SERVICE_BACKOFF_S) + 1
    assert len(attempts[0]) == 1 and all(item == attempts[0] for item in attempts)
    assert not repo._listeners and not router.service_available
    assert caplog.text.count("Router dispatch loop failed") == 1
    assert "private detail" not in caplog.text


async def test_shutdown_cancels_backoff_without_restarting(core, repo, monkeypatch):
    delays, resume = fake_backoff(monkeypatch)
    router = core([])
    attempts = 0

    def broken():
        nonlocal attempts
        attempts += 1
        raise RuntimeError("dispatch fault")

    monkeypatch.setattr(router, "_sync_task_activities", broken)
    router.start()
    await asyncio.wait_for(delays.get(), 2)
    await router.close()
    resume.set()
    assert attempts == 1
    assert not router.service_available and not repo._listeners
    with pytest.raises(RuntimeError, match="closed"):
        router.start()


async def test_lifespan_quiesces_dispatch_before_other_components_drain(tmp_path, monkeypatch):
    delays, resume = fake_backoff(monkeypatch)
    app = server.create_app(tmp_path / "heartbeat.db", FakeModelClient([]), workspace=tmp_path)
    attempts = 0

    def broken():
        nonlocal attempts
        attempts += 1
        raise RuntimeError("dispatch fault")

    async with app.router.lifespan_context(app):
        router = app.state.router
        monkeypatch.setattr(router, "_sync_task_activities", broken)
        await asyncio.wait_for(delays.get(), 2)
        original_close = app.state.dreamer.close

        async def drain():
            assert not router.service_available
            resume.set()
            await original_close()

        monkeypatch.setattr(app.state.dreamer, "close", drain)
    assert attempts == 1 and not router.service_available


async def test_failed_turn_parks_old_intents_and_consumes_only_claimed_receipts(core, repo):
    entered, crash = asyncio.Event(), asyncio.Event()
    effects = []
    clarified, _ = repo.receive_message("chat", "I need a change")
    repo.classify(clarified.id, "question")
    repo.reply("chat", "Which change?", [clarified.id], waiting_user=True)
    original, _ = repo.receive_message("chat", "Save this choice")
    completion = repo.append_event("chat", "background.completed", {"summary": "Earlier work"})

    async def write(context, arguments):
        effects.append("written")
        return "saved"

    async def fail_after_effect(request):
        entered.set()
        await crash.wait()
        raise RuntimeError("fixture failure")

    def followup_response(request):
        assert [m.id for m in request.messages] == [followup.id]
        assert request.tool_results == []
        return ChatResponse(text="I'm here")

    router = core([ChatResponse(tool_calls=[ToolCall(name="save_test", arguments={})]),
                   fail_after_effect, followup_response], [Tool("save_test", write)])
    router.start()
    await asyncio.wait_for(entered.wait(), 2)
    followup, _ = repo.receive_message("chat", "Are you available?")
    late = repo.append_event("chat", "background.completed", {"summary": "Later work"})
    crash.set()
    await until(repo, lambda: repo.get(Message, followup.id).state == "answered")
    first, second = finishes(repo)
    assert first["abort"]["code"] == "turn_failed"
    assert first["completion_event_ids"] == [completion.id]
    assert second["completion_event_ids"] == [late.id]
    assert not repo.pending_completions("chat")
    assert effects == ["written"]
    assert len([e for e in repo.events() if e.kind == "tool.completed"]) == 1
    assert len([e for e in repo.events() if "我不会自动重试" in e.payload.get("text", "")]) == 1
    assert all(repo.get(Message, m.id).state == "waiting_user" for m in (clarified, original))
    assert replay_messages(repo.events()) == {m.id: m for m in repo.list(Message)}


async def test_shutdown_settles_live_turn_without_replaying_its_effect(core, repo):
    entered = asyncio.Event()
    effects = []

    async def write(context, arguments):
        effects.append("written")
        return "saved"

    async def block(request):
        entered.set()
        await asyncio.Future()

    original, _ = repo.receive_message("chat", "Save this")
    completion = repo.append_event("chat", "background.completed", {"summary": "Earlier work"})
    router = core([ChatResponse(tool_calls=[ToolCall(name="save_test", arguments={})]), block],
                  [Tool("save_test", write)])
    router.start()
    await asyncio.wait_for(entered.wait(), 2)
    await router.close()
    finish, = finishes(repo)
    assert finish["abort"]["code"] == "service_interrupted"
    assert finish["completion_event_ids"] == [completion.id]
    assert repo.get(Message, original.id).state == "waiting_user"

    next_router = core([ChatResponse(text="Back online")])
    followup, _ = repo.receive_message("chat", "Are you available?")
    next_router.start()
    await until(repo, lambda: repo.get(Message, followup.id).state == "answered")
    assert [m.id for m in next_router.model.requests[0].messages] == [followup.id]
    assert effects == ["written"] and not repo.pending_completions("chat")


@pytest.mark.parametrize("blocked_on", ["model", "tool"])
async def test_heartbeat_remains_live_while_router_awaits_work(tmp_path, monkeypatch, blocked_on):
    clock = FakeClock()
    monkeypatch.setattr(server, "LoopHeartbeat", lambda _: LoopHeartbeat(clock))
    entered, release = asyncio.Event(), asyncio.Event()

    async def wait(*args):
        entered.set()
        await release.wait()
        return ChatResponse(text="Done") if blocked_on == "model" else "tool done"

    script = ([wait] if blocked_on == "model" else
              [ChatResponse(tool_calls=[ToolCall(name="slow_test", arguments={})]), ChatResponse(text="Done")])
    app = server.create_app(tmp_path / "heartbeat.db", FakeModelClient(script),
                            [Tool("slow_test", wait)], workspace=tmp_path)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post("/messages", json={"conversation_id": "chat", "content": "Please proceed"})
            assert response.status_code == 202
            await asyncio.wait_for(entered.wait(), 2)
            for _ in range(3):
                clock.advance(constants.CORE_HEARTBEAT_INTERVAL_S)
                beat = await client.get("/heartbeat")
                assert beat.status_code == 200 and beat.headers["Cache-Control"] == "no-store"
                assert beat.json() == {"ok": True, "loop_delay_ms": 0.0, "loop_stalled": False}
            assert not app.state.router._turns["chat"].done()
            release.set()
            mid = response.json()["message"]["id"]
            await until(app.state.repo, lambda: app.state.repo.get(Message, mid).state == "answered")
            await app.state.router.close()
            assert (await client.get("/heartbeat")).status_code == 503
    assert all(timer.cancelled for timer in clock.timers)


def test_loop_heartbeat_reports_monotonic_scheduling_delay_then_recovers():
    clock = FakeClock()
    heartbeat = LoopHeartbeat(clock)
    heartbeat.start()
    clock.advance(constants.CORE_HEARTBEAT_INTERVAL_S + constants.CORE_LOOP_STALL_S, dispatch=False)
    expected = {"loop_stalled": True, "loop_delay_ms": constants.CORE_LOOP_STALL_S * 1000}
    assert heartbeat.snapshot() == expected
    clock.advance(0)
    assert heartbeat.snapshot() == expected
    clock.advance(constants.CORE_HEARTBEAT_INTERVAL_S)
    assert heartbeat.snapshot() == {"loop_stalled": False, "loop_delay_ms": 0.0}
    heartbeat.close()
    assert clock.timers[-1].cancelled


def test_closed_loop_heartbeat_keeps_last_measured_delay():
    clock = FakeClock()
    heartbeat = LoopHeartbeat(clock)
    heartbeat.start()
    delay = constants.CORE_LOOP_STALL_S / 2
    clock.advance(constants.CORE_HEARTBEAT_INTERVAL_S + delay)
    expected = {"loop_stalled": False, "loop_delay_ms": delay * 1000}
    assert heartbeat.snapshot() == expected
    heartbeat.close()
    clock.advance(10 * constants.CORE_HEARTBEAT_INTERVAL_S)
    assert heartbeat.snapshot() == expected
