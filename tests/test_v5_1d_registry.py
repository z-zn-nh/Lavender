from fastapi.testclient import TestClient
import pytest

from lavender.db.schema import normalize_folder_root
from lavender.model import FakeModelClient
from lavender.models import Task
from lavender.server import create_app


@pytest.fixture
def registry(tmp_path):
    model = FakeModelClient([])
    app = create_app(tmp_path / "registry.db", model, workspace=tmp_path)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50301)) as client:
        client.portal.call(app.state.router.close)
        client.portal.call(app.state.scheduler.close)
        client.portal.call(app.state.dreamer.close)
        yield app, client
        assert model.requests == []


def test_lists_empty_without_inferring_legacy_tasks(registry):
    app, client = registry
    task = client.portal.call(app.state.repo.add, Task(conversation_id="default", goal="Legacy Task"))
    assert client.get("/folders").json() == {"folders": []}
    assert client.get("/threads").json() == {"threads": []}
    assert [entry["task"]["id"] for entry in client.get("/tasks").json()["tasks"]] == [task.id]


def test_lists_stable_public_metadata_without_writes(registry, tmp_path):
    app, client = registry
    repo = app.state.repo

    def seed():
        folders = []
        threads = []
        for folder_id, leaf, role in [("b", "Alpha", "reviewer"), ("a", "Beta", "writer")]:
            root = tmp_path / leaf
            root.mkdir()
            path = normalize_folder_root(root)
            task = repo.add(Task(conversation_id="default", goal=leaf))
            with repo.connection:
                repo.connection.execute("INSERT INTO folders VALUES (?, ?)", (folder_id, path))
                repo.connection.execute(
                    "INSERT INTO threads (id, folder_id, task_id, adapter, session_id, role, checkpoint, generation)"
                    " VALUES (?, ?, ?, 'pi_rpc', 'private-session', ?, ?, 2)",
                    (f"thread-{folder_id}", folder_id, task.id, role, '{"path": "private-checkpoint"}'),
                )
            folders.append({"id": folder_id, "root_path": path})
            threads.append({"id": f"thread-{folder_id}", "folder_id": folder_id, "task_id": task.id,
                            "adapter": "pi_rpc", "role": role, "generation": 2, "goal": task.goal,
                            "status": "open", "state": "idle", "archived": False, "active": False, "pending_approvals": 0,
                            "created_at": task.model_dump(mode="json")["created_at"], "latest_run": None})
        return folders, threads[::-1]

    def snapshot():
        return {table: [tuple(row) for row in repo.connection.execute(f"SELECT * FROM {table}")]
                for table in ("folders", "threads", "tasks", "events")}

    folders, threads = client.portal.call(seed)
    before = client.portal.call(snapshot)
    for path, payload in [("/folders", {"folders": folders}), ("/threads", {"threads": threads})]:
        response = client.get(path, headers={"Origin": "http://tauri.localhost"})
        assert response.status_code == 200
        assert response.json() == payload
    assert client.post("/threads", json={}).status_code == 422
    assert client.portal.call(snapshot) == before


@pytest.mark.parametrize("path", ["/folders", "/threads"])
def test_lists_reject_untrusted_origin_host_and_peer(registry, path):
    app, client = registry
    assert client.get(path, headers={"Origin": "https://untrusted.test"}).status_code == 403
    assert client.get(path, headers={"Host": "untrusted.test"}).status_code == 403
    # A client used without entering its context does not start a second lifespan.
    remote = TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.1", 50301))
    try:
        assert remote.get(path).status_code == 403
    finally:
        remote.close()


def test_openapi_describes_registry_lists(registry):
    _, client = registry
    spec = client.get("/openapi.json").json()
    for path, response, field, view in [("/folders", "FoldersResponse", "folders", "FolderView"),
                                         ("/threads", "ThreadsResponse", "threads", "ThreadView")]:
        methods = spec["paths"][path]
        assert set(methods) == {"get", "post"}
        responses = methods["get"]["responses"]
        assert "403" in responses
        assert responses["200"]["content"]["application/json"]["schema"]["$ref"] == f"#/components/schemas/{response}"
        props = spec["components"]["schemas"][response]["properties"]
        assert props[field]["items"]["$ref"] == f"#/components/schemas/{view}"
    assert set(spec["components"]["schemas"]["ThreadView"]["properties"]) == {
        "id", "folder_id", "task_id", "adapter", "role", "generation",
        "goal", "status", "state", "archived", "active", "pending_approvals", "created_at", "latest_run",
    }
    assert set(spec["components"]["schemas"]["FolderView"]["properties"]) == {"id", "root_path"}
