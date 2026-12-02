from fastapi.testclient import TestClient

from lavender.events import FlashJudge
from lavender.events.models import EXTERNAL_SOURCE_FACT
from lavender.events.sources.rss import MIN_POLL_INTERVAL
from lavender.model import FakeModelClient
from lavender.models import Brief, Task
from lavender.models.common import utcnow
from lavender.server import create_app


FEED = "https://feed.test/w6e.xml"
ARCHIVE = "<item><guid>archived</guid><title>Archive</title></item>"
NEW_ITEM = "<item><guid>new</guid><title>New</title></item>"


def test_legacy_binding_prefills_only_supported_rss_urls(tmp_path):
    app = create_app(db_path=tmp_path / "core.db", workspace=tmp_path, model=FakeModelClient([]))
    with TestClient(app) as client:
        repo = app.state.repo

        def seed():
            owner = repo.add(Task(conversation_id="legacy-chat", goal="Legacy owner"))
            for source, key in (
                ("rss", "HTTPS://FEED.test:443/w6e.xml#old"),
                ("rss", "author@example.test"),
                ("rss", "https://user:secret@feed.test/w6e.xml"),
                ("github", FEED),
            ):
                repo.register_event_owner(owner.id, source, key)

        client.portal.call(seed)
        rows = client.get("/sources/legacy-bindings").json()["bindings"]
        assert {(row["source"], row["thread_key"]): row["rss_feed_url"] for row in rows} == {
            ("rss", "HTTPS://FEED.test:443/w6e.xml#old"): FEED,
            ("rss", "author@example.test"): None,
            ("rss", "https://user:secret@feed.test/w6e.xml"): None,
            ("github", FEED): None,
        }
        assert all(row["disabled"] is True and "需手动重绑" in row["reason"] for row in rows)
        assert client.get("/sources/rss/bindings").json() == {"bindings": []}


def test_legacy_rss_requires_explicit_rebind_and_routes_new_item_once(tmp_path, monkeypatch):
    now = utcnow()
    monkeypatch.setattr("lavender.server.utcnow", lambda: now)
    model = FakeModelClient([])
    app = create_app(db_path=tmp_path / "rss.db", workspace=tmp_path, model=model)
    items = ARCHIVE
    fetches = []

    def fetch(url):
        fetches.append(url)
        return f'<rss version="2.0"><channel>{items}</channel></rss>'

    app.state.rss_fetch = fetch
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 8001)) as client:
        # Exercise ingestion through HTTP without starting subsequent Router/Worker turns.
        client.portal.call(app.state.router.close)
        client.portal.call(app.state.scheduler.close)
        client.portal.call(app.state.dreamer.close)
        app.state.flash_judge = FlashJudge(model, "unused-flash")
        app.state.main_event_judge = FlashJudge(model, "unused-main")
        repo = app.state.repo

        def seed():
            legacy = repo.add(Task(conversation_id="old-chat", goal="Legacy owner"))
            target = repo.add(Task(conversation_id="new-chat", goal="Replacement owner"))
            repo.add(Brief(task_id=target.id, version=1, goal=target.goal))
            owner = repo.register_event_owner(legacy.id, "rss", FEED)
            return owner, target

        owner, target = client.portal.call(seed)
        legacy_route = "/sources/legacy-bindings"
        bindings_route = "/sources/rss/bindings"
        watch_route = "/sources/rss/watches"
        legacy, = client.get(legacy_route).json()["bindings"]
        assert legacy["disabled"] is True and legacy["task_id"] == owner.task_id
        assert legacy["rss_feed_url"] == FEED
        assert client.get(bindings_route).json()["bindings"] == []
        watch = {"feed_url": FEED, "enabled": True, "interval_minutes": 5}
        assert client.post(watch_route, json=watch).status_code == 422
        assert client.post(bindings_route, json={"feed_url": FEED, "scope": "feed", "task_id": owner.task_id}).status_code == 422
        assert client.get(bindings_route).json()["bindings"] == []
        response = client.post(bindings_route, json={"feed_url": FEED, "scope": "feed", "task_id": target.id})
        assert response.status_code == 200, response.text
        assert client.get(bindings_route).json()["bindings"] == [response.json()]
        assert client.get(watch_route).json()["watches"] == []
        assert fetches == []
        assert client.post(watch_route, json=watch).status_code == 200

        def poll():
            response = client.post("/sources/rss/poll", params={"url": FEED})
            assert response.status_code == 200, response.text
            return response.json()["events"]

        assert poll() == []
        assert client.portal.call(repo.source_events) == []
        items += NEW_ITEM
        now += MIN_POLL_INTERVAL
        delivery, = poll()
        assert delivery["external_id"] == "new" and delivery["stage"] == "routed"
        assert delivery["owner_task_id"] == target.id
        now += MIN_POLL_INTERVAL
        assert poll() == []
        fact, = client.portal.call(lambda: [event for event in repo.events() if event.kind == EXTERNAL_SOURCE_FACT])
        assert fact.conversation_id == target.conversation_id and fact.payload["source_event_id"] == delivery["id"]
        assert client.get(legacy_route).json()["bindings"] == [legacy]
        assert len(client.portal.call(repo.source_events)) == 1
