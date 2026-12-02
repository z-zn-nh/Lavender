from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from lavender.model import FakeModelClient
from pathlib import Path
from lavender.models import Run
from lavender.server import create_app
from lavender.tasks import Scheduler
from lavender.tasks import runtime_probe


@pytest.fixture
def local_api(tmp_path):
    core = tmp_path / "core"
    folder = tmp_path / "folder"
    core.mkdir()
    folder.mkdir()
    app = create_app(core / "test.db", FakeModelClient([]), workspace=core)
    with patch.object(Scheduler, "start"):
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50301)) as client:
            yield app, client, folder


def register_folder(client, folder):
    response = client.post("/folders", json={"root_path": str(folder)})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def test_runtime_probe_endpoint_exposes_only_the_three_supported_choices(local_api, monkeypatch):
    _, client, _ = local_api
    monkeypatch.setattr(runtime_probe, "probe_runtimes", lambda: [
        {"adapter": "pi_rpc", "label": "Pi", "available": True, "version": "1.0", "reason": None},
        {"adapter": "codex_app_server", "label": "Codex", "available": False,
         "version": None, "reason": "CLI not found"},
        {"adapter": "claude_agent_sdk", "label": "Claude", "available": True, "version": "2.0", "reason": None},
    ])
    response = client.get("/thread-runtimes")
    assert response.status_code == 200
    assert [item["adapter"] for item in response.json()["runtimes"]] == [
        "pi_rpc", "codex_app_server", "claude_agent_sdk",
    ]
    assert response.json()["runtimes"][1]["reason"] == "CLI not found"


def test_explicit_unavailable_runtime_is_rejected(local_api, monkeypatch):
    _, client, folder = local_api
    folder_id = register_folder(client, folder)
    monkeypatch.setattr(runtime_probe, "runtime_available", lambda adapter: False)
    response = client.post("/threads", json={
        "folder_id": folder_id, "goal": "inspect", "adapter": "codex_app_server",
    })
    assert response.status_code == 409
    assert "unavailable" in response.json()["detail"]


def test_explicit_runtime_is_persisted_and_omission_defaults_to_pi(local_api, monkeypatch):
    app, client, folder = local_api
    folder_id = register_folder(client, folder)
    monkeypatch.setattr(runtime_probe, "runtime_available", lambda adapter: True)
    codex = client.post("/threads", json={
        "folder_id": folder_id, "goal": "codex thread", "adapter": "codex_app_server",
    })
    assert codex.status_code == 201, codex.text
    assert codex.json()["adapter"] == "codex_app_server"

    monkeypatch.setattr(runtime_probe, "runtime_available", lambda _adapter: pytest.fail("legacy default should not probe"))
    pi = client.post("/threads", json={"folder_id": folder_id, "goal": "legacy Pi thread"})
    assert pi.status_code == 201, pi.text
    assert pi.json()["adapter"] == "pi_rpc"


def test_gemini_thread_creation_is_rejected_unless_explicitly_enabled(local_api, monkeypatch):
    _, client, folder = local_api
    folder_id = register_folder(client, folder)
    monkeypatch.delenv("LAVENDER_ENABLE_GEMINI_THREADS", raising=False)
    rejected = client.post("/threads", json={
        "folder_id": folder_id, "goal": "not visible", "adapter": "gemini_acp",
    })
    assert rejected.status_code == 422

    monkeypatch.setenv("LAVENDER_ENABLE_GEMINI_THREADS", "1")
    enabled = client.post("/threads", json={
        "folder_id": folder_id, "goal": "explicit test switch", "adapter": "gemini_acp",
    })
    assert enabled.status_code == 201, enabled.text
    assert enabled.json()["adapter"] == "gemini_acp"


def test_runtime_probe_reads_local_version_without_launching_cli(monkeypatch, tmp_path):
    executable = tmp_path / "bin" / "codex.exe"
    executable.parent.mkdir()
    executable.write_text("", encoding="utf-8")
    package = tmp_path / "node_modules" / "@openai" / "codex"
    package.mkdir(parents=True)
    (package / "package.json").write_text(
        '{"name":"@openai/codex","version":"0.167.0"}', encoding="utf-8",
    )
    monkeypatch.setattr(runtime_probe.codex_app_server, "executable", lambda: str(executable))
    monkeypatch.setenv("LAVENDER_CODEX_APP_SERVER_ARGV", '["arbitrary.exe"]')
    runtime_probe.clear_probe_cache()
    result = runtime_probe.probe_runtime("codex_app_server")
    assert result["available"] is True
    assert result["version"] == "0.167.0"
    assert result["reason"] is None


def test_runtime_probe_caches_result(monkeypatch):
    runtime_probe.clear_probe_cache()
    calls = []
    monkeypatch.setattr(runtime_probe, "_probe", lambda adapter: calls.append(adapter) or {
        "adapter": adapter, "label": "Pi", "available": True, "version": "1.0", "reason": None,
    })
    assert runtime_probe.probe_runtime("pi_rpc")["available"]
    assert runtime_probe.probe_runtime("pi_rpc")["available"]
    assert calls == ["pi_rpc"]

def test_explicit_worktree_pins_git_base_and_rejects_unsupported_sources(local_api, monkeypatch):
    import subprocess

    app, client, folder = local_api
    subprocess.run(["git", "init", "-b", "main", str(folder)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(folder), "-c", "user.email=test@example.com", "-c", "user.name=Test",
                    "commit", "--allow-empty", "-m", "initial"], check=True, capture_output=True)
    folder_id = register_folder(client, folder)
    monkeypatch.setattr(runtime_probe, "runtime_available", lambda _adapter: True)
    response = client.post("/threads", json={"folder_id": folder_id, "goal": "isolated", "directory_mode": "worktree"})
    assert response.status_code == 201, response.text
    detail = response.json()
    assert detail["directory_mode"] == "worktree"
    thread = client.portal.call(app.state.repo.registered_thread, detail["id"])
    assert len(thread["worktree_base"]) in {40, 64}
    assert thread["worktree_repo"] == str(folder.resolve())

    subprocess.run(["git", "-C", str(folder), "-c", "user.email=test@example.com", "-c", "user.name=Test",
                    "commit", "--allow-empty", "-m", "later"], check=True, capture_output=True)
    from lavender.tasks.worktree import prepare
    run = client.portal.call(lambda: app.state.repo.list(Run, task_id=detail["task_id"])[0])
    workspace = Path(app.state.repo.db_path).parent
    prepared = prepare(folder, run.task_id, workspace=workspace,
                      worktree_dir=workspace / "tasks" / run.task_id / "worktree",
                      base_commit=thread["worktree_base"])
    assert subprocess.check_output(["git", "-C", str(prepared.path), "rev-parse", "HEAD"], text=True).strip() == thread["worktree_base"]

    plain = workspace.parent / "plain"
    plain.mkdir()
    plain_response = client.post("/folders", json={"root_path": str(plain)})
    assert plain_response.status_code == 200
    non_git = client.post("/threads", json={"folder_id": plain_response.json()["id"], "goal": "not git",
                                            "directory_mode": "worktree"})
    assert non_git.status_code == 422

    second = client.post("/threads", json={"folder_id": folder_id, "goal": "second", "directory_mode": "worktree"})
    assert second.status_code == 201
    second_run = client.portal.call(lambda: app.state.repo.list(Run, task_id=second.json()["task_id"])[0])
    other = prepare(folder, second_run.task_id, workspace=workspace,
                    worktree_dir=workspace / "tasks" / second_run.task_id / "worktree",
                    base_commit=client.portal.call(app.state.repo.registered_thread, second.json()["id"])["worktree_base"])
    assert other.path != prepared.path
    assert prepare(folder, run.task_id, workspace=workspace,
                   worktree_dir=workspace / "tasks" / run.task_id / "worktree",
                   base_commit=thread["worktree_base"]).path == prepared.path
    assert non_git.status_code == 422
    claude = client.post("/threads", json={"folder_id": folder_id, "goal": "unsupported", "adapter": "claude_agent_sdk",
                                           "directory_mode": "worktree"})
    assert claude.status_code == 422


def test_shared_directory_mode_is_explicit_and_old_threads_keep_auto(local_api):
    _, client, folder = local_api
    folder_id = register_folder(client, folder)
    shared = client.post("/threads", json={"folder_id": folder_id, "goal": "shared", "directory_mode": "shared"})
    legacy = client.post("/threads", json={"folder_id": folder_id, "goal": "legacy"})
    assert shared.status_code == legacy.status_code == 201
    assert shared.json()["directory_mode"] == "shared"
    assert legacy.json()["directory_mode"] == "auto"
