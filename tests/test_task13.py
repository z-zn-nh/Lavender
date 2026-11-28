"""TASK-13 regressions: fake models and isolated workspaces only."""

from datetime import UTC, datetime
import json

import pytest

from lavender import constants
from lavender.model import ChatResponse, FakeModelClient, ToolCall
from lavender.model.openai_compat import build_messages, build_tools, responses_body, to_response
from lavender.models import Message, Task
from lavender.models.common import utcnow
from lavender.router import Router, ToolContext
from lavender.router.tools import TurnState
from lavender.tasks import Scheduler
from lavender.tasks.tools import script_task_tools, worker_task_tools
from lavender.worker import Worker

from conftest import classify
from test_llm_worker import call, make_ticket
from test_responses import http_model, stream


def task_router(repo, tmp_path, script, *, now=utcnow):
    scheduler = Scheduler(repo, tmp_path, now=now)
    return Router(repo, FakeModelClient(script), [*script_task_tools(), *worker_task_tools()],
                  tmp_path, scheduler=scheduler)


async def close(router):
    await router.close()
    await router.scheduler.close()


@pytest.mark.parametrize("initial,final,run_status,expected", [
    ("open", "running", "running", None),
    ("open", "open", "running", None),
    ("running", "open", "pending", None),
    ("open", "completed", "delivered", "已经做完了"),
    ("running", "failed", "failed", "没能做完"),
    ("open", "cancelled", "cancelled", "已经取消了"),
    ("running", "waiting_user", "stuck", "需要你来确认下一步"),
    ("waiting_user", "waiting_user", "failed", None),
    ("completed", "completed", "delivered", None),
])
async def test_creation_race_preserves_entire_reply(repo, tmp_path, initial, final, run_status, expected):
    original = "现在是 13:41。已创建任务。另一个问题的答案是 42。"

    def set_initial(request):
        state, = request.context["created_tasks"]
        repo.update_task(state["task_id"], status=initial)
        return call("read_marker")  # another request captures the initial state

    def compose(request):
        state, = request.context["created_tasks"]
        assert state["status"] == initial
        repo.update_task(state["task_id"], status=final)
        repo.update_run(state["run_id"], status=run_status)
        return ChatResponse(text=original, waiting_user=True)

    router = task_router(repo, tmp_path, [call("create_worker_task", goal="write"),
                                        set_initial, compose])
    try:
        message, _ = repo.receive_message("chat", "现在几点？创建任务，并回答另一个问题。")
        await router.run_turn("chat")
        reply, = [e for e in repo.events() if e.kind == "reply.created"]
        text = reply.payload["text"]
        task, = repo.list(Task)
        assert text == original + (f"\n\n刚看了下，这个任务{expected}。" if expected else "")
        assert task.id not in text
        assert reply.payload["waiting_user"] is True
        assert repo.get(Message, message.id).state == "waiting_user"
        assert len(router.model.requests) == 3
    finally:
        await close(router)


async def test_only_changed_created_tasks_get_status_lines(repo, tmp_path):
    unrelated = repo.add(Task(conversation_id="chat", goal="old", status="running"))

    def compose(request):
        first, second, third = request.context["created_tasks"]
        repo.update_task(first["task_id"], status="completed")
        repo.update_task(second["task_id"], status="waiting_user")
        repo.update_task(third["task_id"], status="running")
        repo.update_task(unrelated.id, status="failed")
        return ChatResponse(text="时间答案；已创建三个任务。")

    router = task_router(repo, tmp_path, [classify(), ChatResponse(tool_calls=[
        ToolCall(name="create_worker_task", arguments={"goal": str(i)}) for i in range(3)]), compose])
    try:
        repo.receive_message("chat", "创建三个任务")
        await router.run_turn("chat")
        reply, = [e.payload["text"] for e in repo.events() if e.kind == "reply.created"]
        assert reply.startswith("时间答案；已创建三个任务。\n\n")
        assert reply == "时间答案；已创建三个任务。\n\n刚看了下，第1个任务已经做完了。\n刚看了下，第2个任务需要你来确认下一步。"
        assert unrelated.id not in reply
        states = router.model.requests[-1].context["created_tasks"]
        assert all(state["task_id"] not in reply for state in states)
    finally:
        await close(router)


@pytest.mark.parametrize("mixed", [False, True])
async def test_clock_answer_stays_with_router(repo, tmp_path, monkeypatch, mixed):
    fixed_now = datetime(2026, 11, 10, 5, 41, tzinfo=UTC)
    monkeypatch.setattr(constants, "DREAM_TIMEZONE", "Asia/Shanghai")

    def answer(request):
        system, user = build_messages(request)
        assert "Answer current time/date questions directly from context.clock" in system["content"]
        assert "Never delegate these questions" in system["content"]
        assert user["content"].endswith("2026-11-10T13:41:00+08:00 (Asia/Shanghai)")
        for tool in request.tools:
            if tool.name.startswith("create_"):
                assert "context.clock" in tool.description
        if mixed and not request.tool_results:
            return call("create_worker_task", goal="Write notes.txt with Lavender 联调 OK and read it back.")
        return ChatResponse(text="2026-11-10 13:41，Asia/Shanghai。" + ("已创建任务。" if mixed else ""))

    router = task_router(repo, tmp_path, [answer, *([answer] if mixed else [])], now=lambda: fixed_now)
    try:
        repo.receive_message("chat", "今天几号、现在几点？" + ("再写 notes.txt 并读回。" if mixed else ""))
        await router.run_turn("chat")
        tasks = repo.list(Task)
        assert len(tasks) == int(mixed)
        if mixed:
            assert tasks[0].goal == "Write notes.txt with Lavender 联调 OK and read it back."
            assert "date" not in json.dumps(repo.current_brief(tasks[0].id).context)
        reply, = [e.payload["text"] for e in repo.events() if e.kind == "reply.created"]
        assert reply.startswith("2026-11-10 13:41，Asia/Shanghai。")
    finally:
        await close(router)


@pytest.mark.parametrize("api", ["chat", "responses"])
async def test_write_read_finish_keeps_receipt_and_readback(tmp_path, api):
    content = "Lavender 联调 OK\n"

    def inspect(request):
        messages = build_messages(request)
        assert request.role == "worker"
        assert "single-step Worker" in messages[0]["content"]
        assert "the Router" not in messages[0]["content"]
        assert "call finish with status delivered immediately" in messages[0]["content"]
        tools, _ = build_tools(request)
        assert {t["function"]["name"] for t in tools} == {"write_file", "read_file", "list_dir", "finish"}
        if api == "responses":
            body = responses_body({"messages": messages, "tools": tools})
            calls = [m for m in body["input"] if m.get("type") == "function_call"]
            outputs = [m for m in body["input"] if m.get("type") == "function_call_output"]
            assert [m["call_id"] for m in calls] == [m["call_id"] for m in outputs]
        if not request.tool_history:
            return call("write_file", path="notes.txt", content=content)
        write = request.tool_history[0]
        assert write.call.arguments == {"path": "notes.txt", "content": content}
        assert write.result.value == "wrote 15 characters to notes.txt"
        assert write.result.error is None
        if len(request.tool_history) == 1:
            return call("read_file", path="notes.txt")
        read = request.tool_history[1]
        assert read.call.arguments == {"path": "notes.txt"}
        assert read.result.value == content and read.result.error is None
        assert [m["role"] for m in messages] == ["system", "user", "assistant", "tool", "assistant", "tool"]
        assert "wrote 15 characters" in messages[3]["content"]
        assert json.loads(messages[5]["content"].split("\n", 1)[1])["value"] == content
        return call("finish", status="delivered", summary=content, artifacts=["notes.txt"])

    model = FakeModelClient([inspect] * 3)
    events = []
    ticket = make_ticket().model_copy(update={"goal": "Write notes.txt then report its exact content."})
    report = await Worker(ticket, tmp_path, model, events.append).run()
    assert report.status == "delivered" and report.summary == content
    assert (tmp_path / "notes.txt").read_bytes() == content.encode()
    assert len(model.requests) == 3
    assert len([e for e in events if e.type == "side_effect"]) == 1


@pytest.mark.parametrize("api", ["chat", "responses"])
async def test_worker_history_reaches_http_provider(tmp_path, http_model, api):
    make, requests = http_model
    model = make(api, stream(api, call=("write_file", {"path": "notes.txt", "content": "ok\n"})),
                 stream(api, call=("read_file", {"path": "notes.txt"})),
                 stream(api, call=("finish", {"status": "delivered", "summary": "ok\n"})))
    report = await Worker(make_ticket(), tmp_path, model, lambda event: None).run()
    assert report.status == "delivered" and len(requests) == 3
    body = requests[-1]["body"]
    if api == "chat":
        history = body["messages"][2:]
        assert [m["role"] for m in history] == ["assistant", "tool", "assistant", "tool"]
        assert history[0]["tool_calls"][0]["id"] == history[1]["tool_call_id"]
        assert history[2]["tool_calls"][0]["id"] == history[3]["tool_call_id"]
        outputs = [m["content"] for m in history if m["role"] == "tool"]
    else:
        history = body["input"][1:]
        assert [m["type"] for m in history] == ["function_call", "function_call_output"] * 2
        assert history[0]["call_id"] == history[1]["call_id"]
        assert history[2]["call_id"] == history[3]["call_id"]
        outputs = [m["output"] for m in history if m["type"] == "function_call_output"]
    assert [json.loads(o.split("\n", 1)[1])["value"] for o in outputs] == [
        "wrote 3 characters to notes.txt", "ok\n"]


async def test_worker_history_preserves_batch_errors_and_output_limits(tmp_path):
    capped = "x" * constants.TOOL_OUTPUT_LIMIT
    (tmp_path / "large.txt").write_text(capped + "extra", encoding="utf-8")
    question = "Missing required file"
    first = ChatResponse(tool_calls=[ToolCall(name="read_file", arguments={"path": p})
                                     for p in ["missing", "large.txt"]])
    model = FakeModelClient([first, call("finish", status="stuck", question=question)])
    report = await Worker(make_ticket(), tmp_path, model, lambda e: None).run()
    assert report.status == "stuck", report
    assert report.question == question

    _, followup = model.requests
    missing, large = followup.tool_history
    assert [missing.call.arguments["path"], large.call.arguments["path"]] == ["missing", "large.txt"]
    # W4g rejects missing paths when validating the read boundary, before the file check.
    error = "path outside working directory: missing"
    assert missing.result.error == error and missing.result.value is None
    assert large.result.error is None and large.result.value == capped
    outputs = [json.loads(msg["content"].split("\n", 1)[1]) for msg in build_messages(followup)
               if msg["role"] == "tool"]
    assert outputs == [missing.result.model_dump(mode="json"), large.result.model_dump(mode="json")]


async def test_worker_can_correct_a_mismatch_and_continue_past_six_turns(tmp_path):
    def inspect(request):
        history = request.tool_history
        if not history:
            return call("write_file", path="notes.txt", content="wrong\n")
        if len(history) == 1:
            return call("read_file", path="notes.txt")
        if len(history) == 2:
            assert history[-1].result.value == "wrong\n"
            return call("write_file", path="notes.txt", content="right\n")
        if len(history) == 3:
            return call("read_file", path="notes.txt")
        assert history[3].result.value == "right\n"
        if len(history) < 7:
            return call("write_file", path=f"extra{len(history)}.txt", content="extra")
        return call("finish", status="delivered", summary="corrected and completed")

    model = FakeModelClient([inspect] * 8)
    ticket = make_ticket().model_copy(update={"goal": "Write right to notes.txt and create three extra files."})
    report = await Worker(ticket, tmp_path, model, lambda e: None).run()
    assert report.status == "delivered"
    assert len(model.requests) == 8
    assert (tmp_path / "notes.txt").read_text() == "right\n"
    assert len(list(tmp_path.glob("extra*.txt"))) == 3


@pytest.mark.parametrize("user_text", [
    "现在几点？再帮我建个任务：写 notes.txt 并读回。",
    "不要取消旧任务，建个新任务。",
    "旧任务还暂停着吗？",
    "如果取消旧任务会怎样？",
])
async def test_unrequested_cancellation_is_blocked_and_task_is_mentioned(repo, tmp_path, user_text):
    old = repo.add(Task(conversation_id="chat", goal="old notes", status="waiting_user"))

    def respond(request):
        system, _ = build_messages(request)
        assert "Mention other unfinished tasks instead of cancelling them" in system["content"]
        assert "did not request cancellation" in request.tool_results[0].error
        return ChatResponse(text=f"旧任务 {old.id} 仍暂停，等待处理。")

    router = task_router(repo, tmp_path, [classify(), call("cancel_task", task_id=old.id), respond])
    try:
        repo.receive_message("chat", user_text)
        await router.run_turn("chat")
        assert repo.get(Task, old.id).status == "waiting_user"
        assert not any(e.kind == "task.cancelled" for e in repo.events())
        reply, = [e for e in repo.events() if e.kind == "reply.created"]
        assert old.id in reply.payload["text"]
    finally:
        await close(router)


async def test_explicit_cancellation_only_allows_requested_task(repo, tmp_path):
    wanted = repo.add(Task(conversation_id="chat", goal="cancel me", status="waiting_user"))
    other = repo.add(Task(conversation_id="chat", goal="keep me", status="waiting_user"))

    def classify_cancel(request):
        schema = build_tools(request)[0][0]["function"]["parameters"]
        assert "cancel_task_ids" in schema["properties"]["classifications"]["items"]["properties"]
        assert {t["task_id"] for t in request.context["tasks"]} == {wanted.id, other.id}
        return to_response(request, {"text": "", "usage": {}, "calls": [{
            "name": "submit_classifications", "arguments": json.dumps({"classifications": [{
                "message_id": request.messages[0].id, "kind": "new_work", "cancel_task_ids": [wanted.id],
            }]})}]})

    def done(request):
        assert request.tool_results[0].error
        assert request.tool_results[1].value == {"task_id": wanted.id, "status": "cancelled"}
        return ChatResponse(text="已取消指定任务；另一个仍暂停。")

    router = task_router(repo, tmp_path, [classify_cancel, ChatResponse(tool_calls=[
        ToolCall(name="cancel_task", arguments={"task_id": t.id}) for t in [other, wanted]]), done])
    try:
        repo.receive_message("chat", f"取消任务 {wanted.id}，保留另一个。")
        await router.run_turn("chat")
        assert repo.get(Task, wanted.id).status == "cancelled"
        assert repo.get(Task, other.id).status == "waiting_user"
        authorization, = [e for e in repo.events() if e.kind == "task.cancel_requested"]
        assert authorization.trust == "untrusted"
    finally:
        await close(router)


@pytest.mark.parametrize("target", ["missing", "foreign"])
async def test_cancel_classification_rejects_invalid_target_atomically(repo, tmp_path, target):
    foreign = repo.add(Task(conversation_id="other", goal="foreign"))
    task_id = foreign.id if target == "foreign" else "missing"
    router = task_router(repo, tmp_path, [classify(cancel_task_ids=[task_id])])
    try:
        message, _ = repo.receive_message("chat", "取消任务")
        with pytest.raises(ValueError, match="this conversation"):
            await router.classify_unread("chat")
        assert repo.get(Message, message.id).classification is None
        assert not any(e.kind == "task.cancel_requested" for e in repo.events())
    finally:
        await close(router)


async def test_old_cancel_authorization_cannot_be_reused(repo, tmp_path):
    task = repo.add(Task(conversation_id="chat", goal="old", status="waiting_user"))
    router = task_router(repo, tmp_path, [classify(cancel_task_ids=[task.id])])
    try:
        old, _ = repo.receive_message("chat", f"取消 {task.id}")
        await router.classify_unread("chat")
        repo.reply("chat", "Handled", [old.id])
        new, _ = repo.receive_message("chat", "现在几点？")
        repo.classify(new.id, "question")
        tool = router.tools["cancel_task"]
        args = {"task_id": task.id}
        for ids in ([new.id], [old.id]):
            with pytest.raises(ValueError, match="did not request"):
                await tool.execute(ToolContext(router, "chat", tool, args, ids, TurnState()), args)
        assert repo.get(Task, task.id).status == "waiting_user"
    finally:
        await close(router)
