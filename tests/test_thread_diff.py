"""Offline thread diff API tests against temporary local Git checkouts."""

from contextlib import closing
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from lavender.model import FakeModelClient
from lavender.server import create_app
from lavender.tasks import Scheduler, thread_diff
from lavender.tasks.worktree import prepare


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


@pytest.fixture
def fixture(tmp_path):
    core, root = tmp_path / "core", tmp_path / "repo"
    core.mkdir()
    root.mkdir()
    git(root, "init", "-b", "main")
    for key, value in {"user.email": "offline@example.test", "user.name": "Offline", "core.autocrlf": "false"}.items():
        git(root, "config", key, value)
    (root / "notes.txt").write_bytes(b"original\n")
    (root / "gone.txt").write_bytes(b"delete me\n")
    (root / "icon.bin").write_bytes(b"\0old")
    git(root, "add", ".")
    git(root, "commit", "-m", "base")
    app = create_app(core / "test.db", FakeModelClient([]), workspace=core)
    with patch.object(Scheduler, "start"):
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50301)) as client:
            yield app, client, root, core


def add_thread(client, root, mode):
    folder = client.post("/folders", json={"root_path": str(root)})
    assert folder.status_code == 200, folder.text
    thread = client.post("/threads", json={"folder_id": folder.json()["id"], "goal": "fixture", "directory_mode": mode})
    assert thread.status_code == 201, thread.text
    return thread.json()


def endpoint(thread):
    return f"/threads/{thread['id']}/diff"


def read_diff(client, thread):
    response = client.get(endpoint(thread))
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()


def test_shared_diff_dirty_binary_untracked_and_read_only(fixture):
    _, client, root, _ = fixture
    thread = add_thread(client, root, "shared")
    clean = read_diff(client, thread)
    assert clean["scope"] == "shared" and clean["state"] == "ready" and clean["files"] == []
    assert clean["base_commit"] == git(root, "rev-parse", "HEAD")
    (root / "notes.txt").write_bytes(b"staged\n")
    git(root, "add", "notes.txt")
    (root / "notes.txt").write_bytes(b"also unstaged\n")
    (root / "gone.txt").unlink()
    (root / "icon.bin").write_bytes(b"\0new")
    (root / "scratch.txt").write_bytes(b"untracked-canary")
    index = (root / ".git" / "index").read_bytes()
    status = git(root, "--no-optional-locks", "status", "--porcelain")
    data = read_diff(client, thread)
    files = {item["path"]: item for item in data["files"]}
    assert files["notes.txt"]["change"] == "modified"
    assert "-original\n+also unstaged\n" in files["notes.txt"]["patch"]
    assert files["gone.txt"]["change"] == "deleted" and "-delete me" in files["gone.txt"]["patch"]
    assert (files["icon.bin"]["content"], files["icon.bin"]["patch"]) == ("binary", None)
    assert (files["scratch.txt"]["change"], files["scratch.txt"]["patch"]) == ("untracked", None)
    assert "untracked-canary" not in str(data) and not data["truncated"]
    assert (root / "notes.txt").read_bytes() == b"also unstaged\n"
    assert (root / ".git" / "index").read_bytes() == index
    assert git(root, "--no-optional-locks", "status", "--porcelain") == status


def test_worktree_diff_owns_exact_checkout_and_uses_pinned_commit(fixture):
    app, client, root, core = fixture
    first, second = (add_thread(client, root, "worktree") for _ in range(2))
    missing = read_diff(client, first)
    assert (missing["scope"], missing["state"], missing["reason"]) == ("worktree", "not_ready", "worktree_missing")
    assert not (core / "tasks" / first["task_id"] / "worktree").exists()
    base = git(root, "rev-parse", "HEAD")
    paths = [prepare(root, t["task_id"], workspace=core, base_commit=base).path for t in (first, second)]
    (paths[0] / "notes.txt").write_bytes(b"first thread\n")
    git(paths[0], "add", "notes.txt")
    git(paths[0], "commit", "-m", "local change")
    (paths[1] / "notes.txt").write_bytes(b"another thread\n")
    (root / "notes.txt").write_bytes(b"shared directory\n")
    left, right = (read_diff(client, t) for t in (first, second))
    assert left["base_commit"] == right["base_commit"] == base
    assert "+first thread\n" in str(left["files"][0]["patch"])
    assert "another thread" not in str(left) and "shared directory" not in str(left)
    assert "+another thread\n" in right["files"][0]["patch"]
    # Substituting another thread's Git marker must fail before reading its patch.
    client.portal.call(lambda: app.state.repo.connection.execute(
        "UPDATE threads SET worktree_repo = ? WHERE id = ?", (str(core / "other-repository"), first["id"])))
    denied = client.get(endpoint(first))
    assert denied.status_code == 409 and "another thread" not in denied.text
    assert client.get(endpoint(second), headers={"Origin": "https://remote.example"}).status_code == 403
    assert client.get("/threads/missing/diff").status_code == 404
    assert client.get(endpoint(second), params={"path": "../notes.txt"}).status_code == 422


def test_caps_and_diff_drivers_never_run(fixture, monkeypatch):
    _, client, root, core = fixture
    thread = add_thread(client, root, "shared")
    (root / ".gitattributes").write_bytes(b"notes.txt diff=offline filter=offline\n")
    canary = core / "driver-ran"
    command = f"echo ran > '{canary.as_posix()}'"
    for key in ("diff.offline.command", "diff.offline.textconv", "filter.offline.clean", "core.fsmonitor"):
        git(root, "config", key, command)
    (root / "notes.txt").write_bytes(b"large" * 15_000)
    for i in range(8):
        (root / f"temp{i}.txt").write_bytes(b"offline")
    monkeypatch.setattr(thread_diff, "MAX_FILES", 4)
    data = read_diff(client, thread)
    assert data["truncated"] and len(data["files"]) == 4
    omitted = next(row for row in data["files"] if row["path"] == "notes.txt")
    assert omitted["content"] == "omitted" and omitted["patch"] is None
    (root / "notes.txt").write_bytes(b"short changed text\n")
    monkeypatch.setattr(thread_diff, "MAX_PATCH_BYTES", 16)
    data = read_diff(client, thread)
    assert data["truncated"] and not any(row["patch"] for row in data["files"])
    assert not canary.exists()


def test_diff_skips_links_and_reports_unavailable_legacy_modes(fixture):
    _, client, root, core = fixture
    auto = add_thread(client, root, "auto")
    assert read_diff(client, auto)["reason"] == "no_baseline"
    plain = root.parent / "plain"
    plain.mkdir()
    assert read_diff(client, add_thread(client, plain, "shared"))["reason"] == "no_git"
    thread = add_thread(client, root, "shared")
    secret = core / "outside.txt"
    secret.write_bytes(b"outside-canary\n")
    (root / "notes.txt").unlink()
    try:
        os.link(secret, root / "notes.txt")
    except OSError:
        pytest.skip("hard link not permitted")
    data = read_diff(client, thread)
    assert "outside-canary" not in str(data) and not any(f["path"] == "notes.txt" for f in data["files"])
