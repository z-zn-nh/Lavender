import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest

from lavender import constants
from lavender.db import replay_messages
from lavender.model import ChatResponse, ToolCall
from lavender.models import Approval, Message
from lavender.router import Tool
from lavender.router.watchdog import Observation, TurnWatchdog, fingerprint

from conftest import until


def call(name, arguments=None):
    return ToolCall(name=name, arguments=arguments or {})


def calls(*items):
    return ChatResponse(tool_calls=items)


def replies(repo):
    return [event for event in repo.events(conversation_id="chat") if event.kind == "reply.created"]


def assert_abort(repo, message, code):
    reply, = replies(repo)
    assert reply.trust == "core"
    assert "我不会自动重试" in reply.payload["text"]
    assert reply.payload["message_ids"] == [message.id]
    assert reply.payload["waiting_user"]
    events = repo.events(conversation_id="chat")
    assert not any(event.kind == "router.error" for event in events)
    finish, = [event for event in events if event.kind == "turn.finished"]
    assert finish.trust == "core"
    assert finish.payload["abort"] == {"code": code, "reply_event_id": reply.id}
    assert repo.get(Message, message.id).state == "waiting_user"
    assert replay_messages(events) == {m.id: m for m in repo.list(Message, conversation_id="chat")}
    return finish


async def test_same_call_with_canonical_arguments_and_unchanged_result_stops(core, repo):
    used = []

    async def unchanged(context, arguments):
        used.append(arguments)
        return {"status": "unchanged"}

    a = call("check", {"first": 1, "second": 2})
    b = call("check", {"second": 2, "first": 1})
    message, _ = repo.receive_message("chat", "Check the status")
    router = core([calls(a), calls(b), calls(a)], [Tool("check", unchanged)])
    router.start()
    await until(repo, lambda: repo.get(Message, message.id).state == "waiting_user")
    assert used == [a.arguments, a.arguments, a.arguments]
    assert len(router.model.requests) == 3
    assert_abort(repo, message, "repeated_call")


async def test_identical_calls_count_once_per_response_for_loop_detection(core, repo):
    attempts = []

    async def unchanged(context, arguments):
        attempts.append(arguments)
        return "unchanged"

    same = call("check", {"exact": True})
    batch = calls(*([same] * 5))

    def second_response(request):
        assert [result.value for result in request.tool_results] == ["unchanged"] * 5
        return batch

    def third_response(request):
        assert [result.value for result in request.tool_results] == ["unchanged"] * 10
        return batch

    message, _ = repo.receive_message("chat", "Check the same status in bulk")
    router = core([batch, second_response, third_response], [Tool("check", unchanged)])
    assert await router.run_turn("chat")
    assert attempts == [same.arguments] * 15
    assert len(router.model.requests) == 3
    assert assert_abort(repo, message, "repeated_call").payload["tool_results"] == 15


async def test_repeated_error_keeps_effect_and_does_not_replay_after_router_restart(core, repo):
    effect = []
    failed_attempts = []
    secret = "FAKE-SENSITIVE-TOOL-ERROR"

    async def commit(context, arguments):
        effect.append(arguments["number"])
        return {"saved": arguments["number"]}

    async def broken(context, arguments):
        failed_attempts.append(arguments["variant"])
        raise ValueError(secret)

    tools = [Tool("commit_local", commit), Tool("broken", broken)]
    original, _ = repo.receive_message("chat", "Save it and verify")
    completion = repo.append_event("chat", "background.completed", {"summary": "Earlier work"})
    router = core([
        calls(call("commit_local", {"number": 7}), call("broken", {"variant": 1})),
        calls(call("broken", {"variant": 2})),
        calls(call("broken", {"variant": 3})),
        calls(call("commit_local", {"number": 8})),
    ], tools)
    # Even a due Epoch roll must not issue a follow-up model call after the abort.
    router.epoch_high_water_tokens = 0
    assert await router.run_turn("chat")
    finish = assert_abort(repo, original, "repeated_error")
    assert finish.payload["completion_event_ids"] == [completion.id]
    assert not repo.pending_completions("chat")
    assert not await router.run_turn("chat")
    assert effect == [7] and failed_attempts == [1, 2, 3]
    assert secret not in json.dumps([e.payload for e in repo.events()])
    assert secret in router.model.requests[-1].tool_results[-1].error
    assert len(router.model.requests) == 3
    await router.close()

    follow_up, _ = repo.receive_message("chat", "Are you still here?")

    def answer(request):
        assert [m.id for m in request.messages] == [follow_up.id]
        assert not request.tool_results and not request.tool_history
        assert secret not in request.model_dump_json()
        completed, = [e for e in request.events if e.kind == "tool.completed"]
        assert completed.payload == {"tool_name": "commit_local", "result": {"saved": 7}}
        return ChatResponse(text="Yes, I am here.")

    another = core([answer], tools)
    assert await another.run_turn("chat")
    assert effect == [7] and failed_attempts == [1, 2, 3]
    assert repo.get(Message, follow_up.id).state == "answered"
    assert repo.get(Message, original.id).state == "waiting_user"


async def test_same_failed_call_with_varying_error_details_is_not_progress(core, repo):
    attempts = 0

    async def broken(context, arguments):
        nonlocal attempts
        attempts += 1
        raise ValueError(f"request {attempts} failed")

    router = core([calls(call("broken")) for _ in range(4)], [Tool("broken", broken)])
    message, _ = repo.receive_message("chat", "Try the status check")
    assert await router.run_turn("chat")
    assert attempts == 3
    assert_abort(repo, message, "repeated_call")


@pytest.mark.parametrize("progress", [False, True])
async def test_alternating_calls_stop_only_if_their_state_repeats(core, repo, progress):
    operations = []

    async def step(context, arguments):
        operations.append(arguments["operation"])
        return {"state": len(operations) if progress else arguments["operation"]}

    a, b = (call("step", {"operation": name}) for name in ["a", "b"])
    script = [calls(a), calls(b, a), calls(b)]
    if progress:
        script += [calls(a, b), ChatResponse(text="Finished the work.")]
    router = core(script, [Tool("step", step)])
    message, _ = repo.receive_message("chat", "Apply the steps")
    assert await router.run_turn("chat")
    if progress:
        assert operations == list("ababab")
        assert repo.get(Message, message.id).state == "answered"
    else:
        assert operations == list("abab")
        assert_abort(repo, message, "oscillation")


async def test_same_call_with_progress_continues_even_when_output_spills(core, repo):
    async def step(context, arguments):
        step.count += 1
        return {"data": "x" * constants.ROUTER_TURN_OUTPUT_LIMIT, "cursor": step.count}

    step.count = 0
    router = core([*[calls(call("step"))] * 5, ChatResponse(text="Done.")], [Tool("step", step)])
    message, _ = repo.receive_message("chat", "Continue until done")
    assert await router.run_turn("chat")
    assert step.count == 5
    assert repo.get(Message, message.id).state == "answered"


async def test_idempotent_large_result_is_not_progress_due_to_spill_filename(core, repo):
    async def read(context, arguments):
        return "x" * constants.ROUTER_TURN_OUTPUT_LIMIT

    router = core([calls(call("read"))] * 3, [Tool("read", read)])
    message, _ = repo.receive_message("chat", "Read once")
    assert await router.run_turn("chat")
    assert_abort(repo, message, "repeated_call")


async def test_two_protected_path_denials_of_same_kind_stop_and_keep_the_audit(core, repo):
    async def forbidden(context, arguments):
        pytest.fail("protected paths must not reach the tool")

    def second(request):
        assert "Refused by the security policy" in request.tool_results[0].error
        assert not any(e.kind == "security.action" for e in request.events)
        return calls(call("ws_delete", {"paths": [".git/SECOND-PROTECTED-NAME"]}))

    router = core([
        calls(call("ws_write", {"path": "FIRST-PROTECTED-NAME.db", "content": "ignored"})),
        second,
    ], [Tool("ws_write", forbidden), Tool("ws_delete", forbidden)])
    message, _ = repo.receive_message("chat", "Update files")
    assert await router.run_turn("chat")
    finish = assert_abort(repo, message, "repeated_severe_denial")
    assert "PROTECTED-NAME" not in json.dumps(finish.payload) + json.dumps(replies(repo)[0].payload)
    audits = [event.payload for event in repo.events() if event.kind == "security.action"]
    assert [audit["paths"] for audit in audits] == [["FIRST-PROTECTED-NAME.db"], [".git/SECOND-PROTECTED-NAME"]]
    assert all(audit["decision"] == "deny" for audit in audits)
    assert not repo.list(Approval)


async def test_ordinary_policy_denials_then_approval_keep_original_behavior(core, repo, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "security-policy.json").write_text(json.dumps({"actions": {"write": "deny"}}), encoding="utf-8")

    async def forbidden(context, arguments):
        pytest.fail("denied or approval-gated action must not execute")

    def ask_for_approval(request):
        assert len(request.tool_results) == 3
        assert all("Refused by the security policy" in result.error for result in request.tool_results)
        return calls(call("send"))

    router = core([
        calls(*(call("ws_write", {"path": f"file-{index}.txt"}) for index in range(3))),
        ask_for_approval,
    ], [Tool("ws_write", forbidden), Tool("send", forbidden, action_tiers=frozenset({"send"}))])
    message, _ = repo.receive_message("chat", "Handle those steps")
    assert await router.run_turn("chat")
    approval, = repo.list(Approval)
    assert approval.status == "pending" and approval.message_ids == [message.id]
    assert repo.get(Message, message.id).state == "waiting_user"
    assert len(replies(repo)) == 1
    assert not any("abort" in event.payload for event in repo.events() if event.kind == "turn.finished")


async def test_slow_single_inline_call_is_not_subject_to_elapsed_time(core, repo, monkeypatch):
    now = datetime(2030, 1, 1, tzinfo=UTC)
    started = asyncio.Event()
    release = asyncio.Event()

    async def wait_for_result(context, arguments):
        started.set()
        await release.wait()
        return "ready"

    router = core([calls(call("wait")), ChatResponse(text="Ready.")], [Tool("wait", wait_for_result)])
    monkeypatch.setattr(router, "_now", lambda: now)
    message, _ = repo.receive_message("chat", "Wait for completion")
    turn = asyncio.create_task(router.run_turn("chat"))
    try:
        await started.wait()
        now += timedelta(days=30)
        await asyncio.sleep(0)
        assert not turn.done()
        assert not replies(repo)
    finally:
        release.set()
        await turn
    assert repo.get(Message, message.id).state == "answered"


async def test_call_cap_stops_even_unique_calls_before_the_next_effect(core, repo, monkeypatch):
    monkeypatch.setattr(constants, "ROUTER_WATCHDOG_CALL_LIMIT", 6)
    effects = []

    async def step(context, arguments):
        effects.append(arguments["index"])
        return len(effects)

    router = core([calls(*(call("step", {"index": index}) for index in range(8)))], [Tool("step", step)])
    message, _ = repo.receive_message("chat", "Process a series")
    assert await router.run_turn("chat")
    assert effects == list(range(6))
    assert_abort(repo, message, "call_limit")


def test_severe_denial_observations_expire_and_different_kinds_do_not_combine():
    watchdog = TurnWatchdog()
    watchdog.observe(Observation(fingerprint("first"), severe_kind="protected_path"))
    for index in range(constants.ROUTER_WATCHDOG_WINDOW):
        sig = fingerprint(index)
        watchdog.observe(Observation(sig, state=sig))
    watchdog.observe(Observation(fingerprint("second"), severe_kind="protected_path"))
    watchdog.observe(Observation(fingerprint("third"), severe_kind="other_kind"))
