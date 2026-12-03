"""Step 4 rollout gates: public replay, revocation, durable dedupe, and legacy reads."""

import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from conftest import classify
from lavender.events.models import RssBindingRequest, SourceEvent
from lavender.events.sources.rss import MIN_POLL_INTERVAL
from lavender.model import ChatResponse, Classification, FakeModelClient, ToolCall
from lavender.models import Approval, Brief, Feedback, Result, Run, Schedule, SideEffect, Task
from lavender.models.common import utcnow
from lavender.router import Router
from lavender.server import create_app
from lavender.tasks import Scheduler
from test_pi_rpc_worker import records
from test_v5_2b_rss import feed
from test_v5_3b import create, roots, run_next  # noqa: F401
from test_v5_3c import approvals, ledger, paths
from test_v5_3d import fake_read_approval, metadata, pending, post, propose, submit


@contextmanager
def open_app(roots, *, rss_fetch=None):
    core, _ = roots
    app = create_app(core / "readiness.db", FakeModelClient([]), workspace=core)
    app.state.rss_fetch = rss_fetch
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50301)) as client:
        yield app, client


@pytest.fixture(autouse=True)
def manual_turns(monkeypatch):
    # Drive real scheduler ticks and Router turns explicitly, so each crash/reconnect
    # boundary is observed before either loop can take the next step.
    async def no_scheduler_loop(self):
        return None

    monkeypatch.setattr(Scheduler, "_serve", no_scheduler_loop)
    monkeypatch.setattr(Router, "start", lambda self: None)


def http_events(client, after=0):
    response = client.get("/events", params={"after": after})
    assert response.status_code == 200
    return response.json()


def ws_through(ws, end_id):
    events = []
    while True:
        message = ws.receive_json()
        if message["type"] != "event":
            continue
        event = message["event"]
        events.append(event)
        assert event["id"] <= end_id
        if event["id"] == end_id:
            return events


def run_ids(app, client, task_id):
    return client.portal.call(lambda: [run.id for run in app.state.repo.list(Run, task_id=task_id)])


def chat_tool(app, client, conversation, name, **args):
    router = app.state.router
    script = router.model.script
    script.extend([classify("question"), ChatResponse(tool_calls=[ToolCall(name=name, arguments=args)])])
    if name == "approve_on_behalf":
        script.append(ChatResponse(text="Decision recorded."))
    assert client.portal.call(router.run_turn, conversation)
    assert not script


def assert_receipt(client, thread, before, *, who, status, quote, confirmation=None, resume=True):
    receipt, = approvals(client, thread)
    decided, = ledger(client, "approval.decided", before["id"])
    assert receipt["id"] == decided["payload"]["id"] == before["id"]
    assert receipt["decided_by"] == who and receipt["status"] == status
    assert receipt["authorizing_quote"] == quote and receipt["authorizing_message_id"] == confirmation
    assert bool(receipt["resume_run_id"]) == resume
    for field in ("thread_id", "generation", "status", "decided_by", "authorizing_quote", "resume_run_id",
                  "authorizing_message_id", "consumed_at", "proposal_id"):
        assert decided["payload"][field] == receipt[field]
    assert bool(receipt["proposal_id"]) == bool(receipt["consumed_at"]) == (who == "router_on_behalf")
    return receipt


def assert_duplicate_is_noop(app, client, thread, approval):
    before = http_events(client)
    ids = run_ids(app, client, thread["task_id"])
    for path in paths(thread, approval):
        assert client.post(path, json={"action": "approve"}).status_code == 409
    assert submit(app, client, approval)["refused"]
    assert http_events(client, before["last_event_id"])["events"] == []
    assert run_ids(app, client, thread["task_id"]) == ids


def test_disconnect_replays_local_and_proxy_approvals_in_order(roots, monkeypatch):
    _, folder = roots
    fake_read_approval(roots[0].parent, monkeypatch, "read_file")
    with open_app(roots) as (app, client):
        hello = post(client, "Start", "connection-only")
        cursor = http_events(client)["last_event_id"]
        with client.websocket_connect(f"/ws?after={cursor - 1}") as ws:
            saved, = ws_through(ws, cursor)
            assert saved["payload"]["message"]["id"] == hello

        local = create(client, folder, conversation_id="main")
        run_next(client, app)
        direct, = approvals(client, local)
        proxy = create(client, folder, conversation_id="main")
        run_next(client, app)
        delegated, = approvals(client, proxy)
        post(client, "Please discuss proxy approval", "main")
        args = {"approval_id": delegated["id"], "decision": "approved"}
        chat_tool(app, client, "main", "propose_approval_on_behalf", summary="Read README", **args)
        quote = " \u597d \n"
        confirmation = post(client, quote, "main")
        assert client.post(paths(local, direct)[1], json={"action": "reject"}).status_code == 200
        chat_tool(app, client, "main", "approve_on_behalf", **args)

        missed = http_events(client, cursor)
        with client.websocket_connect(f"/ws?after={cursor}") as ws:
            # A new live frame fences the backlog and catches a duplicate at the replay/live boundary.
            marker = client.post("/messages", json={"content": "Live", "conversation_id": "connection-only"}).json()
            replayed = ws_through(ws, marker["event_id"])
        assert replayed[:-1] == missed["events"]
        assert replayed[-1]["payload"]["message"]["id"] == marker["message"]["id"]
        ids = [event["id"] for event in replayed]
        assert cursor < ids[0] and ids == sorted(set(ids))
        assert missed["last_event_id"] == ids[-2]
        expected = [
            ("approvals.created", direct["id"]), ("approvals.created", delegated["id"]),
            ("approval.authorization_proposed", delegated["id"]), ("approval.authorization_bound", delegated["id"]),
            ("approval.decided", direct["id"]), ("approval.decided", delegated["id"]),
            ("approval.authorization_consumed", delegated["id"]),
        ]
        assert [(event["kind"], event["payload"]["approval_id"]) for event in replayed
                if event["kind"] in {kind for kind, _ in expected}] == expected
        proxy_receipt = assert_receipt(client, proxy, delegated, who="router_on_behalf", status="approved",
                                       quote=quote, confirmation=confirmation)
        direct_receipt = assert_receipt(client, local, direct, who="user", status="denied", quote=None)
        proposal, = ledger(client, "approval.authorization_proposed", delegated["id"])
        bound, = ledger(client, "approval.authorization_bound", delegated["id"])
        assert proposal["payload"]["proposal_id"] == bound["payload"]["proposal_id"] == proxy_receipt["proposal_id"]
        for thread, approval, receipt in ((local, direct, direct_receipt), (proxy, delegated, proxy_receipt)):
            assert run_ids(app, client, thread["task_id"]) == [thread["latest_run"]["id"], receipt["resume_run_id"]]
            assert_duplicate_is_noop(app, client, thread, approval)


@pytest.mark.parametrize("already_bound", [False, True])
def test_chat_revocation_blocks_proxy_before_and_after_router_classification(roots, already_bound):
    with open_app(roots) as (app, client):
        repo, router = app.state.repo, app.state.router
        thread, approval = pending((app, client, *roots))
        assert propose(app, client, approval)["proposed"]
        states = lambda: client.portal.call(lambda: repo.pending_authorization_states(
            "default", repo.list(Approval, status="pending"),
        ))
        assert states() == {approval["id"]: "proposed"}
        confirmation = post(client) if already_bound else None
        if already_bound:
            assert states() == {approval["id"]: "bound"}
        revoke_id = post(client, "Withdraw permission for proxy decisions")
        # The revoke is durable chat, but the model hasn't classified it yet.
        if not already_bound:
            post(client)
        assert states() == {}
        assert submit(app, client, approval)["refused"]
        assert metadata(app, client, approval)["authorizing_message_id"] == confirmation

        def classify_revoke(request):
            return ChatResponse(classifications=[
                Classification(message_id=message.id, kind="revoke", revoke_scope="*") if message.id == revoke_id
                else Classification(message_id=message.id, kind="question") for message in request.messages
            ])

        router.model.script.append(classify_revoke)
        client.portal.call(router.classify_unread, "default")
        revoked, = ledger(client, "permission.revoked")
        assert revoked["payload"] == {"message_id": revoke_id, "scope": "*"}
        post(client)
        before = metadata(app, client, approval)
        assert before["authorizing_message_id"] == confirmation and before["consumed_at"] is None
        assert states() == {} and propose(app, client, approval)["refused"]
        blocked = submit(app, client, approval)
        assert blocked["refused"] and (not already_bound or "revocation" in blocked["reason"])
        assert metadata(app, client, approval) == before and approvals(client, thread) == [approval]
        assert len(ledger(client, "approval.authorization_bound", approval["id"])) == int(already_bound)
        assert not ledger(client, "approval.authorization_consumed", approval["id"])
        assert not ledger(client, "approval.decided", approval["id"])
        assert run_ids(app, client, thread["task_id"]) == [thread["latest_run"]["id"]]
        action, status = ("reject", "denied") if already_bound else ("approve", "approved")
        assert client.post(paths(thread, approval)[int(already_bound)], json={"action": action}).status_code == 200
        assert_receipt(client, thread, approval, who="user", status=status, quote=None)


@pytest.mark.parametrize("proxy", [False, True])
def test_cancelled_thread_cannot_resume_through_either_approval_surface(roots, proxy):
    with open_app(roots) as (app, client):
        thread, approval = pending((app, client, *roots))
        if proxy:
            assert propose(app, client, approval)["proposed"]
            confirmation = post(client)
        result = client.post(f"/threads/{thread['id']}/cancel", json={"cancel_thread": True})
        assert result.status_code == 200 and result.json()["cancelled"]
        if proxy:
            assert submit(app, client, approval)["submitted"]
            assert_receipt(client, thread, approval, who="router_on_behalf", status="approved", quote="\u597d",
                           confirmation=confirmation, resume=False)
        else:
            assert client.post(paths(thread, approval)[0], json={"action": "approve"}).status_code == 200
            assert_receipt(client, thread, approval, who="user", status="approved", quote=None, resume=False)
        assert not ledger(client, "pi.approval_applied", approval["id"])
        assert run_ids(app, client, thread["task_id"]) == [thread["latest_run"]["id"]]


@pytest.mark.parametrize("proxy", [False, True])
def test_approval_card_receipt_and_continuation_survive_app_restarts(roots, monkeypatch, proxy):
    _, folder = roots
    fake_read_approval(roots[0].parent, monkeypatch, "read_file")
    confirmation = quote = None
    with open_app(roots) as (app, client):
        thread = create(client, folder)
        run_next(client, app)
        approval, = approvals(client, thread)
        created, = ledger(client, "approvals.created", approval["id"])
        if proxy:
            assert propose(app, client, approval)["proposed"]
            quote = " \u597d "
            confirmation = post(client, quote)

    with open_app(roots) as (app, client):
        run_next(client, app)
        assert approvals(client, thread) == [approval]
        assert ledger(client, "approvals.created") == [created]
        assert run_ids(app, client, thread["task_id"]) == [thread["latest_run"]["id"]]
        if proxy:
            assert submit(app, client, approval)["submitted"]
        else:
            assert client.post(paths(thread, approval)[0], json={"action": "approve"}).status_code == 200
        receipt = assert_receipt(client, thread, approval, who="router_on_behalf" if proxy else "user",
                                 status="approved", quote=quote, confirmation=confirmation)

    with open_app(roots) as (app, client):
        assert approvals(client, thread) == [receipt]
        assert_duplicate_is_noop(app, client, thread, approval)
        run_next(client, app)
        assert approvals(client, thread) == [receipt]
        assert client.get(f"/threads/{thread['id']}").json()["latest_run"]["status"] == "delivered"
        assert run_ids(app, client, thread["task_id"]) == [thread["latest_run"]["id"], receipt["resume_run_id"]]
        assert len(records(folder, "session-launches.jsonl")) == 2
        applied, = ledger(client, "pi.approval_applied", approval["id"])
        assert applied["payload"]["run_id"] == receipt["resume_run_id"]


def test_pending_summary_is_reviewed_once_and_conflict_never_replays(roots):
    _, folder = roots
    with open_app(roots) as (app, client):
        repo, router = app.state.repo, app.state.router
        instruction = client.post("/messages", json={"content": "Do not edit limits.toml."}).json()
        router.model.script.extend([classify("question"), ChatResponse(text="I'll leave it unchanged.")])
        assert client.portal.call(router.run_turn, "default")
        thread = create(client, folder)
        run_id = thread["latest_run"]["id"]

        def finish():
            repo.start_run(run_id, utcnow() + timedelta(minutes=1))
            result = Result(task_id=thread["task_id"], run_id=run_id, summary="Edited limits.toml")
            repo.finish_run(run_id, "delivered", thread_result=(result, result.model_dump(mode="json")))

        client.portal.call(finish)
        summary, = ledger(client, "thread.turn_summary")
        assert summary["trust"] == "untrusted" and not ledger(client, "thread.summary_reviewed")

    with open_app(roots) as (app, client):
        router = app.state.router

        transition, = ledger(client, "thread.state_changed")

        def review(request):
            assert request.phase == "accept_threads" and request.tools
            assert {event.id for event in request.events} == {instruction["event_id"], summary["id"], transition["id"]}
            return ChatResponse(text=f"CONFLICT #{summary['id']} #{instruction['event_id']}: limits.toml was edited.")

        router.model.script.append(review)
        assert client.portal.call(router.run_turn, "default")
        assert not client.portal.call(router.run_turn, "default")
        reviewed, = ledger(client, "thread.summary_reviewed")
        assert reviewed["payload"]["summary_event_ids"] == [summary["id"]]
        assert reviewed["payload"]["outcome"] == "conflict" and reviewed["payload"]["spoke"]
        replies = ledger(client, "reply.created")
        assert len(replies) == 2 and replies[-1]["id"] == reviewed["payload"]["reply_event_id"]
        assert replies[-1]["payload"]["text"] == "limits.toml was edited."

    with open_app(roots) as (app, client):
        router = app.state.router
        assert not client.portal.call(router.has_work, "default")
        assert not client.portal.call(router.run_turn, "default")
        assert not router.model.requests
        assert ledger(client, "thread.turn_summary") == [summary]
        assert ledger(client, "thread.summary_reviewed") == [reviewed]
        assert ledger(client, "reply.created") == replies


def register_worker(repo, kind, *, context=None):
    task = repo.add(Task(conversation_id="workers", goal=f"{kind} worker", kind="script"))
    repo.add(Brief(task_id=task.id, version=1, goal=task.goal, context=context or {}))
    with repo.connection:
        repo.connection.execute("INSERT INTO workers VALUES (?, ?, 'script', 'open', ?, '{}', 'silent', ?)",
                                (task.id, kind, task.id, task.id))
    return task.id


def source_receipt(repo, external_id):
    record, _ = repo.receive_source_event(SourceEvent(source="rss", external_id=external_id))
    return repo.finish_source_event(record.id, "received", stage="ignored").id


def test_registered_schedule_and_subscription_trigger_keys_survive_restart(roots):
    due = utcnow()
    with open_app(roots) as (app, client):
        repo = app.state.repo

        def first_occurrences():
            schedule = register_worker(repo, "schedule")
            subscribe = register_worker(repo, "subscribe")
            source = source_receipt(repo, "first occurrence")
            timed = repo.queue_worker_trigger(schedule, due_at=due)
            event = repo.queue_worker_trigger(subscribe, source_event_id=source)
            for run in (timed, event):
                repo.finish_run(run.id, "delivered")
            return schedule, subscribe, source, timed.id, event.id

        schedule, subscribe, source, timed, event = client.portal.call(first_occurrences)
        before = http_events(client)

    with open_app(roots) as (app, client):
        repo = app.state.repo

        def replay():
            same_instant = due.astimezone(timezone(timedelta(hours=8)))
            return (app.state.scheduler._queue(repo.get(Task, schedule), scheduled_for=same_instant).id,
                    repo.queue_worker_trigger(subscribe, source_event_id=source).id)

        assert client.portal.call(replay) == (timed, event)
        assert http_events(client) == before
        assert run_ids(app, client, schedule) == [timed] and run_ids(app, client, subscribe) == [event]
        assert client.portal.call(lambda: repo.connection.execute("SELECT count(*) FROM worker_triggers").fetchone()[0]) == 2


def test_legacy_history_and_rss_panel_are_readable_without_cross_listing(roots, monkeypatch):
    _, folder = roots
    now = utcnow()
    monkeypatch.setattr("lavender.server.utcnow", lambda: now)
    feed_url = "https://example.test/history.xml"
    fetch = Mock(side_effect=[feed("old"), feed("old", "new")])
    with open_app(roots, rss_fetch=fetch) as (app, client):
        repo = app.state.repo

        def seed():
            active = repo.add(Task(conversation_id="default", goal="Active legacy", status="waiting_user"))
            finished = repo.add(Task(conversation_id="default", goal="Completed legacy", status="completed"))
            archived = repo.add(Task(conversation_id="default", goal="Archived legacy", status="completed",
                                     archived_at=utcnow()))
            history = {}
            for task in (active, finished, archived):
                brief = repo.add(Brief(task_id=task.id, version=1, goal=task.goal))
                run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="delivered"))
                result = Result(task_id=task.id, run_id=run.id, summary=f"Result: {task.goal}")
                repo.record_result(result, "result.created", result.model_dump(mode="json"))
                feedback = repo.add(Feedback(task_id=task.id, text="Review notes"))
                effect = repo.add(SideEffect(conversation_id=task.conversation_id, run_id=run.id,
                                             action="read", resource_key="legacy.txt"))
                approval = repo.add(Approval(conversation_id=task.conversation_id, task_id=task.id,
                                             tool_name="legacy_review", action_tiers=[]))
                if task is not active:
                    approval = repo.decide_approval(approval.id, "approved")
                history[task.id] = (task, brief, run, result, feedback, effect, approval)
            repo.set_rss_binding(RssBindingRequest(feed_url=feed_url, scope="feed", task_id=active.id))
            return active.id, finished.id, archived.id, history

        active, finished, archived, history = client.portal.call(seed)
        thread = create(client, folder)
        watch = client.post("/sources/rss/watches", json={"feed_url": feed_url, "enabled": True}).json()
        assert client.post("/sources/rss/poll", params={"url": feed_url}).json()["events"] == []
        now += MIN_POLL_INTERVAL
        assert client.post("/sources/rss/poll", params={"url": feed_url}).status_code == 200
        panel = client.get(f"/panels/{watch['id']}").json()
        assert [item["title"] for item in panel["items"]] == ["new"]
        assert {row["task"]["id"] for row in client.get("/tasks").json()["tasks"]} == {active, finished}
        assert [row["task"]["id"] for row in client.get("/tasks?archived=true").json()["tasks"]] == [archived]
        for endpoint in ("/inbox", "/inbox?all=true"):
            assert {row["task_id"] for row in client.get(endpoint).json()["tasks"]} == set(history)
        assert [row["id"] for row in client.get("/threads").json()["threads"]] == [thread["id"]]
        for task_id in (thread["task_id"], panel["worker_id"]):
            assert client.get(f"/tasks/{task_id}").status_code == 404
            assert client.get(f"/inbox/{task_id}").status_code == 404
        events = http_events(client)["events"]
        for task_id, (task, brief, run, result, feedback, effect, approval) in history.items():
            detail = client.get(f"/tasks/{task_id}").json()
            assert Task.model_validate(detail["task"]) == task
            assert [detail["brief"]["id"], detail["runs"][0]["id"], detail["results"][0]["id"]] == [
                brief.id, run.id, result.id,
            ]
            inbox = client.get(f"/inbox/{task_id}").json()
            for key, row in zip(("briefs", "runs", "results", "feedback", "side_effects"),
                                (brief, run, result, feedback, effect), strict=True):
                assert inbox[key] == [row.model_dump(mode="json")]
            assert inbox["approvals"] == ([approval.model_dump(mode="json")] if task_id == active else [])
            for kind, row in (("tasks.created", task), ("briefs.created", brief), ("runs.created", run),
                              ("result.created", result), ("feedback.created", feedback),
                              ("side_effects.created", effect), ("approvals.created", approval)):
                assert any(ev["kind"] == kind and ev["payload"]["id"] == row.id for ev in events), kind
            if task_id != active:
                assert any(ev["kind"] == "approval.decided" and ev["payload"]["id"] == approval.id
                           and ev["payload"]["status"] == "approved" for ev in inbox["events"])
        assert fetch.call_count == 2


def test_global_event_projections_redact_thread_private_payloads(roots):
    with open_app(roots) as (app, client):
        repo = app.state.repo
        thread = create(client, roots[1])
        run_id = thread["latest_run"]["id"]
        private = {key: f"private-{key}" for key in (
            "checkpoint", "session_id", "session_ref", "pi_session_ref", "snapshot_ref",
            "params_digest", "handoff_ref", "stderr",
        )}
        public = {
            "run_id": run_id,
            "thread_id": thread["id"],
            "items": [{"status": "ready"}],
            "attachments": [{"id": "artifact", "filename": "report.txt"}],
        }
        payload = {**public, **private, "items": [{"status": "ready", **private}],
                   "attachments": [{**public["attachments"][0], "storage_path": "internal-path"}]}

        def append(kind):
            return client.portal.call(repo.append_event, "default", kind, payload)

        replay = append("pi.session_checkpoint")
        with client.websocket_connect(f"/ws?after={replay.id - 1}") as ws:
            assert ws_through(ws, replay.id)[0]["payload"] == public
            assert ws.receive_json() == {"type": "replay_complete", "cursor": replay.id, "count": 1}
            live = append("approval.authorization_bound")
            assert ws_through(ws, live.id)[0]["payload"] == public

        response = http_events(client, replay.id - 1)
        assert response["last_event_id"] == live.id
        assert [(e["id"], e["kind"], e["payload"]) for e in response["events"]] == [
            (replay.id, replay.kind, public), (live.id, live.kind, public),
        ]
        assert [e.payload for e in client.portal.call(repo.events, replay.id - 1)] == [payload, payload]


def test_thread_event_projection_filters_before_pagination_and_redacts(roots):
    with open_app(roots) as (app, client):
        repo = app.state.repo
        thread, approval = pending((app, client, *roots))
        other = create(client, roots[1])
        worker_run = thread["latest_run"]["id"]
        path = f"/threads/{thread['id']}/events"
        detail = client.get(f"/threads/{thread['id']}").json()
        listed = next(row for row in client.get("/threads").json()["threads"] if row["id"] == thread["id"])
        assert listed == {key: detail[key] for key in listed}
        assert listed["goal"] == "inspect files" and listed["pending_approvals"] == 1
        assert listed["status"] == "waiting_user" and not listed["active"] and listed["latest_run"]["status"] == "stuck"
        assert datetime.fromisoformat(listed["created_at"]).utcoffset() is not None
        cursor = http_events(client)["last_event_id"]
        post(client, "Main chat only")
        client.portal.call(repo.append_event, "default", "worker.update", {"run_id": other["latest_run"]["id"]})
        checkpoint = client.portal.call(repo.append_event, "default", "pi.session_checkpoint", {
            "run_id": worker_run, "session_ref": "private-session.jsonl", "session_id": "private-session",
            "stderr": "private diagnostic", "handoff_ref": "internal run path",
            "attachments": [{"id": "file", "filename": "report.txt", "storage_path": "private-file"}],
        })
        changed = client.portal.call(lambda: repo.update_task(thread["task_id"], goal="Refined thread title"))
        first = client.get(path, params={"after": cursor, "limit": 1}).json()
        assert first["last_event_id"] == checkpoint.id
        assert first["events"][0]["payload"] == {"run_id": worker_run, "attachments": [{"id": "file", "filename": "report.txt"}]}
        second = client.get(path, params={"after": checkpoint.id, "limit": 1}).json()
        updated, = second["events"]
        assert updated["kind"] == "task.updated" and updated["payload"]["id"] == changed.id
        assert client.get(path, params={"after": updated["id"]}).json() == {"events": [], "last_event_id": updated["id"]}
        events = client.get(path).json()["events"]
        assert any(event["kind"] == "tasks.created" and event["payload"]["id"] == changed.id for event in events)
        assert any(event["kind"] == "approvals.created" and event["payload"]["id"] == approval["id"] for event in events)
        for params in ({"after": -1}, {"limit": 0}, {"limit": 1001}):
            assert client.get(path, params=params).status_code == 422
        assert client.get("/threads/missing/events").status_code == 404
        assert_local_only(app, client, "GET", path)


def assert_local_only(app, client, method, path):
    for headers in ({"Host": "external.test"}, {"Origin": "https://external.test"}):
        assert client.request(method, path, headers=headers).status_code == 403
    remote = TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.1", 50302))
    try:
        assert remote.request(method, path).status_code == 403
    finally:
        remote.close()


def test_panels_and_worker_pause_resume_control_real_scheduler_paths(roots, monkeypatch):
    now = utcnow()
    monkeypatch.setattr("lavender.server.utcnow", lambda: now)
    monkeypatch.setattr("lavender.db.repository.utcnow", lambda: now)
    feed_url, other_url = "https://example.test/feeds/a", "https://example.test/feeds/b"
    fetch = Mock(side_effect=[feed("old"), feed("old", "new"), feed("old", "new", "after-resume")])
    with open_app(roots, rss_fetch=fetch) as (app, client):
        repo, scheduler = app.state.repo, app.state.scheduler

        def setup():
            owner = repo.add(Task(conversation_id="default", goal="RSS owner"))
            repo.add(Brief(task_id=owner.id, version=1, goal=owner.goal))
            for url in (feed_url, other_url):
                repo.set_rss_binding(RssBindingRequest(feed_url=url, scope="feed", task_id=owner.id))
            worker = register_worker(repo, "schedule", context={
                "script": {"argv": ["echo", "no"]},
                "schedule": {"kind": "interval", "seconds": 3600},
            })
            repo.add_schedule(Schedule(task_id=worker, enabled=True, next_fire_at=now))
            subscription = register_worker(repo, "subscribe")
            return worker, subscription, source_receipt(repo, "pause-subscription")

        worker, subscription, source = client.portal.call(setup)
        watches = [client.post("/sources/rss/watches", json={
            "feed_url": url, "enabled": enabled, "interval_minutes": 5,
        }).json() for url, enabled in ((feed_url, True), (other_url, False))]
        panel_path = f"/panels/{watches[0]['id']}"
        panel = client.get(panel_path).json()
        rss_worker = panel["worker_id"]
        for method, path in [("GET", "/panels"), ("POST", f"/workers/{rss_worker}/pause"),
                             ("POST", f"/workers/{rss_worker}/resume")]:
            assert_local_only(app, client, method, path)
        assert client.get("/panels").json()["panels"] == [client.get(f"/panels/{watch['id']}").json()
                                                        for watch in sorted(watches, key=lambda row: row["id"])]
        assert not fetch.called
        assert client.post("/sources/rss/poll", params={"url": feed_url}).json()["events"] == []
        now += MIN_POLL_INTERVAL
        assert client.post("/sources/rss/poll", params={"url": feed_url}).status_code == 200
        committed = client.get(panel_path).json()["items"]
        assert [item["title"] for item in committed] == ["new"]
        assert fetch.call_count == 2

        for worker_id in (worker, subscription, rss_worker):
            paused = client.post(f"/workers/{worker_id}/pause")
            assert paused.status_code == 200 and paused.json()["status"] == "paused"
            assert client.post(f"/workers/{worker_id}/pause").json() == paused.json()
        assert client.get(panel_path).json() == {**panel, "enabled": False, "items": committed}
        watch = client.portal.call(repo.get_automation, watches[0]["id"])
        assert not watch.enabled and watch.next_fire_at is None
        now += MIN_POLL_INTERVAL
        executed = []

        async def execute(run):
            executed.append(run.id)
            repo.finish_run(run.id, "delivered")

        async def tick_and_wait():
            scheduler.tick(now)
            await asyncio.wait_for(asyncio.gather(scheduler.drain(), *scheduler._source_polls.values()), timeout=10)

        monkeypatch.setattr(scheduler.runner, "run", execute)  # Keep real admission and teardown.
        client.portal.call(tick_and_wait)
        client.portal.call(scheduler._catch_up)
        assert not executed and fetch.call_count == 2 and run_ids(app, client, worker) == []
        with pytest.raises(ValueError, match="paused"):
            client.portal.call(lambda: repo.queue_worker_trigger(subscription, source_event_id=source))
        assert run_ids(app, client, subscription) == []

        for worker_id in (worker, subscription, rss_worker):
            resumed = client.post(f"/workers/{worker_id}/resume")
            assert resumed.status_code == 200 and resumed.json()["status"] == "active"
        watch = client.portal.call(repo.get_automation, watches[0]["id"])
        assert watch.enabled and watch.next_fire_at is not None and client.get(panel_path).json()["enabled"]
        assert client.post(f"/workers/{rss_worker}/resume").status_code == 200
        assert client.portal.call(repo.get_automation, watch.id) == watch
        now = watch.next_fire_at
        client.portal.call(tick_and_wait)
        assert len(executed) == 1 and run_ids(app, client, worker) == executed
        assert client.portal.call(lambda: repo.queue_worker_trigger(subscription, source_event_id=source)).status == "pending"
        assert fetch.call_count == 3
        assert [item["title"] for item in client.get(panel_path).json()["items"]] == ["after-resume", "new"]
        for action in ("pause", "resume"):
            assert client.post(f"/workers/missing/{action}").status_code == 404
