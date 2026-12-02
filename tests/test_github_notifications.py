"""GitHub connector coverage using fake HTTP sockets only."""

import asyncio
from contextlib import closing
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
import json
import logging
import os

from fastapi.testclient import TestClient
import pytest

from lavender.automations import build_automation
from lavender.db import Repository
from lavender.events.judge import FlashJudge
from lavender.events.models import GitHubBindingRequest, SourceEvent
from lavender.events.pipeline import ingest
from lavender.events.sources.github import GitHubNotificationsSource
from lavender.model import ChatResponse, FakeModelClient
from lavender.models import Brief, Task
from lavender.server import create_app
from lavender.tasks import Scheduler

from test_external_fetch import PUBLIC, fake_http, response
from test_task28_d import _screening_rule

TOKEN = "offline-test-token-not-a-real-secret"
NOW = datetime(2026, 1, 2, tzinfo=UTC)
STAMP = "2026-01-01T12:00:00Z"
NEW = "2026-01-01T13:00:00Z"
VALIDATOR = "Thu, 01 Jan 2026 12:00:00 GMT"


@pytest.fixture(autouse=True)
def github_only(fake_http):
    fake_http.answers["api.github.com"] = [PUBLIC]


def at(seconds):
    return NOW + timedelta(seconds=seconds)


def item(thread="123", stamp=STAMP, kind="PullRequest", route="pulls/42", title="Fix parser"):
    return {"id": thread, "updated_at": stamp, "reason": "mention",
            "repository": {"full_name": "owner/lavender"},
            "subject": {"title": title, "type": kind,
                        "url": f"https://api.github.com/repos/owner/lavender/{route}",
                        "latest_comment_url": "https://api.github.com/ignored/comment"}}


def listing(*items, headers=()):
    return response(json.dumps(items).encode(), headers=headers)


async def test_conditional_304_and_poll_interval(repo, fake_http):
    fake_http.responses.extend([
        listing(item(), headers=[("Last-Modified", VALIDATOR), ("X-Poll-Interval", "120")]),
        response(status=304, headers=[("X-Poll-Interval", "180")]),
        listing(),
    ])
    source = GitHubNotificationsSource.from_env({"LAVENDER_GITHUB_TOKEN": TOKEN,
                                                 "LAVENDER_GITHUB_PARTICIPATING": "true"})
    assert await source.poll(repo, now=NOW) == []
    assert source.status(repo)["status"] == "baseline"
    assert source.status(repo)["poll_interval"] == 120
    assert await source.poll(repo, now=at(119)) == [] and len(fake_http.sent) == 1
    assert await source.poll(repo, now=at(120)) == []
    assert source.status(repo)["http_status"] == 304
    assert source.status(repo)["status"] == "unchanged"
    assert await source.poll(repo, now=at(299)) == [] and len(fake_http.sent) == 2
    assert await source.poll(repo, now=at(300)) == [] and len(fake_http.sent) == 3
    assert fake_http.sent[0].startswith(b"GET /notifications?participating=true&per_page=50&page=1 ")
    assert b"If-Modified-Since:" not in fake_http.sent[0]
    assert f"If-Modified-Since: {VALIDATOR}".encode() in fake_http.sent[1]
    assert f"Authorization: Bearer {TOKEN}".encode() in fake_http.sent[1]
    assert not repo.source_events() and not repo.external_inbox()


@pytest.mark.parametrize("code, headers, delay", [
    (403, [("Retry-After", "150")], 150),
    (429, [("Retry-After", format_datetime(at(190), usegmt=True))], 190),
    (403, [("X-RateLimit-Remaining", "0"), ("X-RateLimit-Reset", str(int(at(200).timestamp())))], 200),
    (429, [("Retry-After", "5"), ("X-Poll-Interval", "110")], 110),
])
async def test_rate_limit_honors_retry_after_and_server_minimum(repo, fake_http, code, headers, delay):
    fake_http.responses.extend([response(TOKEN.encode(), status=code, headers=headers), listing()])
    source = GitHubNotificationsSource(TOKEN)
    assert await source.poll(repo, now=NOW) == []
    state = repo.github_poll_state(False)
    assert state.status == "backoff" and state.http_status == code and state.next_poll_at == at(delay)
    assert await GitHubNotificationsSource(TOKEN).poll(repo, now=at(delay - 1)) == []
    assert len(fake_http.sent) == 1
    assert await source.poll(repo, now=at(delay)) == []
    assert repo.github_poll_state(False).status == "baseline"


async def test_exponential_backoff_default_floor_and_reset(repo, fake_http):
    fake_http.responses.extend([response(status=403), response(status=429),
                                listing(headers=[("X-Poll-Interval", "12")]), response(status=429)])
    source = GitHubNotificationsSource(TOKEN)
    for now, next_at, failures in [(0, 60, 1), (60, 180, 2), (180, 240, 0), (240, 300, 1)]:
        assert await source.poll(repo, now=at(now)) == []
        state = repo.github_poll_state(False)
        assert (state.next_poll_at, state.failures) == (at(next_at), failures)
        assert await source.poll(repo, now=at(next_at - 1)) == []
    assert len(fake_http.sent) == 4


async def test_filter_switch_uses_separate_validator_but_shares_backoff(repo, fake_http):
    fake_http.responses.extend([
        listing(item(), headers=[("Last-Modified", VALIDATOR)]),
        response(status=429, headers=[("Retry-After", "120")]),
        listing(item("456")),
    ])
    default = GitHubNotificationsSource(TOKEN)
    participating = GitHubNotificationsSource(TOKEN, participating=True)
    await default.poll(repo, now=NOW)
    await default.poll(repo, now=at(60))
    await participating.poll(repo, now=at(179))
    assert len(fake_http.sent) == 2
    await participating.poll(repo, now=at(180))
    assert b"participating=true" in fake_http.sent[-1] and b"If-Modified-Since" not in fake_http.sent[-1]
    assert repo.github_poll_state(True).baseline == ["456:2026-01-01T12:00:00+00:00"]


async def test_baseline_and_version_dedup_with_rule_and_inbox(tmp_path, fake_http):
    db = tmp_path / "polls.db"
    fake_http.responses.extend([listing(item()), listing(item(), item(stamp=NEW), item(stamp=NEW),
                                                        item("124", kind="CheckSuite", route="check-suites/81", title="CI")),
                                listing(item(stamp="2026-01-01T14:00:00+01:00"), item("125", kind="Release", route="releases/8"))])
    with closing(Repository(db)) as repo:
        repo.add_automation(build_automation("PR reminder", {"source": "github", "include": ["PullRequest"]},
                                             {"text": "New PR activity"}))
        assert await GitHubNotificationsSource(TOKEN).poll(repo, now=NOW) == []
    with closing(Repository(db)) as repo:
        routed, unmatched = await GitHubNotificationsSource(TOKEN).poll(repo, now=at(60))
        assert routed.stage == "routed" and routed.payload["url"] == "https://github.com/owner/lavender/pull/42"
        assert routed.payload["thread_key"] == "123" and routed.external_id == "123:2026-01-01T13:00:00+00:00"
        assert routed.payload["title"] == "Fix parser"
        assert routed.payload["body"].splitlines() == ["Repository: owner/lavender", "Type: PullRequest",
                                                       "Reason: mention", "Updated: 2026-01-01T13:00:00+00:00"]
        assert unmatched.stage == "ignored" and unmatched.payload["url"].endswith("/actions")
        assert [record.id for record, _, _ in repo.external_inbox()] == [unmatched.id]
    with closing(Repository(db)) as repo:
        release, = await GitHubNotificationsSource(TOKEN).poll(repo, now=at(120))
        assert release.payload["url"].endswith("/releases")
        assert len(repo.source_events()) == 3
        assert not repo.list(Task)
    assert len(fake_http.sent) == 3
    assert all(request.startswith(b"GET /notifications?") for request in fake_http.sent)


async def test_known_thread_uses_same_owner_fact_and_ignores_legacy_binding(repo, fake_http):
    owner = repo.add(Task(conversation_id="owner-dossier", goal="Track the PR"))
    repo.add(Brief(task_id=owner.id, version=1, goal=owner.goal))
    repo.set_github_binding(GitHubBindingRequest(thread_id="123", task_id=owner.id))
    repo.register_event_owner(owner.id, "github", "124")
    repo.add_automation(build_automation("PR reminder", {"source": "github"}, {"text": "New PR activity"}))
    fake_http.responses.extend([listing(), listing(item(), item("124"))])
    source = GitHubNotificationsSource(TOKEN)
    await source.poll(repo, now=NOW)
    bound, unbound = await source.poll(repo, now=at(60))
    assert bound.owner_task_id == owner.id and bound.stage == "routed" and bound.automation_id is None
    assert unbound.owner_task_id is None and unbound.automation_id is not None
    fact, = [event for event in repo.events(conversation_id="owner-dossier") if event.kind == "external.source_item"]
    assert fact.trust == "untrusted" and fact.payload["source_event_id"] == bound.id
    assert fact.payload["thread_key"] == "123" and fact.payload["source"] == "github"
    with pytest.raises(ValueError, match="trusted connector"):
        await ingest(repo, SourceEvent(source="github", external_id="123:spoof", thread_key="123"))


async def test_github_thread_screened_once_and_uses_same_approval_queue(repo, fake_http):
    _screening_rule(repo, source="github")
    task = repo.add(Task(conversation_id="owner-dossier", goal="Track the PR"))
    repo.add(Brief(task_id=task.id, version=1, goal=task.goal))
    repo.set_github_binding(GitHubBindingRequest(thread_id="123", task_id=task.id))
    items = listing(item(), item("124"))
    fake_http.responses.extend([listing(), items, items])
    model = FakeModelClient([ChatResponse(text="[1]")])
    judge = FlashJudge(model, "flash")
    source = GitHubNotificationsSource(TOKEN)
    await source.poll(repo, now=NOW, judge=judge)
    bound, screened = await source.poll(repo, now=at(60), judge=judge)
    assert bound.owner_task_id == task.id and screened.stage == "routed"
    assert await source.poll(repo, now=at(120), judge=judge) == []
    queued, = [event for event in repo.events() if event.kind == "automation.queued"]
    assert len(model.requests) == 1 and queued.payload["source_event_id"] == screened.id


async def test_no_token_is_silent_and_status_explains(repo, fake_http, caplog):
    scheduler = Scheduler(repo)
    source = scheduler.github_source = GitHubNotificationsSource.from_env({})
    try:
        with caplog.at_level(logging.DEBUG):
            scheduler.tick(NOW)
            assert await source.poll(repo, now=NOW) == []
        assert source.status(repo) == {"enabled": False, "status": "disabled", "reason": "missing_token",
                                       "participating": False}
        assert not caplog.records and not scheduler._source_polls and not fake_http.sent
        assert repo.github_poll_state(False).status == "idle"
    finally:
        await scheduler.close()


async def test_token_not_logged_or_persisted_even_with_echoed_text(repo, fake_http, caplog):
    def fail(*_):
        raise OSError(f"synthetic error with Bearer {TOKEN}")

    source = GitHubNotificationsSource(TOKEN, fetch=fail)
    with caplog.at_level(logging.DEBUG):
        assert await source.poll(repo, now=NOW) == []
        assert source.status(repo)["status"] == "failed"
        source.fetch = None
        fake_http.responses.extend([listing(), listing(item(title=TOKEN, route=f"releases/tags/{TOKEN}") |
                                                   {"reason": TOKEN}, headers=[("Last-Modified", TOKEN)])])
        await source.poll(repo, now=at(60))
        record, = await source.poll(repo, now=at(120))
    assert TOKEN not in caplog.text
    assert TOKEN not in record.model_dump_json()
    assert TOKEN not in repr(source.status(repo))
    assert TOKEN not in "\n".join(repo.connection.iterdump())
    assert record.payload["title"] == "[redacted]" and record.payload["url"] == ""


async def test_authenticated_request_rejects_redirect_and_private_address(repo, fake_http):
    fake_http.responses.append(response(status=302, headers=[("Location", "https://evil.test/collect")]))
    source = GitHubNotificationsSource(TOKEN)
    await source.poll(repo, now=NOW)
    assert fake_http.resolved == [("api.github.com", 443)] and len(fake_http.sent) == 1
    assert source.status(repo)["status"] == "failed"
    fake_http.answers["api.github.com"] = ["127.0.0.1"]
    await source.poll(repo, now=at(60))
    assert len(fake_http.sent) == 1 and repo.github_poll_state(False).baseline is None


async def test_pagination_stays_on_notifications_and_baselines_every_page(repo, fake_http):
    link = '<https://api.github.com/notifications?participating=false&page=2>; rel="next"'
    fake_http.responses.extend([listing(item(), headers=[("Link", link)]), listing(item("125")),
                                listing(item(), item("125")),
                                listing(headers=[("Link", '<https://evil.test/?page=2>; rel="next"')])])
    source = GitHubNotificationsSource(TOKEN)
    assert await source.poll(repo, now=NOW) == []
    assert len(repo.github_poll_state(False).baseline) == 2
    assert await source.poll(repo, now=at(60)) == [] and not repo.source_events()
    assert await source.poll(repo, now=at(120)) == [] and source.status(repo)["status"] == "failed"
    assert len(fake_http.sent) == 4 and b"&page=2 " in fake_http.sent[1]
    assert all(host == "api.github.com" for host, _ in fake_http.resolved)


def test_server_config_status_and_scheduler_use_existing_tick(tmp_path, fake_http, monkeypatch):
    monkeypatch.setenv("LAVENDER_GITHUB_TOKEN", TOKEN)
    monkeypatch.setenv("LAVENDER_GITHUB_PARTICIPATING", "1")
    fake_http.responses.extend([listing(), listing(item(kind="Issue", route="issues/42"))])
    app = create_app(tmp_path / "app.db", workspace=tmp_path)
    with TestClient(app) as client:
        assert "LAVENDER_GITHUB_TOKEN" not in os.environ
        scheduler = app.state.scheduler

        async def tick_next():
            # Drive the production path deterministically, without sleeping for the interval.
            state = scheduler.repo.github_poll_state(True)
            scheduler.tick(state.next_poll_at or scheduler._now())
            await asyncio.gather(*scheduler._source_polls.values())

        client.portal.call(tick_next)
        if len(fake_http.sent) < 2:
            client.portal.call(tick_next)
        status = client.get("/sources/github/status").json()
        assert status["participating"] and status["status"] == "processed" and TOKEN not in repr(status)
        notification, = client.get("/inbox").json()["external_events"]
        assert notification["thread_key"] == "123" and notification["url"].endswith("/issues/42")
        assert len(fake_http.sent) == 2


def test_github_binding_api_accepts_only_valid_available_targets(tmp_path, fake_http, monkeypatch):
    monkeypatch.delenv("LAVENDER_GITHUB_TOKEN", raising=False)
    app = create_app(tmp_path / "binding.db", workspace=tmp_path, model=FakeModelClient([]))
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 8001)) as client:
        def seed():
            repo = app.state.repo
            ready = repo.add(Task(conversation_id="test", goal="Ready Lead"))
            missing_brief = repo.add(Task(conversation_id="test", goal="No Brief"))
            failed = repo.add(Task(conversation_id="test", goal="Failed Lead", status="failed"))
            for task in (ready, failed):
                repo.add(Brief(task_id=task.id, version=1, goal=task.goal))
            return ready.id, missing_brief.id, failed.id

        ready, missing_brief, failed = client.portal.call(seed)
        route = "/sources/github/bindings"
        assert client.get("/sources/github/status").json()["reason"] == "missing_token"
        for task_id, status in [("missing", 404), (missing_brief, 422), (failed, 422)]:
            assert client.post(route, json={"thread_id": "123", "task_id": task_id}).status_code == status
        assert client.post(route, json={"thread_id": "#123", "task_id": ready}).status_code == 422
        assert client.get(route).json() == {"bindings": []}

        payload = {"thread_id": "123", "task_id": ready}
        saved = client.post(route, json=payload)
        assert saved.status_code == 200 and saved.json().items() >= payload.items()
        assert client.get(route).json() == {"bindings": [saved.json()]}
        assert not fake_http.sent
