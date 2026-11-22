import sqlite3

import pytest
from pydantic import ValidationError

from lavender.db import Repository, replay_messages
from lavender.db.schema import MIGRATIONS, migrate, schema_markdown
from lavender.models import Approval, Brief, Handle, Message, Result, Run, SideEffect, Task, Usage
from lavender.models.common import utcnow


def test_schema_wal_migration_and_append_only(repo):
    assert repo.connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert repo.connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    migrate(repo.connection)
    assert [row[0] for row in repo.connection.execute("SELECT version FROM schema_version")] == list(
        range(1, len(MIGRATIONS) + 1))
    event = repo.append_event("chat", "test", {})
    for sql in ("UPDATE events SET kind='changed'", "DELETE FROM events"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            with repo.connection:
                repo.connection.execute(sql)
    assert repo.events() == [event]


def test_row_roundtrips_versions_and_references(repo):
    task = repo.add(Task(conversation_id="chat", goal="Draft"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal="First"))
    next_brief = repo.add(Brief(task_id=task.id, version=2, goal="Revised"))
    run = repo.add(Run(task_id=task.id, brief_id=next_brief.id, lease_until=utcnow(),
                       usage=Usage(input_tokens=42), snapshot_ref="checkpoint", retry_count=1))
    approval = repo.add(Approval(conversation_id="chat", tool_name="send", action_tiers=["send"]))
    effect = repo.add(SideEffect(conversation_id="chat", run_id=run.id, action="send", resource_key="account:mail"))
    result = repo.add(Result(task_id=task.id, run_id=run.id, summary="Done", artifacts=["report.txt"]))
    for row in (task, brief, next_brief, run, approval, effect, result):
        assert repo.get(type(row), row.id) == row
    before = repo.events()
    with pytest.raises(sqlite3.IntegrityError):
        repo.add(Brief(task_id=task.id, version=2, goal="Duplicate"))
    assert repo.events() == before
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        with repo.connection:
            repo.connection.execute("UPDATE briefs SET goal='changed'")
    other = repo.add(Task(conversation_id="chat", goal="Other"))
    with pytest.raises(sqlite3.IntegrityError):
        repo.add(Run(task_id=other.id, brief_id=brief.id))
    with pytest.raises(ValidationError):
        Result(task_id=task.id, summary="x" * 4001)


def test_ledger_transitions_and_replay(repo, tmp_path):
    first, _ = repo.receive_message("chat", "Draft this")
    second, _ = repo.receive_message("chat", "Use a warm tone")
    assert first.state == "open" and first.covered_by is None
    repo.classify(first.id, "new_work")
    repo.classify(second.id, "new_work")
    handle = repo.start_handle(Handle(conversation_id="chat", tool_name="draft", message_ids=[first.id, second.id]))
    acknowledgment = repo.reply("chat", "Working", [first.id, second.id], preserve_wait=True)
    assert {m.state for m in repo.list(Message)} == {"waiting_handle"}
    assert {m.covered_by for m in repo.list(Message)} == {acknowledgment.id}
    repo.transition_handle(handle.id, "running")
    repo.transition_handle(handle.id, "completed", result={"file": "draft.md"})
    assert {m.state for m in repo.list(Message)} == {"open"}
    question = repo.reply("chat", "Which title?", [first.id, second.id], waiting_user=True)
    assert {m.state for m in repo.list(Message)} == {"waiting_user"}
    assert {m.covered_by for m in repo.list(Message)} == {question.id}
    answer = repo.reply("chat", "Here is the draft", [first.id, second.id])
    assert {m.covered_by for m in repo.list(Message)} == {answer.id}
    assert {m.state for m in repo.list(Message)} == {"answered"}
    with pytest.raises(ValueError, match="Invalid handle transition"):
        repo.transition_handle(handle.id, "running")
    expected = {m.id: m for m in repo.list(Message)}
    assert replay_messages(repo.events()) == expected
    reopened = Repository(tmp_path / "core.db")
    try:
        assert replay_messages(reopened.events()) == expected
        assert {m.id: m for m in reopened.list(Message)} == expected
    finally:
        reopened.close()


def test_reply_atomicity_and_conversation_isolation(repo):
    first, _ = repo.receive_message("one", "hello")
    second, _ = repo.receive_message("two", "hello")
    events = repo.events()
    with pytest.raises(ValueError, match="another conversation"):
        repo.reply("one", "Hi", [first.id, second.id])
    assert repo.events() == events
    assert repo.get(Message, first.id).state == "open"


def test_trust_and_event_cursor(repo):
    _, typed = repo.receive_message("chat", "hello")
    event = repo.append_event("chat", "derived", {}, "user_typed", sources=("core", "untrusted"))
    assert typed.trust == "user_typed"
    assert event.trust == "untrusted"
    assert repo.events(after=typed.id) == [event]


def test_schema_document_is_generated_from_migrations():
    from pathlib import Path

    assert Path("docs/schema.md").read_text(encoding="utf-8") == schema_markdown()
