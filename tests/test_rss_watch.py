from datetime import timedelta
from email.message import Message
import threading

import pytest
from fastapi.testclient import TestClient

from lavender.automations import fire_due, set_rss_watch
from lavender.db import Repository
from lavender.events.models import RssBindingRequest
from lavender.events.sources.rss import MIN_POLL_INTERVAL, poll
from lavender.tasks.scheduler import MAX_SOURCE_POLLS
from lavender.external_fetch import FetchResult
from lavender.model import FakeModelClient
from lavender.models import Brief, Task
from lavender.models.common import utcnow
from lavender.server import create_app
from lavender.tasks import Scheduler

FEED = "https://feed.test/rss"
XML = '<rss version="2.0"><channel><item><guid>old</guid><title>Old</title></item></channel></rss>'
NEW_XML = XML.replace("</channel>", '<item><guid>new</guid><title>New</title></item></channel>')


async def _binding(repo, feed=FEED):
    task = repo.add(Task(conversation_id="chat", goal="Follow feed", kind="single_step"))
    repo.add(Brief(task_id=task.id, version=1, goal=task.goal))
    repo.set_rss_binding(RssBindingRequest(feed_url=feed, scope="feed", task_id=task.id), now=utcnow())
    return task


class RejectJudge:
    calls = 0

    async def judge(self, *args):
        self.calls += 1
        raise AssertionError("RSS polling must not call a judge")


@pytest.mark.asyncio
async def test_first_success_with_history_is_only_a_baseline(repo):
    now = utcnow()
    task = await _binding(repo)
    judge = RejectJudge()
    assert await poll(repo, FEED, fetch=lambda _: XML, judge=judge, now=now) == []
    state = repo.rss_poll_state(FEED)
    assert state["status"] == "baseline" and state["baseline"] == '["old"]'
    assert not repo.source_events()
    assert not [event for event in repo.events(conversation_id="chat")
                 if event.kind in {"external.source_item", "reply.created"}]
    assert repo.list(Task) == [task] and judge.calls == 0


@pytest.mark.asyncio
async def test_first_fetch_failure_retries_then_sets_baseline(repo):
    now = utcnow()
    await _binding(repo)

    def fail(_):
        raise OSError("do not persist exception details")

    with pytest.raises(OSError):
        await poll(repo, FEED, fetch=fail, now=now)
    state = repo.rss_poll_state(FEED)
    assert state["status"] == "failed" and state["baseline"] is None
    assert "exception details" not in str(dict(state))
    assert await poll(repo, FEED, fetch=lambda _: XML, now=now + MIN_POLL_INTERVAL) == []
    assert repo.rss_poll_state(FEED)["baseline"] == '["old"]'


@pytest.mark.asyncio
async def test_unchanged_conditional_304_and_prebaseline_304(repo):
    now = utcnow()
    await _binding(repo)
    headers = Message()
    headers["ETag"] = '"v1"'
    body = FetchResult(FEED, headers, XML.encode(), False)
    assert await poll(repo, FEED, fetch=lambda _: body, now=now) == []
    assert repo.rss_poll_state(FEED)["etag"] == '"v1"'
    not_modified = FetchResult(FEED, Message(), b"", False, not_modified=True)
    assert await poll(repo, FEED, fetch=lambda _: not_modified,
                      now=now + MIN_POLL_INTERVAL) == []
    assert repo.rss_poll_state(FEED)["status"] == "unchanged"

    other = "https://feed.test/before-304"
    with pytest.raises(ValueError, match="before RSS baseline"):
        await poll(repo, other, fetch=lambda _: not_modified, now=now)
    assert repo.rss_poll_state(other)["status"] == "failed"


@pytest.mark.asyncio
async def test_new_item_routes_once_and_restart_keeps_baseline(tmp_path):
    path = tmp_path / "rss.db"
    now = utcnow()
    from contextlib import closing
    with closing(Repository(path)) as repo:
        task = await _binding(repo)
        assert await poll(repo, FEED, fetch=lambda _: XML, now=now) == []
    with closing(Repository(path)) as restarted:
        judge = RejectJudge()
        records = await poll(restarted, FEED, fetch=lambda _: NEW_XML, judge=judge,
                             now=now + MIN_POLL_INTERVAL)
        assert len(records) == 1 and records[0].stage == "routed"
        assert records[0].owner_task_id == task.id and judge.calls == 0
        assert await poll(restarted, FEED, fetch=lambda _: NEW_XML, judge=judge,
                          now=now + 2 * MIN_POLL_INTERVAL) == []
        assert len(restarted.source_events()) == 1
        assert len([event for event in restarted.events(conversation_id="chat")
                    if event.kind == "external.source_item"]) == 1
        assert judge.calls == 0


@pytest.mark.asyncio
async def test_all_poll_callers_share_baseline_rate_limit_and_manual_then_scheduled(repo):
    now = utcnow()
    await _binding(repo)
    calls = []

    def fetch(xml):
        def run(_):
            calls.append(xml)
            return xml
        return run

    assert await poll(repo, FEED, fetch=fetch(XML), now=now) == []
    set_rss_watch(repo, FEED, enabled=True, minutes=5, now=now)
    assert await poll(repo, FEED, fetch=fetch(NEW_XML), now=now + MIN_POLL_INTERVAL - timedelta(seconds=1),
                      scheduled=True) == []
    assert len(calls) == 1
    records = await poll(repo, FEED, fetch=fetch(NEW_XML), now=now + MIN_POLL_INTERVAL,
                         scheduled=True)
    assert len(records) == 1
    assert await poll(repo, FEED, fetch=fetch(NEW_XML), now=now + 2 * MIN_POLL_INTERVAL) == []
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_same_feed_reentry_is_skipped_and_fetch_does_not_overlap(repo):
    now = utcnow()
    await _binding(repo)
    entered, release = threading.Event(), threading.Event()
    calls = []

    def slow(_):
        calls.append("start")
        entered.set()
        release.wait(timeout=5)
        calls.append("finish")
        return XML

    first = __import__("asyncio").create_task(poll(repo, FEED, fetch=slow, now=now))
    assert await __import__("asyncio").to_thread(entered.wait, 2)
    assert await poll(repo, FEED, fetch=lambda _: NEW_XML, now=now + MIN_POLL_INTERVAL) == []
    assert calls == ["start"]
    release.set()
    assert await first == []
    assert calls == ["start", "finish"]


def test_watch_configuration_preserves_interval_and_reactivates_archived(repo):
    now = utcnow()
    import asyncio
    task = repo.add(Task(conversation_id="chat", goal="RSS", kind="single_step"))
    repo.add(Brief(task_id=task.id, version=1, goal=task.goal))
    repo.set_rss_binding(RssBindingRequest(feed_url=FEED, scope="feed", task_id=task.id), now=now)
    watch = set_rss_watch(repo, FEED, enabled=True, minutes=10, now=now)
    assert watch.trigger["seconds"] == 600
    stopped = set_rss_watch(repo, FEED, enabled=False, minutes=None, now=now + timedelta(minutes=1))
    assert stopped.trigger["seconds"] == 600
    repo.save_automation(stopped.model_copy(update={"archived_at": now}))
    restored = set_rss_watch(repo, FEED, enabled=False, minutes=None, now=now)
    assert restored.archived_at is None and restored.trigger["seconds"] == 600
    for minutes in (4, 1441):
        with pytest.raises(ValueError, match="5–1440"):
            set_rss_watch(repo, FEED, enabled=True, minutes=minutes, now=now)


def test_watch_api_auth_bounds_binding_and_archived_visibility(tmp_path, monkeypatch):
    now = utcnow()
    monkeypatch.setattr("lavender.server.utcnow", lambda: now)
    app = create_app(db_path=tmp_path / "core.db", workspace=tmp_path, model=FakeModelClient([]))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 8001)) as client:
        client.portal.call(app.state.router.close)
        client.portal.call(app.state.scheduler.close)
        client.portal.call(app.state.dreamer.close)
        repo = app.state.repo
        task = client.portal.call(lambda: repo.add(Task(conversation_id="default", goal="RSS", kind="single_step")))
        client.portal.call(lambda: repo.add(Brief(task_id=task.id, version=1, goal=task.goal)))
        payload = {"feed_url": FEED, "enabled": True, "interval_minutes": 5}
        assert client.post("/sources/rss/watches", json=payload).status_code == 422
        client.portal.call(lambda: repo.set_rss_binding(
            RssBindingRequest(feed_url=FEED, scope="feed", task_id=task.id), now=now))
        for minutes in (4, 1441):
            assert client.post("/sources/rss/watches", json={**payload, "interval_minutes": minutes}).status_code == 422
        assert client.post("/sources/rss/watches", json=payload).status_code == 200
        assert len(client.get("/sources/rss/watches").json()["watches"]) == 1
        headers = {"origin": "https://attacker.invalid"}
        assert client.post("/sources/rss/watches", headers=headers, json=payload).status_code == 403
        watch = client.portal.call(lambda: repo.rss_watch_automation(FEED))
        client.portal.call(lambda: repo.save_automation(watch.model_copy(update={"archived_at": now})))
        assert client.get("/sources/rss/watches").json()["watches"] == []


def test_generic_automation_endpoints_reject_rss_watch_edits(tmp_path):
    now = utcnow()
    app = create_app(db_path=tmp_path / "core.db", workspace=tmp_path, model=FakeModelClient([]))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 8001)) as client:
        client.portal.call(app.state.router.close)
        client.portal.call(app.state.scheduler.close)
        client.portal.call(app.state.dreamer.close)
        repo = app.state.repo
        task = client.portal.call(lambda: repo.add(Task(conversation_id="default", goal="RSS", kind="single_step")))
        client.portal.call(lambda: repo.add(Brief(task_id=task.id, version=1, goal=task.goal)))
        client.portal.call(lambda: repo.set_rss_binding(
            RssBindingRequest(feed_url=FEED, scope="feed", task_id=task.id), now=now))
        watch = client.portal.call(lambda: set_rss_watch(repo, FEED, enabled=True, minutes=5, now=now))
        assert client.patch(f"/automations/{watch.id}", json={"enabled": False}).status_code == 422
        assert client.post(f"/automations/{watch.id}/archive").status_code == 422
        assert client.portal.call(lambda: repo.get_automation(watch.id)).enabled


@pytest.mark.asyncio
async def test_rss_watch_disabled_and_no_watch_do_not_fetch(repo):
    now = utcnow()
    calls = []
    assert await poll(repo, FEED, fetch=lambda _: calls.append(True), now=now, scheduled=True) == []
    assert calls == []
    task = await _binding(repo)
    watch = set_rss_watch(repo, FEED, enabled=True, minutes=5, now=now)
    set_rss_watch(repo, FEED, enabled=False, minutes=None, now=now)
    assert await poll(repo, FEED, fetch=lambda _: calls.append(True), now=now + MIN_POLL_INTERVAL,
                      scheduled=True) == []
    assert calls == [] and not repo.source_events()
    panel = repo.rss_panel(watch.id)
    assert not panel["enabled"] and panel["items"] == []
    assert {row.id for row in repo.list(Task)} == {task.id, panel["worker_id"]}


@pytest.mark.asyncio
async def test_scheduler_rss_slots_cap_and_close_cancels_inflight(repo, monkeypatch):
    import asyncio
    from lavender.tasks import scheduler as scheduler_module

    entered = asyncio.Event()
    cancelled = []

    async def hold(*args, **kwargs):
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    monkeypatch.setattr(scheduler_module, "poll_rss_feed", hold)
    scheduler = Scheduler(repo)
    try:
        assert scheduler._queue_rss(FEED, utcnow())
        await entered.wait()
        assert not scheduler._queue_rss(FEED, utcnow())
        assert sum(scheduler._queue_rss(f"https://feed.test/{i}", utcnow())
                   for i in range(8)) == scheduler_module.MAX_SOURCE_POLLS - 1
        await scheduler.close()
        assert cancelled == [True] and not scheduler._source_polls
    finally:
        await scheduler.close()


@pytest.mark.asyncio
async def test_scheduler_due_rss_is_nonblocking_and_failure_is_isolated(repo, monkeypatch):
    import asyncio
    from lavender.tasks import scheduler as scheduler_module

    now = utcnow()
    entered, release = asyncio.Event(), asyncio.Event()
    completed = []

    async def fake_poll(repository, url, **kwargs):
        entered.set()
        if url.endswith("bad"):
            raise OSError("feed failure")
        await release.wait()
        completed.append(url)
        return []

    monkeypatch.setattr(scheduler_module, "poll_rss_feed", fake_poll)
    scheduler = Scheduler(repo)
    for url in ("https://feed.test/bad", "https://feed.test/good"):
        await _binding(repo, url)
        set_rss_watch(repo, url, enabled=True, minutes=5, now=now)
    fired = fire_due(repo, now + MIN_POLL_INTERVAL, queue_rss=scheduler._queue_rss)
    assert len(fired) == 2
    await entered.wait()
    assert completed == []
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(*scheduler._source_polls.values(), return_exceptions=True)
    assert completed == ["https://feed.test/good"]
    assert scheduler.last_error is None
    await scheduler.close()


@pytest.mark.asyncio
async def test_scheduler_close_cancels_inflight_fetch_without_finishing_poll(repo):
    import asyncio

    now = utcnow()
    await _binding(repo)
    set_rss_watch(repo, FEED, enabled=True, minutes=5, now=now)
    entered, release = threading.Event(), threading.Event()

    def slow(_):
        entered.set()
        release.wait(timeout=5)
        return XML

    scheduler = Scheduler(repo, rss_fetch=slow)
    assert scheduler._queue_rss(FEED, now + MIN_POLL_INTERVAL)
    assert await asyncio.to_thread(entered.wait, 2)
    await asyncio.sleep(0)
    await scheduler.close()
    state = repo.rss_poll_state(FEED)
    assert state["status"] == "interrupted" and state["baseline"] is None
    release.set()
    await asyncio.sleep(0.05)
    assert state["status"] == repo.rss_poll_state(FEED)["status"]
    assert not repo.source_events() and not [event for event in repo.events()
                                             if event.kind == "external.source_item"]


@pytest.mark.asyncio
async def test_manual_baseline_then_scheduled_new_items_share_same_state(repo):
    now = utcnow()
    task = await _binding(repo)
    judge = RejectJudge()
    assert await poll(repo, FEED, fetch=lambda _: XML, now=now, judge=judge) == []
    watch = set_rss_watch(repo, FEED, enabled=True, minutes=5, now=now)
    records = await poll(repo, FEED, fetch=lambda _: NEW_XML, now=now + MIN_POLL_INTERVAL,
                         scheduled=True, judge=judge)
    assert len(records) == 1 and records[0].external_id == "new"
    assert repo.rss_poll_state(FEED)["baseline"] == '["old"]'
    assert len(repo.source_events()) == 1
    assert len([event for event in repo.events(conversation_id="chat")
                if event.kind == "external.source_item"]) == 1
    panel = repo.rss_panel(watch.id)
    assert judge.calls == 0 and {row.id for row in repo.list(Task)} == {task.id, panel["worker_id"]}
    assert [item["source_event_id"] for item in panel["items"]] == [records[0].id]
