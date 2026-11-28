from datetime import timedelta

from fastapi.testclient import TestClient
import pytest

from lavender.model import FakeModelClient
from lavender.models import Brief, Run, Task
from lavender.models.common import utcnow
from lavender.server import create_app


@pytest.fixture
def worker_api(tmp_path):
    model = FakeModelClient([])
    app = create_app(tmp_path / "worker-api.db", model, workspace=tmp_path)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50301)) as client:
        client.portal.call(app.state.router.close)
        client.portal.call(app.state.scheduler.close)
        client.portal.call(app.state.dreamer.close)
        yield app, client
    assert not model.requests


def test_workers_is_empty_for_unregistered_legacy_task(worker_api):
    app, client = worker_api
    client.portal.call(app.state.repo.add, Task(conversation_id="default", goal="Legacy"))
    result = client.get("/workers")
    assert result.status_code == 200
    assert result.json() == {"workers": [], "active_count": 0}


def test_workers_projects_durable_status_without_writes(worker_api):
    app, client = worker_api
    repo = app.state.repo

    def seed():
        def register(key, kind, executor, status, output):
            task = repo.add(Task(conversation_id="default", goal=key))
            brief = repo.add(Brief(task_id=task.id, version=1, goal=key))
            with repo.connection:
                repo.connection.execute("INSERT INTO workers VALUES (?, ?, ?, ?, ?, '{}', ?, ?)",
                                        (key, kind, executor, status, None if kind == "async" else "private-ref",
                                         output, task.id))
            return task, brief

        register("c-idle", "subscribe", "rss_panel", "open", "panel:watch")
        task, brief = register("a-active", "async", "builtin", "open", "chat")
        active = repo.add(Run(task_id=task.id, brief_id=brief.id))
        repo.start_run(active.id, utcnow() - timedelta(seconds=1))
        pending = repo.add(Run(task_id=task.id, brief_id=brief.id))
        latest = repo.add(Run(task_id=task.id, brief_id=brief.id, status="failed", snapshot_ref="private-snapshot"))
        task, brief = register("b-paused", "schedule", "script", "paused", "silent")
        paused = repo.add(Run(task_id=task.id, brief_id=brief.id))
        return active, pending, latest, paused

    active, pending, latest, paused = client.portal.call(seed)
    before = client.portal.call(lambda: (repo.connection.total_changes, repo.events()))
    response = client.get("/workers", headers={"Origin": "http://tauri.localhost"})
    assert response.status_code == 200
    payload = response.json()
    assert payload["active_count"] == 2
    assert payload["workers"] == [
        {"id": "a-active", "kind": "async", "executor": "builtin", "status": "open", "output_target": "chat",
         "active": True, "latest_run": {"id": latest.id, "status": "failed",
                                       "created_at": latest.model_dump(mode="json")["created_at"]}},
        {"id": "b-paused", "kind": "schedule", "executor": "script", "status": "paused", "output_target": "silent",
         "active": True, "latest_run": {"id": paused.id, "status": "pending",
                                       "created_at": paused.model_dump(mode="json")["created_at"]}},
        {"id": "c-idle", "kind": "subscribe", "executor": "rss_panel", "status": "open", "output_target": "panel:watch",
         "active": False, "latest_run": None},
    ]
    assert client.get("/workers").json() == payload
    assert client.portal.call(lambda: (repo.connection.total_changes, repo.events())) == before

    client.portal.call(repo.finish_run, active.id, "delivered")
    client.portal.call(repo.finish_run, pending.id, "cancelled")
    finished = client.get("/workers").json()
    assert finished["active_count"] == 1
    assert finished["workers"][0] == {**payload["workers"][0], "active": False}


def test_workers_access_and_openapi_are_read_only(worker_api):
    app, client = worker_api
    assert client.get("/workers", headers={"Host": "untrusted.test"}).status_code == 403
    assert client.get("/workers", headers={"Origin": "https://untrusted.test"}).status_code == 403
    remote = TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.1", 50301))
    try:
        assert remote.get("/workers").status_code == 403
    finally:
        remote.close()
    assert client.post("/workers", json={}).status_code == 405
    spec = client.get("/openapi.json").json()
    assert set(spec["paths"]["/workers"]) == {"get"}
    responses = spec["paths"]["/workers"]["get"]["responses"]
    assert "403" in responses
    assert responses["200"]["content"]["application/json"]["schema"]["$ref"] == "#/components/schemas/WorkersResponse"
