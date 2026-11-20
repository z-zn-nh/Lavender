"""TASK-23: the explicit "创建订阅" endpoint and recurring Worker subscriptions."""

from __future__ import annotations

import json
import sys
from datetime import timedelta

from fastapi.testclient import TestClient

from lavender.model import FakeModelClient
from lavender.models import Brief, Run, Schedule, Task
from lavender.models.common import utcnow
from lavender.server import create_app
from lavender.tasks import Scheduler, WorkerRunner

from conftest import until


DELIVERED = """
import json
print(json.dumps({"type": "report", "status": "delivered", "summary": "整理好了"}), flush=True)
"""


def _close_background(app, client):
    """Stop the lifespan workers so a test can inspect the DB deterministically."""
    client.portal.call(app.state.router.close)
    client.portal.call(app.state.scheduler.close)
    client.portal.call(app.state.dreamer.close)


def test_create_task_queues_a_one_shot_worker(tmp_path):
    app = create_app(tmp_path / "core.db", FakeModelClient([]), workspace=tmp_path)
    with TestClient(app) as client:
        _close_background(app, client)
        response = client.post("/tasks", json={"goal": "整理今天的收件箱", "instructions": "只留下重要的"})
        assert response.status_code == 201
        body = response.json()
        assert body["task"]["kind"] == "single_step"
        assert body["task"]["one_shot"] is True
        assert body["schedule"] is None
        assert body["brief"]["context"]["instructions"] == "只留下重要的"
        assert "subscription" not in body["brief"]["context"]

        runs = client.portal.call(lambda: app.state.repo.list(Run, task_id=body["task"]["id"]))
        assert len(runs) == 1 and runs[0].status == "pending"
        # It shows up in the list the sidebar renders.
        assert any(view["task"]["id"] == body["task"]["id"] for view in client.get("/tasks").json()["tasks"])


def test_create_subscription_schedules_recurring_work(tmp_path):
    app = create_app(tmp_path / "core.db", FakeModelClient([]), workspace=tmp_path)
    with TestClient(app) as client:
        _close_background(app, client)
        response = client.post("/tasks", json={
            "goal": "每天整理收件箱",
            "instructions": "早上九点前完成",
            "schedule": {"kind": "daily", "time": "09:00", "timezone": "UTC"},
        })
        assert response.status_code == 201
        body = response.json()
        assert body["task"]["one_shot"] is False
        assert body["schedule"]["enabled"] is True
        assert body["schedule"]["next_fire_at"] is not None
        assert body["brief"]["context"]["subscription"]["schedule"]["kind"] == "daily"
        # A recurring subscription does not fire immediately.
        assert client.portal.call(lambda: app.state.repo.list(Run, task_id=body["task"]["id"])) == []


def test_create_task_rejects_a_blank_goal(tmp_path):
    app = create_app(tmp_path / "core.db", FakeModelClient([]), workspace=tmp_path)
    with TestClient(app) as client:
        _close_background(app, client)
        assert client.post("/tasks", json={"goal": "   "}).status_code == 422
        assert client.post("/tasks", json={}).status_code == 422
        assert client.post("/tasks", json={"goal": "x", "schedule": {"kind": "nope"}}).status_code == 422


def test_interval_schedule_is_computed(tmp_path):
    app = create_app(tmp_path / "core.db", FakeModelClient([]), workspace=tmp_path)
    with TestClient(app) as client:
        _close_background(app, client)
        before = utcnow()
        body = client.post("/tasks", json={
            "goal": "每隔一小时看看",
            "schedule": {"kind": "interval", "seconds": 3600},
        }).json()
        next_fire = body["schedule"]["next_fire_at"]
        assert next_fire is not None
        assert next_fire[:4] >= str(before.year)


async def test_worker_subscription_fires_and_stays_open(repo, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    script = tmp_path / "subscription_worker.py"
    script.write_text(DELIVERED, encoding="utf-8")
    runner = WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(script)])
    scheduler = Scheduler(repo, workspace, worker_runner=runner, interval=0.01)

    task = repo.add(Task(conversation_id="chat", goal="每天整理", kind="single_step", one_shot=False))
    repo.add(Brief(task_id=task.id, version=1, goal=task.goal, context={
        "source_message_ids": [],
        "subscription": {"schedule": {"kind": "interval", "seconds": 3600},
                         "misfire_policy": "run_once"},
    }))
    repo.add_schedule(Schedule(task_id=task.id, next_fire_at=utcnow() - timedelta(seconds=1), enabled=True))

    scheduler.start()
    try:
        await until(repo, lambda: any(run.status == "delivered" for run in repo.list(Run, task_id=task.id)))
    finally:
        await scheduler.close()

    # A recurring subscription stays open so the schedule keeps firing.
    assert repo.get(Task, task.id).status == "open"
    schedule = repo.get_schedule(task.id)
    assert schedule.enabled is True
    assert schedule.next_fire_at is not None and schedule.next_fire_at > utcnow()
    result = [item for item in repo.events() if item.kind == "result.created"]
    assert result and result[-1].payload["result"]["summary"] == "整理好了"


def test_workspace_raw_serves_file_bytes(tmp_path):
    app = create_app(tmp_path / "core.db", FakeModelClient([]), workspace=tmp_path)
    with TestClient(app) as client:
        _close_background(app, client)
        workspace = app.state.router.router_workspace
        payload = b"\x89PNG\r\n\x1a\nfake"
        (workspace / "shot.png").write_bytes(payload)

        response = client.get("/workspace/raw", params={"path": "shot.png"})
        assert response.status_code == 200
        assert response.content == payload
        assert response.headers["content-type"].startswith("image/png")

        assert client.get("/workspace/raw", params={"path": "missing.png"}).status_code == 404
        assert client.get("/workspace/raw", params={"path": "../escape.png"}).status_code == 400
