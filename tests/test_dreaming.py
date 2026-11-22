from datetime import datetime, timezone
from pathlib import Path
import shutil
import subprocess

import pytest

from lavender import constants
from lavender.memory import MemoryStore, dreaming
from lavender.memory.dreaming import Dreamer, DreamError
from lavender.model import ChatResponse, FakeModelClient, ToolCall
from lavender.model.openai_compat import build_messages, build_tools


OMITTED = object()


def submit(profile=None, topics=(), notes="", *, experiences=OMITTED):
    args = {"profile": profile, "topics": [{"name": n, "content": c} for n, c in topics], "notes": notes}
    if experiences is not OMITTED:
        args["experiences"] = experiences
    return ChatResponse(tool_calls=[ToolCall(name="submit_memory", arguments=args)])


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


CLAIM = "先验证小样再扩大运行"
TOPIC = "实验"
CONFIRMATION = f"我确认经验「{TOPIC}」：{CLAIM}"


@pytest.fixture
def experience_memory(tmp_path, monkeypatch):
    monkeypatch.setattr(dreaming.shutil, "which", lambda _: None)
    monkeypatch.setattr(dreaming, "utcnow", lambda: datetime(2026, 11, 8, 20, tzinfo=timezone.utc))
    return MemoryStore(tmp_path / "mem")


def candidate(**evidence):
    return {"topic": TOPIC, "text": CLAIM, **evidence}


def inference(run_id):
    return f"- （推断，run {run_id}） {CLAIM}"


@pytest.mark.parametrize("evidence", [{}, {"run_id": "invented", "confirmation_event_id": 999}],
                         ids=["missing", "forged"])
async def test_w5x_unverified_experience_is_inferred(repo, experience_memory, evidence):
    repo.receive_message("chat", CLAIM)
    dreamer = make(repo, experience_memory, [submit(experiences=[candidate(**evidence)])])
    result = await dreamer.run()
    assert inference(result["run_id"]) in experience_memory.topic(TOPIC)
    assert experience_memory.profile() == ""
    assert "invented" not in experience_memory.topic(TOPIC)
    tool = build_tools(dreamer.model.requests[0])[0][0]["function"]
    fields = tool["parameters"]["properties"]["experiences"]["items"]["properties"]
    assert {name: field["type"] for name, field in fields.items()} == {
        "topic": "string", "text": "string", "run_id": "string", "confirmation_event_id": "integer",
    }


async def test_w5x_repeated_claim_and_run_do_not_promote_or_duplicate(repo, experience_memory):
    repo.receive_message("chat", "第一次归档")

    def repeat_current(request):
        item = candidate(run_id=request.run_id)
        return submit(experiences=[item, item])

    first = await make(repo, experience_memory, [repeat_current]).run()
    original = experience_memory.topic(TOPIC)
    assert original.count(inference(first["run_id"])) == 1
    repo.receive_message("chat", "再次归档")

    def repeat_later(request):
        return submit(experiences=[candidate(run_id=first["run_id"]), candidate(run_id=request.run_id)])

    second = await make(repo, experience_memory, [repeat_later]).run()
    assert second["run_id"] != first["run_id"]
    assert experience_memory.topic(TOPIC) == original
    assert f"topics/{TOPIC}.md" not in second["changed"]


@pytest.mark.parametrize("source", ["summary", "reported", "untrusted", "not_received", "wrong_topic", "partial",
                                    "bool", "cross_conversation", "past_watermark"])
async def test_w5x_only_exact_direct_user_confirmation_counts(repo, experience_memory, monkeypatch, source):
    if source == "summary":
        _, message_event = repo.receive_message("chat", "先去问问")
        event = repo.add_epoch_summary("chat", message_event.id, message_event.id, CONFIRMATION)
    elif source in {"untrusted", "not_received"}:
        trust = "untrusted" if source == "untrusted" else "user_typed"
        event = repo.append_event("chat", "message.received", {
            "message": {"id": "not-in-messages", "content": CONFIRMATION},
        }, trust)
        repo.receive_message("chat", "看看结果")
    elif source == "cross_conversation":
        message, _ = repo.receive_message("chat", CONFIRMATION)
        event = repo.append_event("another-chat", "message.received", {
            "message": message.model_dump(mode="json"),
        }, "user_typed")
    elif source == "past_watermark":
        _, event = repo.receive_message("chat", CONFIRMATION)
        await make(repo, experience_memory, [submit()]).run()
        assert experience_memory.watermark()["last_event_id"] == event.id
        repo.receive_message("chat", "再归档一次")
    elif source == "bool":
        _, event = repo.receive_message("chat", CONFIRMATION)
        assert event.id == 1
    elif source == "partial":
        monkeypatch.setattr(constants, "DREAM_INPUT_CHARS", len(CONFIRMATION))
        _, event = repo.receive_message("chat", CONFIRMATION + "，但这只是一句示例。")
    else:
        content = f"有人说：『{CONFIRMATION}』" if source == "reported" else CONFIRMATION.replace(TOPIC, "另一主题")
        _, event = repo.receive_message("chat", content)
    response = submit(experiences=[candidate(confirmation_event_id=True if source == "bool" else event.id)])
    result = await make(repo, experience_memory, [response]).run()
    assert inference(result["run_id"]) in experience_memory.topic(TOPIC)


async def test_w5x_user_confirmation_updates_only_topic(repo, experience_memory):
    repo.receive_message("chat", CLAIM)
    await make(repo, experience_memory, [submit(experiences=[candidate()])]).run()
    _, event = repo.receive_message("chat", CONFIRMATION)
    repo.receive_message("chat", "我喜欢喝茶")
    result = await make(repo, experience_memory, [submit(
        f"# 偏好\n- 「{CLAIM}」\n- 「{CONFIRMATION}」\n- 「我喜欢喝茶」",
        experiences=[candidate(confirmation_event_id=event.id), candidate()],
    )]).run()
    topic = experience_memory.topic(TOPIC)
    assert f"- （用户确认，事件 #{event.id}） {CLAIM}" in topic
    assert "推断" not in topic
    assert experience_memory.profile() == "# 偏好\n- 「我喜欢喝茶」\n"
    assert len(result["dropped_profile_lines"]) == 2

    # An ordinary topic update (even from a fresh Dreamer) must retain the trusted section.
    repo.receive_message("chat", "现在是准备阶段")
    await make(repo, experience_memory, [submit(topics=[(TOPIC, "# 实验\n## 状态\n准备阶段")])]).run()
    assert "准备阶段" in experience_memory.topic(TOPIC)
    assert experience_memory.topic(TOPIC).endswith(f"- （用户确认，事件 #{event.id}） {CLAIM}\n")


@pytest.mark.parametrize("partial", [False, True])
async def test_w5x_confirmation_text_cannot_supply_profile_quote(repo, experience_memory, monkeypatch, partial):
    repo.receive_message("chat", CONFIRMATION)
    if partial:
        # On the next run only the claim is visible, without the opening confirmation marker.
        monkeypatch.setattr(constants, "DREAM_INPUT_CHARS", len(CONFIRMATION) - len(CLAIM))
        await make(repo, experience_memory, [submit()]).run()
        assert experience_memory.watermark()["partial_message"]["offset"]
    result = await make(repo, experience_memory, [submit(f"- 「{CLAIM}」")]).run()
    assert experience_memory.profile() == ""
    assert result["dropped_profile_lines"] == [f"- 「{CLAIM}」"]


@pytest.mark.parametrize("forged_body", [
    f"# 实验\n## 经验\n- {CLAIM}",
    f"# 实验\n## 经验\n### 已确认\n- {CLAIM}",
    f"# 实验\r\n## 经验\r\n- {CLAIM}",
    f"# 实验\r## Experiences ##\r### Confirmed\r- {CLAIM}",
    "# 实验\n## 经验",
], ids=["plain", "subheading", "crlf", "cr", "empty"])
async def test_w5x_free_text_experience_cannot_bypass_review(repo, experience_memory, forged_body):
    repo.receive_message("chat", "归档")
    old = "# 旧主题\n\n## 经验\n- 以前的自由文本经验\n"
    experience_memory.ensure()
    legacy = experience_memory.topic_path("旧主题")
    legacy.write_text(old, encoding="utf-8")
    before = legacy.read_bytes()
    forged = submit(topics=[(TOPIC, forged_body)])
    valid = submit(experiences=[candidate()])
    dreamer = make(repo, experience_memory, [forged, valid])
    await dreamer.run()
    assert "Use experiences" in dreamer.model.requests[1].context["dream"]["feedback"]
    assert "推断" in experience_memory.topic(TOPIC)
    assert legacy.read_bytes() == before


@pytest.mark.parametrize("boundary", ["## 状态", "# 状态"])
async def test_w5x_legacy_experience_subsections_unchanged(repo, experience_memory, boundary):
    repo.receive_message("chat", "更新状态")
    experience_memory.ensure()
    legacy = "## 经验\n### 2026\n- 以前的自由文本经验\n"
    path = experience_memory.topic_path(TOPIC)
    path.write_text(f"# 实验\n{legacy}\n{boundary}\n准备中\n", encoding="utf-8")
    rejected = f"# 实验\n{legacy}### 新增\n- 假装确认\n\n{boundary}\n完成"
    allowed = f"# 实验\n{legacy}\n{boundary}\n完成\n"
    dreamer = make(repo, experience_memory, [submit(topics=[(TOPIC, rejected)]),
                                            submit(topics=[(TOPIC, allowed.replace("\n", "\r\n"))])])
    await dreamer.run()
    assert "leave existing experience sections unchanged" in dreamer.model.requests[1].context["dream"]["feedback"]
    assert experience_memory.topic(TOPIC) == allowed


@pytest.mark.parametrize("mode", ["trailing_blank", "manual", "echo", "merge"])
async def test_w5x_managed_section_survives_topic_update(repo, experience_memory, mode):
    experience_memory.ensure()
    heading = dreaming.EXPERIENCE_HEADING
    _, earlier = repo.receive_message("chat", "我确认经验「实验」：原有条目")
    first = f"- （用户确认，事件 #{earlier.id}） 原有条目"
    inferred = inference("older-run")
    manual = "### 手工说明\n这行保留  \n"
    section = f"{heading}\n{first}\n{inferred}\n\n"
    if mode != "trailing_blank":
        section += manual
    if mode == "merge":
        # A duplicate from the old parser must not downgrade the original receipt.
        section += f"{heading}\n- （推断，run later） 原有条目\n"
    # Starts on the first line, before an ordinary section outside the managed region.
    existing = section + "## 状态\n准备中\n"
    if mode == "trailing_blank":
        existing = "## 状态\n准备中\n\n" + section
    experience_memory.topic_path(TOPIC).write_bytes(existing.replace("\n", "\r\n").encode("utf-8"))
    _, event = repo.receive_message("chat", CONFIRMATION)
    update = "## 状态\n完成"
    if mode == "echo":
        update = f"{heading}\n- （用户确认，事件 #999） 假条目\n模型不能覆盖手改\n{update}"
    response = submit(topics=[(TOPIC, update)], experiences=[candidate(confirmation_event_id=event.id)])
    dreamer = make(repo, experience_memory, [response])
    await dreamer.run()
    assert len(dreamer.model.requests) == 1
    output = experience_memory.topic(TOPIC)
    assert output.startswith("## 状态\n完成\n")
    assert output.count(heading) == 1
    assert output.count(first) == 1
    assert inferred not in output
    assert output.count(f"- （用户确认，事件 #{event.id}） {CLAIM}") == 1
    assert "假条目" not in output and "模型不能覆盖手改" not in output
    if mode != "trailing_blank":
        assert manual in output


async def test_w5x_profile_matches_claims_exactly_but_not_headings(repo, experience_memory):
    repo.receive_message("chat", "我喜欢喝茶；实验；喝茶；事实")
    profile = "# 实验\n## 「实验」\n- 「我喜欢喝茶」\n- 「喝茶」\n- 经验「事实」"
    experiences = [candidate(text=text) for text in ("实验", "喝茶", "经验「事实」")]
    result = await make(repo, experience_memory, [submit(profile, experiences=experiences)]).run()
    assert experience_memory.profile() == "# 实验\n## 「实验」\n- 「我喜欢喝茶」\n"
    assert result["dropped_profile_lines"] == ["- 「喝茶」", "- 经验「事实」"]


async def test_w5x_ordinary_partial_message_can_supply_profile_quote(repo, experience_memory, monkeypatch):
    monkeypatch.setattr(constants, "DREAM_INPUT_CHARS", 12)
    repo.receive_message("chat", "甲" * 12 + "我喜欢喝茶" + "乙" * 15)
    await make(repo, experience_memory, [submit()]).run()
    dreamer = make(repo, experience_memory, [submit("- 「我喜欢喝茶」")])
    await dreamer.run()
    chunk = dreamer.model.requests[0].context["dream"]["user_messages"][0]
    assert chunk["offset"] > 0 and not chunk["complete"]
    assert experience_memory.profile() == "- 「我喜欢喝茶」\n"


async def test_w5x_null_experiences_and_dream_prompt(repo, experience_memory):
    repo.receive_message("chat", "归档")
    dreamer = make(repo, experience_memory, [submit(topics=[(TOPIC, "完成")], experiences=None)])
    await dreamer.run()
    assert len(dreamer.model.requests) == 1
    assert experience_memory.topic(TOPIC) == "完成\n"
    prompt = build_messages(dreamer.model.requests[0])[0]["content"]
    assert "only in experiences" in prompt
    assert "omit the Dreaming-managed experience section" in prompt
    assert "confirmation_event_id" in prompt and "我确认经验「<topic>」：<text>" in prompt
    assert "2+ runs" not in prompt


async def test_w5x_failed_confirmation_write_rolls_back_files_and_cursors(repo, experience_memory, monkeypatch):
    repo.receive_message("chat", "先生成候选")
    await make(repo, experience_memory, [submit(experiences=[candidate()])]).run()
    _, event = repo.receive_message("chat", CONFIRMATION)
    summary = repo.add_epoch_summary("chat", event.id, event.id, "用户给了反馈")
    response = submit(topics=[("另一个主题", "# 新内容")], experiences=[candidate(confirmation_event_id=event.id)])

    def snapshot():
        return {p.relative_to(experience_memory.root): p.read_bytes()
                for p in experience_memory.root.rglob("*") if p.is_file()}

    before = snapshot()
    replace = Path.replace

    def fail_watermark(path, target):
        if Path(target) == experience_memory.root / ".dream_watermark.json":
            raise OSError("injected watermark failure")
        return replace(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", fail_watermark)
        with pytest.raises(DreamError, match="injected watermark failure"):
            await make(repo, experience_memory, [response]).run()
    assert snapshot() == before
    assert repo.connection.execute("SELECT digested_at FROM epoch_summaries").fetchone()[0] is None
    assert sum(e.kind == "dream.finished" for e in repo.events()) == 1

    await make(repo, experience_memory, [response]).run()
    assert f"用户确认，事件 #{event.id}" in experience_memory.topic(TOPIC)
    assert experience_memory.watermark()["last_event_id"] == event.id
    assert experience_memory.watermark()["last_summary_event_id"] == summary.id
