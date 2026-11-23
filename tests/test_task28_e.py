"""W5n: retired Coordinator compatibility and disabled legacy bindings."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from fastapi.testclient import TestClient

from lavender.automations import build_automation
from lavender.db import Repository, schema
from lavender.db.schema import MIGRATIONS, migrate
from lavender.events import FlashJudge, ingest
from lavender.events.models import SourceEvent
from lavender.model import ChatResponse, FakeModelClient, ToolCall
from lavender.models import Brief, Budget, Permissions, Task, Ticket
from lavender.server import create_app
from lavender.worker.loop import Worker


def _close_background(app, client):
    client.portal.call(app.state.router.close)
    client.portal.call(app.state.scheduler.close)
    client.portal.call(app.state.dreamer.close)


def test_legacy_owner_registry_is_preserved_but_listed_as_disabled(repo, tmp_path):
    task = repo.add(Task(conversation_id="chat", goal="Legacy RSS dossier"))
    repo.add(Brief(task_id=task.id, version=1, goal=task.goal))
    owner = repo.register_event_owner(task.id, "rss", "author@example.test")
    event = repo.append_event("chat", "coordinator.notice", {"text": "historical"})

    app = create_app(db_path=tmp_path / "core.db", workspace=tmp_path, model=FakeModelClient([]))
    with TestClient(app) as client:
        _close_background(app, client)
        response = client.get("/sources/legacy-bindings")
        assert response.status_code == 200
        (binding,) = response.json()["bindings"]
        assert binding["task_id"] == owner.task_id
        assert binding["thread_key"] == "author@example.test"
        assert binding["target"] == task.goal and binding["disabled"] is True
        assert "手动重绑" in binding["reason"]
        assert client.portal.call(lambda: app.state.repo.events(conversation_id="chat"))[-1].id == event.id
        assert client.portal.call(lambda: app.state.repo.event_owners()) == [owner]
        assert client.portal.call(lambda: app.state.repo.event_owners(task_id=owner.task_id)) == [owner]


def test_coordinator_compatibility_flag_fails_before_creating_anything(tmp_path):
    app = create_app(db_path=tmp_path / "core.db", workspace=tmp_path, model=FakeModelClient([]))
    with TestClient(app) as client:
        _close_background(app, client)
        repo = app.state.repo
        before = client.portal.call(lambda: (len(repo.list(Task)), len(repo.events())))
        response = client.post("/tasks", json={"goal": "old request", "coordinator": True})
        assert response.status_code == 409
        assert "disabled" in response.json()["detail"].lower()
        assert client.portal.call(lambda: (len(repo.list(Task)), len(repo.events()))) == before
        assert client.portal.call(lambda: repo.connection.execute("SELECT count(*) FROM runs").fetchone()[0]) == 0
        ordinary = client.post("/tasks", json={"goal": "ordinary"})
        assert ordinary.status_code == 201


def test_ingest_never_routes_or_calls_model_for_legacy_owner(repo):
    task = repo.add(Task(conversation_id="chat", goal="Old owner", coordinator_enabled=True))
    repo.add(Brief(task_id=task.id, version=1, goal=task.goal))
    repo.register_event_owner(task.id, "rss", "author@example.test")
    event = SourceEvent(source="rss", external_id="item-1", author="author@example.test")

    import asyncio
    from lavender.events import ingest

    record = asyncio.run(ingest(repo, event))
    assert record.stage == "ignored" and record.owner_task_id is None
    assert not [item for item in repo.events() if item.kind.startswith("coordinator.")]


async def test_legacy_owner_does_not_suppress_zero_token_reminder_or_independent_judge(repo):
    task = repo.add(Task(conversation_id="chat", goal="Old owner", coordinator_enabled=True))
    repo.add(Brief(task_id=task.id, version=1, goal=task.goal))
    repo.register_event_owner(task.id, "rss", "author@example.test")
    repo.add_automation(build_automation("new rule", {"source": "rss"}, {"text": "handled"},
                                         trigger_kind="event"))
    model = FakeModelClient([ChatResponse(text="HANDLE accepted")])
    judge = FlashJudge(model, "fake-flash")
    event = SourceEvent(source="rss", external_id="item-2", author="author@example.test")
    record = await ingest(repo, event, judge=judge)
    assert record.stage == "routed" and record.owner_task_id is None
    assert model.requests == []
    reminder, = [item for item in repo.events() if item.kind == "reply.created"]
    assert "handled" in reminder.payload["text"]
    assert (await judge.judge(event, "independent screen"))[0] is True
    assert len(model.requests) == 1
    assert not [item for item in repo.events() if item.kind.startswith("coordinator.")]


async def test_automation_read_only_ticket_rejects_write_file(tmp_path):
    ticket = Ticket(goal="read-only summary", verify=[], permissions=Permissions(tools=["read_file", "list_dir"]),
                    budget=Budget(), context={})
    worker = Worker(ticket, tmp_path / "worker", FakeModelClient([]))
    result, report, effect = await worker._execute(ToolCall(
        name="write_file", arguments={"path": "draft.txt", "content": "must not write"}))
    assert report is None and effect is None
    assert result.error == "This Run has no file write authorization"
    assert not (tmp_path / "worker" / "draft.txt").exists()


def test_schema_keeps_legacy_fields_and_events_without_new_migration(repo):
    columns = {row[1] for row in repo.connection.execute("PRAGMA table_info(tasks)")}
    assert "coordinator_enabled" in columns
    assert {row[1] for row in repo.connection.execute("PRAGMA table_info(event_owners)")} == {
        "task_id", "source", "thread_key", "created_at",
    }
    assert repo.connection.execute("SELECT max(version) FROM schema_version").fetchone()[0] == len(MIGRATIONS)


def test_legacy_schema_backup_upgrade_and_history_restore(tmp_path, monkeypatch):
    source_path = tmp_path / "legacy.db"
    backup_path = tmp_path / "legacy-backup.db"
    restored_path = tmp_path / "restored.db"
    with monkeypatch.context() as patch:
        patch.setattr(schema, "MIGRATIONS", MIGRATIONS[:21])
        with closing(Repository(source_path)) as old:
            task = old.add(Task(conversation_id="chat", goal="Legacy feed", coordinator_enabled=True))
            old.add(Brief(task_id=task.id, version=1, goal=task.goal,
                          reason="coordinator: rss event old-item"))
            old.add_automation(build_automation("Legacy event rule", {"source": "rss"},
                                                {"text": "handled"}, trigger_kind="event"))
            old.append_event("chat", "coordinator.note", {"task_id": task.id, "text": "historical note"})
            old.append_event("chat", "coordinator.notice", {"task_id": task.id, "text": "historical notice"})
            source_event = SourceEvent(source="rss", external_id="owner-started", author="old@example.test")
            receipt = old.record_source_event(source_event, stage="ignored", verdict="awaiting routing")
            with old.connection:
                old.connection.execute(
                    "INSERT INTO source_event_pending(source_event_id, state) VALUES (?, 'owner_started')",
                    (receipt.id,))
            with closing(sqlite3.connect(backup_path)) as backup:
                old.connection.backup(backup)

    with closing(Repository(source_path)) as upgraded:
        migrate(upgraded.connection)
        migrate(upgraded.connection)
        assert upgraded.connection.execute("SELECT max(version) FROM schema_version").fetchone()[0] == len(MIGRATIONS)
        assert upgraded.current_brief(task.id).reason == "coordinator: rss event old-item"
        assert {event.kind for event in upgraded.events(conversation_id="chat")} >= {
            "coordinator.note", "coordinator.notice",
        }
        assert upgraded.connection.execute(
            "SELECT state FROM source_event_pending WHERE source_event_id = ?", (receipt.id,)
        ).fetchone()[0] == "owner_started"

    with closing(sqlite3.connect(backup_path)) as backup, closing(sqlite3.connect(restored_path)) as restored:
        backup.backup(restored)

    app = create_app(db_path=restored_path, workspace=tmp_path, model=FakeModelClient([]))
    with TestClient(app) as client:
        _close_background(app, client)
        response = client.get(f"/inbox/{task.id}")
        assert response.status_code == 200
        payload = response.json()
        assert [brief["reason"] for brief in payload["briefs"]] == ["coordinator: rss event old-item"]
        assert {event["kind"] for event in payload["events"]} >= {"coordinator.note", "coordinator.notice"}
        with client.websocket_connect("/ws?after=0") as websocket:
            frames = [websocket.receive_json() for _ in range(client.portal.call(lambda: len(app.state.repo.events())))]
        historical = {frame["event"]["kind"] for frame in frames if frame.get("type") == "event"}
        assert {"coordinator.note", "coordinator.notice"} <= historical

        async def recover_owner_started():
            from lavender.events import ingest
            record = await ingest(app.state.repo, SourceEvent(
                source="rss", external_id="owner-started", author="old@example.test"))
            return record, app.state.repo.events(conversation_id="chat")
        recovered, after_events = client.portal.call(recover_owner_started)
        assert recovered.stage == "ignored" and "uncertain legacy owner" in recovered.verdict
        assert not [event for event in after_events if event.kind == "reply.created"]
