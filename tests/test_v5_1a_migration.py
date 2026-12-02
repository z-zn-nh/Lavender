from contextlib import closing
import json
import sqlite3

import pytest

from lavender.db import Repository, schema
from lavender.models import Brief, Budget, Run, Schedule, Task


V4_VERSION = 29
V5_TABLES = {"workers", "folders", "threads"}


def old_repository(tmp_path, monkeypatch):
    path = tmp_path / "legacy.db"
    with monkeypatch.context() as legacy:
        legacy.setattr(schema, "MIGRATIONS", schema.MIGRATIONS[:V4_VERSION])
        return Repository(path)


def snapshot(repo):
    return {table: [tuple(row) for row in repo.connection.execute(f"SELECT * FROM {table} ORDER BY rowid")]
            for table in ("tasks", "briefs", "runs", "schedules", "messages", "events")}


def test_v5_upgrade_backfills_only_explicit_task_ownership(tmp_path, monkeypatch):
    with closing(old_repository(tmp_path, monkeypatch)) as legacy:
        def seed(id, *, kind="single_step", context=None, scheduled=False, parent=None, status="open"):
            task = legacy.add(Task(id=id, conversation_id="review", goal=id, kind=kind,
                                   status=status, one_shot=not scheduled, parent_task_id=parent))
            brief = legacy.add(Brief(task_id=task.id, version=1, goal=id,
                                     context=context or {}, budget=Budget(max_tokens=200)))
            legacy.add(Run(task_id=task.id, brief_id=brief.id))
            if scheduled:
                legacy.add_schedule(Schedule(task_id=task.id, enabled=False))
            return task

        seed("async", kind="background", status="completed", context={"background": True})
        seed("unknown-background", kind="background")
        seed("external-background", kind="background", context={"background": True, "worker": {"kind": "external"}})
        seed("child-background", kind="background", parent="async", context={"background": True})
        script = {"script": {"argv": ["job.py"]}, "schedule": {"kind": "interval", "seconds": 60}}
        scheduled = seed("schedule", kind="script", context=script, scheduled=True)
        legacy.add(Brief(task_id=scheduled.id, version=2, goal="new brief",
                         context={**script, "notify": "never"}, budget=Budget(max_seconds=90)))
        seed("notify", kind="script", context=script, scheduled=True)
        seed("no-schedule-row", kind="script", context=script)
        seed("no-schedule-rule", kind="script", context={"script": script["script"]}, scheduled=True)
        seed("pi", context={"worker": {"kind": "pi_rpc"}, "coding": {"repo_path": str(tmp_path)}})
        legacy.register_event_owner("pi", "rss", "historical-owner")
        legacy.receive_message("review", "retain this message")
        legacy.append_event("review", "legacy.note", {"task_id": "pi", "session": "legacy-session"})
        before = snapshot(legacy)
        path = legacy.db_path

    for _ in range(2):
        with closing(Repository(path)) as upgraded:
            rows = upgraded.connection.execute("SELECT * FROM workers ORDER BY id").fetchall()
            assert [(row["id"], row["kind"], row["executor"], row["status"], row["trigger_ref"],
                     row["output_target"], row["task_id"]) for row in rows] == [
                ("async", "async", "builtin", "completed", None, "chat", "async"),
                ("notify", "schedule", "script", "open", "notify", "inbox", "notify"),
                ("schedule", "schedule", "script", "open", "schedule", "silent", "schedule"),
            ]
            assert [json.loads(row["budget"]) for row in rows] == [
                Budget(max_tokens=200).model_dump(), Budget(max_tokens=200).model_dump(),
                Budget(max_seconds=90).model_dump(),
            ]
            assert not upgraded.connection.execute("SELECT * FROM folders").fetchall()
            assert not upgraded.connection.execute("SELECT * FROM threads").fetchall()
            assert snapshot(upgraded) == before
            assert upgraded.find_event_owner("rss", "historical-owner").task_id == "pi"
            assert upgraded.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_v5_migration_rolls_back_tables_and_version_if_backfill_fails(tmp_path, monkeypatch):
    with closing(old_repository(tmp_path, monkeypatch)) as repo:
        connection = repo.connection
        before = snapshot(repo)

        def deny_worker_insert(action, table, *_):
            return sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_INSERT and table == "workers" else sqlite3.SQLITE_OK

        connection.set_authorizer(deny_worker_insert)
        try:
            with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
                schema.migrate(connection)
        finally:
            connection.set_authorizer(None)

        assert not connection.in_transaction
        assert connection.execute("SELECT max(version) FROM schema_version").fetchone()[0] == V4_VERSION
        assert not (V5_TABLES & {row[0] for row in connection.execute("SELECT name FROM sqlite_master")})
        assert snapshot(repo) == before
        schema.migrate(connection)
        assert V5_TABLES <= {row[0] for row in connection.execute("SELECT name FROM sqlite_master")}


def test_v5_registry_constraints_and_folder_normalization(repo, tmp_path):
    connection = repo.connection
    root = tmp_path / "Folder"
    root.mkdir()
    normalized = schema.normalize_folder_root(root)
    assert schema.normalize_folder_root(root / ".." / root.name) == normalized
    with pytest.raises(ValueError, match="absolute"):
        schema.normalize_folder_root("relative")

    task = repo.add(Task(conversation_id="review", goal="legacy identity"))
    with connection:
        connection.execute("INSERT INTO folders VALUES (?, ?)", ("root", normalized))
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            connection.execute("INSERT INTO folders VALUES (?, ?)",
                               ("alias", schema.normalize_folder_root(root / ".." / root.name)))

        worker = "INSERT INTO workers VALUES (?, ?, 'script', 'open', ?, ?, 'silent', ?)"
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            connection.execute(worker, ("bad", "async", None, "{}", "missing"))
        for kind, trigger, budget in [("invalid", None, "{}"), ("subscribe", None, "{}"), ("async", None, "[]")]:
            with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
                connection.execute(worker, ("bad", kind, trigger, budget, task.id))

        thread = (
            "INSERT INTO threads (id, folder_id, task_id, adapter, session_id, role, checkpoint, generation)"
            " VALUES ('thread', ?, ?, 'pi_rpc', 'session', ?, ?, ?)"
        )
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            connection.execute(thread, ("missing", task.id, "writer", None, 0))
        for role, checkpoint, generation in [("owner", None, 0), ("writer", "[]", 0), ("writer", None, -1)]:
            with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
                connection.execute(thread, ("root", task.id, role, checkpoint, generation))
        connection.execute(thread, ("root", task.id, "reviewer", '{"offset": 7}', 1))
    assert connection.execute("SELECT task_id FROM threads").fetchone()[0] == task.id
