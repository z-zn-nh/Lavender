"""TASK-20: transient live activity + streamed command output."""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient
import pytest

from lavender.model import FakeModelClient
from lavender.models import Approval, Message, Task
from lavender.router import Router
from lavender.router.activity import ActivityStream, short_result, summarize
from lavender.router.tools import ApprovalRequired, ToolContext, TurnState
from lavender.router.workspace import workspace_tools
from lavender.server import create_app

from conftest import classify


def build(repo, tmp_path, script=()) -> Router:
    return Router(repo, FakeModelClient(list(script)), workspace_tools(), tmp_path,
                  router_workspace=tmp_path / "router-workspace")


def context(router: Router, tool_name: str, arguments: dict, message_ids=()) -> ToolContext:
    return ToolContext(router, "chat", router.tools[tool_name], arguments,
                       list(message_ids), TurnState())


# --- summaries ---------------------------------------------------------------

def test_summaries_are_short_and_human():
    assert summarize("ws_write", {"path": "notes.txt", "content": "x"}) == "写入 notes.txt"
    assert summarize("ws_edit", {"path": "notes.txt", "old": "a", "new": "b"}) == "修改 notes.txt"
    assert summarize("ws_read", {"path": "notes.txt"}) == "读取 notes.txt"
    assert summarize("run_command", {"argv": ["python", "script.py"]}) == "运行 python script.py"
    assert summarize("web_fetch", {"url": "https://example.com/page"}) == "抓取 example.com"
    assert summarize("search_archive", {"query": "搬家"}) == "查记忆：搬家"
    assert summarize("read_topic", {"name": "工作"}) == "读记忆：工作"
    assert summarize("create_worker_task", {"goal": "整理资料"}) == "开任务：整理资料"
    assert summarize("create_script_task", {"goal": "备份"}) == "开任务：备份"
    assert summarize("run_background", {"goal": "读十篇论文"}) == "后台：读十篇论文"
    assert summarize("cancel_task", {"task_id": "t"}) == "取消任务"


def test_summaries_never_carry_secrets_and_are_clipped():
    assert "supersecret" not in summarize("search_archive", {"query": "api_key=supersecret"})
    assert "[REDACTED]" in summarize("search_archive", {"query": "api_key=supersecret"})
    assert "sk-abcdefghijklmnopqrstuvwxyz" not in summarize(
        "run_command", {"argv": ["python", "-c", "sk-abcdefghijklmnopqrstuvwxyz"]})
    long = summarize("search_archive", {"query": "查" * 200})
    assert len(long) <= 80
    assert summarize("ws_write", {"path": "notes.txt"}) == "写入 notes.txt"


def test_short_result_is_redacted_and_compact():
    assert short_result("ws_write", {"path": "a.txt", "bytes": 12}) == "a.txt · 12 字节"
    assert short_result("run_command", {"exit_code": 0, "timeout": False}) == "退出码 0"
    assert short_result("run_command", {"exit_code": 1, "timeout": True}) == "退出码 1 · 超时"
    secret = short_result("web_search", {"results": [{"title": "api_key=supersecret"}]})
    assert "supersecret" not in secret
    assert short_result("web_fetch", None) is None


# --- start / finish pairs ----------------------------------------------------

async def test_every_tool_call_emits_a_started_finished_pair(repo, tmp_path):
    router = build(repo, tmp_path)
    ctx = context(router, "ws_write", {"path": "a.txt", "content": "hi"}, ["m1"])
    assert await router.execute_fast(ctx) == {"path": "a.txt", "bytes": 2}
    frames = router.activity.bus.snapshot()
    assert [frame["kind"] for frame in frames] == ["activity.started", "activity.finished"]
    started, finished = frames
    assert started["summary"] == "写入 a.txt"
    assert started["message_ids"] == ["m1"]
    assert started["tool"] == "ws_write"
    assert finished["activity_id"] == started["activity_id"]
    assert finished["ok"] is True
    assert finished["short_result"] == "a.txt · 2 字节"
    assert finished["duration_ms"] >= 0


async def test_a_failing_tool_still_pairs_and_marks_failure(repo, tmp_path):
    router = build(repo, tmp_path)
    ctx = context(router, "ws_read", {"path": "missing.txt"})
    with pytest.raises(ValueError, match="not a file"):
        await router.execute_fast(ctx)
    frames = router.activity.bus.snapshot()
    assert [frame["kind"] for frame in frames] == ["activity.started", "activity.finished"]
    assert frames[1]["ok"] is False
    assert frames[1]["short_result"] is None


async def test_activity_never_enters_the_ledger_or_changes_message_state(repo, tmp_path):
    router = build(repo, tmp_path, [classify()])
    message, _ = repo.receive_message("chat", "写个文件")
    before = repo.get(Message, message.id).state
    ctx = context(router, "ws_write", {"path": "a.txt", "content": "hi"}, [message.id])
    await router.execute_fast(ctx)
    assert router.activity.bus.snapshot()
    assert not [event for event in repo.events() if "activity" in event.kind]
    assert repo.get(Message, message.id).state == before


# --- throttling / truncation / redaction ------------------------------------

async def test_output_is_merged_throttled_and_redacted():
    stream = ActivityStream(throttle=0.05)
    activity = stream.start(conversation_id="chat", tool="run_command", summary="运行 x")
    stream.output(activity, "stdout", "first ")
    stream.output(activity, "stdout", "second")
    assert not [frame for frame in stream.bus.snapshot() if frame["kind"] == "activity.output"]
    await asyncio.sleep(0.12)
    chunks = [frame["chunk"] for frame in stream.bus.snapshot() if frame["kind"] == "activity.output"]
    assert chunks == ["first second"]

    stream.output(activity, "stderr", "api_key=supersecret\n")
    stream.finish(activity, True)
    text = "".join(frame["chunk"] for frame in stream.bus.snapshot()
                   if frame["kind"] == "activity.output")
    assert "[REDACTED]" in text
    assert "supersecret" not in text


def test_output_chunks_respect_the_chunk_limit():
    stream = ActivityStream(throttle=0.0, chunk_limit=100, total_limit=10_000)
    activity = stream.start(conversation_id="chat", tool="run_command", summary="运行 x")
    stream.output(activity, "stdout", "x" * 250)
    chunks = [frame["chunk"] for frame in stream.bus.snapshot() if frame["kind"] == "activity.output"]
    assert len(chunks) == 3
    assert all(len(chunk.encode("utf-8")) <= 100 for chunk in chunks)
    assert "".join(chunks) == "x" * 250


def test_output_is_truncated_after_the_total_limit():
    stream = ActivityStream(throttle=0.0, total_limit=10)
    activity = stream.start(conversation_id="chat", tool="run_command", summary="运行 x")
    stream.output(activity, "stdout", "a" * 40)
    stream.output(activity, "stdout", "more")
    frames = [frame for frame in stream.bus.snapshot() if frame["kind"] == "activity.output"]
    assert [frame["chunk"] for frame in frames] == ["a" * 10, "…(已截断)"]
    stream.finish(activity, True)
    finished = [frame for frame in stream.bus.snapshot() if frame["kind"] == "activity.finished"]
    assert len(finished) == 1


async def test_run_command_streams_stdout_and_stderr_into_the_activity(repo, tmp_path):
    router = build(repo, tmp_path)
    source = ("import sys, time\n"
              "print('hello out', flush=True)\n"
              "print('api_key=supersecret', file=sys.stderr, flush=True)\n"
              "time.sleep(0.35)\n"
              "print('tail', flush=True)\n")
    ctx = context(router, "run_command", {"argv": ["python", "-c", source]})
    with pytest.raises(ApprovalRequired):
        await router.execute_fast(ctx)
    pending, = repo.list(Approval)
    assert not any(frame["kind"] == "activity.output" for frame in router.activity.bus.snapshot())
    assert await router.apply_approval(repo.decide_approval(pending.id, "approved"))
    await asyncio.sleep(0.4)  # let the throttled flush timer fire
    frames = router.activity.bus.snapshot()
    kinds = [frame["kind"] for frame in frames]
    assert kinds[0] == "activity.started" and kinds[-1] == "activity.finished"
    assert kinds.count("activity.output") >= 1
    text = "".join(frame["chunk"] for frame in frames if frame["kind"] == "activity.output")
    assert "hello out" in text and "tail" in text
    assert "supersecret" not in text
    assert "[REDACTED]" in text


async def test_run_command_does_not_stream_the_sandbox_ready_marker(repo, tmp_path, monkeypatch):
    from lavender.router import workspace as ws
    monkeypatch.setattr(ws, "SANDBOX_READY", "LAVENDER_SANDBOX_READY")
    # Feed the filter directly: the marker may arrive split across reads.
    ready = ws._ReadyFilter(True)
    assert ready.feed(b"LAVENDER_") == b""
    assert ready.feed(b"SANDBOX_READY\r\nreal output") == b"real output"
    assert ready.feed(b"LAVENDER_SANDBOX_READY\n") == b"LAVENDER_SANDBOX_READY\n"


# --- background / Task worker progress --------------------------------------

def test_task_progress_maps_into_an_activity(repo, tmp_path):
    router = build(repo, tmp_path)
    task = repo.add(Task(conversation_id="chat", goal="整理资料", kind="background", one_shot=True))
    repo.append_event("chat", "run.started", {"task_id": task.id, "run_id": "r1"})
    repo.append_event("chat", "worker.progress",
                      {"type": "progress", "message": "第一步", "task_id": task.id, "run_id": "r1"})
    repo.append_event("chat", "background.completed",
                      {"task_id": task.id, "run_id": "r1", "summary": "整理好了"})
    router._sync_task_activities()
    frames = router.activity.bus.snapshot()
    assert [frame["kind"] for frame in frames] == [
        "activity.started", "activity.output", "activity.finished"]
    assert frames[0]["summary"] == "后台：整理资料"
    assert frames[1]["chunk"] == "第一步\n"
    assert frames[2]["ok"] is True
    assert frames[2]["short_result"] == "整理好了"
    # A second sync never replays the same durable events.
    router._sync_task_activities()
    assert len(router.activity.bus.snapshot()) == 3


def test_task_without_progress_still_pairs_started_and_finished(repo, tmp_path):
    router = build(repo, tmp_path)
    task = repo.add(Task(conversation_id="chat", goal="没有进度", kind="single_step", one_shot=True))
    repo.append_event("chat", "run.started", {"task_id": task.id, "run_id": "r1"})
    repo.append_event("chat", "task.updated",
                      {**task.model_dump(mode="json"), "status": "completed"})
    router._sync_task_activities()
    frames = router.activity.bus.snapshot()
    assert [frame["kind"] for frame in frames] == ["activity.started", "activity.finished"]
    assert frames[0]["summary"] == "任务：没有进度"
    assert frames[1]["ok"] is True


def test_background_failure_is_reported_as_failed(repo, tmp_path):
    router = build(repo, tmp_path)
    task = repo.add(Task(conversation_id="chat", goal="会失败", kind="background", one_shot=True))
    repo.append_event("chat", "run.started", {"task_id": task.id, "run_id": "r1"})
    repo.append_event("chat", "background.failed",
                      {"task_id": task.id, "run_id": "r1", "reason": "boom"})
    router._sync_task_activities()
    frames = router.activity.bus.snapshot()
    assert [frame["kind"] for frame in frames] == ["activity.started", "activity.finished"]
    assert frames[1]["ok"] is False
    assert frames[1]["short_result"] == "boom"


async def _poll(predicate, timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.02)


async def test_the_running_router_syncs_background_progress(repo, tmp_path):
    router = build(repo, tmp_path)
    router.start()
    try:
        await _poll(lambda: router._activity_ready)
        task = repo.add(Task(conversation_id="chat", goal="后台活", kind="background", one_shot=True))
        repo.append_event("chat", "run.started", {"task_id": task.id, "run_id": "r1"})
        repo.append_event("chat", "worker.progress",
                          {"type": "progress", "message": "干活中",
                           "task_id": task.id, "run_id": "r1"})
        await _poll(lambda: any(frame["kind"] == "activity.started" for frame in router.activity.bus.snapshot()))
        await _poll(lambda: any(frame.get("chunk") == "干活中\n" for frame in router.activity.bus.snapshot()))
        repo.append_event("chat", "background.completed",
                          {"task_id": task.id, "run_id": "r1", "summary": "好了"})
        await _poll(lambda: any(frame["kind"] == "activity.finished" for frame in router.activity.bus.snapshot()))
        frames = router.activity.bus.snapshot()
        assert frames[0]["summary"] == "后台：后台活"
        assert frames[-1]["ok"] is True
        assert frames[-1]["short_result"] == "好了"
    finally:
        await router.close()


# --- delivery ----------------------------------------------------------------

def test_activity_endpoint_and_websocket_push(tmp_path):
    app = create_app(tmp_path / "core.db", FakeModelClient([]), workspace=tmp_path)
    with TestClient(app) as client:
        client.portal.call(app.state.router.close)
        client.portal.call(app.state.scheduler.close)
        client.portal.call(app.state.dreamer.close)

        def emit():
            return app.state.router.activity.start(
                conversation_id="default", tool="ws_write", summary="写入 a.txt",
                message_ids=["m1"]).id

        activity_id = client.portal.call(emit)
        body = client.get("/activity").json()
        assert body["activities"][0]["kind"] == "activity.started"
        assert body["activities"][0]["summary"] == "写入 a.txt"
        assert body["activities"][0]["activity_id"] == activity_id
        assert body["last_seq"] >= 1
        after = body["activities"][0]["seq"]
        assert client.get("/activity", params={"after": after}).json()["activities"] == []

        last_event = client.get("/events").json()["last_event_id"]
        with client.websocket_connect(f"/ws?after={last_event}") as ws:
            assert ws.receive_json() == {"type": "replay_complete", "cursor": None, "count": 0}
            client.portal.call(emit)
            frame = ws.receive_json()
            assert frame["type"] == "activity"
            assert frame["activity"]["kind"] == "activity.started"


def test_websocket_does_not_replay_activity_without_a_cursor(tmp_path):
    app = create_app(tmp_path / "core.db", FakeModelClient([]), workspace=tmp_path)
    with TestClient(app) as client:
        client.portal.call(app.state.router.close)
        client.portal.call(app.state.scheduler.close)
        client.portal.call(app.state.dreamer.close)
        client.portal.call(lambda: app.state.router.activity.start(
            conversation_id="default", tool="ws_write", summary="旧的"))
        last_event = client.get("/events").json()["last_event_id"]
        with client.websocket_connect(f"/ws?after={last_event}") as ws:
            assert ws.receive_json() == {"type": "replay_complete", "cursor": None, "count": 0}
            client.portal.call(lambda: app.state.router.activity.start(
                conversation_id="default", tool="ws_read", summary="新的"))
            frame = ws.receive_json()
            assert frame["activity"]["summary"] == "新的"
