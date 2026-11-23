import asyncio
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import sys
import textwrap

from fastapi.testclient import TestClient
import pytest

from lavender.db.repository import Repository
from lavender.model import ChatResponse
from lavender.models import (
    Brief,
    Handle,
    Mandate,
    Message,
    Result,
    Run,
    SideEffect,
    Task,
    Usage,
)
from lavender.models.common import Permissions
from lavender.router.core import Router
from lavender.router.handles import HandleManager
from lavender.router.tools import Tool
from lavender.router.watchdog import HandleStop
from lavender.server import create_app
from lavender.tasks import WorkerRunner


@dataclass
class FakeClock:
    current: float = 0.0
    timers: list = field(default_factory=list)

    def time(self) -> float:
        return self.current

    def call_later(self, delay: float, callback, *args):
        handle = _FakeTimer(self.current + max(0.0, delay), callback, args)
        self.timers.append(handle)
        return handle


@dataclass
class _FakeTimer:
    when: float
    callback: object
    args: tuple
    cancelled: bool = False

    def cancel(self) -> None:
        self.cancelled = True


class ScriptedModel:
    def __init__(self, responses: list[ChatResponse] | None = None) -> None:
        self.responses = list(responses or [])
        self.requests = []

    async def chat(self, request) -> ChatResponse:
        self.requests.append(request)
        if self.responses:
            item = self.responses.pop(0)
            return item(request) if callable(item) else item
        return ChatResponse(text="done", usage=Usage(input_tokens=5, output_tokens=3, cost_usd=0.001))


def _usage_events(repo: Repository, conversation_id: str = "default"):
    return [e for e in repo.events(conversation_id=conversation_id) if e.kind == "model.usage"]


def _make_router(
    tmp_path: Path,
    model: ScriptedModel | None = None,
    *,
    stop_timeout_s: float = 2.0,
    separate_router_workspace: bool = False,
):
    from lavender.router.workspace import ensure_workspace, workspace_tools

    core_ws = tmp_path / "core_ws" if separate_router_workspace else tmp_path
    router_ws = tmp_path / "router_ws" if separate_router_workspace else None
    core_ws.mkdir(parents=True, exist_ok=True)
    if router_ws is not None:
        router_ws.mkdir(parents=True, exist_ok=True)
    repo = Repository(core_ws / "lavender.db")
    clock = FakeClock()
    scripted = model or ScriptedModel()
    router = Router(
        repo,
        scripted,
        list(workspace_tools()),
        workspace=core_ws,
        router_workspace=router_ws,
    )
    ensure_workspace(router.router_workspace)
    router.handles = HandleManager(router, clock=clock, stop_timeout_s=stop_timeout_s)
    return repo, router, scripted, clock


def _register_tool(router: Router, tool: Tool) -> None:
    router.tools[tool.name] = tool


def _receive_classified(repo: Repository, conversation_id: str, content: str, kind: str = "new_work") -> Message:
    msg, _ = repo.receive_message(conversation_id, content)
    repo.classify(msg.id, kind)
    return repo.get(Message, msg.id)


@pytest.mark.asyncio
async def test_promote_handle_success_stops_first_persists_stable_handoff_and_preserves_permissions(
    tmp_path: Path,
):
    repo, router, model, _ = _make_router(tmp_path)
    try:
        started = asyncio.Event()
        cleaned_up = asyncio.Event()
        events_order: list[str] = []

        async def run_command_impl(ctx, args):
            events_order.append("handle_started")
            ctx.activity_output("stdout", "step-1 partial line\n")
            await ctx.perform("ws_write", {"path": "notes/progress.txt", "content": "step-1 done\n"})

            class DummyProc:
                returncode = None

            async def spawn():
                return DummyProc()

            async def cleanup(proc):
                events_order.append("process_cleaned")
                proc.returncode = -15
                cleaned_up.set()

            async with ctx.owned_process(spawn, cleanup):
                started.set()
                await asyncio.Future()

        _register_tool(
            router,
            Tool(
                "run_command",
                run_command_impl,
                "Slow workspace command with local file write",
                {
                    "type": "object",
                    "properties": {
                        "argv": {"type": "array", "items": {"type": "string"}},
                        "path": {"type": "string"},
                    },
                },
                slow=True,
                read_path_arg="path",
            ),
        )
        (router.router_workspace / "notes").mkdir(parents=True, exist_ok=True)
        (router.router_workspace / "notes" / "input.txt").write_text("seed input", encoding="utf-8")

        msg = _receive_classified(repo, "default", "统计 notes/input.txt 并把进度写到 notes/progress.txt")
        handle = router.handles.submit(
            Handle(
                conversation_id="default",
                tool_name="run_command",
                arguments={"argv": ["python", "stats.py"], "path": "notes/input.txt"},
                message_ids=[msg.id],
                resource_keys=["file:notes/input.txt", "file:notes/progress.txt"],
            )
        )
        await asyncio.wait_for(started.wait(), timeout=5.0)

        # Core emits a trusted handle.promotable event for whitelisted workspace handles.
        promotable_events = [
            e for e in repo.events(conversation_id="default")
            if e.kind == "handle.promotable" and e.trust == "core"
        ]
        assert len(promotable_events) == 1
        assert promotable_events[0].payload == {
            "handle_id": handle.id,
            "tool_name": "run_command",
            "promotable": True,
            "promotable_kind": "workspace_command",
        }

        # Before clicking promote, there is NO dossier and NO SideEffect row in SQLite (B3).
        assert repo.list(Task) == []
        assert repo.list(Brief) == []
        assert repo.list(Run) == []
        assert repo.list(SideEffect) == []
        assert not [e for e in repo.events(conversation_id="default") if e.kind == "side_effects.created"]
        assert router.handles._resource_locks.owner("file:notes/input.txt") == handle.id

        model_calls_before = len(model.requests)
        usage_rows_before = len(_usage_events(repo))

        promotion = await router.promote_handle(handle.id)

        # 0 model calls during promotion; old handle stopped and cleaned up before handoff.
        assert len(model.requests) == model_calls_before == 0
        assert len(_usage_events(repo)) == usage_rows_before == 0
        assert cleaned_up.is_set()
        assert events_order == ["handle_started", "process_cleaned"]
        assert router.handles._resource_locks.owner("file:notes/input.txt") is None
        assert router.handles._resource_locks.owner("file:notes/progress.txt") is None

        assert promotion["promoted"] is True
        assert promotion["status"] == "promoted"
        task_id = promotion["task_id"]
        brief_id = promotion["brief_id"]
        run_id = promotion["run_id"]
        assert isinstance(task_id, str) and task_id
        assert promotion["handoff_path"] == f".lavender/handles/{handle.id}/handoff.json"
        assert promotion["shared_handoff_path"] == f"shared/handle-{handle.id}.json"

        # Stable on-disk handoff files exist at both workspace and task shared/ paths.
        ws_handoff = tmp_path / ".lavender" / "handles" / handle.id / "handoff.json"
        shared_handoff = tmp_path / "tasks" / task_id / "shared" / f"handle-{handle.id}.json"
        assert ws_handoff.is_file()
        assert shared_handoff.is_file()
        handoff_data = json.loads(ws_handoff.read_text(encoding="utf-8"))
        assert handoff_data == json.loads(shared_handoff.read_text(encoding="utf-8"))
        assert handoff_data["handle_id"] == handle.id
        assert handoff_data["original_quote"] == "统计 notes/input.txt 并把进度写到 notes/progress.txt"
        assert "step-1 partial line" in handoff_data["partial_output"]["stdout"]
        assert len(handoff_data["side_effects"]) == 1
        assert handoff_data["side_effects"][0]["action"] == "ws_write"
        assert handoff_data["side_effects"][0]["resource_key"] == "file:notes/progress.txt"

        # Seeded files exist in tasks/<task_id>/drafts/<run_id> matching WorkerRunner's draft layout (B2).
        assert (
            tmp_path / "tasks" / task_id / "drafts" / run_id / "notes" / "progress.txt"
        ).read_text(encoding="utf-8") == "step-1 done\n"
        assert (
            tmp_path / "tasks" / task_id / "drafts" / run_id / "notes" / "input.txt"
        ).read_text(encoding="utf-8") == "seed input"

        # Dossier rows and permissions preserve the original handle scope without model synthesis.
        task = repo.get(Task, task_id)
        brief = repo.get(Brief, brief_id)
        mandate = repo.current_mandate(task_id)
        run = repo.get(Run, run_id)
        assert task.goal == "统计 notes/input.txt 并把进度写到 notes/progress.txt"
        assert task.kind == "single_step"
        assert task.one_shot is True
        assert brief.created_by == "core"
        assert brief.permissions.actions == []
        assert brief.permissions.read_paths == ["notes/input.txt"]
        assert brief.permissions.write_paths == ["notes/progress.txt"]
        assert brief.permissions.tools == ["read_file", "list_dir", "write_file"]
        assert brief.context["handoff_path"] == f".lavender/handles/{handle.id}/handoff.json"
        assert brief.context["shared_handoff_path"] == f"shared/handle-{handle.id}.json"
        assert "step-1 partial line" in brief.context["handoff_note"]
        assert mandate is not None
        assert mandate.created_by == "user_typed"
        assert mandate.original_quote == task.goal
        assert mandate.read_paths == ["notes/input.txt"]
        assert mandate.write_paths == ["notes/progress.txt"]
        assert mandate.account_bounds == []
        assert run.status == "pending"

        # SideEffect in SQLite is committed during promote() and linked to the promoted Run.
        effects = repo.list(SideEffect, handle_id=handle.id)
        assert len(effects) == 1
        assert effects[0].run_id == run.id
        assert len([e for e in repo.events(conversation_id="default") if e.kind == "side_effects.created"]) == 1

        # Handle is cancelled and user message is covered by core notice; run_turn does NOT rerun old action.
        assert repo.get(Handle, handle.id).status == "cancelled"
        assert repo.get(Message, msg.id).state == "answered"
        await router.run_turn("default")
        assert len(model.requests) == 0
    finally:
        await router.close()
        repo.close()


@pytest.mark.asyncio
async def test_promote_handle_read_only_preserves_read_only_permissions_and_stable_path_on_duplicate_clicks(
    tmp_path: Path,
):
    repo, router, model, _ = _make_router(tmp_path)
    try:
        gate = asyncio.Event()

        async def inspect_cmd(ctx, args):
            ctx.activity_output("stdout", "scanning workspace...\n")
            gate.set()
            await asyncio.Future()

        _register_tool(
            router,
            Tool(
                "run_command",
                inspect_cmd,
                "Run workspace command",
                {"type": "object", "properties": {"argv": {"type": "array", "items": {"type": "string"}}}},
                slow=True,
            ),
        )

        msg = _receive_classified(repo, "default", "跑一下全量统计")
        handle = router.handles.submit(
            Handle(
                conversation_id="default",
                tool_name="run_command",
                arguments={"argv": ["python", "stats.py"]},
                message_ids=[msg.id],
                resource_keys=["workspace"],
            )
        )
        await asyncio.wait_for(gate.wait(), timeout=5.0)

        # Concurrent duplicate clicks must return the exact same Task and stable handoff path.
        first, second = await asyncio.gather(
            router.promote_handle(handle.id),
            router.promote_handle(handle.id),
        )
        third = await router.promote_handle(handle.id)

        assert first == second == third
        assert first["promoted"] is True
        assert first["handoff_path"] == f".lavender/handles/{handle.id}/handoff.json"
        assert len(repo.list(Task)) == 1
        brief = repo.get(Brief, first["brief_id"])
        assert brief.permissions.tools == ["read_file", "list_dir"]
        assert brief.permissions.write_paths == []
        assert brief.permissions.actions == []
        assert not model.requests
    finally:
        await router.close()
        repo.close()


@pytest.mark.asyncio
async def test_promote_lock_survives_unlock_before_queued_caller_acquires(tmp_path, monkeypatch):
    repo, router, _, _ = _make_router(tmp_path)
    release_a = asyncio.Event()
    callers = []
    try:
        a_cancelling = asyncio.Event()
        race_started = asyncio.Event()

        async def hold_until_release(ctx, args):
            race_started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                a_cancelling.set()
                await release_a.wait()
                raise

        _register_tool(
            router,
            Tool(
                "run_command",
                hold_until_release,
                "Run workspace command",
                {"type": "object", "properties": {"argv": {"type": "array", "items": {"type": "string"}}}},
                slow=True,
            ),
        )
        msg_race = _receive_classified(repo, "default", "并发测试锁引用计数")
        h_race = router.handles.submit(
            Handle(
                conversation_id="default",
                tool_name="run_command",
                arguments={"argv": ["python", "stats_race.py"]},
                message_ids=[msg_race.id],
                resource_keys=["workspace"],
            )
        )
        await asyncio.wait_for(race_started.wait(), timeout=5.0)

        task_a = asyncio.create_task(router.promote_handle(h_race.id))
        callers.append(task_a)
        await asyncio.wait_for(a_cancelling.wait(), timeout=5.0)
        locks = router.handles._promote_locks
        entry_a = locks[h_race.id]
        assert entry_a.lock.locked()

        task_b = asyncio.create_task(router.promote_handle(h_race.id))
        callers.append(task_b)
        await asyncio.sleep(0)
        assert entry_a.users == 2

        async def late_caller():
            assert not entry_a.lock.locked()
            assert locks.get(h_race.id) is entry_a
            return await router.promote_handle(h_race.id)

        release = entry_a.lock.release

        def release_with_late_caller():
            if len(callers) == 2:
                # Queue C before release wakes B, but C runs after A's finally.
                callers.append(asyncio.create_task(late_caller()))
            release()

        monkeypatch.setattr(entry_a.lock, "release", release_with_late_caller)
        release_a.set()
        res_a, res_b = await asyncio.wait_for(asyncio.gather(task_a, task_b), timeout=5.0)
        res_c = await asyncio.wait_for(callers[2], timeout=5.0)
        assert res_a == res_b == res_c and res_a["promoted"]
        assert len(repo.list(Task)) == len(repo.list(Run)) == 1
        assert sum(e.kind == "handle.promoted" for e in repo.events()) == 1
        assert locks == {}
    finally:
        release_a.set()
        for caller in callers:
            if not caller.done():
                caller.cancel()
        await asyncio.gather(*callers, return_exceptions=True)
        await router.close()
        repo.close()


@pytest.mark.asyncio
async def test_cancel_promotion_request_during_stop_settles_without_creating_task(tmp_path):
    from conftest import until

    repo, router, _, _ = _make_router(tmp_path)
    started = asyncio.Event()
    stopping = asyncio.Event()
    allow_exit = asyncio.Event()
    request = None

    async def slow_command(ctx, args):
        started.set()
        try:
            await asyncio.Future()
        finally:
            stopping.set()
            await allow_exit.wait()

    _register_tool(router, Tool("run_command", slow_command, slow=True))
    msg = _receive_classified(repo, "default", "运行本地检查")
    handle = router.handles.submit(Handle(
        conversation_id="default", tool_name="run_command", message_ids=[msg.id], resource_keys=["workspace"],
    ))
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        request = asyncio.create_task(router.promote_handle(handle.id))
        await asyncio.wait_for(stopping.wait(), timeout=5)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert repo.get(Handle, handle.id).status == "running"
        with pytest.raises(ValueError, match="still stopping"):
            await router.promote_handle(handle.id)

        allow_exit.set()
        await until(repo, lambda: repo.get(Handle, handle.id).status == "cancelled")
        assert repo.get(Message, msg.id).state == "answered"
        assert not repo.list(Task) and not repo.list(Run)
        assert not (router.workspace / ".lavender" / "handles" / handle.id).exists()
        assert not router.handles._promote_locks
    finally:
        allow_exit.set()
        if request is not None and not request.done():
            request.cancel()
            await asyncio.gather(request, return_exceptions=True)
        await router.close()
        repo.close()


@pytest.mark.asyncio
async def test_promote_handle_completion_and_cancellation_races_produce_single_result_without_rerun(
    tmp_path: Path,
):
    from conftest import until

    repo, router, model, _ = _make_router(tmp_path)
    try:
        finish_now = asyncio.Event()

        async def fast_finishing_handle(ctx, args):
            await finish_now.wait()
            return {"summary": "finished right on time"}

        _register_tool(
            router,
            Tool(
                "run_command",
                fast_finishing_handle,
                "Run workspace command",
                {"type": "object", "properties": {"argv": {"type": "array", "items": {"type": "string"}}}},
                slow=True,
            ),
        )

        # 1. Completion race: handle finishes right before promotion is called.
        msg1 = _receive_classified(repo, "default", "统计今日日志")
        h1 = router.handles.submit(
            Handle(
                conversation_id="default",
                tool_name="run_command",
                arguments={"argv": ["python", "log_count.py"]},
                message_ids=[msg1.id],
                resource_keys=["workspace"],
            )
        )
        finish_now.set()
        await until(repo, lambda: repo.get(Handle, h1.id).status == "completed")
        assert repo.get(Handle, h1.id).status == "completed"

        res = await router.promote_handle(h1.id)
        assert res["promoted"] is False
        assert res["status"] == "completed"
        assert res["task_id"] is None
        assert repo.list(Task) == []

        # Router turn answers the single handle completion; model is called once and usage is recorded once.
        model.responses.append(
            ChatResponse(
                text="日志统计已完成。",
                message_ids=[msg1.id],
                usage=Usage(input_tokens=12, output_tokens=6, cost_usd=0.002),
            )
        )
        await router.run_turn("default")
        assert len(model.requests) == 1
        assert len(_usage_events(repo)) == 1

        # 2. Completion race during stop handshake: task finishes naturally before running_task.cancel() is reached.
        in_cleanup = asyncio.Event()

        async def finish_right_before_cancel(ctx, args):
            in_cleanup.set()
            return {"summary": "completed while stopping"}

        _register_tool(
            router,
            Tool(
                "run_command",
                finish_right_before_cancel,
                "Completes on cancel",
                {"type": "object", "properties": {}},
                slow=True,
            ),
        )
        msg2 = _receive_classified(repo, "default", "检查缓存体积")
        h2 = router.handles.submit(
            Handle(
                conversation_id="default",
                tool_name="run_command",
                arguments={"argv": ["python", "cache.py"]},
                message_ids=[msg2.id],
                resource_keys=["workspace"],
            )
        )
        await asyncio.wait_for(in_cleanup.wait(), timeout=5.0)
        res2 = await router.promote_handle(h2.id)
        assert res2["promoted"] is False
        assert res2["status"] == "completed"
        assert res2["task_id"] is None
        assert repo.get(Handle, h2.id).status == "completed"
        assert repo.list(Task) == []

        # Answer h2 completion so msg2 is settled before testing subtest 3.
        model.responses.append(
            ChatResponse(
                text="缓存检查已完成。",
                message_ids=[msg2.id],
                usage=Usage(input_tokens=10, output_tokens=5, cost_usd=0.001),
            )
        )
        await router.run_turn("default")
        assert repo.get(Message, msg2.id).state == "answered"

        # 3. Cancellation race: handle already cancelled before promotion is requested.
        msg3 = _receive_classified(repo, "default", "跑另一个检查")
        h3 = Handle(
            conversation_id="default",
            tool_name="run_command",
            arguments={"argv": ["python", "-V"]},
            message_ids=[msg3.id],
            resource_keys=["workspace"],
        )
        repo.start_handle(h3)
        repo.transition_handle(h3.id, "cancelled", error="Core is shutting down")

        with pytest.raises(ValueError, match="already cancelled"):
            await router.promote_handle(h3.id)
        assert repo.list(Task) == []
    finally:
        await router.close()
        repo.close()


@pytest.mark.asyncio
async def test_unpromoted_handles_preserve_original_side_effect_and_cancelled_behavior(
    tmp_path: Path,
):
    from conftest import until

    repo, router, model, _ = _make_router(tmp_path)
    try:
        # 1. An unpromoted handle that performs ws_write and completes normally must NOT write SideEffect rows
        # or emit side_effects.created events to SQLite (B3).
        async def normal_cmd(ctx, args):
            await ctx.perform("ws_write", {"path": "out.txt", "content": "hello\n"})
            return {"exit_code": 0}

        _register_tool(
            router,
            Tool(
                "run_command",
                normal_cmd,
                "Normal workspace command",
                {"type": "object", "properties": {"argv": {"type": "array", "items": {"type": "string"}}}},
                slow=True,
            ),
        )
        msg1 = _receive_classified(repo, "default", "写一个普通文件")
        h1 = router.handles.submit(
            Handle(
                conversation_id="default",
                tool_name="run_command",
                arguments={"argv": ["python", "-c", "pass"]},
                message_ids=[msg1.id],
                resource_keys=["workspace"],
            )
        )
        await until(repo, lambda: repo.get(Handle, h1.id).status == "completed")
        assert repo.list(SideEffect) == []
        assert not [e for e in repo.events(conversation_id="default") if e.kind == "side_effects.created"]

        model.responses.append(ChatResponse(text="写好了。", message_ids=[msg1.id]))
        await router.run_turn("default")
        assert repo.get(Message, msg1.id).state == "answered"

        # 2. An ordinary handle cancelled with HandleStop.CANCELLED (e.g. during close/shutdown, not promoted)
        # is NOT intercepted by notify_stopped, preserving original Router continuation behavior (B3).
        msg2 = _receive_classified(repo, "default", "普通停机取消句柄")
        h2 = repo.start_handle(
            Handle(
                conversation_id="default",
                tool_name="run_command",
                arguments={"argv": ["python", "-V"]},
                message_ids=[msg2.id],
                resource_keys=["workspace"],
            )
        )
        repo.transition_handle(h2.id, "cancelled", error=HandleStop.CANCELLED.value)
        completions = repo.pending_completions("default")
        assert any(e.kind == "handle.cancelled" and e.payload.get("id") == h2.id for e in completions)
        assert router.handles.notify_stopped(completions) == set()
        assert repo.get(Message, msg2.id).state == "open"
    finally:
        await router.close()
        repo.close()


@pytest.mark.asyncio
async def test_promote_handle_rejects_non_whitelisted_tools_missing_quote_unsafe_types_and_unconfirmed_external(
    tmp_path: Path,
):
    repo, router, model, _ = _make_router(tmp_path, stop_timeout_s=0.05)
    try:
        started_handles: dict[str, asyncio.Event] = {}

        async def wait_forever(ctx, args):
            ev = started_handles.get(ctx.handle_id)
            if ev is not None:
                ev.set()
            await asyncio.Future()

        _register_tool(
            router,
            Tool(
                "run_command",
                wait_forever,
                "Run workspace command",
                {"type": "object", "properties": {"argv": {"type": "array", "items": {"type": "string"}}}},
                slow=True,
            ),
        )
        _register_tool(
            router,
            Tool(
                "custom_slow_tool",
                wait_forever,
                "Non-whitelisted custom slow tool",
                {"type": "object", "properties": {}},
                slow=True,
            ),
        )
        _register_tool(
            router,
            Tool(
                "send_mail",
                wait_forever,
                "Outbound mail tool",
                {"type": "object", "properties": {}},
                slow=True,
                action_tiers=frozenset({"send"}),
                network=True,
            ),
        )

        # 0. Non-whitelisted custom slow tool -> rejected by single-type strict whitelist (B1 / N5.6),
        # and does NOT emit a handle.promotable event.
        msg_custom = _receive_classified(repo, "default", "运行自定义慢工具")
        h_custom = Handle(
            conversation_id="default",
            tool_name="custom_slow_tool",
            arguments={"foo": "bar"},
            message_ids=[msg_custom.id],
            resource_keys=["workspace"],
        )
        ev_custom = started_handles[h_custom.id] = asyncio.Event()
        router.handles.submit(h_custom)
        await asyncio.wait_for(ev_custom.wait(), timeout=5.0)
        assert not [
            e for e in repo.events(conversation_id="default")
            if e.kind == "handle.promotable" and e.payload.get("handle_id") == h_custom.id
        ]
        with pytest.raises(ValueError, match="whitelist"):
            await router.promote_handle(h_custom.id)

        # 1. Missing user_typed source message -> rejected.
        h_no_quote = Handle(
            conversation_id="default",
            tool_name="run_command",
            arguments={"argv": ["python", "a.py"]},
            message_ids=[],
            resource_keys=[],
        )
        ev1 = started_handles[h_no_quote.id] = asyncio.Event()
        router.handles.submit(h_no_quote)
        await asyncio.wait_for(ev1.wait(), timeout=5.0)
        with pytest.raises(ValueError, match="user_typed"):
            await router.promote_handle(h_no_quote.id)

        # 2. Unsupported handle type / outbound action_tiers / account resource key -> rejected.
        blocker = Handle(
            conversation_id="default",
            tool_name="run_command",
            arguments={"argv": ["python", "hold.py"]},
            message_ids=[],
            resource_keys=["account:mail"],
        )
        ev_block = started_handles[blocker.id] = asyncio.Event()
        router.handles.submit(blocker)
        await asyncio.wait_for(ev_block.wait(), timeout=5.0)

        msg_mail = _receive_classified(repo, "default", "发邮件给团队")
        h_mail = router.handles.submit(
            Handle(
                conversation_id="default",
                tool_name="send_mail",
                arguments={},
                message_ids=[msg_mail.id],
                resource_keys=["account:mail"],
            )
        )
        with pytest.raises(ValueError, match="whitelist|non-replayable|not promotable"):
            await router.promote_handle(h_mail.id)

        # 3. Handle with unconfirmed side effect in SQLite -> rejected.
        msg_unconfirmed = _receive_classified(repo, "default", "同步本地报告")
        h_unconfirmed = Handle(
            conversation_id="default",
            tool_name="run_command",
            arguments={"argv": ["python", "sync.py"]},
            message_ids=[msg_unconfirmed.id],
            resource_keys=["file:report.txt"],
        )
        ev3 = started_handles[h_unconfirmed.id] = asyncio.Event()
        router.handles.submit(h_unconfirmed)
        await asyncio.wait_for(ev3.wait(), timeout=5.0)
        repo.add(
            SideEffect(
                conversation_id="default",
                handle_id=h_unconfirmed.id,
                action="external_webhook",
                resource_key="file:report.txt",
                details={"confirmed": False, "status": "in_flight"},
            )
        )
        with pytest.raises(ValueError, match="unconfirmed"):
            await router.promote_handle(h_unconfirmed.id)

        # 4. Handle whose external process exit is unconfirmed on cleanup (returncode remains None) -> rejected.
        proc_started = asyncio.Event()

        async def unconfirmed_proc_tool(ctx, args):
            class ZombieProc:
                returncode = None

            async def spawn():
                return ZombieProc()

            async def cleanup(proc):
                # Leaves proc.returncode as None (unconfirmed termination).
                pass

            async with ctx.owned_process(spawn, cleanup):
                proc_started.set()
                await asyncio.Future()

        _register_tool(
            router,
            Tool(
                "run_command",
                unconfirmed_proc_tool,
                "Spawns process that fails termination confirmation",
                {"type": "object", "properties": {}},
                slow=True,
            ),
        )
        msg_zombie = _receive_classified(repo, "default", "运行外部脚本")
        h_zombie = router.handles.submit(
            Handle(
                conversation_id="default",
                tool_name="run_command",
                arguments={"argv": ["python", "zombie.py"]},
                message_ids=[msg_zombie.id],
                resource_keys=["file:zombie.txt"],
            )
        )
        await asyncio.wait_for(proc_started.wait(), timeout=5.0)
        with pytest.raises(ValueError, match="unconfirmed"):
            await router.promote_handle(h_zombie.id)

        assert repo.list(Task) == []
        assert len(model.requests) == 0
    finally:
        await router.close()
        repo.close()


@pytest.mark.asyncio
async def test_promote_handle_separate_router_workspace_and_fake_worker_continues_from_drafts_and_shared(
    tmp_path: Path,
):
    """B2 / N5.1: When workspace != router_workspace and handle is submitted with router.resource_keys(),
    promote() resolves file: keys against router_workspace, seeds drafts/<run_id>/<rel>, and a fake Worker
    executed by WorkerRunner reads both shared/handle-<id>.json and the seeded file in drafts/<run_id>."""
    repo, router, model, _ = _make_router(tmp_path, separate_router_workspace=True)
    try:
        assert router.workspace != router.router_workspace
        started = asyncio.Event()

        async def slow_cmd(ctx, args):
            ctx.activity_output("stdout", "partial progress line 1\n")
            await ctx.perform("ws_write", {"path": "sub/partial.txt", "content": "already-written\n"})
            started.set()
            await asyncio.Future()

        tool = Tool(
            "run_command",
            slow_cmd,
            "Slow workspace command",
            {
                "type": "object",
                "properties": {
                    "argv": {"type": "array", "items": {"type": "string"}},
                    "path": {"type": "string"},
                },
            },
            slow=True,
            read_path_arg="path",
        )
        _register_tool(router, tool)

        (router.router_workspace / "sub").mkdir(parents=True, exist_ok=True)
        (router.router_workspace / "sub" / "input.txt").write_text("router-ws-input\n", encoding="utf-8")

        msg = _receive_classified(repo, "default", "读取 sub/input.txt 并续写 sub/partial.txt")
        call_args = {"argv": ["python", "job.py"], "path": "sub/input.txt"}
        # Submit using router.resource_keys(tool, call_args) just like Router._act does!
        computed_keys = router.resource_keys(tool, call_args)
        handle = router.handles.submit(
            Handle(
                conversation_id="default",
                tool_name="run_command",
                arguments=call_args,
                message_ids=[msg.id],
                resource_keys=computed_keys,
            )
        )
        await asyncio.wait_for(started.wait(), timeout=5.0)

        promotion = await router.promote_handle(handle.id)
        assert promotion["promoted"] is True
        task_id = promotion["task_id"]
        run_id = promotion["run_id"]

        # Both core_workspace and router_workspace have the handoff record, and drafts/<run_id> has seeded files.
        assert (router.workspace / ".lavender" / "handles" / handle.id / "handoff.json").is_file()
        assert (router.router_workspace / ".lavender" / "handles" / handle.id / "handoff.json").is_file()
        draft_partial = router.workspace / "tasks" / task_id / "drafts" / run_id / "sub" / "partial.txt"
        draft_input = router.workspace / "tasks" / task_id / "drafts" / run_id / "sub" / "input.txt"
        assert draft_partial.is_file() and draft_partial.read_text(encoding="utf-8") == "already-written\n"
        assert draft_input.is_file() and draft_input.read_text(encoding="utf-8") == "router-ws-input\n"
        # N2: Task-root baseline is also seeded so any subsequent retry Run inherits the stopped handle's files via _seed_draft_from_task.
        task_root_partial = router.workspace / "tasks" / task_id / "sub" / "partial.txt"
        task_root_input = router.workspace / "tasks" / task_id / "sub" / "input.txt"
        assert task_root_partial.is_file() and task_root_partial.read_text(encoding="utf-8") == "already-written\n"
        assert task_root_input.is_file() and task_root_input.read_text(encoding="utf-8") == "router-ws-input\n"
        for core_only in ("tasks/other-task/a.txt", "sub/input.txt"):
            with pytest.raises(ValueError, match="escapes the Router workspace"):
                router.handles._resolve_file_resource_rel(str(router.workspace / core_only))

        # Now run a fake Worker via WorkerRunner to verify it sees the seeded draft files and shared handoff JSON.
        worker_script = tmp_path / "fake_worker.py"
        worker_script.write_text(
            textwrap.dedent(
                """
                import json, pathlib, sys
                ticket = json.load(open(sys.argv[1], encoding="utf-8"))
                shared_dir = pathlib.Path(ticket["context"]["shared"]["path"])
                shared_rel = pathlib.Path(ticket["context"]["shared_handoff_path"]).name
                handoff = json.loads((shared_dir / shared_rel).read_text(encoding="utf-8"))
                existing_partial = pathlib.Path("sub/partial.txt").read_text(encoding="utf-8")
                existing_input = pathlib.Path("sub/input.txt").read_text(encoding="utf-8")
                assert handoff["partial_output"]["stdout"].startswith("partial progress line 1")
                assert existing_partial == "already-written\\n"
                assert existing_input == "router-ws-input\\n"
                pathlib.Path("sub/partial.txt").write_text(
                    existing_partial + "continued-by-worker\\n", encoding="utf-8"
                )
                print(json.dumps({
                    "type": "report",
                    "status": "delivered",
                    "summary": "continued from handoff without replaying step 1",
                    "artifacts": ["sub/partial.txt"],
                }), flush=True)
                """
            ),
            encoding="utf-8",
        )
        runner = WorkerRunner(repo, router.workspace, worker_argv=[sys.executable, str(worker_script)])
        run = repo.get(Run, run_id)
        task = repo.get(Task, task_id)
        retry_draft = runner.draft_dir(task, Run(task_id=task.id, brief_id=run.brief_id, retry_count=1))
        runner._seed_draft_from_task(task, retry_draft)
        assert (retry_draft / "sub" / "partial.txt").read_bytes() == draft_partial.read_bytes()
        assert (retry_draft / "sub" / "input.txt").read_bytes() == draft_input.read_bytes()
        await runner.run(run)

        assert repo.get(Run, run_id).status == "delivered"
        assert repo.get(Task, task_id).status == "completed"
        assert draft_partial.read_text(encoding="utf-8") == "already-written\ncontinued-by-worker\n"
        promoted_artifact = router.workspace / "tasks" / task_id / "shared" / "sub" / "partial.txt"
        assert promoted_artifact.read_text(encoding="utf-8") == "already-written\ncontinued-by-worker\n"
        results = repo.list(Result, task_id=task_id)
        assert len(results) == 1
        assert results[0].summary == "continued from handoff without replaying step 1"
    finally:
        await router.close()
        repo.close()


@pytest.mark.asyncio
async def test_promote_handle_rolls_back_files_and_settles_handle_when_step4_or_step5_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """B4 / N5.2: If step 4 (_seed_promoted_task_files) or step 5 (DB transaction) raises an error,
    created handoff.json and task directories are cleaned up, and the handle is transitioned to
    cancelled with its user message answered in a single transaction."""
    repo, router, _, _ = _make_router(tmp_path, separate_router_workspace=True)
    try:
        started1 = asyncio.Event()
        started2 = asyncio.Event()

        async def slow_cmd(ctx, args):
            if args.get("step") == 1:
                started1.set()
            else:
                started2.set()
            await asyncio.Future()

        _register_tool(
            router,
            Tool(
                "run_command",
                slow_cmd,
                "Slow command",
                {"type": "object", "properties": {"argv": {"type": "array", "items": {"type": "string"}}}},
                slow=True,
            ),
        )

        # Case 1: Fault in step 4 (_seed_promoted_task_files)
        msg1 = _receive_classified(repo, "default", "测试步骤四失败回滚")
        h1 = router.handles.submit(
            Handle(
                conversation_id="default",
                tool_name="run_command",
                arguments={"argv": ["python", "step4.py"], "step": 1},
                message_ids=[msg1.id],
                resource_keys=["workspace"],
            )
        )
        await asyncio.wait_for(started1.wait(), timeout=5.0)

        def boom_seed(*args, **kwargs):
            raise OSError("disk full while seeding draft")

        with monkeypatch.context() as m:
            m.setattr(router.handles, "_seed_promoted_task_files", boom_seed)
            with pytest.raises(OSError, match="disk full"):
                await router.promote_handle(h1.id)

        assert not (router.workspace / ".lavender" / "handles" / h1.id).exists()
        assert not (router.router_workspace / ".lavender" / "handles" / h1.id).exists()
        assert repo.list(Task) == []
        assert repo.get(Handle, h1.id).status == "cancelled"
        assert repo.get(Message, msg1.id).state == "answered"

        # Case 2: Fault in step 5 (DB _insert_mandate failure inside transaction)
        msg2 = _receive_classified(repo, "default", "测试步骤五数据库异常回滚")
        h2 = router.handles.submit(
            Handle(
                conversation_id="default",
                tool_name="run_command",
                arguments={"argv": ["python", "step5.py"], "step": 2},
                message_ids=[msg2.id],
                resource_keys=["workspace"],
            )
        )
        await asyncio.wait_for(started2.wait(), timeout=5.0)

        def boom_mandate(*args, **kwargs):
            raise RuntimeError("simulated db mandate insert error")

        with monkeypatch.context() as m:
            m.setattr(repo, "_insert_mandate", boom_mandate)
            with pytest.raises(RuntimeError, match="simulated db mandate insert error"):
                await router.promote_handle(h2.id)

        assert not (router.workspace / ".lavender" / "handles" / h2.id).exists()
        assert not (router.router_workspace / ".lavender" / "handles" / h2.id).exists()
        tasks_dir = router.workspace / "tasks"
        assert not tasks_dir.exists() or list(tasks_dir.iterdir()) == []
        assert repo.list(Task) == []
        assert repo.list(Brief) == []
        assert repo.list(Run) == []
        assert repo.get(Handle, h2.id).status == "cancelled"
        assert repo.get(Message, msg2.id).state == "answered"
    finally:
        await router.close()
        repo.close()


@pytest.mark.asyncio
async def test_promote_handle_rejects_internal_paths_traversal_and_hardlinked_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """B5 / N5.3 / N6: Reject unsafe handle.id ('../evil'), internal paths (.lavender/..., shared/...),
    traversal (..), symlink/reparse files, and hardlinked workspace files (st_nlink > 1)."""
    from lavender.router.handles import _validate_handle_id

    repo, router, _, _ = _make_router(tmp_path)
    try:
        events: dict[str, asyncio.Event] = {}

        async def hold_cmd(ctx, args):
            ev = events.get(ctx.handle_id)
            if ev is not None:
                ev.set()
            await asyncio.Future()

        _register_tool(
            router,
            Tool(
                "run_command",
                hold_cmd,
                "Slow command",
                {"type": "object", "properties": {"argv": {"type": "array", "items": {"type": "string"}}}},
                slow=True,
            ),
        )

        # 0. Unsafe handle.id ("../evil") -> rejected by _validate_handle_id before any path resolution.
        with pytest.raises(ValueError, match="Unsafe handle id"):
            _validate_handle_id("../evil")
        msg0 = _receive_classified(repo, "default", "尝试非法句柄ID")
        h_evil_id = Handle(
            id="../evil",
            conversation_id="default",
            tool_name="run_command",
            arguments={"argv": ["python", "a.py"]},
            message_ids=[msg0.id],
            resource_keys=[],
        )
        ev0 = events[h_evil_id.id] = asyncio.Event()
        router.handles.submit(h_evil_id)
        await asyncio.wait_for(ev0.wait(), timeout=5.0)
        with pytest.raises(ValueError, match="Unsafe handle id"):
            await router.promote_handle(h_evil_id.id)

        # 1. Internal path (.lavender/secret.json) in resource_keys -> rejected.
        msg1 = _receive_classified(repo, "default", "尝试携带内部目录")
        h_internal = Handle(
            conversation_id="default",
            tool_name="run_command",
            arguments={"argv": ["python", "a.py"]},
            message_ids=[msg1.id],
            resource_keys=["file:.lavender/secret.json"],
        )
        ev1 = events[h_internal.id] = asyncio.Event()
        router.handles.submit(h_internal)
        await asyncio.wait_for(ev1.wait(), timeout=5.0)
        with pytest.raises(ValueError, match="internal task path refused"):
            await router.promote_handle(h_internal.id)

        # 2. Path traversal (../escape.txt) in resource_keys -> rejected.
        msg2 = _receive_classified(repo, "default", "尝试路径穿越")
        h_trav = Handle(
            conversation_id="default",
            tool_name="run_command",
            arguments={"argv": ["python", "a.py"]},
            message_ids=[msg2.id],
            resource_keys=["file:../escape.txt"],
        )
        ev2 = events[h_trav.id] = asyncio.Event()
        router.handles.submit(h_trav)
        await asyncio.wait_for(ev2.wait(), timeout=5.0)
        with pytest.raises(ValueError, match=r"escapes|traversal|\.\."):
            await router.promote_handle(h_trav.id)

        # 3. Hardlinked workspace file (st_nlink > 1) -> rejected during seeding and rolled back cleanly.
        src_file = router.router_workspace / "linked.txt"
        link_peer = router.router_workspace / "linked_peer.txt"
        src_file.write_text("sensitive hardlink target", encoding="utf-8")
        os.link(src_file, link_peer)
        assert src_file.lstat().st_nlink == 2

        msg3 = _receive_classified(repo, "default", "尝试拷贝硬链接文件")
        h_hardlink = Handle(
            conversation_id="default",
            tool_name="run_command",
            arguments={"argv": ["python", "a.py"]},
            message_ids=[msg3.id],
            resource_keys=["file:linked.txt"],
        )
        ev3 = events[h_hardlink.id] = asyncio.Event()
        router.handles.submit(h_hardlink)
        await asyncio.wait_for(ev3.wait(), timeout=5.0)
        with pytest.raises(ValueError, match="linked or non-regular"):
            await router.promote_handle(h_hardlink.id)
        assert repo.list(Task) == []
        assert repo.get(Handle, h_hardlink.id).status == "cancelled"
        assert repo.get(Message, msg3.id).state == "answered"

        # 4. Symlink / reparse point workspace file -> rejected during path check / seeding and rolled back cleanly.
        sym_target = tmp_path / "outside_secret.txt"
        sym_target.write_text("outside secret", encoding="utf-8")
        sym_path = router.router_workspace / "symlinked.txt"
        created_native_symlink = False
        try:
            os.symlink(sym_target, sym_path)
            created_native_symlink = True
        except OSError:
            sym_path.write_text("fallback file simulating symlink via is_symlink", encoding="utf-8")

        msg4 = _receive_classified(repo, "default", "尝试拷贝符号链接文件")
        h_sym = Handle(
            conversation_id="default",
            tool_name="run_command",
            arguments={"argv": ["python", "a.py"]},
            message_ids=[msg4.id],
            resource_keys=[f"file:{sym_path}"],
        )
        ev4 = events[h_sym.id] = asyncio.Event()
        router.handles.submit(h_sym)
        await asyncio.wait_for(ev4.wait(), timeout=5.0)
        if created_native_symlink:
            with pytest.raises(ValueError, match=r"symbolic link|linked|symlink|reparse|escapes"):
                await router.promote_handle(h_sym.id)
        else:
            orig_is_symlink = Path.is_symlink

            def fake_is_symlink(self_path: Path) -> bool:
                if self_path.name == "symlinked.txt":
                    return True
                return orig_is_symlink(self_path)

            with monkeypatch.context() as m:
                m.setattr(Path, "is_symlink", fake_is_symlink)
                with pytest.raises(ValueError, match=r"symbolic link|linked|symlink|reparse|escapes"):
                    await router.promote_handle(h_sym.id)
        assert repo.list(Task) == []
    finally:
        await router.close()
        repo.close()


@pytest.mark.asyncio
async def test_promote_handle_respects_write_approve_and_deny_security_policies_and_redacts_secrets(
    tmp_path: Path,
):
    """B7 / R2-B3: Security policy decisions ('auto', 'log', 'approve', 'deny') for BOTH 'write' and 'overwrite'
    are enforced, protected paths (SOUL.md*, memory/**, security-policy.json, *.db, etc.) are never granted
    write permissions or seeded into drafts, Mandate.write_paths and proposed_write_paths remain empty on
    read-only downgrade, and secrets are redacted."""
    repo, router, _, _ = _make_router(tmp_path)
    try:
        events: dict[str, asyncio.Event] = {}

        async def write_cmd(ctx, args):
            secret = "sk-ant-api03-SuperSecretTokenValue1234567890ABCD"
            ctx.activity_output("stdout", f"using token {secret}\n")
            target_rel = args.get("target", "notes/out.txt")
            if args.get("mode") == "overwrite_approve":
                await ctx.perform("ws_edit", {"path": target_rel, "old": "original", "new": "partial"})
            elif not args.get("skip_write"):
                await ctx.perform("ws_write", {"path": target_rel, "content": "partial\n"})
            ev = events.get(ctx.handle_id)
            if ev is not None:
                ev.set()
            await asyncio.Future()

        _register_tool(
            router,
            Tool(
                "run_command",
                write_cmd,
                "Slow command",
                {"type": "object", "properties": {"argv": {"type": "array", "items": {"type": "string"}}}},
                slow=True,
            ),
        )

        # 1. Under write="approve", promotion succeeds as read-only (does NOT grant write_file or write_paths,
        # and Mandate.write_paths / Mandate.proposed_write_paths are both empty), and redacts secrets.
        msg1 = _receive_classified(repo, "default", "在审批策略下升档")
        h1 = Handle(
            conversation_id="default",
            tool_name="run_command",
            arguments={
                "argv": ["python", "run.py", "--api-key=sk-proj-SecretKey12345678901234567890"],
                "mode": "approve",
                "target": "notes/out1.txt",
            },
            message_ids=[msg1.id],
            resource_keys=["file:notes/out1.txt"],
        )
        ev1 = events[h1.id] = asyncio.Event()
        router.handles.submit(h1)
        await asyncio.wait_for(ev1.wait(), timeout=5.0)
        router.security.policy["actions"]["write"] = "approve"

        res = await router.promote_handle(h1.id)
        assert res["promoted"] is True
        brief = repo.get(Brief, res["brief_id"])
        assert "write_file" not in brief.permissions.tools
        assert brief.permissions.tools == ["read_file", "list_dir"]
        assert brief.permissions.write_paths == []
        assert "notes/out1.txt" in brief.permissions.read_paths
        mandate1 = repo.current_mandate(res["task_id"])
        assert mandate1 is not None
        assert mandate1.write_paths == []
        assert mandate1.proposed_write_paths == []

        handoff_text = (tmp_path / res["handoff_path"]).read_text(encoding="utf-8")
        assert "SuperSecretTokenValue" not in handoff_text
        assert "SecretKey1234567890" not in handoff_text
        assert "SuperSecretTokenValue" not in json.dumps(brief.context, ensure_ascii=False)

        # 2. Under write="deny", a handle that performed a write side effect is rejected from promotion.
        router.security.policy["actions"]["write"] = "log"
        msg2 = _receive_classified(repo, "default", "在拒绝写策略下升档")
        h2 = Handle(
            conversation_id="default",
            tool_name="run_command",
            arguments={"argv": ["python", "run.py"], "mode": "deny", "target": "notes/out2.txt"},
            message_ids=[msg2.id],
            resource_keys=["file:notes/out2.txt"],
        )
        ev2 = events[h2.id] = asyncio.Event()
        router.handles.submit(h2)
        await asyncio.wait_for(ev2.wait(), timeout=5.0)
        router.security.policy["actions"]["write"] = "deny"
        with pytest.raises(ValueError, match="denied"):
            await router.promote_handle(h2.id)

        # 3. Under overwrite="approve" (with write="auto"), promotion also downgrades to read-only (R2-B3).
        router.security.policy["actions"]["write"] = "auto"
        router.security.policy["actions"]["overwrite"] = "log"
        msg3 = _receive_classified(repo, "default", "在覆盖审批策略下升档")
        h3 = Handle(
            conversation_id="default",
            tool_name="run_command",
            arguments={"argv": ["python", "run.py"], "mode": "overwrite_approve", "target": "notes/out3.txt"},
            message_ids=[msg3.id],
            resource_keys=["file:notes/out3.txt"],
        )
        (router.router_workspace / "notes" / "out3.txt").write_text("original\n", encoding="utf-8")
        ev3 = events[h3.id] = asyncio.Event()
        router.handles.submit(h3)
        await asyncio.wait_for(ev3.wait(), timeout=5.0)
        router.security.policy["actions"]["overwrite"] = "approve"

        res3 = await router.promote_handle(h3.id)
        assert res3["promoted"] is True
        brief3 = repo.get(Brief, res3["brief_id"])
        assert "write_file" not in brief3.permissions.tools
        assert brief3.permissions.write_paths == []
        mandate3 = repo.current_mandate(res3["task_id"])
        assert mandate3 is not None
        assert mandate3.write_paths == []
        assert mandate3.proposed_write_paths == []

        # 4. Under overwrite="deny", promoting a handle with write side effects is rejected (R2-B3).
        router.security.policy["actions"]["overwrite"] = "log"
        msg4 = _receive_classified(repo, "default", "在覆盖拒绝策略下升档")
        h4 = Handle(
            conversation_id="default",
            tool_name="run_command",
            arguments={"argv": ["python", "run.py"], "mode": "overwrite_deny", "target": "notes/out4.txt"},
            message_ids=[msg4.id],
            resource_keys=["file:notes/out4.txt"],
        )
        (router.router_workspace / "notes" / "out4.txt").write_text("original\n", encoding="utf-8")
        ev4 = events[h4.id] = asyncio.Event()
        router.handles.submit(h4)
        await asyncio.wait_for(ev4.wait(), timeout=5.0)
        router.security.policy["actions"]["overwrite"] = "deny"
        with pytest.raises(ValueError, match="denied"):
            await router.promote_handle(h4.id)
        router.security.policy["actions"]["overwrite"] = "log"

        # 5. Protected paths (SOUL.md, security-policy.json, memory/a.md, state.db) never emit handle.promotable,
        # are never copied into drafts, and are rejected if promote_handle is called (R2-B3).
        for protected_rel in ("SOUL.md.bak", "security-policy.json", "memory/a.md", "state.db", ".git/config"):
            p_file = router.router_workspace / protected_rel
            p_file.parent.mkdir(parents=True, exist_ok=True)
            p_file.write_text("protected content\n", encoding="utf-8")

            msg_p = _receive_classified(repo, "default", f"尝试触碰受保护路径 {protected_rel}")
            h_p = Handle(
                conversation_id="default",
                tool_name="run_command",
                arguments={"argv": ["python", "run.py"], "skip_write": True},
                message_ids=[msg_p.id],
                resource_keys=[f"file:{protected_rel}"],
            )
            ev_p = events[h_p.id] = asyncio.Event()
            router.handles.submit(h_p)
            await asyncio.wait_for(ev_p.wait(), timeout=5.0)
            assert not [
                e for e in repo.events(conversation_id="default")
                if e.kind == "handle.promotable" and e.payload.get("handle_id") == h_p.id
            ]
            with pytest.raises(ValueError, match="protected"):
                await router.promote_handle(h_p.id)
    finally:
        await router.close()
        repo.close()


@pytest.mark.parametrize("rel", ["SOUL.md.bak", "memory/a.md", "security-policy.json", "state.db", ".git/config"])
@pytest.mark.asyncio
async def test_promoted_draft_seed_independently_refuses_protected_files(tmp_path, rel):
    repo, router, _, _ = _make_router(tmp_path, separate_router_workspace=True)
    try:
        source = router.router_workspace / rel
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("protected", encoding="utf-8")
        task = Task(conversation_id="default", goal="Test draft seeding")
        run = Run(task_id=task.id, brief_id="fixture-brief")
        handle = Handle(conversation_id="default", tool_name="run_command")
        # Exercise the copy boundary directly; earlier authorization is deliberately not called.
        with pytest.raises(ValueError, match="Refusing to seed protected workspace file"):
            router.handles._seed_promoted_task_files(
                task, run, handle, {}, Permissions(read_paths=[rel]), [],
            )
        task_root = router.workspace / "tasks" / task.id
        assert not (task_root / rel).exists()
        assert not (task_root / "drafts" / run.id / rel).exists()
        assert source.read_text(encoding="utf-8") == "protected"
    finally:
        await router.close()
        repo.close()


def test_server_promote_handle_endpoint_enforces_local_user_conversation_ownership_and_inbox_side_effects(
    tmp_path: Path,
):
    """B6 / R2-B1 / N5.4: Unscoped POST /handles/{id}/promote is removed (404), scoped endpoint enforces
    _require_local_user (403 on untrusted Origin/Host), checks conversation ownership (409 on mismatched
    conversation_id), requires non-empty conversation_id in HandleManager.promote, and links SideEffect to Run."""
    import threading
    from lavender.model import FakeModelClient, ToolCall

    entered = threading.Event()
    model = FakeModelClient([
        ChatResponse(
            text="好，我先跑一下。",
            tool_calls=[ToolCall(name="run_command", arguments={"argv": ["pytest", "-q"]})],
        ),
    ])
    app = create_app(tmp_path / "server.db", model, workspace=tmp_path / "ws")
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50321)) as client:
        repo: Repository = app.state.repo
        router: Router = app.state.router
        # Pause scheduler background polling so the promoted pending Run stays deterministic for inspection.
        client.portal.call(app.state.scheduler.close)

        async def slow_hold(ctx, args):
            ctx.activity_output("stdout", "server handle output\n")
            await ctx.perform("ws_write", {"path": "bench.log", "content": "partial benchmark\n"})
            entered.set()
            await asyncio.Future()

        _register_tool(
            router,
            Tool(
                "run_command",
                slow_hold,
                "Slow command",
                {"type": "object", "properties": {"argv": {"type": "array", "items": {"type": "string"}}}},
                slow=True,
            ),
        )

        # 403 for non-local Origin, untrusted Host header, or non-loopback peer (B6 / N5.4)
        forged_origin = client.post(
            "/conversations/default/handles/any-id/promote",
            headers={"Origin": "https://evil.example"},
        )
        assert forged_origin.status_code == 403
        forged_host = client.post(
            "/conversations/default/handles/any-id/promote",
            headers={"Host": "evil.example"},
        )
        assert forged_host.status_code == 403
        remote_peer = TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.99", 50322))
        try:
            assert remote_peer.post("/conversations/default/handles/any-id/promote").status_code == 403
        finally:
            remote_peer.close()

        # 404 for unknown handle from trusted local request
        assert client.post("/conversations/default/handles/nonexistent/promote").status_code == 404

        post_res = client.post(
            "/messages",
            json={"conversation_id": "default", "content": "在后台跑完整的基准测试"},
        )
        assert post_res.status_code == 202
        assert entered.wait(timeout=5.0)

        handles = client.portal.call(lambda: repo.list(Handle, conversation_id="default"))
        assert len(handles) == 1
        handle = handles[0]

        # R2-B1: Legacy unscoped route POST /handles/{handle_id}/promote is removed (404),
        # and HandleManager.promote requires a non-empty conversation_id.
        assert client.post(f"/handles/{handle.id}/promote").status_code == 404
        assert client.post(f"/handles/{handle.id}/promote", params={"conversation_id": "default"}).status_code == 404
        with pytest.raises(ValueError, match="conversation_id is required"):
            client.portal.call(lambda: router.promote_handle(handle.id, conversation_id=""))

        # 409 when promoting via another conversation's path (cross-conversation ownership check, B6 / R2-B1)
        cross_conv = client.post(f"/conversations/other-conv/handles/{handle.id}/promote")
        assert cross_conv.status_code == 409
        assert "does not belong to conversation" in cross_conv.json()["detail"]
        assert client.portal.call(lambda: repo.get(Handle, handle.id).status) == "running"
        assert not client.portal.call(lambda: repo.list(Task))

        resp = client.post(f"/conversations/default/handles/{handle.id}/promote")
        assert resp.status_code == 200
        body = resp.json()
        assert body["promoted"] is True
        assert body["status"] == "promoted"
        assert body["task"]["id"] == body["task_id"]
        assert body["handoff_path"] == f".lavender/handles/{handle.id}/handoff.json"

        # Repeated POST is idempotent and returns the same Task.
        resp2 = client.post(f"/conversations/default/handles/{handle.id}/promote")
        assert resp2.status_code == 200
        assert resp2.json()["task_id"] == body["task_id"]

        # Inbox detail surfaces the promoted handle's SideEffect linked to the new Run.
        detail = client.get(f"/inbox/{body['task_id']}")
        assert detail.status_code == 200
        effects = detail.json()["side_effects"]
        assert len(effects) == 1
        assert effects[0]["handle_id"] == handle.id
        assert effects[0]["run_id"] == body["run_id"]
        assert effects[0]["resource_key"] == "file:bench.log"
