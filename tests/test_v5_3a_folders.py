import os
from pathlib import Path
import subprocess

from fastapi.testclient import TestClient
import pytest

from lavender.db.schema import normalize_folder_root
from lavender.model import FakeModelClient
from lavender.models import Task
from lavender.server import create_app


@pytest.fixture
def folder_api(tmp_path):
    core = tmp_path / "core"
    core.mkdir()
    app = create_app(core / "test.db", FakeModelClient([]), workspace=core)
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50301)) as client:
        client.portal.call(app.state.router.close)
        client.portal.call(app.state.scheduler.close)
        client.portal.call(app.state.dreamer.close)
        yield app, client, core


def test_register_existing_root_idempotently_and_remove_only_registration(folder_api, tmp_path):
    app, client, _ = folder_api
    project = tmp_path / "My Project"
    project.mkdir()
    content = project / "keep.txt"
    content.write_text("keep", encoding="utf-8")
    response = client.post("/folders", json={"root_path": str(project)})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["root_path"] == normalize_folder_root(project)
    alias = str(project) + os.sep + "."
    if os.name == "nt":
        alias = alias.upper()
    assert client.post("/folders", json={"root_path": alias}).json() == data
    assert client.get("/folders").json() == {"folders": [data]}
    assert client.portal.call(app.state.repo.registered_folder, data["id"]) == data
    assert client.delete(f"/folders/{data['id']}").status_code == 204
    assert client.get("/folders").json() == {"folders": []}
    assert client.delete(f"/folders/{data['id']}").status_code == 404
    with pytest.raises(KeyError):
        client.portal.call(app.state.repo.registered_folder, data["id"])
    assert content.read_text(encoding="utf-8") == "keep"


def test_root_validation_rejects_unsafe_paths_without_registration(folder_api, tmp_path):
    app, client, core = folder_api
    regular = tmp_path / "regular.txt"
    regular.touch()
    project = tmp_path / "project"
    project.mkdir()
    paths = ["relative", str(regular), str(tmp_path / "missing"), str(project / ".." / "project"),
             str(project) + "\x00", str(core), str(tmp_path), str(Path(tmp_path.anchor)),
             str(Path(app.state.router.memory.root)), str(app.state.router.router_workspace)]
    if os.name == "nt":
        paths += [r"\\untrusted.invalid\share", "\\\\?\\" + str(project)]
    for path in paths:
        assert client.post("/folders", json={"root_path": path}).status_code == 422, path
    assert client.get("/folders").json() == {"folders": []}


def test_rejects_directory_link_even_when_target_can_be_registered(folder_api, tmp_path):
    _, client, _ = folder_api
    project, alias = tmp_path / "project", tmp_path / "alias"
    (project / "child").mkdir(parents=True)
    if os.name == "nt":
        cmd = Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"
        subprocess.run([str(cmd), "/d", "/c", "mklink", "/J", str(alias), str(project)],
                       check=True, capture_output=True, timeout=10)
    else:
        alias.symlink_to(project, target_is_directory=True)
    assert client.post("/folders", json={"root_path": str(project)}).status_code == 200
    for path in (alias, alias / "child"):
        response = client.post("/folders", json={"root_path": str(path)})
        assert response.status_code == 422 and "reparse" in response.json()["detail"]


def test_removal_is_blocked_by_a_registered_thread(folder_api, tmp_path):
    app, client, _ = folder_api
    project = tmp_path / "project"
    project.mkdir()
    folder_id = client.post("/folders", json={"root_path": str(project)}).json()["id"]

    def seed():
        repo = app.state.repo
        task = repo.add(Task(conversation_id="default", goal="Retain the thread"))
        with repo.connection:
            repo.connection.execute("INSERT INTO threads(id, folder_id, task_id, adapter, role)"
                                    " VALUES ('thread', ?, ?, 'pi_rpc', 'writer')", (folder_id, task.id))

    client.portal.call(seed)
    assert client.delete(f"/folders/{folder_id}").status_code == 409
    assert client.get("/threads").json()["threads"][0]["folder_id"] == folder_id
    assert client.get("/folders").json()["folders"][0]["id"] == folder_id


def test_folder_writes_require_local_user_and_are_documented(folder_api, tmp_path):
    _, client, _ = folder_api
    for headers in ({"Host": "untrusted.test"}, {"Origin": "https://untrusted.test"}):
        assert client.post("/folders", json={"root_path": str(tmp_path)}, headers=headers).status_code == 403
        assert client.delete("/folders/missing", headers=headers).status_code == 403
    paths = client.get("/openapi.json").json()["paths"]
    assert set(paths["/folders"]) == {"get", "post"}
    assert set(paths["/folders/{folder_id}"]) == {"delete"}
    assert {"204", "403", "404", "409"} <= paths["/folders/{folder_id}"]["delete"]["responses"].keys()
    assert set(paths["/threads"]) == {"get", "post"}
