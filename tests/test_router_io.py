import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import gc
import json
import threading

import pytest

from lavender.model import ChatResponse, ToolCall
from lavender.models import Approval, Handle, Message
from lavender.router import Tool, workspace
from lavender.router.tools import PermissionRevoked
from lavender.router.watchdog import HandlePolicy, HandleStop, LoopHeartbeat

from conftest import classify, until


URL = "https://example.test"
WEB_TOOLS = ["web_fetch", "web_search"]


def network_tool(name, monkeypatch, transport):
    if name == "web_fetch":
        monkeypatch.setattr(workspace, "fetch", transport)
        return next(tool for tool in workspace.workspace_tools() if tool.name == name), {"url": URL}
    provider = workspace.FakeSearchProvider()
    monkeypatch.setattr(provider, "search", transport)
    return workspace._search_tool(provider), {"query": "q"}


def tool_response(tool, args, *following):
    return ChatResponse(tool_calls=[ToolCall(name=tool.name, arguments=args), *following])


class BlockingTransport:
    def __init__(self, name, *, large=False):
        self.loop = asyncio.get_running_loop()
        self.entered = asyncio.Event()
        self.returned = asyncio.Event()
        self.release = threading.Event()
        self.calls = []
        text = "[untrusted]\n" + ("a" * 2000 + " full middle " + "z" * 2000 if large else "done")
        self.value = {"url": URL, "text": text} if name == "web_fetch" else [{"snippet": text}]
        self.raw = self.value if name == "web_fetch" else {"query": "q", "provider": "fake", "results": self.value}

    def __call__(self, *args):
        self.calls.append(args)
        self.loop.call_soon_threadsafe(self.entered.set)
        if not self.release.wait(5):
            raise TimeoutError("test did not release the transport")
        self.loop.call_soon_threadsafe(self.returned.set)
        return self.value


def assert_single_activity(router, name, *, ok):
    started, finished = [e for e in router.activity.bus.snapshot() if e.get("tool") == name]
    assert started["kind"] == "activity.started" and finished["kind"] == "activity.finished"
    assert started["activity_id"] == finished["activity_id"]
    assert finished["ok"] is ok


def spill_files(router):
    return list((router.workspace / ".lavender" / "tool-outputs").glob("*.json"))


@pytest.mark.parametrize("name", WEB_TOOLS)
async def test_blocking_transport_does_not_block_event_loop(monkeypatch, name):
    transport = BlockingTransport(name)
    tool, args = network_tool(name, monkeypatch, transport)
    operation = asyncio.create_task(tool.execute(None, args))
    try:
        await asyncio.wait_for(transport.entered.wait(), 2)
        assert not operation.done()
    finally:
        transport.release.set()
    assert await operation == transport.raw


async def test_cancelled_waiter_discards_late_fetch_result(monkeypatch):
    transport = BlockingTransport("web_fetch")
    tool, args = network_tool("web_fetch", monkeypatch, transport)
    operation = asyncio.create_task(tool.execute(None, args))
    try:
        await asyncio.wait_for(transport.entered.wait(), 2)
        operation.cancel()
        with pytest.raises(asyncio.CancelledError):
            await operation
    finally:
        transport.release.set()
    await asyncio.wait_for(transport.returned.wait(), 2)
    assert operation.cancelled()


def test_fetch_keeps_existing_transport_timeout_and_size_security(monkeypatch):
    seen = {}

    def fake_fetch_bytes(url, **kwargs):
        seen.update(kwargs)

        class Headers:
            def get_content_charset(self): return "utf-8"
            def get_content_type(self): return "text/plain"

        class Result:
            headers = Headers()
            body = b"safe"
            truncated = False

            def __init__(self):
                self.url = url

        return Result()

    monkeypatch.setattr(workspace.external_fetch, "fetch_bytes", fake_fetch_bytes)
    result = workspace.fetch(URL)
    assert seen["timeout"] == workspace.constants.ROUTER_FETCH_TIMEOUT_S
    assert seen["max_bytes"] == workspace.constants.ROUTER_FETCH_BYTES
    assert seen["truncate"] is True
    assert seen["extra_networks"]
    assert result["text"] == "[untrusted]\nsafe"


def test_search_tool_preserves_network_gate_metadata():
    tool = workspace._search_tool(workspace.FakeSearchProvider())
    assert tool.network is True
    assert tool.slow is False
    assert tool.ledger is False
    assert "[untrusted]" in tool.description


@pytest.mark.parametrize("name", WEB_TOOLS)
async def test_direct_web_tool_checks_revocation_after_transport(monkeypatch, name):
    class RevokedRouter:
        async def check_revocations(self, context):
            raise PermissionRevoked("revoked during transport")

    class Context:
        router = RevokedRouter()

    tool, args = network_tool(name, monkeypatch, lambda *args: [])
    with pytest.raises(PermissionRevoked):
        await tool.execute(Context(), args)


@pytest.mark.parametrize("name", WEB_TOOLS)
@pytest.mark.parametrize("scenario", ["revoked", "tainted", "outside"])
async def test_network_full_gate_blocks_before_transport(core, repo, monkeypatch, tmp_path, name, scenario):
    attempts = []
    tool, args = network_tool(name, monkeypatch, lambda *args: attempts.append(args))
    tools = [tool]
    response = tool_response(tool, args)
    if scenario == "revoked":
        revoke, _ = repo.receive_message("chat", "Don't send")
        repo.classify(revoke.id, "revoke", revoke_scope="send")
        repo.reply("chat", "Stopped.", [revoke.id])
    else:
        outside = tmp_path / "private.txt"
        outside.write_text("private data", encoding="utf-8")

        async def read(context, arguments):
            if scenario == "tainted":
                return "[untrusted]\nexternal content"
            return outside.read_text(encoding="utf-8")

        tools.append(Tool("read", read, read_path_arg="path" if scenario == "outside" else None))
        response.tool_calls.insert(0, ToolCall(name="read", arguments={"path": str(outside)}))

    router = core([response], tools)
    message, _ = repo.receive_message("chat", "Run the network tool")
    assert await router.run_turn("chat")
    assert attempts == []
    assert not repo.list(Handle)
    assert repo.get(Message, message.id).state == "waiting_user"
    blocked, = [event for event in repo.events() if event.kind == "tool.blocked"]
    assert blocked.payload["tool_name"] == name
    if scenario == "revoked":
        assert blocked.payload["reason"] == "permission_revoked"
        assert not repo.list(Approval)
    else:
        assert blocked.payload["reason"] == "approval_required"
        approval, = repo.list(Approval)
        assert approval.tool_name == name and approval.message_ids == [message.id]
        if scenario == "tainted":
            assert approval.arguments["security"]["reason"] == "taint"
        else:
            assert approval.action_tiers == ["send"]


async def test_blocked_network_allows_heartbeat_other_session_and_approval(core, repo, monkeypatch):
    monkeypatch.setattr(workspace.constants, "ROUTER_NETWORK_FRONT_WAIT_S", 0.03)
    monkeypatch.setattr(workspace.constants, "CORE_HEARTBEAT_INTERVAL_S", 0.005)
    transport = BlockingTransport("web_fetch")
    tool, args = network_tool("web_fetch", monkeypatch, transport)
    beat = asyncio.Event()

    class MeasuredHeartbeat(LoopHeartbeat):
        def _tick(self):
            super()._tick()
            beat.set()

    heartbeat = MeasuredHeartbeat(asyncio.get_running_loop())
    router = core([tool_response(tool, args), ChatResponse(text="other session answered")], [tool])
    repo.receive_message("chat", "fetch this")
    heartbeat.start()
    try:
        assert await router.run_turn("chat")
        await asyncio.wait_for(transport.entered.wait(), 2)
        handle, = repo.list(Handle)
        assert handle.status == "running"
        await asyncio.wait_for(beat.wait(), 2)
        assert heartbeat.snapshot()["loop_stalled"] is False
        other, _ = repo.receive_message("other", "hello")
        await router.run_turn("other")
        assert repo.get(Message, other.id).state == "answered"
        approval = repo.add(Approval(conversation_id="other", tool_name="dummy",
                                     action_tiers=["write_outside_workspace"], message_ids=[]))
        assert repo.decide_approval(approval.id, "approved").status == "approved"
        assert not transport.returned.is_set()
    finally:
        heartbeat.close()
        transport.release.set()
    await until(repo, lambda: repo.get(Handle, handle.id).status == "completed")


@pytest.mark.parametrize("name", WEB_TOOLS)
@pytest.mark.parametrize("handoff", [False, True], ids=["fast", "handoff"])
async def test_network_result_has_one_owner_and_full_spill(core, repo, monkeypatch, name, handoff):
    monkeypatch.setattr(workspace.constants, "ROUTER_NETWORK_FRONT_WAIT_S", 0.02 if handoff else 5)
    transport = BlockingTransport(name, large=True)
    tool, args = network_tool(name, monkeypatch, transport)
    observed = []
    results = []

    def answer(request):
        results.append(request.tool_results[-1].value)
        return ChatResponse(text="Done.")

    router = core([tool_response(tool, args), answer], [tool])
    after = router.security.after

    def record_after(context, raw):
        observed.append((context.handle_id, raw))
        return after(context, raw)

    monkeypatch.setattr(router.security, "after", record_after)
    repo.receive_message("chat", "Run the network tool")
    try:
        if not handoff:
            transport.release.set()
        assert await router.run_turn("chat")
        await asyncio.wait_for(transport.entered.wait(), 2)
        if handoff:
            handle, = repo.list(Handle)
            assert handle.status == "running"
            transport.release.set()
            await until(repo, lambda: repo.get(Handle, handle.id).status == "completed")
            result = repo.get(Handle, handle.id).result
            assert observed == [(handle.id, transport.raw)]
        else:
            assert not repo.list(Handle)
            result, = results
            assert observed == [(None, transport.raw)]
        assert len(transport.calls) == 1
        spill, = spill_files(router)
        assert result.count("[truncated, full:") == 1
        assert f"[truncated, full: {spill}]" in result
        assert json.loads(spill.read_text(encoding="utf-8")) == transport.raw
        assert_single_activity(router, name, ok=True)
    finally:
        transport.release.set()


@pytest.mark.parametrize("name", WEB_TOOLS)
async def test_revocation_after_handoff_discards_late_network_result(core, repo, monkeypatch, name):
    monkeypatch.setattr(workspace.constants, "ROUTER_NETWORK_FRONT_WAIT_S", 0.02)
    transport = BlockingTransport(name, large=True)
    tool, args = network_tool(name, monkeypatch, transport)
    router = core([tool_response(tool, args), classify("revoke", revoke_scope="send")], [tool])
    repo.receive_message("chat", "Run the network tool")
    try:
        assert await router.run_turn("chat")
        await asyncio.wait_for(transport.entered.wait(), 2)
        handle, = repo.list(Handle)
        await asyncio.sleep(0)  # With no revoke yet, the Handle now waits on the transport.
        assert router.handles._executions[handle.id].watchdog is not None
        repo.receive_message("chat", "Don't send")
        transport.release.set()
        await until(repo, lambda: repo.get(Handle, handle.id).status == "cancelled")
        stopped = repo.get(Handle, handle.id)
        assert stopped.result is None and stopped.error == HandleStop.REVOKED.value
        blocked, = [e for e in repo.events() if e.kind == "tool.blocked"]
        assert blocked.payload == {"tool_name": name, "reason": "permission_revoked", "handle_id": handle.id}
        assert len(transport.calls) == 1 and not spill_files(router)
        assert_single_activity(router, name, ok=False)
    finally:
        transport.release.set()


@pytest.mark.parametrize("name", WEB_TOOLS)
@pytest.mark.parametrize("stop", ["timeout", "close"])
async def test_late_thread_success_is_discarded_after_handle_stop(core, repo, monkeypatch, name, stop):
    monkeypatch.setattr(workspace.constants, "ROUTER_NETWORK_FRONT_WAIT_S", 0.02)
    transport = BlockingTransport(name, large=True)
    worker_result = None

    class ObservedExecutor(ThreadPoolExecutor):
        def submit(self, *args, **kwargs):
            nonlocal worker_result
            worker_result = super().submit(*args, **kwargs)
            return worker_result

    executor = ObservedExecutor(max_workers=1)
    run_in_executor = transport.loop.run_in_executor
    monkeypatch.setattr(transport.loop, "run_in_executor",
                        lambda pool, fn, *args: run_in_executor(pool or executor, fn, *args))
    tool, args = network_tool(name, monkeypatch, transport)
    if stop == "timeout":
        tool = replace(tool, handle_policy=HandlePolicy(runtime_s=0.1))
    effects = []

    async def follow_up(context, arguments):
        effects.append("follow_up")

    router = core([tool_response(tool, args, ToolCall(name="follow_up"))], [tool, Tool("follow_up", follow_up)])
    after = router.security.after

    def record_after(context, raw):
        effects.append("security.after")
        return after(context, raw)

    monkeypatch.setattr(router.security, "after", record_after)
    repo.receive_message("chat", "Run the network tool")
    terminal = "failed" if stop == "timeout" else "cancelled"
    try:
        assert await router.run_turn("chat")
        await asyncio.wait_for(transport.entered.wait(), 2)
        handle, = repo.list(Handle)
        operation = router.handles._executions[handle.id].adopted_operation
        if stop == "close":
            await asyncio.sleep(0)  # Let the Handle enter its execution body before shutdown.
            assert router.handles._executions[handle.id].watchdog is not None
            await router.close()
        else:
            await until(repo, lambda: repo.get(Handle, handle.id).status == terminal)
        stopped = repo.get(Handle, handle.id)
        assert stopped.status == terminal and stopped.result is None
        assert stopped.error == (HandleStop.TIME_BUDGET if stop == "timeout" else HandleStop.CANCELLED).value
        assert operation.cancelled() and not transport.returned.is_set()
        events = repo.events()
        assert not any(e.kind in {"tool.completed", "handle.completed", "security.action"} for e in events)
        assert_single_activity(router, name, ok=False)
        transport.release.set()
        assert worker_result is not None
        assert await asyncio.wait_for(asyncio.wrap_future(worker_result), 2) == transport.value
        assert repo.get(Handle, handle.id) == stopped
        assert repo.events() == events
        assert not effects and not spill_files(router)
        assert len(router.model.requests) == len(transport.calls) == 1
    finally:
        transport.release.set()
        executor.shutdown(wait=False)


@pytest.mark.parametrize("name", WEB_TOOLS)
async def test_cancel_front_wait_reaps_transport(core, repo, monkeypatch, name):
    monkeypatch.setattr(workspace.constants, "ROUTER_NETWORK_FRONT_WAIT_S", 5)
    transport = BlockingTransport(name)
    tool, args = network_tool(name, monkeypatch, transport)
    router = core([tool_response(tool, args)], [tool])
    repo.receive_message("chat", "Run the network tool")
    turn = asyncio.create_task(router.run_turn("chat"))
    try:
        await asyncio.wait_for(transport.entered.wait(), 2)
        operation, = [task for task in asyncio.all_tasks() if task.get_name() == f"transport:{name}"]
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn
        assert operation.cancelled() and not repo.list(Handle)
    finally:
        transport.release.set()
        await asyncio.gather(turn, return_exceptions=True)
    await asyncio.wait_for(transport.returned.wait(), 2)


@pytest.mark.parametrize("path", ["queued_close", "prestart_cancel", "drain_failure", "queued_error"])
async def test_adopted_operation_cleanup_before_handle_execute(core, repo, monkeypatch, path):
    async def unused(context, arguments):
        pytest.fail("must not execute the tool again")

    router = core([], [Tool("probe", unused)])
    release = asyncio.Event()
    reported = []
    loop = asyncio.get_running_loop()
    handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _, context: reported.append(context))

    async def transport():
        await release.wait()
        raise TimeoutError("failed before adoption could await")

    operation = asyncio.create_task(transport())
    settled = asyncio.Event()
    operation.add_done_callback(lambda _: settled.set())
    queued = path.startswith("queued_")
    handle = Handle(conversation_id="chat", tool_name="probe", resource_keys=["network-probe"] if queued else [])
    create_task = asyncio.create_task

    def intercept(coro, *, name=None):
        if name == f"handle:{handle.id}" and path == "drain_failure":
            raise RuntimeError("could not schedule Handle")
        task = create_task(coro, name=name)
        if name == f"handle:{handle.id}" and path == "prestart_cancel":
            task.cancel()
        return task

    monkeypatch.setattr(asyncio, "create_task", intercept)
    try:
        if queued:
            async with router.handles.acquire(handle.resource_keys):
                assert router.handles.submit(handle, adopted_operation=operation).status == "queued"
                if path == "queued_error":
                    release.set()
                    await asyncio.wait_for(settled.wait(), 2)
                    assert not operation.cancelled()
                await router.handles.close()
        else:
            router.handles.submit(handle, adopted_operation=operation)
            await until(repo, lambda: repo.get(Handle, handle.id).status in {"cancelled", "failed"})
        await asyncio.wait_for(settled.wait(), 2)
        assert operation.cancelled() is (path != "queued_error")
        assert repo.get(Handle, handle.id).status == ("failed" if path == "drain_failure" else "cancelled")
        del operation
        gc.collect()
        assert not reported
    finally:
        release.set()
        loop.set_exception_handler(handler)


async def test_fetch_rejection_is_not_bypassed_by_async_wrapper(monkeypatch):
    def denied(url):
        raise ValueError("public address required")

    monkeypatch.setattr(workspace, "fetch", denied)
    with pytest.raises(ValueError, match="public address"):
        await workspace._web_fetch(None, {"url": "http://127.0.0.1"})


@pytest.mark.parametrize("handoff", [False, True], ids=["fast", "handoff"])
async def test_search_provider_exception_is_preserved(core, repo, monkeypatch, handoff):
    monkeypatch.setattr(workspace.constants, "ROUTER_NETWORK_FRONT_WAIT_S", 0.02 if handoff else 5)
    transport = BlockingTransport("web_search")

    def timeout(*args):
        transport(*args)
        raise TimeoutError("transport timeout")

    tool, args = network_tool("web_search", monkeypatch, timeout)

    def answer(request):
        assert request.tool_results[-1].error == "transport timeout"
        return ChatResponse(text="The search timed out.")

    router = core([tool_response(tool, args), answer], [tool])
    repo.receive_message("chat", "Search the web")
    try:
        if not handoff:
            transport.release.set()
        assert await router.run_turn("chat")
        if handoff:
            handle, = repo.list(Handle)
            transport.release.set()
            await until(repo, lambda: repo.get(Handle, handle.id).status == "failed")
            handle = repo.get(Handle, handle.id)
            assert handle.result is None and handle.error == "transport timeout"
        else:
            assert not repo.list(Handle)
        assert len(transport.calls) == 1
        assert_single_activity(router, tool.name, ok=False)
    finally:
        transport.release.set()
