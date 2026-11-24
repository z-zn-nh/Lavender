import asyncio
from dataclasses import replace
import json

import pytest

from lavender.db import Repository, replay_messages
from lavender.model import ChatResponse, Classification, FakeModelClient, ToolCall
from lavender.model.openai_compat import build_messages
from lavender.models import Approval, Brief, Feedback, Handle, Message, Run, Task, Usage
from lavender.router import Router, Tool
from lavender.router.tools import ToolContext, TurnState
from lavender.router.workspace import workspace_tools
from lavender.tasks import Scheduler, scheduler as scheduler_module, worker_runner
from lavender.tasks.tools import script_task_tools, worker_task_tools

from conftest import classify, until


def call(name, arguments=None, message_ids=None):
    return ChatResponse(tool_calls=[ToolCall(name=name, arguments=arguments or {}, message_ids=message_ids or [])])


async def test_router_redirects_workspace_write_to_task22_gate(repo, tmp_path):
    quote = "开个后台任务，在工作区建 w5-guard 目录并写 1.txt。"
    message, _ = repo.receive_message("chat", quote)
    path = "w5-guard/1.txt"
    (tmp_path / "security-policy.json").write_text(json.dumps({"actions": {"write": "approve"}}), encoding="utf-8")

    def try_delegate(request):
        system = build_messages(request)[0]["content"]
        assert "router-workspace), use ws_write yourself in this turn" in system
        tool = next(tool for tool in request.tools if tool.name == "create_worker_task")
        assert "private drafts/shared" in tool.description and "ws_write" in tool.description
        return call(tool.name, {"goal": quote, "proposed_write_paths": [path]}, [message.id])

    def write_in_router(request):
        error = request.tool_results[-1].error
        assert "No Task was created" in error and "use ws_write now" in error
        assert not repo.list(Task) and not repo.list(Brief) and not repo.list(Run)
        return call("ws_write", {"path": path, "content": "静夜思"}, [message.id])

    scheduler = Scheduler(repo, tmp_path)
    router = Router(repo, FakeModelClient([try_delegate, write_in_router]),
                    [*workspace_tools(), *worker_task_tools()], workspace=tmp_path,
                    router_workspace=tmp_path / "router-workspace", scheduler=scheduler)
    try:
        await router.run_turn("chat")
        approval, = repo.list(Approval)
        target = router.router_workspace / path
        assert approval.tool_name == "ws_write" and approval.status == "pending"
        assert approval.arguments["path"] == path and not target.exists()
        assert await router.apply_approval(repo.decide_approval(approval.id, "approved"))
        assert target.read_text(encoding="utf-8") == "静夜思"
        assert not repo.list(Task) and not repo.list(Brief) and not repo.list(Run)
        assert any(e.kind == "security.action" and e.payload["decision"] == "approve" for e in repo.events())
    finally:
        await router.close()
        await scheduler.close()


@pytest.mark.parametrize("invalid", [
    "/file.txt", "../file.txt", r"reports\file.txt", "reports/a.txt:stream", "", " reports/a.txt",
    "reports/a\x00.txt", "reports/a\x7f.txt", "reports/ a.txt", None,
])
async def test_create_worker_task_rejects_invalid_workspace_write_targets(core, repo, tmp_path, invalid):
    router = core([], worker_task_tools())
    scheduler = router.scheduler = Scheduler(repo, tmp_path)
    tool = router.tools["create_worker_task"]
    args = {"goal": "Write a workspace file", "proposed_write_paths": [invalid] if invalid is not None else "not a list"}
    try:
        with pytest.raises(ValueError, match="workspace-relative POSIX paths.*use ws_write"):
            await tool.execute(ToolContext(router, "chat", tool, args, [], TurnState()), args)
        assert not repo.list(Task) and not repo.list(Brief) and not repo.list(Run)
    finally:
        await scheduler.close()


async def test_decided_approval_answers_its_waiting_messages(core, repo):
    message, _ = repo.receive_message("chat", "Do the gated action")
    approval = repo.add(Approval(conversation_id="chat", tool_name="gated", arguments={},
                                 action_tiers=[], message_ids=[message.id]))
    repo.reply("chat", "Please approve", [message.id], waiting_user=True)

    decided = repo.decide_approval(approval.id, "denied")

    assert decided.status == "denied"
    closed = repo.get(Message, message.id)
    assert closed.state == "answered"
    assert closed.covered_by is not None


async def test_stale_approval_waiting_ids_ignores_orphaned_message_id(core, repo):
    message, _ = repo.receive_message("chat", "Gated action")
    approval = repo.add(Approval(conversation_id="chat", tool_name="gated", arguments={},
                                 action_tiers=[], message_ids=[message.id, "orphan-message-id"]))
    repo.reply("chat", "Please approve", [message.id], waiting_user=True)
    repo.decide_approval(approval.id, "denied")
    router = core([])

    assert router._stale_approval_waiting_ids("chat") == set()


async def test_repeated_slow_handoff_does_not_duplicate_notice(core, repo):
    async def slow(context, arguments):
        return "finished"

    message, _ = repo.receive_message("chat", "Fetch this twice")
    router = core([call("slow")], [Tool("slow", slow, slow=True)])
    await router.run_turn("chat")
    # A second pass through the real handoff notifier for the same message
    # models a subsequent fetch before the first handle has completed.
    router._reply_handoff_once("chat", "好，我来处理，有结果就告诉你。", [message.id])
    notices = [event for event in repo.events(conversation_id="chat")
               if event.kind == "reply.created" and "好，我来处理" in event.payload.get("text", "")]
    assert len(notices) == 1


async def test_stale_approval_waiting_message_is_not_replayed_or_aborted(core, repo):
    stale, _ = repo.receive_message("chat", "Old gated action")
    approval = repo.add(Approval(conversation_id="chat", tool_name="gated", arguments={},
                                 action_tiers=[], message_ids=[stale.id]))
    repo.reply("chat", "Please approve", [stale.id], waiting_user=True)
    prompt_id = repo.get(Message, stale.id).covered_by
    repo.decide_approval(approval.id, "denied")
    # Recreate a legacy row that escaped the atomic approval settlement.
    with repo.connection:
        repo._message_update(repo.get(Message, stale.id), state="waiting_user", covered_by=prompt_id)
    fresh, _ = repo.receive_message("chat", "New request")
    router = core([ChatResponse(text="Done")])
    await router.run_turn("chat")
    assert [message.id for message in router.model.requests[-1].messages] == [fresh.id]
    assert repo.get(Message, stale.id).state == "waiting_user"

    fresh_abort, _ = repo.receive_message("chat", "Another new request")
    finished = {}
    router._abort_turn("chat", [repo.get(Message, stale.id), fresh_abort],
                       finished, "turn_failed", "error")
    reply = next(event for event in reversed(repo.events(conversation_id="chat"))
                 if event.kind == "reply.created" and event.payload.get("text") == "error")
    assert reply.payload["message_ids"] == [fresh_abort.id]


async def test_batch_read_one_reply_covers_every_message(core, repo):
    first, _ = repo.receive_message("chat", "Make it blue")
    second, _ = repo.receive_message("chat", "Actually, green")

    def answer(request):
        assert [m.content for m in request.messages] == ["Make it blue", "Actually, green"]
        return ChatResponse(text="Using green, following your latest message.", usage=Usage(output_tokens=8))

    router = core([answer])
    await router.run_turn("chat")
    assert [m.id for m in router.model.requests[0].messages] == [first.id, second.id]
    assert {m.state for m in repo.list(Message)} == {"answered"}
    assert len({m.covered_by for m in repo.list(Message)}) == 1
    assert any(e.kind == "model.usage" and e.payload["output_tokens"] == 8 for e in repo.events())
    assert not await router.run_turn("chat")


async def test_waiting_user_resumes_with_answer(core, repo):
    original, _ = repo.receive_message("chat", "Draft a note")
    router = core([ChatResponse(text="Who is it for?", waiting_user=True),
                   ChatResponse(text="Here is your note.")])
    await router.run_turn("chat")
    assert repo.get(Message, original.id).state == "waiting_user"
    assert not await router.run_turn("chat")
    reply, _ = repo.receive_message("chat", "For Sam")
    await router.run_turn("chat")
    assert repo.get(Message, reply.id).covered_by == repo.get(Message, original.id).covered_by
    assert repo.get(Message, original.id).state == "answered"


async def test_handle_completion_wakes_router_without_another_user_message(core, repo):
    release = asyncio.Event()

    async def slow(context, arguments):
        await release.wait()
        return {"answer": 42}

    def complete(request):
        assert any(e.kind == "handle.completed" and e.payload["result"] == {"answer": 42} for e in request.events)
        return ChatResponse(text="The answer is 42.")

    router = core([call("slow"), complete], [Tool("slow", slow, slow=True)])
    message, _ = repo.receive_message("chat", "Find the answer")
    router.start()
    await until(repo, lambda: repo.get(Message, message.id).state == "waiting_handle")
    handle = repo.list(Handle)[0]
    assert handle.status == "running"
    assert len(router.model.requests) == 1
    release.set()
    await until(repo, lambda: repo.get(Message, message.id).state == "answered")
    assert repo.get(Handle, handle.id).status == "completed"
    assert len(router.model.requests) == 2
    assert not repo.pending_completions("chat")
    assert replay_messages(repo.events()) == {m.id: m for m in repo.list(Message)}


async def _fake_pi_run(repo, tmp_path, monkeypatch, *, start=True):
    scheduler = Scheduler(repo, tmp_path)
    task = repo.add(Task(conversation_id="chat", goal="draft"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal=task.goal,
                           context={"worker": {"kind": "pi_rpc"}}))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id))
    entered = asyncio.Event()
    stop = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def worker(attempt):
        repo.start_run(attempt.id, None)
        repo.update_task(task.id, status="running")
        runner = scheduler.worker_runner
        runner._pi_controls[task.id] = worker_runner._PiControl(tmp_path, run_id=attempt.id)
        entered.set()
        try:
            if attempt.id == run.id:
                await release.wait()
                repo.finish_run(attempt.id, "failed")
            else:
                await asyncio.Future()
        except asyncio.CancelledError:
            repo.finish_run(attempt.id, "cancelled")
            raise
        finally:
            runner._pi_controls.pop(task.id)

    def request_stop(task_id):
        calls.append(scheduler.active_pi_run_id(task_id))
        stop.set()
        return True

    monkeypatch.setattr(scheduler.worker_runner, "run", worker)
    monkeypatch.setattr(scheduler.worker_runner, "request_stop", request_stop)
    if start:
        scheduler.tick()
        await asyncio.wait_for(entered.wait(), 2)
    return scheduler, task, run, stop, release, calls


def _task_action(tool, task_id):
    if tool == "cancel_task":
        return [classify(cancel_task_ids=[task_id]), call(tool, {"task_id": task_id})]
    return [classify(), call(tool, {"task_id": task_id, "text": "Use blue", "mode": "immediate"})]


@pytest.mark.parametrize("tool,timeout", [
    ("cancel_task", False), ("give_feedback", False), ("cancel_task", True), ("give_feedback", True),
])
async def test_pi_stop_does_not_hold_router_turn_lock(core, repo, tmp_path, monkeypatch, caplog, tool, timeout):
    scheduler, task, run, stop, release, calls = await _fake_pi_run(repo, tmp_path, monkeypatch)
    if timeout:
        monkeypatch.setattr(scheduler_module, "PI_STOP_GRACE_S", 0)
        monkeypatch.setattr(scheduler_module, "KILL_TIMEOUT_S", 0)
    # Change the current Brief while the real attempt is still Pi.
    repo.add(Brief(task_id=task.id, version=2, goal="revised without Pi"))
    router = core([*_task_action(tool, task.id), classify("question"), ChatResponse(text="Still here.")],
                  [*script_task_tools(), *worker_task_tools()])
    router.scheduler = scheduler
    try:
        first, _ = repo.receive_message("chat", "Stop or change the draft")
        assert await asyncio.wait_for(router.run_turn("chat"), 2)
        await asyncio.wait_for(stop.wait(), 2)
        handle, = repo.list(Handle)
        assert handle.status == "running" and handle.resource_keys == [f"task:{task.id}"]
        assert repo.get(Message, first.id).waiting_handle_id == handle.id
        question, _ = repo.receive_message("chat", "Are you there?")
        assert await asyncio.wait_for(router.run_turn("chat"), 2)
        assert repo.get(Message, question.id).state == "answered"
        assert repo.get(Run, run.id).status == "running" and not release.is_set()
        if not timeout:
            release.set()
        await until(repo, lambda: repo.get(Handle, handle.id).status == "completed")
        assert calls == [run.id]
        assert len([e for e in repo.events() if e.kind == "handle.completed"]) == 1
        assert repo.get(Run, run.id).status == ("cancelled" if timeout else "failed")
        if timeout:
            assert "timed out; cancelling the runner" in caplog.text
        if tool == "give_feedback":
            replacement, = repo.list(Run, task_id=task.id, status="pending")
            assert repo.get(Handle, handle.id).result["run_id"] == replacement.id
            assert repo.get(Task, task.id).status == "open"
        else:
            assert repo.get(Task, task.id).status == "cancelled"
            assert len(repo.list(Run, task_id=task.id)) == 1
    finally:
        release.set()
        await router.close()
        await scheduler.close()


async def test_blank_pi_feedback_does_not_queue_handle(core, repo, tmp_path, monkeypatch):
    scheduler, task, run, stop, release, calls = await _fake_pi_run(repo, tmp_path, monkeypatch)

    def respond(request):
        assert request.tool_results[-1].error == "text is required"
        return ChatResponse(text="Please provide feedback text.")

    router = core([classify(), call("give_feedback", {"task_id": task.id, "mode": "immediate", "text": " "}),
                   respond], worker_task_tools())
    router.scheduler = scheduler
    try:
        repo.receive_message("chat", "Change the draft")
        assert await router.run_turn("chat")
        assert not repo.list(Handle) and not stop.is_set() and calls == []
        assert repo.get(Run, run.id).status == "running"
    finally:
        release.set()
        await router.close()
        await scheduler.close()


@pytest.mark.parametrize("second", ["cancel_task", "give_feedback"])
async def test_queued_pi_stop_cannot_stop_replacement(core, repo, tmp_path, monkeypatch, second):
    scheduler, task, run, stop, release, calls = await _fake_pi_run(repo, tmp_path, monkeypatch)
    router = core([*_task_action("give_feedback", task.id), *_task_action(second, task.id)],
                  [*script_task_tools(), *worker_task_tools()])
    router.scheduler = scheduler
    gate = router.gate

    async def gate_after_replacement(context):
        if context.handle_id is not None and context.handle_id != first.id:
            scheduler.tick()
            await asyncio.sleep(0)
        await gate(context)

    try:
        repo.receive_message("chat", "Change it now")
        await asyncio.wait_for(router.run_turn("chat"), 2)
        first, = repo.list(Handle)
        monkeypatch.setattr(router, "gate", gate_after_replacement)
        await asyncio.wait_for(stop.wait(), 2)
        repo.receive_message("chat", "Another request for the old Run")
        await asyncio.wait_for(router.run_turn("chat"), 2)
        _, stale = repo.list(Handle)
        assert stale.status == "queued" and stale.resource_keys == first.resource_keys
        release.set()
        await until(repo, lambda: repo.get(Handle, stale.id).status == "failed")
        replacement, = [attempt for attempt in repo.list(Run, task_id=task.id) if attempt.id != run.id]
        assert scheduler.active_pi_run_id(task.id) == replacement.id
        assert repo.get(Task, task.id).status == "running"
        assert len(repo.list(Feedback, task_id=task.id)) == 1
        assert calls == [run.id]
        assert "targeted Pi Run is no longer active" in repo.get(Handle, stale.id).error
    finally:
        release.set()
        await router.close()
        await scheduler.close()


async def test_pi_stop_rechecks_queued_revocation(core, repo, tmp_path, monkeypatch):
    scheduler, task, run, stop, release, calls = await _fake_pi_run(repo, tmp_path, monkeypatch)
    unblock = asyncio.Event()

    async def blocker(context, arguments):
        await unblock.wait()

    router = core([classify(), call("blocker"), *_task_action("cancel_task", task.id),
                   classify("revoke", revoke_scope=f"task:{task.id}")],
                  [*script_task_tools(), Tool("blocker", blocker, slow=True, resources=lambda _: [f"task:{task.id}"])])
    router.scheduler = scheduler
    try:
        repo.receive_message("chat", "Hold the task resource")
        await router.run_turn("chat")
        repo.receive_message("chat", "Cancel the task")
        await router.run_turn("chat")
        _, queued = repo.list(Handle)
        assert queued.status == "queued"
        repo.receive_message("chat", "Withdraw permission")
        unblock.set()
        await until(repo, lambda: repo.get(Handle, queued.id).status == "cancelled")
        assert calls == [] and not stop.is_set()
        assert repo.get(Run, run.id).status == "running"
    finally:
        unblock.set()
        release.set()
        await router.close()
        await scheduler.close()


async def test_router_queues_stop_if_pi_starts_during_gate(core, repo, tmp_path, monkeypatch):
    scheduler, task, run, stop, release, calls = await _fake_pi_run(repo, tmp_path, monkeypatch, start=False)
    router = core(_task_action("cancel_task", task.id), script_task_tools())
    router.scheduler = scheduler
    gate = router.gate

    async def start_during_gate(context):
        await gate(context)
        if context.handle_id is None:
            assert scheduler.active_pi_run_id(task.id) is None
            scheduler.tick()
            await asyncio.sleep(0)
            assert scheduler.active_pi_run_id(task.id) == run.id

    monkeypatch.setattr(router, "gate", start_during_gate)
    try:
        repo.receive_message("chat", "Cancel the task")
        assert await asyncio.wait_for(router.run_turn("chat"), 2)
        await asyncio.wait_for(stop.wait(), 2)
        handle, = repo.list(Handle)
        assert handle.status == "running" and calls == [run.id]
        release.set()
        await until(repo, lambda: repo.get(Handle, handle.id).status == "completed")
    finally:
        release.set()
        await router.close()
        await scheduler.close()


async def test_pi_stop_still_requires_approval_before_queueing(core, repo, tmp_path, monkeypatch):
    scheduler, task, run, stop, release, calls = await _fake_pi_run(repo, tmp_path, monkeypatch)
    cancel = next(tool for tool in script_task_tools() if tool.name == "cancel_task")
    router = core(_task_action("cancel_task", task.id), [replace(cancel, action_tiers=frozenset({"delete"}))])
    router.scheduler = scheduler
    try:
        message, _ = repo.receive_message("chat", "Cancel the task")
        await asyncio.wait_for(router.run_turn("chat"), 2)
        approval, = repo.list(Approval)
        assert approval.status == "pending" and approval.task_id == task.id
        assert repo.get(Message, message.id).state == "waiting_user"
        assert not repo.list(Handle) and not stop.is_set() and calls == []
        assert repo.get(Run, run.id).status == "running"
    finally:
        release.set()
        await router.close()
        await scheduler.close()


@pytest.mark.parametrize("kind", ["correction", "ambiguous"])
async def test_correction_delivered_to_existing_handle_without_restart(core, repo, kind):
    received = asyncio.Event()
    release = asyncio.Event()
    starts = []
    corrections = []

    async def slow(context, arguments):
        starts.append(context.handle_id)
        corrections.extend(await context.next_correction())
        received.set()
        await release.wait()
        return "revised"

    router = core([call("slow"), classify(kind)], [Tool("slow", slow, slow=True)])
    original, _ = repo.receive_message("chat", "Draft")
    await router.run_turn("chat")
    handle = repo.list(Handle)[0]
    correction, _ = repo.receive_message("chat", "Use green instead")
    await router.run_turn("chat")
    await asyncio.wait_for(received.wait(), 3)
    assert starts == [handle.id]
    assert [m.id for m in corrections] == [correction.id]
    assert repo.get(Message, correction.id).state == "answered"
    assert repo.get(Message, original.id).waiting_handle_id == handle.id
    assert len(repo.list(Handle)) == 1


async def test_correction_cannot_target_another_conversation(core, repo):
    other, _ = repo.receive_message("other", "Work")
    handle = repo.start_handle(Handle(conversation_id="other", tool_name="slow", message_ids=[other.id]))
    message, _ = repo.receive_message("chat", "Change it")
    router = core([classify("correction", target_handle_id=handle.id)])
    await router.classify_unread("chat")
    assert repo.get(Message, message.id).state == "waiting_user"
    assert not [e for e in repo.events() if e.kind == "handle.correction"]


async def test_side_question_does_not_restart_or_wait_for_handle(core, repo):
    async def slow(context, arguments):
        await asyncio.Event().wait()

    router = core([call("slow"), classify("question"), ChatResponse(text="Yes.")],
                  [Tool("slow", slow, slow=True)])
    original, _ = repo.receive_message("chat", "Work")
    await router.run_turn("chat")
    question, _ = repo.receive_message("chat", "Is it Friday?")
    await router.run_turn("chat")
    assert repo.get(Message, original.id).state == "waiting_handle"
    assert repo.get(Message, question.id).state == "answered"
    assert len(repo.list(Handle)) == 1


async def test_revoke_arriving_during_tool_blocks_next_action_and_persists(core, repo, tmp_path):
    performed = []

    async def first(context, arguments):
        performed.append("first")
        repo.receive_message("chat", "Don't send")
        return "done"

    async def network(context, arguments):
        performed.append("network")
        return "sent"

    router = core([ChatResponse(tool_calls=[ToolCall(name="first"), ToolCall(name="network")]),
                   classify("revoke", revoke_scope="send")],
                  [Tool("first", first), Tool("network", network, network=True)])
    repo.receive_message("chat", "Read and search")
    await router.run_turn("chat")
    assert performed == ["first"]
    assert repo.revoked_scopes("chat") == {"send"}
    assert not repo.list(Approval)
    reopened = Repository(tmp_path / "core.db")
    another = Router(reopened, FakeModelClient([call("network"),
                                               call("network"), ChatResponse(text="Done")]),
                     [Tool("network", network, network=True)])
    try:
        reopened.receive_message("chat", "Try again")
        await another.run_turn("chat")
        assert performed == ["first"]
        reopened.receive_message("other", "Search")
        await another.run_turn("other")
        assert performed == ["first", "network"]
    finally:
        await another.close()
        reopened.close()


async def test_running_handle_observes_stop_before_its_next_action(core, repo):
    started = asyncio.Event()
    release = asyncio.Event()
    actions = []

    async def slow(context, arguments):
        started.set()
        await release.wait()
        await context.checkpoint()
        actions.append("next")

    router = core([call("slow"), classify("revoke")], [Tool("slow", slow, slow=True)])
    repo.receive_message("chat", "Work")
    await router.run_turn("chat")
    await asyncio.wait_for(started.wait(), 3)
    repo.receive_message("chat", "Stop")
    release.set()
    await until(repo, lambda: repo.list(Handle)[0].status == "cancelled")
    assert not actions
    assert repo.revoked_scopes("chat") == {"*"}


async def test_resource_lock_queue_is_fifo_and_unrelated_resources_run(core, repo):
    releases = {name: asyncio.Event() for name in ("a", "b", "c")}
    starts = []

    async def work(context, arguments):
        starts.append(arguments["name"])
        await releases[arguments["name"]].wait()
        return arguments["name"]

    tool = Tool("work", work, slow=True, resources=lambda args: [args["resource"]])
    script = []
    for index, (name, resource) in enumerate([("a", "account:mail"), ("b", "account:mail"), ("c", "account:other")]):
        if index > 0:
            script.append(classify())
        script.append(call("work", {"name": name, "resource": resource}))
    router = core(script, [tool])
    for name in ("a", "b", "c"):
        repo.receive_message("chat", name)
        await router.run_turn("chat")
    handles = repo.list(Handle)
    assert [handle.status for handle in handles] == ["running", "queued", "running"]
    await asyncio.sleep(0)
    assert starts == ["a", "c"]
    releases["a"].set()
    await until(repo, lambda: repo.get(Handle, handles[1].id).status == "running")
    await asyncio.sleep(0)
    assert starts == ["a", "c", "b"]


async def test_queued_handle_rechecks_revoke_after_lock_release(core, repo):
    release = asyncio.Event()
    started = asyncio.Event()
    starts = []

    async def work(context, arguments):
        starts.append(context.handle_id)
        started.set()
        await release.wait()
        return "done"

    router = core([call("work"), classify(), call("work"), classify("revoke")],
                  [Tool("work", work, slow=True, resources=lambda _: ["account:mail"])])
    repo.receive_message("chat", "First")
    await router.run_turn("chat")
    await asyncio.wait_for(started.wait(), 3)
    repo.receive_message("chat", "Second")
    await router.run_turn("chat")
    first, second = repo.list(Handle)
    assert second.status == "queued"
    repo.receive_message("chat", "Stop")
    release.set()
    await until(repo, lambda: repo.get(Handle, second.id).status == "cancelled")
    assert starts == [first.id]


@pytest.mark.parametrize("tier", ["spend", "delete", "send", "write_outside_workspace"])
@pytest.mark.parametrize("slow", [False, True])
async def test_action_tiers_create_approval_instead_of_execution(core, repo, tier, slow):
    executed = []

    async def action(context, arguments):
        executed.append(True)

    router = core([call("action")],
                  [Tool("action", action, slow=slow, action_tiers=frozenset({tier}))])
    message, _ = repo.receive_message("chat", "Do it")
    await router.run_turn("chat")
    approval, = repo.list(Approval)
    assert approval.action_tiers == [tier]
    assert approval.status == "pending"
    assert approval.message_ids == [message.id]
    assert repo.get(Message, message.id).state == "waiting_user"
    assert not executed and not repo.list(Handle)


async def test_read_then_network_approval_resets_next_turn(core, repo, tmp_path):
    executed = []
    outside = tmp_path / "private.txt"
    outside.write_text("private", encoding="utf-8")

    async def read(context, arguments):
        return outside.read_text(encoding="utf-8")

    async def network(context, arguments):
        executed.append("network")
        return "result"

    router = core([call("read", {"path": str(outside)}), call("network"),
                   classify(), call("network"), ChatResponse(text="Found it")],
                  [Tool("read", read, read_path_arg="path"), Tool("network", network, network=True)])
    repo.receive_message("chat", "Read and search")
    await router.run_turn("chat")
    assert not executed
    approval, = repo.list(Approval)
    assert approval.action_tiers == ["send"]
    repo.receive_message("chat", "Search for the weather")
    await router.run_turn("chat")
    assert executed == ["network"]
    assert len(repo.list(Approval)) == 1


async def test_write_outside_derived_from_resolved_path_and_file_key_aliases(core, repo, tmp_path):
    executed = []

    async def write(context, arguments):
        executed.append(arguments)

    tool = Tool("write", write, write_path_arg="path")
    router = core([call("write", {"path": "../outside.txt"})], [tool])
    assert router.resource_keys(tool, {"path": "a/../draft.md"}) == router.resource_keys(
        tool, {"path": str(tmp_path / "workspace" / "draft.md")})
    repo.receive_message("chat", "Write")
    await router.run_turn("chat")
    assert repo.list(Approval)[0].action_tiers == ["write_outside_workspace"]
    assert not executed


async def test_handle_failure_releases_lock(core, repo):
    release = asyncio.Event()

    async def work(context, arguments):
        await release.wait()
        raise RuntimeError("broken tool")

    router = core([call("work"), classify(), call("work")],
                  [Tool("work", work, slow=True, resources=lambda _: ["account:mail"])])
    for _ in range(2):
        repo.receive_message("chat", "Work")
        await router.run_turn("chat")
    release.set()
    await until(repo, lambda: all(h.status == "failed" for h in repo.list(Handle)))
    assert [h.error for h in repo.list(Handle)] == ["broken tool", "broken tool"]


async def test_restart_marks_orphan_handle_failed_and_wakes_router(core, repo):
    message, _ = repo.receive_message("chat", "Work")
    repo.classify(message.id, "new_work")
    handle = repo.start_handle(Handle(conversation_id="chat", tool_name="missing", message_ids=[message.id]))
    repo.transition_handle(handle.id, "running")
    router = core([ChatResponse(text="The previous execution was interrupted.")])
    router.start()
    await until(repo, lambda: repo.get(Message, message.id).state == "answered")
    assert repo.get(Handle, handle.id).status == "failed"


async def test_shutdown_before_callback_starts_cancels_running_and_queued(core, repo):
    starts = []

    async def work(context, arguments):
        starts.append(context.handle_id)
        await asyncio.Event().wait()

    router = core([call("work"), classify(), call("work")],
                  [Tool("work", work, slow=True, resources=lambda _: ["account:mail"])])
    for _ in range(2):
        repo.receive_message("chat", "Work")
        await router.run_turn("chat")
    assert [h.status for h in repo.list(Handle)] == ["running", "queued"]
    await router.close()
    assert not starts
    assert [h.status for h in repo.list(Handle)] == ["cancelled", "cancelled"]
    assert {m.state for m in repo.list(Message)} == {"open"}


async def test_failed_classification_waits_without_inventing_a_class(core, repo):
    # Non-empty desk triggers classify_unread so failed classification can be exercised.
    repo.add(Task(conversation_id="chat", goal="active", status="running"))
    router = core([ChatResponse(), classify("question"), ChatResponse(text="Recovered")])
    message, _ = repo.receive_message("chat", "Hello")
    router.start()
    await until(repo, lambda: repo.get(Message, message.id).state == "waiting_user")
    assert repo.get(Message, message.id).classification is None
    assert len(router.model.requests) == 1
    repo.receive_message("chat", "Try again")
    await until(repo, lambda: repo.get(Message, message.id).state == "answered")
    assert repo.get(Message, message.id).classification == "question"


async def test_nested_handle_action_uses_approval_gate(core, repo):
    executed = []

    async def send(context, arguments):
        executed.append("sent")

    async def work(context, arguments):
        return await context.perform("send", {"text": "hello"})

    router = core([call("work")], [Tool("work", work, slow=True),
                  Tool("send", send, action_tiers=frozenset({"send"}))])
    repo.receive_message("chat", "Work")
    await router.run_turn("chat")
    await until(repo, lambda: repo.list(Handle)[0].status == "failed")
    assert not executed
    approval, = repo.list(Approval)
    assert approval.handle_id == repo.list(Handle)[0].id
    assert approval.action_tiers == ["send"]


async def test_router_error_replies_always_in_chinese_and_report_quota_reset(core, repo):
    from lavender.model.openai_compat import RetryableModelError

    # Non-Chinese input should still receive the unified Chinese fallback on router failure.
    def fail_generic(request):
        raise RuntimeError("upstream timeout")

    m1, _ = repo.receive_message("chat1", 'localStorage.setItem("lavender.demo","tasks")')
    router1 = core([fail_generic])
    router1.start()
    try:
        await until(repo, lambda: repo.get(Message, m1.id).state == "waiting_user")
    finally:
        await router1.close()
    replies1 = [e for e in repo.events(conversation_id="chat1") if e.kind == "reply.created"]
    assert replies1[-1].payload["text"] == "刚才出了点问题，这次没处理完。你可以稍后再试。"

    # 429 INFERENCE_CAP_ERROR with reset duration surfaces Chinese quota message + parsed recovery time.
    def fail_quota(request):
        raise RetryableModelError(
            "HTTP 429 (status=429) [INFERENCE_CAP_ERROR]: model quota exhausted, resets in 2d 9h.",
            status=429,
        )

    m2, _ = repo.receive_message("chat2", "hello")
    router2 = core([fail_quota])
    router2.start()
    try:
        await until(repo, lambda: repo.get(Message, m2.id).state == "waiting_user")
    finally:
        await router2.close()
    replies2 = [e for e in repo.events(conversation_id="chat2") if e.kind == "reply.created"]
    assert replies2[-1].payload["text"] == "当前模型额度已用完，约 2 天 9 小时后恢复。"

    # 429 with rate limit without reset span still reports Chinese quota exhaustion.
    def fail_limit(request):
        raise RetryableModelError("HTTP 429 (status=429): rate limit exceeded", status=429)

    m3, _ = repo.receive_message("chat3", "ping")
    router3 = core([fail_limit])
    router3.start()
    try:
        await until(repo, lambda: repo.get(Message, m3.id).state == "waiting_user")
    finally:
        await router3.close()
    replies3 = [e for e in repo.events(conversation_id="chat3") if e.kind == "reply.created"]
    assert replies3[-1].payload["text"] == "当前模型额度已用完，请稍后再试。"
