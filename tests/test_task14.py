"""TASK-14 chat contracts and Inbox regressions, with fake models only."""

import asyncio
from datetime import UTC, datetime
import shutil

from fastapi.testclient import TestClient
import pytest

from lavender import constants
from lavender.memory import MemoryStore
from lavender.memory.dreaming import Dreamer
from lavender.model import ChatResponse, FakeModelClient, ToolCall
from lavender.model.openai_compat import SYSTEM, build_messages, responses_body
from lavender.persona import default_soul
from lavender.models import Approval, Brief, Handle, Message, Result, Run, Task
from lavender.router import Tool
from lavender.server import create_app

from conftest import classify, until
from test_dreaming import submit
from test_task13 import close, task_router


def replies(repo):
    return [event for event in repo.events() if event.kind == "reply.created"]


@pytest.mark.parametrize("api", ["chat", "responses"])
async def test_stable_voice_prompt_and_clock_in_both_protocols(core, repo, api):
    systems = []

    def inspect(request):
        messages = build_messages(request)
        system = messages[0]["content"]
        if api == "responses":
            system = responses_body({"messages": messages})["instructions"]
        systems.append(system)
        for rule in (
            "Use no Markdown", "backticks, headings, tables, or bullet syntax",
            "unless the user asks", "task/run/brief/event/handle IDs",
            "status codes, tool names, or file paths",
            "retell the actual result in your own words", "Never narrate memory mechanics",
            "已写入记忆", "我记下了档案", "context.clock", "propose_soul_edit",
        ):
            assert rule in system
        for persona in ("zining", "先给结论", "有自己的看法", "你是别人生活里的客人"):
            assert persona in system
        assert request.context["clock"]["local_time"] not in system
        assert messages[-1]["content"].endswith(
            f"{request.context['clock']['local_time']} ({request.context['clock']['timezone']})")
        if request.phase == "classify":
            return classify("question")(request)
        assert "say naturally what you will do" in system
        return ChatResponse(text="行，今天就当你的外置大脑。")

    # Non-empty desk exercises both classify and act system prompts.
    repo.add(Task(conversation_id="chat", goal="active", status="running"))
    router = core([inspect, inspect])
    repo.receive_message("chat", "今天脑子不转了，借你的用用。")
    await router.run_turn("chat")
    assert len(systems) == 2
    # The editable persona comes first; the mechanical rules follow it unchanged.
    for system in systems:
        assert system.startswith(default_soul().strip())
        assert system.index(default_soul().strip()) < system.index(SYSTEM)
    assert replies(repo)[0].payload["text"] == "行，今天就当你的外置大脑。"


@pytest.mark.parametrize("source,expected", [
    ("**好了**，已经**做完**。", "好了，已经做完。"),
    ("## 结论\n已经好了。", "结论\n已经好了。"),
    ("### 结果 ###\r\n- **整理好了**\r\n* `完成`\r\n+ 可查看", "结果\r\n整理好了\r\n完成\r\n可查看"),
    ("1. 已完成\n2) 还差确认", "已完成\n还差确认"),
    ("现在是 `13:41`。", "现在是 13:41。"),
    ("**`完成`**，`**literal**` 保持原意。", "完成，**literal** 保持原意。"),
    ("保持 `**kwargs` 和 `x**2`。", "保持 **kwargs 和 x**2。"),
    ("**Ready**. All done.", "Ready. All done."),
    ("温度 -3°C，值为 2**3 + 4**5。", "温度 -3°C，值为 2**3 + 4**5。"),
    ("#tag 和 C#，版本 1.2；a_b、x*y。", "#tag 和 C#，版本 1.2；a_b、x*y。"),
    ("-5\n- 3\n---\n***", "-5\n- 3\n---\n***"),
    ("**说明**\n```python\n# comment\nx = 2**3\nf(**kwargs)\n```\n好了。",
     "说明\n# comment\nx = 2**3\nf(**kwargs)\n好了。"),
    ("~~~sh\n# comment\nprintf '%s' **\n~~~\n**完成**", "# comment\nprintf '%s' **\n完成"),
    ("    # comment\n    f(**kwargs)\n\t- literal", "    # comment\n    f(**kwargs)\n\t- literal"),
    ("不成对的 ** 和 ` 先保留。", "不成对的 ** 和 ` 先保留。"),
    ("```literal```", "```literal```"),
    ("`" + "x" * 81 + "`", "`" + "x" * 81 + "`"),
])
async def test_plain_reply_is_saved_and_archived(core, repo, source, expected):
    message, _ = repo.receive_message("chat", "给我结论。")
    router = core([ChatResponse(text=source)])
    await router.run_turn("chat")
    reply, = replies(repo)
    assert reply.payload["text"] == expected
    assert repo.get(Message, message.id).covered_by == reply.id
    assert repo.get(Message, message.id).content == "给我结论。"
    archived, = repo.connection.execute("SELECT text FROM archive_fts WHERE source='reply'").fetchall()
    assert archived["text"] == expected
    assert len(router.model.requests) == 1


@pytest.mark.parametrize("user_request,source", [
    ("给我 Python 代码", "# comment\ndef f(**kwargs):\n    return 2**3\n"),
    ("给我 PowerShell 命令", "$value = `\n    'ok'\n# comment\n"),
    ("写个脚本", "#!/bin/sh\n# comment\nprintf '%s' **\n"),
    ("原样输出", "## 标题\n- **literal**\n`literal`"),
    ("Show the source code", "# comment\nx = 2**3\nf(**kwargs)\n"),
    ("Give me a regex", r"^\*\*([^*]+)\*\*$"),
])
async def test_requested_code_and_literals_are_not_rewritten(core, repo, user_request, source):
    router = core([ChatResponse(text=source)])
    repo.receive_message("chat", user_request)
    await router.run_turn("chat")
    assert replies(repo)[0].payload["text"] == source


async def test_question_and_slow_ack_and_completion_are_cleaned(core, repo):
    release = asyncio.Event()

    async def slow(context, arguments):
        await release.wait()
        return {"value": "42", "internal_receipt": "opaque-fixture-id"}

    def complete(request):
        assert any(e.kind == "handle.completed" for e in request.events)
        assert "retell the actual result in your own words" in build_messages(request)[0]["content"]
        return ChatResponse(text="**算好了**，答案是 `42`。")

    router = core([
        ChatResponse(text="**你想算哪一项？**", waiting_user=True),
        ChatResponse(text="**好**，我来算。", tool_calls=[ToolCall(name="slow")]),
        complete,
    ], [Tool("slow", slow, slow=True)])
    first, _ = repo.receive_message("chat", "帮我算一下。")
    await router.run_turn("chat")
    assert replies(repo)[0].payload["text"] == "你想算哪一项？"
    assert repo.get(Message, first.id).state == "waiting_user"
    repo.receive_message("chat", "算第一项。")
    router.start()
    await until(repo, lambda: len(replies(repo)) == 2)
    assert replies(repo)[1].payload["text"] == "好，我来算。"
    assert repo.get(Message, first.id).state == "waiting_handle"
    release.set()
    await until(repo, lambda: repo.get(Message, first.id).state == "answered")
    assert replies(repo)[2].payload["text"] == "算好了，答案是 42。"
    assert len(router.model.requests) == 3


async def test_cleaning_and_natural_status_append_keep_clock_and_waiting(repo, tmp_path):
    def compose(request):
        state, = request.context["created_tasks"]
        repo.update_task(state["task_id"], status="completed")
        return ChatResponse(text="现在是 **13:41**。好，我来整理。", waiting_user=True)

    router = task_router(repo, tmp_path, [ChatResponse(tool_calls=[
        ToolCall(name="create_worker_task", arguments={"goal": "整理"})]), compose])
    try:
        message, _ = repo.receive_message("chat", "现在几点？帮我整理一下。")
        await router.run_turn("chat")
        assert replies(repo)[0].payload["text"] == "现在是 13:41。好，我来整理。\n\n刚看了下，这个任务已经做完了。"
        assert repo.get(Message, message.id).state == "waiting_user"
        assert len(router.model.requests) == 2
    finally:
        await close(router)


@pytest.mark.parametrize("chinese", [True, False])
@pytest.mark.parametrize("mode", ["start", "approval", "error", "revoke", "correction"])
async def test_core_replies_do_not_expose_internals(core, repo, chinese, mode):
    async def slow(context, arguments):
        await asyncio.Event().wait()

    def fail(request):
        raise RuntimeError("fixture_status_500 tool_secret D:/fixture/private.txt")

    tool = Tool("internal_tool", slow, slow=True, action_tiers={"send"} if mode == "approval" else ())
    script = [fail if mode == "error" else ChatResponse(tool_calls=[ToolCall(name=tool.name)])]
    if mode in {"revoke", "correction"}:
        repo.add(Task(conversation_id="chat", goal="active", status="running"))
        if mode == "correction":
            repo.add(Task(conversation_id="chat", goal="second", status="running"))
        script = [classify(mode, revoke_scope="file:D:/fixture/private.txt")]
    router = core(script, [tool])
    message, _ = repo.receive_message("chat", "帮我处理一下。" if chinese else "Please handle this.")
    router.start()
    await until(repo, lambda: bool(replies(repo)))
    text = replies(repo)[0].payload["text"]
    for value in ("internal_tool", "fixture_status_500", "D:/fixture/private.txt", message.id,
                  *(h.id for h in repo.list(Handle)), *(a.id for a in repo.list(Approval))):
        assert value not in text
    if mode == "error":
        assert any("\u3400" <= char <= "\u9fff" for char in text)
        assert any(e.kind == "router.error" and "fixture_status_500" in e.payload["reason"] for e in repo.events())
    else:
        assert any("\u3400" <= char <= "\u9fff" for char in text) == chinese


def test_inbox_only_attention_and_results_without_memory(tmp_path, monkeypatch):
    # The API starts against a disposable workspace; no real scheduler/model work.
    original_which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name: None if name == "git" else original_which(name))
    app = create_app(tmp_path / "core.db", FakeModelClient([]), workspace=tmp_path)
    with TestClient(app) as client:
        client.portal.call(app.state.router.close)
        client.portal.call(app.state.scheduler.close)
        client.portal.call(app.state.dreamer.close)
        def seed():
            repo = app.state.repo
            active = repo.add(Task(conversation_id="chat", goal="working", status="running"))
            approval = repo.add(Task(conversation_id="chat", goal="approval"))
            repo.add(Approval(conversation_id="chat", task_id=approval.id, tool_name="send", action_tiers=["send"]))
            stuck = repo.add(Task(conversation_id="chat", goal="stuck", status="waiting_user"))
            paused = repo.add(Task(conversation_id="chat", goal="paused", status="waiting_user"))
            completed = repo.add(Task(conversation_id="chat", goal="delivered", status="completed", one_shot=True))
            brief = repo.add(Brief(task_id=completed.id, version=1, goal=completed.goal))
            run = repo.add(Run(task_id=completed.id, brief_id=brief.id, status="delivered"))
            result = repo.add(Result(task_id=completed.id, run_id=run.id, summary="整理好了"))
            repo.append_event("chat", "result.created", {"task_id": completed.id, "result": result.model_dump(mode="json")})
            silent = repo.add(Task(conversation_id="chat", goal="silent", status="completed", one_shot=True))
            repo.append_event("chat", "result.silent", {"task_id": silent.id})
            for kind in ("dream.finished", "dream.failed", "memory.profile_changed", "memory.profile_reverted"):
                repo.append_event("dreaming", kind, {"before": "old", "after": "new"})
            return active, approval, stuck, paused, completed, silent

        active, approval, stuck, paused, completed, silent = client.portal.call(seed)
        payload = client.get("/inbox").json()
        assert set(payload) == {"tasks", "external_events"}
        assert payload["external_events"] == []
        items = payload["tasks"]
        assert {item["task_id"] for item in items} == {approval.id, stuck.id, paused.id, completed.id}
        assert all(item["needs_user"] for item in items[:-1]) and items[-1]["task_id"] == completed.id
        assert client.get(f"/inbox/{completed.id}").json()["results"][0]["summary"] == "整理好了"
        history = client.get("/inbox?all=1").json()
        assert set(history) == {"tasks", "external_events"}
        assert history["external_events"] == []
        assert {item["task_id"] for item in history["tasks"]} == {active.id, approval.id, stuck.id, paused.id, completed.id, silent.id}
        properties = client.get("/openapi.json").json()["components"]["schemas"]["InboxResponse"]["properties"]
        assert set(properties) == {"tasks", "external_events"}


async def test_nightly_memory_still_feeds_router_without_announcements(core, repo, tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda _: None)
    monkeypatch.setattr(constants, "DREAM_TIMEZONE", "Asia/Shanghai")
    monkeypatch.setattr(constants, "DREAM_NIGHT_HOUR", 3)
    memory = MemoryStore(tmp_path / "nightly-memory")
    memory.ensure()
    message, _ = repo.receive_message("chat", "我喜欢喝茶")
    repo.classify(message.id, "question")
    repo.reply("chat", "热茶还是冰茶？", [message.id])
    dreamer = Dreamer(repo, FakeModelClient([submit('- 「我喜欢喝茶」\n', [("饮品", "偏爱茶")])]), memory)
    assert dreamer.due(datetime(2026, 11, 10, 20, 0, tzinfo=UTC)) == "nightly"
    await dreamer.run("nightly")
    assert memory.profile() == '- 「我喜欢喝茶」\n'
    assert memory.topic("饮品") == "偏爱茶\n"
    assert memory.watermark()["last_nightly"]

    def answer(request):
        assert "我喜欢喝茶" in request.context["memory"]["profile"]
        assert "Never narrate memory mechanics" in build_messages(request)[0]["content"]
        return ChatResponse(text="喝杯茶吧，正合你口味。")

    router = core([answer])
    router.memory = memory
    repo.receive_message("chat", "喝点什么好？")
    await router.run_turn("chat")
    assert replies(repo)[-1].payload["text"] == "喝杯茶吧，正合你口味。"
