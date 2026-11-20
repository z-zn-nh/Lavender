"""TASK-28 A: archive completed/cancelled Tasks (viewed or quiet 24h), never delete."""

from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient

from lavender.model import FakeModelClient
from lavender.models import Brief, Result, Task
from lavender.models.common import utcnow
from lavender.server import create_app
from lavender.tasks import Scheduler
from lavender.tasks.archive import ARCHIVE_AFTER, archive_due


def _close_background(app, client):
    """Stop the lifespan workers so a test can inspect the DB deterministically."""
    client.portal.call(app.state.router.close)
    client.portal.call(app.state.scheduler.close)
    client.portal.call(app.state.dreamer.close)


def _task(repo, status="completed", **changes):
    task = repo.add(Task(conversation_id="chat", goal="done", kind="single_step", one_shot=True))
    repo.add(Brief(task_id=task.id, version=1, goal="done"))
    repo.update_task(task.id, status=status, **changes)
    return repo.get(Task, task.id)


def test_viewed_completed_task_is_archived_once(repo):
    task = _task(repo, viewed_at=utcnow())
    assert archive_due(repo, utcnow()) == [task.id]
    archived = repo.get(Task, task.id)
    assert archived.archived_at is not None and archived.viewed_at is not None
    # Idempotent: an archived Task is not archived again.
    assert archive_due(repo, utcnow() + timedelta(days=30)) == []
    # Archiving never deletes the record.
    assert repo.get(Task, task.id).goal == "done"


def test_quiet_task_archived_after_24h(repo):
    task = _task(repo, status="cancelled")
    repo.add(Result(task_id=task.id, summary="最终结果"))
    now = utcnow()
    # Not viewed and the last result/event is fresh: stays in the list.
    assert archive_due(repo, now) == []
    assert repo.get(Task, task.id).archived_at is None
    assert archive_due(repo, now + ARCHIVE_AFTER) == [task.id]


def test_failed_and_waiting_user_are_never_archived(repo):
    failed = _task(repo, status="failed", viewed_at=utcnow())
    waiting = _task(repo, status="waiting_user", viewed_at=utcnow())
    open_task = _task(repo, status="open")
    assert archive_due(repo, utcnow() + timedelta(days=365)) == []
    for task in (failed, waiting, open_task):
        assert repo.get(Task, task.id).archived_at is None


def test_scheduler_tick_archives_due_tasks(repo, tmp_path):
    task = _task(repo)
    scheduler = Scheduler(repo, tmp_path)
    future = utcnow() + ARCHIVE_AFTER
    scheduler.tick(now=future)
    assert repo.get(Task, task.id).archived_at == future


def test_tasks_api_filters_marks_viewed_and_unarchives(tmp_path):
    app = create_app(tmp_path / "core.db", FakeModelClient([]), workspace=tmp_path)
    with TestClient(app) as client:
        _close_background(app, client)
        repo = app.state.repo
        keep = client.post("/tasks", json={"goal": "留着"}).json()["task"]
        done = client.post("/tasks", json={"goal": "完结"}).json()["task"]
        client.portal.call(lambda: repo.update_task(done["id"], status="completed"))

        # Marking viewed makes a completed Task due for archiving immediately.
        viewed = client.post(f"/tasks/{done['id']}/viewed")
        assert viewed.status_code == 200
        assert viewed.json()["viewed_at"] is not None
        assert client.portal.call(lambda: repo.get(Task, done["id"])).viewed_at is not None
        assert client.portal.call(lambda: archive_due(repo, utcnow())) == [done["id"]]

        listed = client.get("/tasks").json()["tasks"]
        assert [view["task"]["id"] for view in listed] == [keep["id"]]
        assert all(view["archived_at"] is None for view in listed)
        archived = client.get("/tasks?archived=1").json()["tasks"]
        assert [view["task"]["id"] for view in archived] == [done["id"]]
        assert archived[0]["archived_at"] is not None
        assert archived[0]["viewed_at"] is not None
        # Nothing was deleted: the detail endpoint still serves the Task.
        assert client.get(f"/tasks/{done['id']}").status_code == 200

        restored = client.post(f"/tasks/{done['id']}/unarchive")
        assert restored.status_code == 200
        assert restored.json()["archived_at"] is None
        assert restored.json()["unarchived_at"] is not None
        assert client.portal.call(lambda: repo.get(Task, done["id"])).archived_at is None
        assert done["id"] in [view["task"]["id"] for view in client.get("/tasks").json()["tasks"]]
        assert client.get("/tasks?archived=1").json()["tasks"] == []

        # Manually unarchived Tasks stay out of archive_due (even after 24h)
        # until a subsequent status change resets unarchived_at.
        later = utcnow() + timedelta(days=2)
        assert client.portal.call(lambda: archive_due(repo, later)) == []
        assert client.portal.call(lambda: repo.get(Task, done["id"])).archived_at is None

        client.portal.call(lambda: repo.update_task(done["id"], status="open"))
        assert client.portal.call(lambda: repo.get(Task, done["id"])).unarchived_at is None
        client.portal.call(lambda: repo.update_task(done["id"], status="completed"))
        assert client.portal.call(lambda: archive_due(repo, later)) == [done["id"]]

        assert client.post("/tasks/nope/viewed").status_code == 404
        assert client.post("/tasks/nope/unarchive").status_code == 404
