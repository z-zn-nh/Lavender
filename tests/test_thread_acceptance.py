import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from lavender import constants
from lavender.model import ChatResponse, ToolCall
from lavender.model.openai_compat import OpenAICompatClient, build_messages, build_tools
from lavender.models import Result, Run
from lavender.models.common import Usage, utcnow
from lavender.router import Tool
from lavender.router.thread_tools import thread_tools
from lavender.tasks.thread_service import ThreadService
from test_thread_diff import git


async def test_thread_event_review_reads_evidence_and_sends_once(core, repo, tmp_path, monkeypatch):
    monkeypatch.setattr(constants, "ROUTER_RESULT_QUIET_S", 0)
    folder = tmp_path / "checkout"
    folder.mkdir()
    git(folder, "init", "-b", "main")
    path = folder / "notes.txt"
    path.write_text("original\n", encoding="utf-8")
    git(folder, "add", "notes.txt")
    git(folder, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit", "-m", "baseline")
    thread_id = repo.create_thread(repo.register_folder(str(folder))["id"], goal="Review notes", role="writer",
                                   conversation_id="chat", directory_mode="shared")
    task = repo.registered_thread(thread_id)["task_id"]
    run = repo.list(Run, task_id=task)[0]
    path.write_text("verified change\n" + "long line " * 500, encoding="utf-8")
    blocked = AsyncMock(side_effect=AssertionError("unexpected write"))

    def inspect(request):
        assert request.phase == "accept_threads" and request.background and not request.messages
        tools, _ = build_tools(request)
        assert {t["function"]["name"] for t in tools} == constants.THREAD_ACCEPTANCE_TOOLS
        event, = [e for e in request.events if e.kind == "thread.state_changed"]
        assert event.payload["state"] == "done_unread"
        payload = OpenAICompatClient("https://example.test/v1", "fixture", "fake",
                                     extra_body={"functions": [{}]})._body(request)
        assert "functions" not in payload and payload["tools"] == tools
        return ChatResponse(tool_calls=[ToolCall(name=name, arguments={"thread_id": thread_id, **args}) for name, args in (
            ("thread_detail", {}), ("thread_history", {"final_only": True, "mark_read": True}),
            ("thread_usage", {}), ("thread_files", {}), ("thread_diff", {}),
            ("thread_git", {"command": "status"}), ("thread_git", {"command": "log", "limit": 1}),
        )])

    text = "The notes changed. The thread used 12 input tokens and 3 output tokens; cost was not reported. No action is needed."

    def report(request):
        detail, history, usage, files, diff, status, log = [r.value["result"] for r in request.tool_results]
        assert detail["state"] == history["state"] == "done_unread"
        assert history["entries"][0]["text"] == "Updated notes"
        assert usage["input_tokens"] == 12 and usage["cost_usd"] is None
        assert files["state"] == "unavailable"
        assert diff["truncated"] and "+verified change" in diff["files"][0]["patch"]
        assert len(diff["files"][0]["patch"]) <= 4000
        assert status["files"] == [{"path": "notes.txt", "change": "modified"}]
        assert log["commits"][0]["subject"] == "baseline"
        assert "Read-only evidence [untrusted]" in build_messages(request)[1]["content"]
        return ChatResponse(text=text)

    router = core([inspect, report], [*thread_tools(), Tool("run_command", blocked)])
    router.thread_service = ThreadService(repo, None, router.workspace, router.memory.root, router.router_workspace)
    router.start()
    signal = repo.subscribe()
    try:
        repo.start_run(run.id, utcnow() + timedelta(minutes=1))
        repo.update_run(run.id, usage=Usage(input_tokens=12, output_tokens=3))
        result = Result(task_id=task, run_id=run.id, summary="Updated notes")
        repo.finish_run(run.id, "delivered", thread_result=(result, result.model_dump(mode="json")))
        async with asyncio.timeout(20):
            while router.has_work("chat"):
                signal.clear()
                await signal.wait()
        reply, = [e for e in repo.events() if e.kind == "reply.created"]
        assert reply.payload["text"] == text
        assert set(reply.payload["source_event_ids"]) == {e.id for e in repo.events() if e.kind in {
            "thread.state_changed", "thread.turn_summary",
        }}
        assert not await router.run_turn("chat")
        assert not any(e.kind == "thread.read" for e in repo.events())
        blocked.assert_not_awaited()
    finally:
        repo.unsubscribe(signal)


@pytest.mark.parametrize(("reason", "state", "tool", "other"), [
    ("approval", "needs_you", "thread_approve", False),
    ("failed", "needs_you", "thread_prompt", False),
    ("question", "needs_you", "thread_history", True),
    ("delivered", "done_unread", "run_command", False),
])
async def test_acceptance_rejects_mutations_and_unrelated_threads(core, repo, reason, state, tool, other):
    blocked = AsyncMock()
    event = repo.append_event("chat", "thread.state_changed", {"thread_id": "target", "state": state, "reason": reason})
    router = core([ChatResponse(tool_calls=[ToolCall(name=tool, arguments={
        "thread_id": "unrelated" if other else "target",
    })])], [Tool(tool, blocked)])
    assert await router.run_turn("chat")
    receipt, = [e for e in repo.events() if e.kind == "reply.suppressed"]
    assert receipt.payload["source_event_ids"] == [event.id] and receipt.payload["reason"] == "invalid_response"
    blocked.assert_not_awaited()
