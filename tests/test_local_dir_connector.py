"""Offline API and scheduler tests for explicitly authorized directory watches."""

import asyncio
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from lavender.model import FakeModelClient
from lavender.server import create_app
from lavender.tasks import Scheduler
from test_task28_d import _screening_rule

ROUTE = "/sources/local-dir/watches"
NOW = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def roots(tmp_path, monkeypatch):
    for name in ("LAVENDER_LOCAL_DIR_WATCH", "LAVENDER_LOCAL_DIR_INTERVAL_S", "LAVENDER_LOCAL_DIR_IGNORE",
                 "LAVENDER_GITHUB_TOKEN", "LAVENDER_GMAIL_CLIENT_ID", "LAVENDER_GMAIL_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)
    core, root = tmp_path / "core", tmp_path / "notes"
    core.mkdir()
    root.mkdir()
    return core, root


@contextmanager
def local_app(core):
    app = create_app(core / "test.db", FakeModelClient([]), workspace=core)
    with patch.object(Scheduler, "start"):
        with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50301)) as client:
            yield app, client


def register(client, path):
    response = client.post("/folders", json={"root_path": str(path)})
    assert response.status_code == 200, response.text
    return response.json()


def update(client, folder, *, enabled=True, alias="notes", **extra):
    return client.post(ROUTE, json={"folder_id": folder["id"], "alias": alias, "enabled": enabled,
                                    "interval_seconds": 10, **extra})


def tick(client, scheduler, step):
    async def run():
        scheduler.tick(NOW + timedelta(seconds=10 * step))
        await asyncio.gather(*(task for key, task in scheduler._source_polls.items() if key[0] == "local_dir"))
    client.portal.call(run)


def test_registration_is_not_authorization_and_restart_keeps_baseline(roots):
    core, root = roots
    with local_app(core) as (app, client):
        folder = register(client, root)
        assert client.get(ROUTE).json() == {"watches": [], "environment": []}
        assert app.state.scheduler.local_dir_watches == []
        assert update(client, {"id": "unknown"}).status_code == 404
        assert update(client, folder, root_path=str(root)).status_code == 422
        assert update(client, folder, alias="bad/name").status_code == 422
        assert client.get(ROUTE, headers={"Origin": "https://remote.example"}).status_code == 403
        assert client.post(ROUTE, headers={"Origin": "https://remote.example"}, json={
            "folder_id": folder["id"], "alias": "notes", "enabled": True,
        }).status_code == 403
        created = update(client, folder)
        assert created.status_code == 200, created.text
        watch = created.json()
        assert "root_path" not in watch and watch["enabled"]
        assert client.get(ROUTE).headers["Cache-Control"] == "no-store"
        tick(client, app.state.scheduler, 0)
        (root / "new.txt").write_text("CONTENT-CANARY", encoding="utf-8")
        tick(client, app.state.scheduler, 1)
        assert not client.portal.call(app.state.repo.source_events)

    with local_app(core) as (app, client):
        assert client.get(ROUTE).json()["watches"] == [watch]
        tick(client, app.state.scheduler, 2)
        receipt, = client.portal.call(app.state.repo.source_events)
        body = json.loads(receipt.payload["body"])
        assert body == {"directory_alias": "notes", "relative_path": "new.txt", "event_type": "created",
                        "size": (root / "new.txt").stat().st_size, "mtime_ns": (root / "new.txt").stat().st_mtime_ns}
        assert not receipt.payload["url"] and "CONTENT-CANARY" not in str(receipt.payload)
        assert str(root) not in str(receipt.payload)
        tick(client, app.state.scheduler, 3)
        assert len(client.portal.call(app.state.repo.source_events)) == 1
        assert client.delete(f"/folders/{folder['id']}").status_code == 204
        assert not client.get(ROUTE).json()["watches"] and not app.state.scheduler.local_dir_watches
        assert (root / "new.txt").exists()


def test_pause_during_screening_stops_delivery_and_resume_rebaselines(roots):
    core, root = roots
    with local_app(core) as (app, client):
        folder = register(client, root)
        first = update(client, folder).json()
        scheduler, repo = app.state.scheduler, app.state.repo
        client.portal.call(lambda: _screening_rule(repo, source="local_dir", include=["canary"]))
        tick(client, scheduler, 0)
        (root / "canary.txt").touch()
        tick(client, scheduler, 1)

        async def begin():
            entered, release = asyncio.Event(), asyncio.Event()

            class Judge:
                async def screen(self, _event, _candidates):
                    entered.set()
                    await release.wait()
                    return frozenset({1})

            scheduler.event_judge = Judge()
            scheduler.tick(NOW + timedelta(seconds=20))
            task, = scheduler._source_polls.values()
            await asyncio.wait_for(entered.wait(), 5)
            return release, task

        release, task = client.portal.call(begin)
        try:
            paused = update(client, folder, enabled=False).json()
            assert not paused["enabled"] and paused["generation"] == first["generation"] + 1
            assert not scheduler.local_dir_watches
        finally:
            async def finish():
                release.set()
                await asyncio.wait_for(task, 5)
            client.portal.call(finish)

        receipt, = client.portal.call(repo.source_events)
        assert receipt.stage == "ignored" and receipt.verdict == "source authorization ended before delivery"
        assert not client.portal.call(repo.external_inbox, receipt.id)
        (root / "created-while-paused.txt").touch()
        resumed = update(client, folder).json()
        assert resumed["id"] == first["id"] and resumed["generation"] == paused["generation"] + 1
        tick(client, scheduler, 3)
        tick(client, scheduler, 4)
        assert [receipt] == client.portal.call(repo.source_events)
        assert client.portal.call(lambda: repo.connection.execute("SELECT count(*) FROM local_dir_poll_state").fetchone()[0]) == 1


def test_environment_configuration_is_read_only(roots, monkeypatch):
    core, root = roots
    monkeypatch.setenv("LAVENDER_LOCAL_DIR_WATCH", json.dumps({"legacy": str(root)}))
    with local_app(core) as (app, client):
        folder = register(client, root)
        assert client.get(ROUTE).json() == {"watches": [], "environment": [
            {"alias": "legacy", "enabled": True, "interval_seconds": 30, "read_only": True},
        ]}
        assert update(client, folder).status_code == 409
        watch, = app.state.scheduler.local_dir_watches
        assert watch.alias == "legacy" and watch.watch_id is None


def test_protected_directory_still_allows_revocation(roots):
    core, root = roots
    with local_app(core) as (app, client):
        for path in (core, Path.home()):
            assert client.post("/folders", json={"root_path": str(path)}).status_code == 422
        folder = register(client, root)
        assert update(client, folder).status_code == 200
        (core / "security-policy.json").write_text(json.dumps({"protected_paths": [folder["root_path"]]}), encoding="utf-8")
        assert update(client, folder).status_code == 422
        tick(client, app.state.scheduler, 0)
        assert client.portal.call(lambda: app.state.repo.connection.execute(
            "SELECT count(*) FROM local_dir_poll_state").fetchone()[0]) == 0
        assert update(client, folder, enabled=False).status_code == 200
