"""Regressions for review 06c; memory Git operations are simulated."""

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess

import pytest

from lavender import constants
from lavender.memory import MemoryStore
from lavender.memory import dreaming
from lavender.memory.dreaming import Dreamer, DreamError
from lavender.model import ChatResponse, FakeModelClient, ToolCall


def submit(profile=None, topics=()):
    return ChatResponse(tool_calls=[ToolCall(name="submit_memory", arguments={
        "profile": profile, "topics": [{"name": name, "content": text} for name, text in topics]})])


@pytest.fixture
def memory(tmp_path, monkeypatch):
    monkeypatch.setattr(dreaming.shutil, "which", lambda _: None)
    store = MemoryStore(tmp_path / "mem")
    store.ensure()
    return store


def snapshot(memory):
    return {str(p.relative_to(memory.root)): p.read_bytes() for p in memory.root.rglob("*") if p.is_file()}


def test_06c_1_headings_validate_every_quote(repo, memory):
    repo.receive_message("chat", "I like tea")
    dreamer = Dreamer(repo, FakeModelClient([]), memory)
    bad = '# 「never said this」'
    mixed = '## 「I like tea」 and "made up"'
    cleaned, dropped = dreamer.clean_profile('# Profile\n## 「I like tea」\n' + bad + '\n' + mixed, [])
    assert cleaned == '# Profile\n## 「I like tea」\n'
    assert dropped == [bad, mixed]


async def test_06c_2_late_summary_is_consumed_with_separate_cursor(repo, memory):
    _, first = repo.receive_message("chat", "remember")
    dreamer = Dreamer(repo, FakeModelClient([submit(), submit(), submit()]), memory)
    await dreamer.run()
    old_watermark = (memory.root / ".dream_watermark.json").read_bytes()
    rolled = repo.add_epoch_summary("chat", first.id, first.id, "late summary")
    night = datetime(2026, 11, 8, 20, tzinfo=timezone.utc)
    assert dreamer.due(night) == "nightly"
    await dreamer.run()
    assert [s["summary"] for s in dreamer.model.requests[-1].context["dream"]["summaries"]] == ["late summary"]
    assert memory.watermark()["last_summary_event_id"] == rolled.id
    assert repo.connection.execute("SELECT digested_at FROM epoch_summaries").fetchone()[0]
    await dreamer.run()
    assert len(dreamer.model.requests) == 2
    # Restoring memory's cursor replays summaries even if the DB records digestion.
    (memory.root / ".dream_watermark.json").write_bytes(old_watermark)
    await dreamer.run()
    assert len(dreamer.model.requests) == 3


@pytest.mark.parametrize("failure_path", ["topics/b.md", "INDEX.md", ".dream_watermark.json"])
async def test_06c_3_partial_write_restores_entire_batch(repo, memory, monkeypatch, failure_path):
    _, event = repo.receive_message("chat", "I like tea")
    repo.add_epoch_summary("chat", event.id, event.id, "summary")
    (memory.root / "PROFILE.md").write_text("# old\n", encoding="utf-8")
    memory.topic_path("a").write_text("old a\n", encoding="utf-8")
    before = snapshot(memory)
    dreamer = Dreamer(repo, FakeModelClient([submit('- 「I like tea」', [("a", "new a"), ("b", "new b")])]), memory)
    original_write, original_replace = Path.write_text, Path.replace
    failed = []
    target = memory.root / failure_path

    def write(path, *args, **kwargs):
        if path == target and not failed:
            failed.append(True)
            raise OSError("injected write failure")
        return original_write(path, *args, **kwargs)

    def replace(path, destination):
        if Path(destination) == target and not failed:
            failed.append(True)
            raise OSError("injected write failure")
        return original_replace(path, destination)

    monkeypatch.setattr(Path, "write_text", write)
    monkeypatch.setattr(Path, "replace", replace)
    with pytest.raises(DreamError, match="injected write failure"):
        await dreamer.run()
    assert failed
    assert snapshot(memory) == before
    assert repo.connection.execute("SELECT digested_at FROM epoch_summaries").fetchone()[0] is None
    kinds = [e.kind for e in repo.events()]
    assert kinds.count("dream.failed") == 1
    assert "dream.finished" not in kinds


@pytest.mark.parametrize("failure", ["add", "diff", "commit", "missing_git"])
async def test_06c_4_git_failure_rolls_back_without_success(repo, memory, monkeypatch, failure):
    _, event = repo.receive_message("chat", "I like tea")
    repo.add_epoch_summary("chat", event.id, event.id, "summary")
    git_dir = memory.root / ".git"
    git_dir.mkdir()
    (git_dir / "index").write_bytes(b"previous staging")
    before = snapshot(memory)
    monkeypatch.setattr(dreaming.shutil, "which", lambda _: None if failure == "missing_git" else "git")

    def run(argv, **kwargs):
        command = next((c for c in ("add", "diff", "commit", "rev-parse") if c in argv), "")
        if command == "add":
            (git_dir / "index").write_bytes(b"new staging")
        if command == failure:
            if command == "diff":
                return subprocess.CompletedProcess(argv, 128)
            raise subprocess.CalledProcessError(1, argv, stderr=b"commit failed")
        return subprocess.CompletedProcess(argv, 1 if command == "diff" else 0, stdout="abc123\n")

    monkeypatch.setattr(dreaming.subprocess, "run", run)
    dreamer = Dreamer(repo, FakeModelClient([submit('- 「I like tea」', [("new", "content")])]), memory)
    with pytest.raises(DreamError):
        await dreamer.run()
    assert snapshot(memory) == before
    assert repo.connection.execute("SELECT digested_at FROM epoch_summaries").fetchone()[0] is None
    assert any(e.kind == "dream.failed" for e in repo.events())
    assert not any(e.kind == "dream.finished" for e in repo.events())


@pytest.mark.parametrize("retry_succeeds", [False, True])
async def test_06c_5_index_limit_retries_before_any_write(repo, memory, retry_succeeds):
    repo.receive_message("chat", "hello")
    # Keep an existing topic to ensure validation covers the merged final INDEX.
    memory.topic_path("existing").write_text("# Existing\n", encoding="utf-8")
    before = snapshot(memory)
    huge = [(f"t{i:02}", "x" * 80) for i in range(60)]
    small = [("tiny", "Short")]

    def retry(request):
        assert snapshot(memory) == before
        assert "INDEX" in request.context["dream"]["feedback"]
        assert "3000" in request.context["dream"]["feedback"]
        return submit(topics=small if retry_succeeds else huge)

    dreamer = Dreamer(repo, FakeModelClient([submit(topics=huge), retry]), memory)
    if retry_succeeds:
        await dreamer.run()
        assert set(memory.list_topics()) == {"existing", "tiny"}
        assert len(memory.index()) <= constants.INDEX_LIMIT
    else:
        with pytest.raises(DreamError, match="INDEX"):
            await dreamer.run()
        assert snapshot(memory) == before
        assert any(e.kind == "dream.failed" for e in repo.events())
    assert len(dreamer.model.requests) == 2


async def test_06c_6_long_message_resumes_without_loss_across_runs(repo, memory):
    content = "甲" * 30000 + "乙" * 30000 + "丙" * 30000 + "丁" * 10000
    _, event = repo.receive_message("chat", content)
    _, next_event = repo.receive_message("chat", "next message")
    seen = []
    for index in range(4):
        # A new instance must resume the persisted message offset.
        dreamer = Dreamer(repo, FakeModelClient([submit()]), memory)
        await dreamer.run()
        messages = dreamer.model.requests[0].context["dream"]["user_messages"]
        assert sum(len(m["text"]) for m in messages) <= constants.DREAM_INPUT_CHARS
        seen.extend(m["text"] for m in messages if m["event_id"] == event.id)
        if index < 3:
            assert memory.watermark()["last_event_id"] < event.id
        else:
            assert memory.watermark()["last_event_id"] >= next_event.id
            assert messages[-1]["text"] == "next message"
    assert "".join(seen) == content
