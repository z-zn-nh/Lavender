"""Directory option probes are read-only and use the same worktree check as creation."""

import subprocess
from unittest.mock import patch

from fastapi.testclient import TestClient

from lavender.model import FakeModelClient
from lavender.server import create_app
from lavender.tasks import Scheduler, runtime_probe


def test_directory_options_and_creation_recheck(tmp_path, monkeypatch):
    core, folder = tmp_path / "core", tmp_path / "repo"
    core.mkdir()
    folder.mkdir()
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "1")
    monkeypatch.setattr(runtime_probe, "runtime_available", lambda _: True)
    app = create_app(core / "test.db", FakeModelClient([]), workspace=core)
    with patch.object(Scheduler, "start"), TestClient(
        app, base_url="http://127.0.0.1", client=("127.0.0.1", 50301),
    ) as client:
        data = client.post("/folders", json={"root_path": str(folder)}).json()
        path = f"/folders/{data['id']}/thread-directory-options"
        probe = client.get(path, params={"adapter": "codex_app_server"})
        assert probe.status_code == 200 and probe.headers["Cache-Control"] == "no-store"
        reason = probe.json()["worktree_reason"]
        assert "Git" in reason and probe.json()["shared_reason"] is None
        payload = {"goal": "offline fixture", "folder_id": data["id"], "adapter": "codex_app_server",
                   "directory_mode": "worktree"}
        denied = client.post("/threads", json=payload)
        assert denied.status_code == 422 and denied.json()["detail"] == reason
        assert "不支持" in client.get(path, params={"adapter": "claude_agent_sdk"}).json()["worktree_reason"]
        assert client.get(path, params={"adapter": "pi_rpc"}, headers={"Origin": "https://remote.example"}).status_code == 403
        assert client.get("/folders/missing/thread-directory-options", params={"adapter": "pi_rpc"}).status_code == 404
        assert client.get("/threads").json()["threads"] == []

        subprocess.run(["git", "init", "-q", str(folder)], check=True)
        subprocess.run(["git", "-C", str(folder), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.test",
                        "commit", "-qm", "baseline", "--allow-empty"], check=True)
        assert client.get(path, params={"adapter": "codex_app_server"}).json()["worktree_reason"] is None
        assert client.get("/threads").json()["threads"] == []
        created = client.post("/threads", json=payload)
        assert created.status_code == 201, created.text
        assert created.json()["directory_mode"] == "worktree"
