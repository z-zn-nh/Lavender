import json
from pathlib import Path
import shutil
import sqlite3

import pytest

from lavender.db import Repository
from lavender.db.schema import MIGRATIONS
from lavender.memory import MemoryStore
from lavender.memory.tools import memory_tools
from lavender.model import ChatResponse, ToolCall
from lavender.models import Message
from lavender.router import Tool

from conftest import classify


def call(name, arguments=None):
    return ChatResponse(tool_calls=[ToolCall(name=name, arguments=arguments or {})])


# Archive search -----------------------------------------------------------

def test_archive_finds_chinese_and_english_messages_and_replies(repo):
    message, _ = repo.receive_message("chat", "明天下午去图书馆借地质学教材")
    repo.receive_message("chat", "Remind me about the quarterly report")
    repo.reply("chat", "好的，已经记下图书馆的事。", [message.id])

    chinese = repo.search_archive("图书馆")
    assert {hit["source"] for hit in chinese} == {"message", "reply"}
    assert any(hit["ref_id"] == message.id for hit in chinese)
    english = repo.search_archive("quarterly")
    assert len(english) == 1
    assert "quarterly report" in english[0]["snippet"]


@pytest.mark.parametrize("query", ['"', 'a" OR "b', "x*", "NEAR(a b)", "col:val", "a AND"])
def test_archive_treats_fts_syntax_literally(repo, query):
    repo.receive_message("chat", f"literal {query} text")
    hits = repo.search_archive(query)
    assert any(query in hit["snippet"] for hit in hits)
    assert repo.search_archive(query + "zzz-not-there") == []


def test_archive_short_query_uses_like(repo):
    repo.receive_message("chat", "我想去爬山")
    repo.receive_message("chat", "100%_done")
    assert len(repo.search_archive("爬山")) == 1
    assert len(repo.search_archive("%_")) == 1
    assert repo.search_archive("游泳") == []


def test_migration_backfills_existing_messages(tmp_path):
    path = tmp_path / "old.db"
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
    for version, sql in enumerate(MIGRATIONS[:3], start=1):
        connection.executescript(sql)
        connection.execute("INSERT INTO schema_version VALUES (?, 'x')", (version,))
    payload = {"message": {"id": "m1", "content": "旧消息里的矿物资源"}}
    connection.execute(
        "INSERT INTO events(conversation_id, kind, trust, payload, created_at) VALUES (?, ?, ?, ?, ?)",
        ("chat", "message.received", "user_typed", json.dumps(payload, ensure_ascii=False), "2026-01-01T00:00:00"))
    connection.commit()
    connection.close()

    repo = Repository(path)
    try:
        hits = repo.search_archive("矿物资源")
        assert [hit["ref_id"] for hit in hits] == ["m1"]
    finally:
        repo.close()


def test_epoch_summaries_are_immutable_except_digested_at(repo):
    first = repo.append_event("chat", "note", {})
    repo.add_epoch_summary("chat", first.id, first.id, "summary one")
    repo.connection.execute("UPDATE epoch_summaries SET digested_at = 'now'")
    with pytest.raises(sqlite3.IntegrityError):
        repo.connection.execute("UPDATE epoch_summaries SET summary = 'changed'")
    with pytest.raises(sqlite3.IntegrityError):
        repo.connection.execute("DELETE FROM epoch_summaries")
    with pytest.raises(ValueError):
        repo.add_epoch_summary("chat", first.id, first.id, "overlap")


# Epoch --------------------------------------------------------------------

def summarize(text="早先的对话摘要"):
    def step(request):
        assert request.phase == "summarize"
        assert request.events
        return ChatResponse(text=text)
    return step


async def test_epoch_rolls_past_high_water(core, repo):
    repo.receive_message("chat", "第一条消息 " + "x" * 400)
    router = core([classify(), ChatResponse(text="收到第一条。" + "y" * 400), summarize(),
                   classify(), ChatResponse(text="收到第二条。")])
    router.epoch_high_water_tokens = 100
    await router.run_turn("chat")

    rolled = [event for event in repo.events() if event.kind == "epoch.rolled"]
    assert len(rolled) == 1
    start = repo.epoch_start("chat")
    assert start == rolled[0].payload["last_event_id"]

    repo.receive_message("chat", "第二条消息")
    router.epoch_high_water_tokens = 10_000
    await router.run_turn("chat")
    act = [request for request in router.model.requests if request.phase == "act"][-1]
    assert all(event.id > start for event in act.events)
    summaries = act.context["memory"]["summaries"]
    assert [item["summary"] for item in summaries] == ["早先的对话摘要"]
    assert summaries[0]["epoch"] == 1


async def test_epoch_summary_failure_keeps_epoch_and_reply(core, repo):
    message, _ = repo.receive_message("chat", "hello " + "x" * 400)

    def broken(request):
        raise RuntimeError("model down")

    router = core([classify(), ChatResponse(text="Hi there."), broken])
    router.epoch_high_water_tokens = 10
    await router.run_turn("chat")

    assert repo.get(Message, message.id).state == "answered"
    assert repo.epoch_start("chat") == 0
    failed = [event for event in repo.events() if event.kind == "epoch.failed"]
    assert len(failed) == 1
    assert "model down" in failed[0].payload["reason"]


async def test_empty_summary_does_not_roll(core, repo):
    repo.receive_message("chat", "hello " + "x" * 400)
    router = core([classify(), ChatResponse(text="Hi."), ChatResponse(text="  ")])
    router.epoch_high_water_tokens = 10
    await router.run_turn("chat")
    assert repo.epoch_start("chat") == 0
    assert any(event.kind == "epoch.failed" for event in repo.events())


# Tool output truncation -----------------------------------------------------

async def _big(context, arguments):
    return "B" * arguments.get("size", 5000)


async def test_long_tool_output_is_clipped_and_saved(core, repo, tmp_path):
    repo.receive_message("chat", "run big")
    big = Tool("big", _big)
    router = core([classify(), call("big", {"size": 5000}), ChatResponse(text="done")], [big])
    await router.run_turn("chat")

    request = router.model.requests[-1]
    value = request.tool_results[0].value
    assert isinstance(value, str)
    assert "[truncated, full: " in value
    assert len(value) < 5000
    path = Path(value.split("[truncated, full: ")[1].split("]")[0])
    assert path.is_file()
    assert json.loads(path.read_text(encoding="utf-8")) == "B" * 5000
    completed = [event for event in repo.events() if event.kind == "tool.completed"]
    assert completed[0].payload["result"] == value


async def test_turn_limit_gives_only_paths(core, repo):
    repo.receive_message("chat", "run many")
    big = Tool("big", _big)
    calls = ChatResponse(tool_calls=[ToolCall(name="big", arguments={"size": 2900}) for _ in range(5)])
    router = core([classify(), calls, ChatResponse(text="done")], [big])
    await router.run_turn("chat")

    values = [result.value for result in router.model.requests[-1].tool_results]
    assert all(isinstance(value, str) for value in values[:3])
    assert values[3:] == [{"truncated": True, "full": values[3]["full"]},
                          {"truncated": True, "full": values[4]["full"]}]
    assert Path(values[4]["full"]).is_file()


# Memory directory -----------------------------------------------------------

def test_memory_store_initializes_layout(tmp_path):
    store = MemoryStore(tmp_path / "mem")
    store.ensure()
    assert (tmp_path / "mem" / "PROFILE.md").is_file()
    assert (tmp_path / "mem" / "INDEX.md").is_file()
    assert (tmp_path / "mem" / "topics").is_dir()
    assert store.watermark() == {}
    if shutil.which("git"):
        assert (tmp_path / "mem" / ".git").is_dir()
    store.ensure()  # idempotent
    assert store.profile() == ""


@pytest.mark.parametrize("name", ["../x", "a/b", "a\\b", "", "..", "x.md"])
def test_topic_rejects_bad_names(tmp_path, name):
    store = MemoryStore(tmp_path / "mem")
    store.ensure()
    with pytest.raises(ValueError):
        store.topic(name)


async def test_read_topic_and_search_tools(core, repo, tmp_path):
    store = MemoryStore(tmp_path / "memory")
    store.ensure()
    (store.topics_dir / "课程.md").write_text("矿物加工学周三上课", encoding="utf-8")
    repo.receive_message("chat", "上次说的矿物加工学")
    router = core([classify(), call("read_topic", {"name": "课程"}), call("read_topic", {"name": "缺失"}),
                   call("read_topic", {"name": "../PROFILE"}), call("search_archive", {"query": "矿物加工"}),
                   ChatResponse(text="ok")], memory_tools())
    await router.run_turn("chat")

    results = router.model.requests[-1].tool_results
    assert results[0].value == {"name": "课程", "content": "矿物加工学周三上课"}
    assert results[1].error is not None
    assert results[2].error is not None
    assert results[3].value[0]["source"] == "message"
    assert router.model.requests[-1].context["memory"]["profile"] == ""
