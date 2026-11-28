from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone
from threading import Barrier
import sqlite3

import pytest

from lavender.db import Repository, schema
from lavender.events.models import SourceEvent
from lavender.models import Brief, Run, Task


DUE = datetime(2026, 11, 28, 12, tzinfo=UTC)


def register(repo, kind):
    task = repo.add(Task(conversation_id="default", goal=f"Test {kind} trigger"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal=task.goal))
    with repo.connection:
        repo.connection.execute(
            "INSERT INTO workers(id, kind, executor, status, trigger_ref, budget, output_target, task_id)"
            " VALUES (?, ?, 'script', 'open', ?, '{}', 'silent', ?)",
            (task.id, kind, None if kind == "async" else "rule-1", task.id),
        )
    return task, brief


def test_schedule_replay_after_restart_uses_canonical_utc_and_original_run(repo):
    task, brief = register(repo, "schedule")
    first = repo.queue_worker_trigger(task.id, due_at=DUE)
    repo.finish_run(first.id, "cancelled")
    before = repo.events()
    with closing(Repository(repo.db_path)) as reopened:
        same_time = DUE.astimezone(timezone(timedelta(hours=8)))
        found = reopened.queue_worker_trigger(task.id, due_at=same_time)
        assert (found.id, found.status, found.brief_id) == (first.id, "cancelled", brief.id)
        assert reopened.events() == before
        assert reopened.queue_worker_trigger(task.id, due_at=DUE + timedelta(minutes=1)).id != first.id
        assert len(reopened.list(Run, task_id=task.id)) == 2
    key = repo.connection.execute(
        "SELECT due_at FROM worker_triggers WHERE run_id = ?", (first.id,),
    ).fetchone()[0]
    assert key == DUE.isoformat()


def test_subscription_scopes_receipt_to_worker_even_with_same_upstream_id(repo):
    task, _ = register(repo, "subscribe")
    other, _ = register(repo, "subscribe")
    # Same GUID in two feeds: the existing source pipeline gives separate receipt IDs.
    event = SourceEvent(source="rss", external_id="same-guid")
    receipts = []
    for suffix in ("one", "two"):
        record, _ = repo.receive_source_event(event, rss_feed=f"https://example.test/{suffix}")
        receipts.append(repo.finish_source_event(record.id, "received", stage="ignored"))
    first = repo.queue_worker_trigger(task.id, source_event_id=receipts[0].id)
    before = repo.events()
    assert repo.queue_worker_trigger(task.id, source_event_id=receipts[0].id) == first
    assert repo.events() == before
    second = repo.queue_worker_trigger(task.id, source_event_id=receipts[1].id)
    other_run = repo.queue_worker_trigger(other.id, source_event_id=receipts[0].id)
    assert len({first.id, second.id, other_run.id}) == 3
    assert other_run.task_id == other.id
    assert repo.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_duplicate_concurrent_schedule_creates_one_run_and_one_event(repo):
    task, _ = register(repo, "schedule")
    barrier = Barrier(2, timeout=10)

    def queue():
        with closing(Repository(repo.db_path)) as connection:
            barrier.wait()
            return connection.queue_worker_trigger(task.id, due_at=DUE).id

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(queue) for _ in range(2)]
        first, second = [future.result(timeout=15) for future in futures]
    assert first == second
    assert [run.id for run in repo.list(Run, task_id=task.id)] == [first]
    assert [event.payload["id"] for event in repo.events() if event.kind == "runs.created"] == [first]


def test_failed_trigger_insert_rolls_back_run_and_creation_event(repo):
    task, _ = register(repo, "schedule")
    before = repo.events()
    with repo.connection:
        repo.connection.execute(
            "CREATE TEMP TRIGGER fail_occurrence BEFORE INSERT ON worker_triggers"
            " BEGIN SELECT RAISE(ABORT, 'injected occurrence failure'); END",
        )
    with pytest.raises(sqlite3.IntegrityError, match="injected occurrence failure"):
        repo.queue_worker_trigger(task.id, due_at=DUE)
    assert not repo.connection.in_transaction
    assert repo.events() == before and repo.list(Run, task_id=task.id) == []
    assert repo.connection.execute("SELECT count(*) FROM worker_triggers").fetchone()[0] == 0
    with repo.connection:
        repo.connection.execute("DROP TRIGGER fail_occurrence")
    assert repo.queue_worker_trigger(task.id, due_at=DUE).status == "pending"


def test_trigger_rejects_wrong_kind_and_unfinalized_receipts(repo):
    task, _ = register(repo, "subscribe")
    pending, _ = repo.receive_source_event(SourceEvent(source="rss", external_id="pending"))
    for options in ({}, {"due_at": DUE, "source_event_id": pending.id}, {"due_at": DUE.replace(tzinfo=None)},
                    {"due_at": DUE}, {"source_event_id": True}, {"source_event_id": pending.id + 1},
                    {"source_event_id": pending.id}):
        with pytest.raises(ValueError):
            repo.queue_worker_trigger(task.id, **options)
    assert repo.list(Run, task_id=task.id) == []


def test_upgrade_does_not_guess_occurrence_for_legacy_run(tmp_path, monkeypatch):
    db = tmp_path / "legacy.db"
    with monkeypatch.context() as previous:
        previous.setattr(schema, "MIGRATIONS", schema.MIGRATIONS[:31])
        with closing(Repository(db)) as repo:
            task, brief = register(repo, "schedule")
            run = repo.add(Run(task_id=task.id, brief_id=brief.id, created_at=DUE))
            before = repo.events()
    with closing(Repository(db)) as upgraded:
        assert upgraded.get(Run, run.id) == run
        assert upgraded.events() == before
        assert upgraded.connection.execute("SELECT count(*) FROM worker_triggers").fetchone()[0] == 0
