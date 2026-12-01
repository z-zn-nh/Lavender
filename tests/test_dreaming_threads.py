"""Thread notes are bounded Ledger projections, not adapter transcript files."""

from datetime import UTC, datetime
from dataclasses import dataclass
import json

import pytest

from lavender.memory import thread_memory
from lavender.memory.dreaming import DreamError
from lavender.router import Router
from test_dreaming import make, memory, submit


@dataclass(frozen=True)
class Thread:
    id: str
    task: str
    adapter: str


def create(repo, tmp_path, adapter, goal="Review the migration"):
    root = tmp_path / adapter
    root.mkdir(exist_ok=True)
    folder = repo.register_folder(str(root))["id"]
    tid = repo.create_thread(folder, goal=goal, role="reviewer", conversation_id="chat", adapter=adapter)
    return Thread(tid, repo.registered_thread(tid)["task_id"], adapter)


def result(repo, thread, text):
    return repo.append_event("chat", "thread.turn_summary", {
        "task_id": thread.task, "thread_id": thread.id, "source": "thread_turn",
        "status": "delivered", "summary": text,
    }, "untrusted")


def notes(request):
    return request.context["dream"]["thread_notes_untrusted"]


async def test_nightly_thread_only_input_and_restart_do_not_reingest(repo, memory, tmp_path):
    threads = [create(repo, tmp_path, adapter) for adapter in thread_memory.ADAPTERS]
    sources = [result(repo, t, "Migration verified") for t in threads]
    dreamer = make(repo, memory, [submit(notes="Migration verified")])
    assert dreamer.due(datetime(2026, 12, 1, 0, tzinfo=UTC)) == "nightly"
    response = await dreamer.run()
    batch = notes(dreamer.model.requests[0])
    assert {item["kind"] for item in batch} == {"intent", "result"}
    assert {item["adapter"] for item in batch} == set(thread_memory.ADAPTERS)
    assert memory.thread_notes() == batch
    assert memory.watermark()["thread_cursors"] == {t.id: e.id for t, e in zip(threads, sources)}
    assert thread_memory.FILE not in response["changed"] and not response["notes"]
    assert "Migration verified" not in json.dumps(response)
    router = Router(repo, dreamer.model, workspace=tmp_path, memory=memory)
    assert router._memory_context("chat")["thread_notes_untrusted"] == batch
    assert not router._memory_context("unrelated").get("thread_notes_untrusted")

    restarted = make(repo, memory, [])
    await restarted.run()
    assert not restarted.model.requests and memory.thread_notes() == batch
    follow = repo.append_event("chat", "feedback.created", {"task_id": threads[1].task, "text": "Check index"}, "user_typed")
    approval = repo.append_event("chat", "approval.decided", {
        "task_id": threads[1].task, "tool_name": "read_file", "status": "denied",
    }, "user_typed")
    restarted.model.script.append(submit())
    await restarted.run()
    assert [item["event_id"] for item in notes(restarted.model.requests[0])] == [follow.id, approval.id]
    assert memory.watermark()["thread_cursors"][threads[0].id] == sources[0].id
    assert len(memory.thread_notes()) == len(batch) + 2
    await router.close()


async def test_large_output_and_unselected_tool_events_never_enter_notes(repo, memory, tmp_path):
    t = create(repo, tmp_path, "pi_rpc", "Review\n```py\nCODE_SHOULD_NOT_APPEAR\n```")
    repo.append_event("chat", "worker.progress", {"task_id": t.task, "message": "RAW_TOOL_OUTPUT" * 4000})
    source = result(repo, t, "result token=hunter123 " + "x " * 1700 + "TAIL_MARKER")
    dreamer = make(repo, memory, [submit()])
    await dreamer.run()
    batch = notes(dreamer.model.requests[0])
    wire = json.dumps(batch)
    assert all(s not in wire for s in ("RAW_TOOL_OUTPUT", "CODE_SHOULD_NOT_APPEAR", "hunter123", "TAIL_MARKER"))
    outcome = next(item for item in batch if item["event_id"] == source.id)
    assert len(outcome["text"]) <= thread_memory.TEXT_LIMIT and "[REDACTED]" in outcome["text"]


async def test_deleted_threads_and_malformed_transcript_records_do_not_block(repo, memory, tmp_path):
    deleted = create(repo, tmp_path, "pi_rpc", "Deleted thread")
    dreamer = make(repo, memory, [submit(), submit()])
    await dreamer.run()
    result(repo, deleted, "never ingest from deleted thread")
    with repo.connection:
        repo.connection.execute("DELETE FROM threads WHERE id = ?", (deleted.id,))
    usable = create(repo, tmp_path, "codex_app_server")
    result(repo, usable, {"bad": "not a summary"})
    event = result(repo, usable, "valid result without CLI transcript")
    # Simulate disk corruption without changing the real append-only schema.
    with repo.connection:
        repo.connection.execute("PRAGMA ignore_check_constraints = ON")
        try:
            repo.connection.execute("""INSERT INTO events (conversation_id, kind, trust, payload, created_at)
                VALUES ('chat', 'thread.turn_summary', 'untrusted', '{broken', ?)""", (event.created_at.isoformat(),))
        finally:
            repo.connection.execute("PRAGMA ignore_check_constraints = OFF")
    await dreamer.run()
    data = memory.thread_notes()
    assert all(item["thread_id"] == usable.id for item in data)
    assert any(item["event_id"] == event.id and item["text"].startswith("valid result") for item in data)
    assert "not a summary" not in json.dumps(data)
    assert deleted.id not in memory.watermark()["thread_cursors"]


async def test_failed_commit_does_not_advance_thread_cursor(repo, memory, tmp_path, monkeypatch):
    t = create(repo, tmp_path, "claude_agent_sdk")
    result(repo, t, "Reviewed")
    dreamer = make(repo, memory, [submit(), submit()])

    def fail(*args):
        raise DreamError("commit failure")

    with monkeypatch.context() as patcher:
        patcher.setattr(dreamer, "_git_commit", fail)
        with pytest.raises(DreamError, match="private thread batch"):
            await dreamer.run()
    assert not memory.thread_notes() and not memory.watermark().get("thread_cursors")
    await dreamer.run()
    assert notes(dreamer.model.requests[0]) == notes(dreamer.model.requests[1])
    assert memory.thread_notes() == notes(dreamer.model.requests[-1])


async def test_saved_note_without_cursor_is_not_duplicated(repo, memory, tmp_path):
    t = create(repo, tmp_path, "pi_rpc")
    result(repo, t, "Reviewed")
    projected, _ = thread_memory.collect(repo, {}, 1000)
    (memory.root / thread_memory.FILE).write_text(json.dumps(projected), encoding="utf-8")
    await make(repo, memory, [submit()]).run()
    assert memory.thread_notes() == projected
