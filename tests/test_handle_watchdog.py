import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from conftest import until
from lavender.model import ChatResponse
from lavender.model.budget import BudgetBlocked
from lavender.models import Handle, Message
from lavender.router import Tool
from lavender.router import workspace as ws
from lavender.router.handles import HandleManager
from lavender.router.tools import PermissionRevoked, ToolContext, TurnState
from lavender.router.watchdog import HandlePolicy, HandleStop, HandleStopped


class Clock:
    def __init__(self):
        self.now = 0
        self.timers = []

    def time(self):
        return self.now

    def call_later(self, delay, callback):
        timer = SimpleNamespace(at=self.now + delay, callback=callback, cancelled=False)
        timer.cancel = lambda: setattr(timer, "cancelled", True)
        self.timers.append(timer)
        return timer

    def advance(self, seconds):
        self.now += seconds
        for timer in sorted(self.timers, key=lambda item: item.at):
            if timer.at <= self.now and not timer.cancelled:
                timer.cancelled = True
                timer.callback()
        self.timers = [item for item in self.timers if not item.cancelled]


def submit(router, tool="work", *, label="first", key="account:mail", message_ids=()):
    return router.handles.submit(Handle(conversation_id="chat", tool_name=tool,
                                        arguments={"label": label}, resource_keys=[key],
                                        message_ids=list(message_ids)))


def terminals(repo, handle):
    return [event for event in repo.pending_completions("chat") if event.payload.get("id") == handle.id]


def clocked(core, *tools, script=()):
    router = core(script, tools)
    clock = Clock()
    router.handles = HandleManager(router, clock=clock)
    return router, clock


@pytest.mark.parametrize("signal", ["none", "heartbeat", "output"])
async def test_slow_wait_and_queue_do_not_expire_while_healthy(core, repo, signal):
    release = asyncio.Event()
    started = asyncio.Event()
    contexts = []

    async def work(ctx, args):
        contexts.append(ctx)
        if args["label"] == "first":
            started.set()
            await release.wait()
        return "done"

    policy = HandlePolicy(heartbeat_s=None if signal == "none" else 5)
    router, clock = clocked(core, Tool("work", work, slow=True, handle_policy=policy))
    first = submit(router)
    second = submit(router, label="second")
    await started.wait()
    for _ in range(20):
        clock.advance(4)
        if signal == "heartbeat":
            contexts[0].heartbeat()
        elif signal == "output":
            contexts[0].activity_output("stdout", b"alive\n")
        assert repo.get(Handle, first.id).status == "running"
        assert repo.get(Handle, second.id).status == "queued"
    release.set()
    await until(repo, lambda: repo.get(Handle, second.id).status == "completed")
    assert len(contexts) == 2
    assert len(terminals(repo, first)) == len(terminals(repo, second)) == 1
    assert not [timer for timer in clock.timers if not timer.cancelled]


async def test_heartbeat_loss_only_stops_owner_and_discards_late_result(core, repo):
    started = asyncio.Event()
    release = asyncio.Event()
    awaiting_io = asyncio.Event()
    other = asyncio.Event()
    effects = []

    async def action(ctx, args):
        effects.append("late")

    async def work(ctx, args):
        if args["label"] != "first":
            await other.wait()
            return "healthy"
        started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            awaiting_io.set()
            await release.wait()  # simulate I/O that cannot stop immediately
        ctx.activity_output("stdout", "late output")
        with pytest.raises(HandleStopped, match=HandleStop.HEARTBEAT.value):
            await ctx.perform("action", {})
        return "late result"

    router, clock = clocked(core, Tool("work", work, slow=True, handle_policy=HandlePolicy(heartbeat_s=5)),
                           Tool("action", action))
    unrelated = replace(router.tools["work"], name="unrelated", handle_policy=HandlePolicy())
    router.tools[unrelated.name] = unrelated
    first = submit(router)
    second = submit(router, "unrelated", label="second", key="account:other")
    await started.wait()
    clock.advance(5)
    await awaiting_io.wait()
    assert repo.get(Handle, first.id).status == "running"
    assert router.handles._resource_locks.owner("account:mail") == first.id
    other.set()
    await until(repo, lambda: repo.get(Handle, second.id).status == "completed")
    release.set()
    await until(repo, lambda: bool(terminals(repo, first)))
    row = repo.get(Handle, first.id)
    assert (row.status, row.result, row.error) == ("failed", None, HandleStop.HEARTBEAT.value)
    assert not effects
    assert not [frame for frame in router.activity.bus.snapshot() if frame["kind"] == "activity.output"]


@pytest.mark.parametrize("stop", [HandleStop.STEP_BUDGET, HandleStop.REVOKED, HandleStop.REPEATED,
                                 HandleStop.BUDGET_BLOCKED])
async def test_checked_stops_are_sticky_preserve_effects_and_do_not_replay(core, repo, stop):
    effects = []
    acquired = []

    async def write(ctx, args):
        if args["n"] == 0:
            raise BudgetBlocked("not authorized to spend", periods=("day",))
        effects.append(args["n"])
        return args["n"]

    async def work(ctx, args):
        acquired.append(ctx.handle_id)
        if args["label"] == "second":
            return "done"
        await ctx.perform("effect", {"n": 1})
        if stop == HandleStop.REVOKED:
            repo.append_event("chat", "permission.revoked", {"scope": "work"}, trust="core")
        try:
            if stop == HandleStop.BUDGET_BLOCKED:
                await ctx.perform("effect", {"n": 0})
            for _ in range(5):
                await ctx.checkpoint()
        except (PermissionRevoked, HandleStopped, BudgetBlocked):
            with pytest.raises(HandleStopped, match=stop.value):
                await ctx.perform("effect", {"n": 2})
        return "must not publish"

    policy = HandlePolicy(max_steps=1 if stop == HandleStop.STEP_BUDGET else None)
    router, _ = clocked(core, Tool("work", work, slow=True, handle_policy=policy), Tool("effect", write),
                        Tool("other", work, slow=True), script=[ChatResponse(text="New answer")])
    msg, _ = repo.receive_message("chat", "Start work")
    repo.classify(msg.id, "new_work")
    first = submit(router, message_ids=[msg.id])
    second = submit(router, "other", label="second")
    await until(repo, lambda: repo.get(Handle, second.id).status == "completed")
    row = repo.get(Handle, first.id)
    assert (row.status, row.error, row.result) == (
        "cancelled" if stop == HandleStop.REVOKED else "failed", stop.value, None)
    assert acquired == [first.id, second.id]
    assert effects == [1]
    assert len([event for event in repo.events() if event.kind == "tool.completed"]) == 1
    (terminal,) = terminals(repo, first)

    # Simulate interruption after replying but before the terminal receipt is consumed.
    assert router.handles.notify_stopped([terminal]) == {terminal.id}
    assert repo.get(Message, msg.id).state == "answered"
    assert router.handles.notify_stopped([terminal]) == {terminal.id}
    assert len([event for event in repo.events() if event.kind == "reply.created"]) == 1


async def test_stop_completion_skips_model_and_next_request_can_run(core, repo):
    async def work(ctx, args):
        for _ in range(10):
            await ctx.checkpoint()

    router, _ = clocked(core, Tool("work", work, slow=True), script=[ChatResponse(text="New answer")])
    msg, _ = repo.receive_message("chat", "Start work")
    repo.classify(msg.id, "new_work")
    handle = submit(router, message_ids=[msg.id])
    await until(repo, lambda: bool(terminals(repo, handle)))
    assert await router.run_turn("chat")
    assert not router.model.requests
    assert not repo.pending_completions("chat")
    assert repo.get(Message, msg.id).state == "answered"
    reply, = [event for event in repo.events() if event.kind == "reply.created"]
    assert "不会自动重试" in reply.payload["text"]
    new, _ = repo.receive_message("chat", "A different question")
    repo.classify(new.id, "question")
    assert await router.run_turn("chat")
    assert [message.id for message in router.model.requests[0].messages] == [new.id]


@pytest.mark.parametrize("progress", [False, True])
async def test_perform_repeats_or_advances(core, repo, progress):
    calls = []

    async def step(ctx, args):
        calls.append(True)
        return len(calls) if progress else "same"

    async def work(ctx, args):
        for _ in range(6):
            await ctx.perform("step", {"item": 1})
            await ctx.checkpoint()
        return "done"

    router, _ = clocked(core, Tool("work", work, slow=True), Tool("step", step))
    handle = submit(router)
    await until(repo, lambda: bool(terminals(repo, handle)))
    row = repo.get(Handle, handle.id)
    assert (row.status, row.error, len(calls)) == (("completed", None, 6) if progress
                                                  else ("failed", HandleStop.REPEATED.value, 3))


async def test_cancel_before_first_instruction_releases_next_lock_once(core, repo):
    starts = []

    async def work(ctx, args):
        starts.append(ctx.handle_id)
        return "done"

    router, _ = clocked(core, Tool("work", work, slow=True))
    first = submit(router)
    second = submit(router, label="second")
    router.handles._running[first.id].cancel()
    await until(repo, lambda: bool(terminals(repo, second)))
    assert starts == [second.id]
    assert [event.kind for event in terminals(repo, first)] == ["handle.cancelled"]
    assert [event.kind for event in terminals(repo, second)] == ["handle.completed"]
    assert not router.handles._locks
    assert [f["kind"] for f in router.activity.bus.snapshot()] == ["activity.started", "activity.finished"]


async def test_close_finalizes_done_task_before_its_callback(core, repo, monkeypatch):
    returned = asyncio.Event()
    transitions = []
    transition_handle = repo.transition_handle

    def record_transition(handle_id, status, **kwargs):
        transitions.append(status)
        return transition_handle(handle_id, status, **kwargs)

    async def work(ctx, args):
        returned.set()
        return "done"

    router, _ = clocked(core, Tool("work", work, slow=True))
    manager = router.handles
    monkeypatch.setattr(repo, "transition_handle", record_transition)
    handle = submit(router)
    task = manager._running[handle.id]
    await returned.wait()
    # The Event wakes this test before Task's done callback is dispatched.
    assert task.done()
    assert repo.get(Handle, handle.id).status == "running"
    await manager.close()
    assert repo.get(Handle, handle.id).status == "completed"
    assert not (manager._running or manager._executions or manager._locks)
    assert [event.kind for event in terminals(repo, handle)] == ["handle.completed"]
    assert [f["kind"] for f in router.activity.bus.snapshot()] == ["activity.started", "activity.finished"]
    await asyncio.sleep(0)  # Let the original callback run after the explicit finalization.
    assert transitions == ["running", "completed"]
    assert [event.kind for event in terminals(repo, handle)] == ["handle.completed"]
    assert [f["kind"] for f in router.activity.bus.snapshot()] == ["activity.started", "activity.finished"]


@pytest.mark.parametrize("reason", [HandleStop.STEP_BUDGET, HandleStop.HEARTBEAT])
async def test_close_cancels_already_stopped_task_without_overwriting_reason(core, repo, reason):
    started = asyncio.Event()
    blocked = asyncio.Event()
    release = asyncio.Event()
    cancelled = asyncio.Event()

    async def work(ctx, args):
        started.set()
        try:
            if reason == HandleStop.STEP_BUDGET:
                await ctx.checkpoint()
                await ctx.checkpoint()
            else:
                await asyncio.Future()
        except (HandleStopped, asyncio.CancelledError):
            blocked.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

    policy = HandlePolicy(max_steps=1) if reason == HandleStop.STEP_BUDGET else HandlePolicy(heartbeat_s=5)
    router, clock = clocked(core, Tool("work", work, slow=True, handle_policy=policy))
    manager = router.handles
    handle = submit(router)
    await started.wait()
    if reason == HandleStop.HEARTBEAT:
        clock.advance(5)
    await blocked.wait()
    assert manager._executions[handle.id].watchdog.reason == reason

    closing = asyncio.create_task(manager.close())
    try:
        async with asyncio.timeout(2):
            await asyncio.shield(closing)
    finally:
        release.set()  # Let fixture teardown proceed even if close fails to cancel.
        await closing
    assert cancelled.is_set()
    row = repo.get(Handle, handle.id)
    assert (row.status, row.error) == ("failed", reason.value)
    assert [event.kind for event in terminals(repo, handle)] == ["handle.failed"]
    assert not (manager._running or manager._executions or manager._locks)


async def test_orphan_queue_does_not_reserve_resources_before_recovery(core, repo):
    router, _ = clocked(core)
    manager = router.handles
    orphan = repo.start_handle(Handle(conversation_id="chat", tool_name="old", resource_keys=["account:mail"]))
    async with asyncio.timeout(2):
        async with manager.acquire(orphan.resource_keys) as token:
            assert manager._resource_locks.owner("account:mail") == token
            assert repo.get(Handle, orphan.id).status == "queued"
    manager.recover()
    assert repo.get(Handle, orphan.id).status == "failed"


async def test_recovery_during_start_does_not_reap_owned_handles(core, repo, monkeypatch):
    gate_started = asyncio.Event()
    release_gate = asyncio.Event()

    async def work(ctx, args):
        return "done"

    policy = HandlePolicy(runtime_s=5, heartbeat_s=5)
    router, clock = clocked(core, Tool("work", work, slow=True, handle_policy=policy))
    gate = router.gate

    async def wait_before_gate(ctx):
        ctx.activity_output("stdout", "checking authorization\n")
        ctx.heartbeat()
        gate_started.set()
        await release_gate.wait()
        await gate(ctx)

    monkeypatch.setattr(router, "gate", wait_before_gate)
    orphan = repo.start_handle(Handle(conversation_id="chat", tool_name="old"))
    first = submit(router)
    second = submit(router, label="second")
    await gate_started.wait()
    clock.advance(100)
    router.handles.recover()
    assert repo.get(Handle, orphan.id).status == "failed"
    assert repo.get(Handle, first.id).status == "running"
    assert repo.get(Handle, second.id).status == "queued"
    release_gate.set()
    await until(repo, lambda: repo.get(Handle, second.id).status == "completed")
    assert [event.kind for event in terminals(repo, first)] == ["handle.completed"]


async def test_task_creation_failure_does_not_strand_resource(core, repo, monkeypatch):
    async def work(ctx, args):
        return "ok"

    router, _ = clocked(core, Tool("work", work, slow=True))
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise RuntimeError("task factory")

        patch.setattr(asyncio, "create_task", fail)
        first = submit(router)
    assert first.status == "failed"
    second = submit(router, label="second")
    await until(repo, lambda: bool(terminals(repo, second)))
    assert len(terminals(repo, first)) == 1
    assert repo.get(Handle, second.id).status == "completed"


@pytest.fixture
def mocked_command_tool():
    # These tests replace spawn_process; exercise process ownership without the approval UI.
    return replace(next(tool for tool in ws.workspace_tools() if tool.name == "run_command"),
                   opaque_execution=False)


@pytest.mark.parametrize("half_started", [False, True])
async def test_command_tree_is_joined_before_lock_release(core, repo, monkeypatch, half_started, mocked_command_tool):
    starting = asyncio.Event()
    spawn_return = asyncio.Event()
    reading = asyncio.Event()
    killing = asyncio.Event()
    wait_entered = asyncio.Event()
    process_exit = asyncio.Event()
    kill_calls = []
    successor = asyncio.Event()
    if not half_started:
        spawn_return.set()

    class Pipe:
        async def read(self, size):
            reading.set()
            await process_exit.wait()
            return b""

    class Proc:
        stdout = Pipe()
        stderr = Pipe()
        returncode = None

        async def wait(self):
            wait_entered.set()
            await process_exit.wait()
            self.returncode = 0
            return 0

    proc = Proc()

    async def spawn(*argv, **kwargs):
        starting.set()
        await spawn_return.wait()
        return proc

    async def kill(_, process):
        kill_calls.append(process)
        killing.set()

    async def command(ctx, args):
        return await ctx.perform("run_command", {"argv": ["python", "-V"]})

    async def next_work(ctx, args):
        successor.set()
        return "done"

    monkeypatch.setattr(ws, "spawn_process", spawn)
    monkeypatch.setattr(ws, "sandbox_enabled", lambda: False)
    monkeypatch.setattr(ws.ScriptRunner, "_kill_tree", kill)
    router, clock = clocked(core, Tool("work", command, slow=True, handle_policy=HandlePolicy(runtime_s=5)),
                           Tool("next", next_work, slow=True), mocked_command_tool)
    first = submit(router)
    second = submit(router, "next", label="second")
    await starting.wait()
    if not half_started:
        await reading.wait()
    clock.advance(5)
    backup = router.handles._running[first.id]
    await asyncio.sleep(0)
    assert not successor.is_set()
    assert not terminals(repo, first)
    spawn_return.set()
    await killing.wait()
    await wait_entered.wait()
    backup.cancel()  # A second cancellation must not interrupt the join.
    await asyncio.sleep(0)
    assert router.handles._resource_locks.owner("account:mail") == first.id
    assert repo.get(Handle, second.id).status == "queued"
    assert kill_calls == [proc]
    process_exit.set()
    await until(repo, lambda: bool(terminals(repo, second)))
    assert successor.is_set()
    assert repo.get(Handle, first.id).error == HandleStop.TIME_BUDGET.value
    assert [event.kind for event in terminals(repo, first)] == ["handle.failed"]
    finishes = [f for f in router.activity.bus.snapshot() if f["kind"] == "activity.finished"]
    assert sorted(f["ok"] for f in finishes) == [False, False, True]


@pytest.mark.parametrize("mode", ["inline", "handle", "unmonitored"])
async def test_command_timeout_uses_inline_result_or_nonretryable_handle_stop(core, repo, monkeypatch, mode,
                                                                            mocked_command_tool):
    cleanup = []

    class Pipe:
        async def read(self, size):
            return b""

    class Proc:
        returncode = 1
        stdout = stderr = Pipe()

        async def wait(self):
            cleanup.append("wait")
            return self.returncode

    async def spawn(*args, **kwargs):
        return Proc()

    async def kill(_, process):
        cleanup.append("kill")

    async def timeout(tasks, **kwargs):
        return set(), set(tasks)

    async def work(ctx, args):
        return await ctx.perform("run_command", {"argv": ["python", "-V"]})

    monkeypatch.setattr(ws, "spawn_process", spawn)
    monkeypatch.setattr(ws, "sandbox_enabled", lambda: False)
    monkeypatch.setattr(ws.ScriptRunner, "_kill_tree", kill)
    monkeypatch.setattr(ws.asyncio, "wait", timeout)
    router = core([], [Tool("work", work, slow=True), mocked_command_tool])
    tool = router.tools["run_command"]
    args = {"argv": ["python", "-V"]}
    if mode == "inline":
        ctx = ToolContext(router, "chat", tool, args, [], TurnState())
        result = await router.execute_fast(ctx)
        assert result["exit_code"] == 1 and result["timeout"] is True
    elif mode == "unmonitored":
        ctx = SimpleNamespace(router=SimpleNamespace(router_workspace=router.router_workspace))
        result = await tool.execute(ctx, args)
        assert result["exit_code"] == 1 and result["timeout"] is True
        assert cleanup == ["kill", "wait"]
    else:
        handle = submit(router)
        await until(repo, lambda: bool(terminals(repo, handle)))
        row = repo.get(Handle, handle.id)
        assert (row.status, row.error, row.result) == ("failed", HandleStop.TIME_BUDGET.value, None)
