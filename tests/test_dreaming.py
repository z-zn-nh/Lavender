from datetime import datetime, timezone
import json
import shutil
import subprocess

import pytest

from lavender import constants
from lavender.memory import MemoryStore
from lavender.memory.dreaming import Dreamer, DreamError
from lavender.model import ChatResponse, FakeModelClient, ToolCall


def submit(profile=None, topics=(), notes=""):
    return ChatResponse(tool_calls=[ToolCall(name="submit_memory", arguments={
        "profile": profile, "topics": [{"name": n, "content": c} for n, c in topics], "notes": notes})])


@pytest.fixture
def memory(tmp_path):
    store = MemoryStore(tmp_path / "mem")
    store.ensure()
    return store


def make(repo, memory, script):
    return Dreamer(repo, FakeModelClient(script), memory)


async def test_dream_writes_profile_topics_index_and_watermark(repo, memory):
    repo.receive_message("chat", "我是广西大学矿物资源工程的学生")
    repo.receive_message("chat", "周三下午有矿物加工学")
    profile = "# 关于我\n- 「我是广西大学矿物资源工程的学生」\n- 喜欢跑步\n- 「我是外星人」\n"
    dreamer = make(repo, memory, [submit(profile, [("课程", "# 课程\n## 状态\n周三下午矿物加工学")])])
    result = await dreamer.run()

    assert memory.profile() == "# 关于我\n- 「我是广西大学矿物资源工程的学生」\n"
    assert set(result["dropped_profile_lines"]) == {"- 喜欢跑步", "- 「我是外星人」"}
    assert "周三下午" in memory.topic("课程")
    assert "- 课程: 课程" in memory.index()
    started = next(e for e in repo.events() if e.kind == "dream.started")
    assert memory.watermark()["last_event_id"] == started.id - 1
    kinds = [e.kind for e in repo.events()]
    assert "dream.finished" in kinds
    assert "memory.profile_changed" in kinds
    if shutil.which("git"):
        assert result["commit"]
        log = subprocess.run(["git", "-C", str(memory.root), "log", "--oneline"], capture_output=True, text=True).stdout
        assert "dream" in log


async def test_watermark_skips_digested_input(repo, memory):
    repo.receive_message("chat", "第一条")
    dreamer = make(repo, memory, [submit(None, [("a", "x")])])
    await dreamer.run()
    request_count = len(dreamer.model.requests)
    second = await dreamer.run()
    assert len(dreamer.model.requests) == request_count
    assert second["changed"] == []

    repo.receive_message("chat", "第二条")
    dreamer.model.script.append(submit())
    await dreamer.run()
    sent = dreamer.model.requests[-1].context["dream"]["user_messages"]
    assert [m["text"] for m in sent] == ["第二条"]


async def test_summaries_are_digested_once(repo, memory):
    first = repo.append_event("chat", "note", {})
    repo.add_epoch_summary("chat", first.id, first.id, "用户在准备期中考试")
    dreamer = make(repo, memory, [submit()])
    await dreamer.run()
    summaries = dreamer.model.requests[0].context["dream"]["summaries"]
    assert [s["summary"] for s in summaries] == ["用户在准备期中考试"]
    assert dreamer.pending_summaries(dreamer._watermark_id()) == []
    digested = repo.connection.execute("SELECT digested_at FROM epoch_summaries").fetchone()[0]
    assert digested is not None


async def test_over_limit_is_retried_with_feedback_then_fails(repo, memory):
    repo.receive_message("chat", "hello")
    huge = "- 「hello」\n" * (constants.PROFILE_LIMIT // 5)
    dreamer = make(repo, memory, [submit(huge), submit(huge)])
    with pytest.raises(DreamError):
        await dreamer.run()
    assert "limit" in dreamer.model.requests[1].context["dream"]["feedback"]
    assert memory.profile() == ""
    assert memory.watermark() == {}
    assert any(e.kind == "dream.failed" for e in repo.events())


async def test_bad_topic_name_then_good_retry(repo, memory):
    repo.receive_message("chat", "hello")
    dreamer = make(repo, memory, [submit(None, [("../escape", "x")]), submit(None, [("ok", "fine")])])
    result = await dreamer.run()
    assert result["changed"] == ["topics/ok.md", "INDEX.md"]
    assert not (memory.root.parent / "escape.md").exists()


async def test_missing_submit_call_is_rejected(repo, memory):
    repo.receive_message("chat", "hello")
    dreamer = make(repo, memory, [ChatResponse(text="done"), ChatResponse(text="done")])
    with pytest.raises(DreamError, match="submit_memory"):
        await dreamer.run()


async def test_due_threshold_and_nightly(repo, memory):
    dreamer = make(repo, memory, [])
    night = datetime(2026, 11, 8, 20, 0, tzinfo=timezone.utc)  # 04:00 Asia/Shanghai
    day_early = datetime(2026, 11, 8, 18, 0, tzinfo=timezone.utc)  # 02:00 Asia/Shanghai
    assert dreamer.due(night) is None  # nothing new
    repo.receive_message("chat", "hi")
    assert dreamer.due(day_early) is None
    assert dreamer.due(night) == "nightly"
    for _ in range(constants.DREAM_SUMMARY_THRESHOLD):
        event = repo.append_event("chat", "note", {})
        repo.add_epoch_summary("chat", event.id, event.id, "s")
    assert dreamer.due(day_early) == "threshold"


async def test_profile_quotes_must_match_archive(repo, memory):
    repo.receive_message("chat", "我喜欢喝冰美式")
    dreamer = make(repo, memory, [])
    cleaned, dropped = dreamer.clean_profile("- 「喜欢喝冰美式」\n- “我讨厌咖啡”\n", [])
    assert cleaned == "- 「喜欢喝冰美式」\n"
    assert dropped == ["- “我讨厌咖啡”"]
