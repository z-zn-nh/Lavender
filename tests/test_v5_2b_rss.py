from contextlib import closing
from datetime import timedelta
import sqlite3

from fastapi.testclient import TestClient
import pytest

from lavender.automations import set_rss_watch
from lavender.db import Repository, schema
from lavender.events.models import RssBindingRequest
from lavender.events.sources.rss import MIN_POLL_INTERVAL, poll
from lavender.model import FakeModelClient
from lavender.models import Brief, Run, Task
from lavender.models.common import utcnow
from lavender.server import create_app
from lavender.tasks import Scheduler


FEED = "https://example.test/rss"


def feed(*ids):
    items = "".join(f"<item><guid>{item}</guid><title>{item}</title></item>" for item in ids)
    return f"<rss><channel>{items}</channel></rss>"


def bind(repo, *, item_id=None):
    task = repo.add(Task(conversation_id="default", goal="Follow RSS"))
    repo.add(Brief(task_id=task.id, version=1, goal=task.goal))
    repo.set_rss_binding(RssBindingRequest(feed_url=FEED, scope="feed" if item_id is None else "item",
                                           item_id=item_id, task_id=task.id))
    return task


def test_upgrade_registers_existing_watch_without_rewriting_or_replaying(tmp_path, monkeypatch):
    path = tmp_path / "legacy.db"
    now = utcnow()
    with monkeypatch.context() as prev:
        prev.setattr(schema, "MIGRATIONS", schema.MIGRATIONS[:32])
        with closing(Repository(path)) as repo:
            bind(repo)
            with repo.connection:
                repo.connection.execute(
                    "INSERT INTO automations(id, name, created_at, enabled, trigger_kind, trigger,"
                    " action_kind, action, output_kind) VALUES"
                    " ('legacy', 'RSS', ?, 1, 'time', '{\"kind\":\"interval\",\"seconds\":300}',"
                    " 'rss_watch', ?, 'line')", (now.isoformat(), '{"feed_url":"' + FEED + '"}'),
                )
            repo.begin_rss_poll(FEED, now)
            repo.finish_rss_poll(FEED, "baseline", baseline={"old"})
            before = repo.get_automation("legacy"), dict(repo.rss_poll_state(FEED)), repo.events()

    with closing(Repository(path)) as repo:
        assert (repo.get_automation("legacy"), dict(repo.rss_poll_state(FEED)), repo.events()) == before
        panel = repo.rss_panel("legacy")
        assert panel["enabled"] and panel["items"] == []
        assert repo.connection.execute("SELECT kind, executor FROM workers").fetchone()[:] == ("subscribe", "rss_panel")
        assert repo.connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_panel_is_local_read_only_and_legacy_poll_only_projects_bound_new_items(tmp_path, monkeypatch):
    now = utcnow()
    monkeypatch.setattr("lavender.server.utcnow", lambda: now)
    model = FakeModelClient([])
    app = create_app(tmp_path / "rss.db", model, workspace=tmp_path)
    payload = feed("old")
    calls = []

    def fetch(url):
        calls.append(url)
        return payload

    app.state.rss_fetch = fetch
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        client.portal.call(app.state.router.close)
        client.portal.call(app.state.scheduler.close)
        task = client.portal.call(lambda: bind(app.state.repo, item_id="new"))
        watch = client.post("/sources/rss/watches", json={"feed_url": FEED, "enabled": True}).json()
        panel_url = f"/panels/{watch['id']}"
        assert client.get(panel_url, headers={"Origin": "https://untrusted.test"}).status_code == 403
        assert client.get("/panels/missing").status_code == 404
        assert client.post(panel_url).status_code == 405
        panel = client.get(panel_url).json()
        assert panel["items"] == [] and calls == []
        assert [row["task"]["id"] for row in client.get("/tasks").json()["tasks"]] == [task.id]
        assert client.post("/sources/rss/poll", params={"url": FEED}).json()["events"] == []

        payload = feed("old", "new", "unmatched")
        now += MIN_POLL_INTERVAL
        records = client.post("/sources/rss/poll", params={"url": FEED}).json()["events"]
        delivery, = [record for record in records if record["stage"] == "routed"]
        assert delivery["owner_task_id"] == task.id
        updated = client.get(panel_url).json()
        assert updated["items"] == [{"source_event_id": delivery["id"], "received_at": delivery["received_at"],
                                     "title": "new", "trust": "untrusted"}]
        now += MIN_POLL_INTERVAL
        assert client.post("/sources/rss/poll", params={"url": FEED}).json()["events"] == []
        assert client.get(panel_url).json() == updated and calls == [FEED] * 3
        worker_run, = client.portal.call(lambda: app.state.repo.list(Run, task_id=panel["worker_id"]))
        assert worker_run.status == "delivered"
        assert worker_run.usage.input_tokens == worker_run.usage.output_tokens == 0
        settings = {"feed_url": FEED, "enabled": False}
        assert client.post("/sources/rss/watches", json=settings).json()["id"] == watch["id"]
        assert client.get(panel_url).json() == {**updated, "enabled": False}
        assert client.post("/sources/rss/poll", params={"url": FEED}).json()["events"] == []
        assert calls == [FEED] * 3
        assert client.post("/sources/rss/watches", json={**settings, "enabled": True}).json()["id"] == watch["id"]
        assert client.get(panel_url).json() == updated
        assert set(client.get("/openapi.json").json()["paths"]["/panels/{panel_id}"]) == {"get"}
    assert not model.requests


async def test_scheduled_projection_rolls_back_with_source_delivery(repo, tmp_path):
    now = utcnow()
    bind(repo)
    watch = set_rss_watch(repo, FEED, enabled=True, minutes=5, now=now)
    await poll(repo, FEED, fetch=lambda _: feed("old"), now=now)
    with repo.connection:
        repo.connection.execute("CREATE TEMP TRIGGER fail_projection BEFORE INSERT ON worker_triggers"
                                " BEGIN SELECT RAISE(ABORT, 'failed projection'); END")
    with pytest.raises(sqlite3.IntegrityError, match="failed projection"):
        await poll(repo, FEED, fetch=lambda _: feed("old", "new"), now=now + MIN_POLL_INTERVAL)
    assert not repo.source_events() and repo.rss_panel(watch.id)["items"] == []
    assert not repo.list(Run)
    with repo.connection:
        repo.connection.execute("DROP TRIGGER fail_projection")
    scheduler = Scheduler(repo, tmp_path, rss_fetch=lambda _: feed("old", "new"))
    try:
        assert scheduler._queue_rss(FEED, now + 2 * MIN_POLL_INTERVAL)
        await next(iter(scheduler._source_polls.values()))
        assert [item["title"] for item in repo.rss_panel(watch.id)["items"]] == ["new"]
    finally:
        await scheduler.close()
