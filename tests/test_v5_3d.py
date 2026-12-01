"""V5-3d: Core-backed consent and registered Pi thread proxy receipts."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
from threading import Barrier
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from conftest import classify
from lavender.db import Repository
from lavender.db import repository as db
from lavender.model import ChatResponse, ToolCall
from lavender.models import Approval, Message, Run, StuckReport, Task
from lavender.models.common import utcnow
from lavender.router import Router
from lavender.router.security import user_only
from lavender.router.tools import ToolContext, TurnState
from lavender.tasks import Scheduler
from lavender.tasks.pi_lifecycle import CHECKPOINT, unread_facts
from test_pi_rpc_runner import configure
from test_pi_rpc_worker import FAKE_PI, records
from test_v5_3b import create, local_app, roots, run_next  # noqa: F401
from test_v5_3c import approvals, ledger, paths, pause


@pytest.fixture
def api(roots):
    core, folder = roots
    app, client = local_app(core)
    with patch.object(Scheduler, "start"), patch.object(Router, "start"), client:
        yield app, client, core, folder


def pending(api, *, tool="read_file", arguments=None, tiers=(), conversation="default"):
    app, client, _, folder = api
    thread = create(client, folder, conversation_id=conversation)
    repo = app.state.repo
    run_id = thread["latest_run"]["id"]

    def start_session():
        repo.start_run(run_id, utcnow() + timedelta(minutes=1))
        repo.record_thread_session(run_id, "session", fresh=True)

    client.portal.call(start_session)
    pause(app, client, thread, StuckReport(question="Confirm?", need="permission", tool_name=tool,
                                          arguments=arguments if arguments is not None else {"path": "README.md"},
                                          action_tiers=list(tiers)))
    view, = approvals(client, thread)
    return thread, view


def call(app, client, name, approval, *, conversation=None, **args):
    router = app.state.router
    tool = router.tools[name]
    arguments = {"approval_id": approval["id"], **args}
    ctx = ToolContext(router, conversation or approval["conversation_id"], tool, arguments, [], TurnState())
    return client.portal.call(tool.execute, ctx, arguments)


def propose(app, client, approval, decision="approved", **kw):
    return call(app, client, "propose_approval_on_behalf", approval, decision=decision,
                summary=f"{approval['thread_id']}: {decision} {approval['tool_name']}", **kw)


def submit(app, client, approval, decision="approved", **kw):
    return call(app, client, "approve_on_behalf", approval, decision=decision, **kw)


def post(client, content="\u597d", conversation="default", **kwargs):
    response = client.post("/messages", json={"content": content, "conversation_id": conversation, **kwargs})
    assert response.status_code == 202, response.text
    return response.json()["message"]["id"]


def metadata(app, client, approval):
    return client.portal.call(app.state.repo.approval_decision_metadata, approval["id"])


def assert_pending(app, client, thread, view, *, unbound=True):
    assert approvals(client, thread) == [view]
    assert not ledger(client, "approval.decided", view["id"])
    assert not ledger(client, "pi.approval_applied", view["id"])
    if unbound:
        assert metadata(app, client, view)["authorizing_message_id"] is None
        assert not ledger(client, "approval.authorization_bound", view["id"])


def fake_read_approval(tmp_path, monkeypatch, tool):
    report = {"status": "stuck", "question": "Read this?", "need": "permission", "tool_name": tool,
              "arguments": {"path": "README.md"}}
    source = FAKE_PI.replace("session.parent.parent.parent == Path.cwd()", "session.parent == session_dir")
    source = source.replace('elif mode == "incomplete-events":',
                            'elif mode == "proxy-approval" and "--session" not in args:\n'
                            f'            turn({("LAVENDER_REPORT " + json.dumps(report))!r})\n'
                            '        elif mode == "incomplete-events":')
    configure(tmp_path, monkeypatch, "proxy-approval", source=source)
    monkeypatch.setenv("LAVENDER_PI_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fixture-key")
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    monkeypatch.setenv("LAVENDER_PI_RPC_ALLOW_UNSANDBOXED", "1")


@pytest.mark.parametrize(("decision", "tool", "outcome", "lose_session"), [
    ("approved", "read_file", "applied", False), ("denied", "list_dir", "denied", False),
    ("approved", "read_file", "applied", True),
])
def test_full_handshake_restarts_and_delivers_once(roots, monkeypatch, decision, tool, outcome, lose_session):
    core, folder = roots
    fake_read_approval(core.parent, monkeypatch, tool)
    conversation = "main"
    original_quote = " \u597d \n"
    with patch.object(Scheduler, "start"), patch.object(Router, "start"):
        app, client = local_app(core)
        with client:
            scheduler, router = app.state.scheduler, app.state.router
            thread = create(client, folder, conversation_id=conversation)
            path = f"/threads/{thread['id']}"
            steer_text = "Only read the requested file"
            read_process = scheduler.worker_runner._read_process

            async def late_steer(process, run, *args, **kwargs):
                result = await read_process(process, run, *args, **kwargs)
                if decision == "approved":
                    assert scheduler.prompt_thread(run.task_id, steer_text) == ("queued_steer", run.id)
                return result

            monkeypatch.setattr(scheduler.worker_runner, "_read_process", late_steer)
            run_next(client, app)
            view, = approvals(client, thread)
            assert view["status"] == "pending" and not view["user_only"]
            assert client.get(path).json()["latest_run"]["id"] == thread["latest_run"]["id"]
            assert client.post(path + "/prompt", json={"text": "No bypass"}).status_code == 409
            assert call(app, client, "approve_on_behalf", view, reason="guess")["refused"]

            # Drive the real Router tool loop: Core's canonical reply ends the proposing turn.
            request_id = post(client, "Let's discuss this approval", conversation)
            router.model.script.extend([classify("question"), ChatResponse(tool_calls=[
                ToolCall(name="propose_approval_on_behalf", arguments={
                    "approval_id": view["id"], "decision": decision, "summary": "One exact thread approval",
                }),
                ToolCall(name="approve_on_behalf", arguments={"approval_id": view["id"], "decision": decision}),
            ])])
            assert client.portal.call(router.run_turn, conversation)
            proposed, = ledger(client, "approval.authorization_proposed", view["id"])
            proposal = proposed["payload"]
            assert proposed["trust"] == "core" and proposal["decision"] == decision
            assert proposal["thread_id"] == thread["id"] and proposal["session_generation"] == 1
            reply, = ledger(client, "reply.created")
            assert reply["trust"] == "core" and reply["payload"]["message_ids"] == [request_id]
            assert view["id"] in reply["payload"]["text"] and tool in reply["payload"]["text"]
            assert_pending(app, client, thread, view)
            confirmation = post(client, original_quote, conversation)
            assert metadata(app, client, view)["authorizing_message_id"] == confirmation
            assert_pending(app, client, thread, view, unbound=False)
            bound, = ledger(client, "approval.authorization_bound", view["id"])
            assert bound["payload"]["proposal_id"] == proposal["proposal_id"]
            assert not ledger(client, "approval.authorization_consumed", view["id"])

        app, client = local_app(core)
        with client:
            router = app.state.router
            wrong = "denied" if decision == "approved" else "approved"
            assert submit(app, client, view, wrong)["refused"]
            assert submit(app, client, view, decision, conversation="other")["refused"]
            assert_pending(app, client, thread, view, unbound=False)

            def see_binding(request):
                assert any(event.kind == "approval.authorization_bound" and event.trust == "core"
                           and event.payload["authorizing_message_id"] == confirmation for event in request.events)
                return ChatResponse(tool_calls=[ToolCall(name="approve_on_behalf", arguments={
                    "approval_id": view["id"], "decision": decision,
                })])

            router.model.script.extend([classify("question"), see_binding, ChatResponse(text="Decision submitted")])
            with patch.object(router, "apply_approval", side_effect=AssertionError("Router executed the operation")):
                assert client.portal.call(router.run_turn, conversation)
            receipt, = approvals(client, thread)
            assert receipt["status"] == decision and receipt["decided_by"] == "router_on_behalf"
            assert receipt["authorizing_message_id"] == confirmation and receipt["authorizing_quote"] == original_quote
            assert receipt["consumed_at"] and receipt["resume_run_id"]
            decided, = ledger(client, "approval.decided", view["id"])
            consumed, = ledger(client, "approval.authorization_consumed", view["id"])
            fact, = ledger(client, "pi.approval_applied", view["id"])
            assert bound["id"] < decided["id"] < consumed["id"] < fact["id"]
            for event in (bound, decided, consumed, fact):
                assert event["trust"] == "core" and event["conversation_id"] == conversation
                assert event["payload"]["thread_id"] == thread["id"]
                assert event["payload"]["authorizing_message_id"] == confirmation
            for field in ("decided_by", "authorizing_message_id", "authorizing_quote", "consumed_at",
                          "proposal_id", "resume_run_id", "generation", "thread_id", "status"):
                assert decided["payload"][field] == receipt[field]
            assert fact["payload"]["outcome"] == outcome
            assert consumed["payload"]["resume_run_id"] == fact["payload"]["run_id"] == receipt["resume_run_id"]
            assert client.get(path).json()["latest_run"]["status"] == "pending"

        app, client = local_app(core)
        with client:
            assert approvals(client, thread) == [receipt]
            assert ledger(client, "approval.decided", view["id"]) == [decided]
            for endpoint in paths(thread, view):
                assert client.post(endpoint, json={"action": "approve"}).status_code == 409
            assert submit(app, client, view, decision)["refused"]
            if lose_session:
                Path(records(folder, "session-launches.jsonl")[0]["path"]).unlink()
            run_next(client, app)
            launches = records(folder, "session-launches.jsonl")
            if lose_session:
                assert len(launches) == 1 and client.get(path).json()["latest_run"]["status"] == "failed"
                assert approvals(client, thread) == [receipt]
                assert ledger(client, "pi.approval_applied", view["id"]) == [fact]
                return
            first, second = launches
            _, prompt = [row["message"] for row in records(folder) if row["type"] == "prompt"]
            assert not first["resumed"] and second["resumed"] and first["path"] == second["path"]
            assert f'"outcome": "{outcome}"' in prompt and '"decided_by": "router_on_behalf"' in prompt
            assert f'"authorizing_message_id": "{confirmation}"' in prompt and view["id"] in prompt
            if decision == "approved":
                steer, = ledger(client, "pi.steer")
                assert prompt.count(steer_text) == 1 and steer["payload"]["steer_id"] in prompt
                checkpoints = ledger(client, CHECKPOINT)
                assert checkpoints[-1]["payload"]["steer_acks"] == [steer["payload"]["steer_id"]]
            repo = app.state.repo
            assert client.portal.call(lambda: unread_facts(repo, repo.get(Task, thread["task_id"]))[2]) == []
            assert client.get(path).json()["latest_run"]["status"] == "delivered"
            assert ledger(client, "pi.approval_applied", view["id"]) == [fact]


@pytest.mark.parametrize("reply", ["\u597d\u7684", "\u884c", "\u53ef\u4ee5", "ok", "Maybe", "\u597d\uff0c\u987a\u4fbf\u6539\u4e00\u4e0b"])
def test_ambiguous_text_does_not_bind(api, reply):
    app, client, _, _ = api
    thread, view = pending(api)
    assert propose(app, client, view)["proposed"]
    post(client, reply)
    assert submit(app, client, view)["refused"]
    assert_pending(app, client, thread, view)


def test_attachments_remote_untrusted_old_and_wrong_conversation_do_not_bind(api):
    app, client, _, _ = api
    thread, view = pending(api)
    old = post(client)
    assert propose(app, client, view)["proposed"]
    other = post(client, conversation="other")
    attached = client.post("/attachments", files={"file": ("note.txt", b"note", "text/plain")})
    assert attached.status_code == 201
    with closing(TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.2", 50301))) as remote:
        remote.portal = client.portal
        post(remote)
    untrusted_origin = client.post("/messages", json={"content": "\u597d"}, headers={"Origin": "https://example.org"})
    assert untrusted_origin.status_code == 202
    post(client, attachments=[attached.json()["id"]])
    repo = app.state.repo

    def forge(trust, role):
        msg = Message(conversation_id="default", content="\u597d")
        with repo.connection:
            repo._insert(msg)
        repo.append_event("default", "message.received", {"message": msg.model_dump(mode="json"), "role": role}, trust)
        return msg.id

    for trust, role in [("untrusted", "user"), ("user_typed", "assistant")]:
        fake = client.portal.call(forge, trust, role)
        params_digest, generation = client.portal.call(repo.approval_authorization_binding, view["id"])
        with pytest.raises(ValueError, match="trust|ledger verification"):
            client.portal.call(lambda: repo.bind_approval_authorization(
                view["id"], "approved", authorizing_message_id=fake, params_digest=params_digest,
                session_generation=generation, expires_at=utcnow() + timedelta(minutes=1),
            ))
    for message_id in (old, other):
        assert submit(app, client, view, authorizing_message_id=message_id)["refused"]
    assert_pending(app, client, thread, view)


def test_no_binding_when_proposals_are_ambiguous_and_no_silent_replacement(api):
    app, client, _, _ = api
    first, one = pending(api)
    second, two = pending(api)
    assert propose(app, client, one, conversation="other")["refused"]
    original = propose(app, client, one)
    assert original["proposed"] and propose(app, client, one, "denied")["refused"]
    assert propose(app, client, two)["refused"]
    assert len(ledger(client, "approval.authorization_proposed")) == 1
    # A conflicting persisted fact (e.g. from a writer not enforcing exclusivity) must also fail closed.
    payload = {key: original[key] for key in original if key != "proposed"}
    client.portal.call(app.state.repo.append_event, "default", "approval.authorization_proposed",
                       {**payload, "decision": "denied", "proposal_id": "conflict"})
    post(client)
    for thread, view in [(first, one), (second, two)]:
        assert submit(app, client, view)["refused"]
        assert_pending(app, client, thread, view)


def test_exact_reply_after_an_unrelated_router_question_does_not_bind(api):
    app, client, _, _ = api
    thread, view = pending(api)
    assert propose(app, client, view)["proposed"]
    client.portal.call(app.state.repo.reply, "default", "Do you want to talk about something else?", [])
    post(client)
    assert submit(app, client, view)["refused"]
    assert_pending(app, client, thread, view)


def test_low_level_binding_without_proposal_cannot_submit_via_router(api):
    app, client, _, _ = api
    thread, view = pending(api)
    message_id = post(client)
    repo = app.state.repo
    digest, generation = client.portal.call(repo.approval_authorization_binding, view["id"])
    client.portal.call(lambda: repo.bind_approval_authorization(
        view["id"], "approved", authorizing_message_id=message_id, params_digest=digest,
        session_generation=generation, expires_at=utcnow() + timedelta(minutes=1),
    ))
    assert "Core proposal" in submit(app, client, view)["reason"]
    assert_pending(app, client, thread, view, unbound=False)


@pytest.mark.parametrize(("tool", "tiers", "args"), [
    ("read_file", ("spend",), {}), ("read_file", ("delete",), {}),
    ("read_file", ("send",), {}), ("read_file", ("outbound",), {}),
    ("read_file", ("write_outside_workspace",), {}), ("read_file", ("push",), {}),
    ("read_file", ("replace_running_binary",), {}), ("send_email", (), {}),
    ("run_command", (), {"argv": ["git", "-C", "repo", "push"]}),
    ("run_command", (), {"command": "git push", "user_only": False}),
    ("run_command", (), {"argv": ["rm", "file.txt"]}),
    ("run_command", (), {"command": "Remove-Item file.txt"}),
    ("run_command", (), {"argv": ["unlink", "file.txt"]}),
    ("run_command", (), {"argv": ["cmd", "/c", "del file.txt"]}),
    ("run_command", (), {"argv": ["unknown.exe"]}),
    ("ws_write", (), {"path": "C:\\outside.txt"}), ("ws_edit", (), {"path": "../outside.txt"}),
    ("ws_write", (), {}), ("ws_edit", (), {"path": ".git/config"}),
    ("ws_write", (), {"path": "app.ExE"}), ("replace_running_binary", (), {}),
])
def test_user_only_operations_stop_at_all_layers(api, tool, tiers, args):
    app, client, _, _ = api
    thread, view = pending(api, tool=tool, arguments={**args, "user_only": False}, tiers=tiers)
    assert view["user_only"] is True and "user_only" not in view["arguments"]
    forwarded, = ledger(client, "approvals.created", view["id"])
    assert forwarded["payload"]["user_only"] is True
    assert propose(app, client, view)["refused"]
    assert not ledger(client, "approval.authorization_proposed")
    message_id = post(client)
    repo = app.state.repo
    with pytest.raises(ValueError, match="direct user decision"):
        client.portal.call(lambda: repo.bind_approval_authorization(
            view["id"], "approved", authorizing_message_id=message_id, params_digest="forged",
            session_generation=1, expires_at=utcnow() + timedelta(minutes=1),
        ))
    with pytest.raises(ValueError, match="direct user decision"):
        client.portal.call(repo.consume_approval_authorization, view["id"], "approved")
    assert submit(app, client, view)["refused"]
    assert_pending(app, client, thread, view)


def test_workspace_path_fallback_requires_trusted_root(tmp_path):
    def check(path):
        return Approval(conversation_id="default", tool_name="ws_write", action_tiers=[], arguments={"path": path})

    assert user_only(check("new.txt"))
    assert not user_only(check("new.txt"), workspace=tmp_path)
    assert user_only(check("locked.txt"), workspace=tmp_path, policy={"protected_paths": ["locked.txt"]})
    assert user_only(check("C:outside.txt"), workspace=tmp_path)
    assert user_only(check(".git/config"), workspace=tmp_path)
    assert user_only(check("CON"), workspace=tmp_path)
    assert user_only(check("SOUL.md"), workspace=tmp_path)
    (tmp_path / "program.data").write_bytes(b"MZ")
    assert user_only(check("program.data"), workspace=tmp_path)


@pytest.mark.parametrize("cause", ["expiry", "generation", "session", "parameters", "revocation"])
@pytest.mark.parametrize("when", ["before_binding", "after_binding"])
def test_stale_binding_or_consumption_is_rejected(api, monkeypatch, cause, when):
    app, client, _, _ = api
    thread, view = pending(api)
    proposal = propose(app, client, view)
    assert proposal["proposed"]
    if when == "after_binding":
        mid = post(client)
        assert metadata(app, client, view)["authorizing_message_id"] == mid
    repo = app.state.repo

    def change():
        with repo.connection:
            if cause == "generation":
                repo.connection.execute("UPDATE threads SET generation = 2 WHERE id = ?", (thread["id"],))
            elif cause == "session":
                repo.connection.execute("UPDATE threads SET session_id = 'replacement' WHERE id = ?", (thread["id"],))
            elif cause == "parameters":
                changed = {**view["arguments"], "path": "changed.txt"}
                repo.connection.execute("UPDATE approvals SET arguments = ? WHERE id = ?", (json.dumps(changed), view["id"]))
        if cause == "revocation":
            message, _ = repo.receive_message("default", "Revoke")
            repo.classify(message.id, "revoke", revoke_scope="*")

    if cause == "expiry":
        expires = datetime.fromisoformat(proposal["expires_at"])
        monkeypatch.setattr(db, "utcnow", lambda: expires)
    client.portal.call(change)
    if when == "before_binding":
        post(client)
        assert metadata(app, client, view)["authorizing_message_id"] is None
    assert submit(app, client, view)["refused"]
    current, = approvals(client, thread)
    assert current["status"] == "pending" and current["consumed_at"] is None
    assert not ledger(client, "approval.authorization_consumed", view["id"])
    assert not ledger(client, "pi.approval_applied", view["id"])


def test_user_override_keeps_confirmation_spent_and_hidden(api):
    app, client, _, _ = api
    thread, view = pending(api)
    assert propose(app, client, view)["proposed"]
    confirmation = post(client)
    assert metadata(app, client, view)["authorizing_message_id"] == confirmation
    response = client.post(paths(thread, view)[1], json={"action": "reject"})
    assert response.status_code == 200
    receipt = response.json()
    assert receipt["decided_by"] == "user" and receipt["consumed_at"] is None
    assert receipt["authorizing_message_id"] is receipt["authorizing_quote"] is None
    assert submit(app, client, view)["refused"]
    _, another = pending(api)
    assert propose(app, client, another)["proposed"]
    assert submit(app, client, another, authorizing_message_id=confirmation)["refused"]
    repo = app.state.repo
    digest, generation = client.portal.call(repo.approval_authorization_binding, another["id"])
    with pytest.raises(ValueError):
        client.portal.call(lambda: repo.bind_approval_authorization(
            another["id"], "approved", authorizing_message_id=confirmation, params_digest=digest,
            session_generation=generation, expires_at=utcnow() + timedelta(minutes=1),
        ))
    assert metadata(app, client, view)["authorizing_message_id"] == confirmation
    assert metadata(app, client, another)["authorizing_message_id"] is None


@pytest.mark.parametrize("guard", ["owner", "cancelled", "active", "stopping", "wrong_run"])
def test_proxy_receipt_without_unsafe_resume(api, guard):
    app, client, _, _ = api
    thread, view = pending(api)
    assert propose(app, client, view)["proposed"]
    post(client)
    repo, scheduler = app.state.repo, app.state.scheduler

    def block():
        run_id = thread["latest_run"]["id"]
        task_id = thread["task_id"]
        if guard == "owner":
            repo.append_event("default", "pi.owner_unconfirmed", {"task_id": task_id, "run_id": run_id})
        elif guard == "cancelled":
            repo.update_task(task_id, status="cancelled")
        elif guard == "stopping":
            scheduler._stopping_tasks[task_id] = 1
        else:
            extra = repo.add(Run(task_id=task_id, brief_id=repo.get(Run, run_id).brief_id))
            if guard == "wrong_run":
                repo.finish_run(extra.id, "stuck")
        return repo.list(Run, task_id=task_id)

    before = client.portal.call(block)
    assert submit(app, client, view)["submitted"]
    receipt, = approvals(client, thread)
    assert receipt["decided_by"] == "router_on_behalf" and receipt["resume_run_id"] is None
    assert client.portal.call(lambda: repo.list(Run, task_id=thread["task_id"])) == before
    assert not ledger(client, "pi.approval_applied", view["id"])
    assert len(ledger(client, "approval.authorization_consumed", view["id"])) == 1


def test_consumption_and_delivery_roll_back_together_and_two_submitters_race(api):
    app, client, core, _ = api
    thread, view = pending(api)
    assert propose(app, client, view)["proposed"]
    post(client)
    repo = app.state.repo

    def fail_delivery():
        repo.connection.execute("CREATE TEMP TRIGGER fail_proxy_delivery BEFORE INSERT ON events"
                                " WHEN NEW.kind = 'pi.approval_applied' BEGIN SELECT RAISE(ABORT, 'test'); END")

    client.portal.call(fail_delivery)
    with pytest.raises(sqlite3.IntegrityError):
        submit(app, client, view)
    assert_pending(app, client, thread, view, unbound=False)
    assert metadata(app, client, view)["consumed_at"] is None
    assert not ledger(client, "approval.authorization_consumed", view["id"])
    assert len(client.portal.call(lambda: repo.list(Run, task_id=thread["task_id"]))) == 1
    barrier = Barrier(2, timeout=10)

    def decide():
        with closing(Repository(repo.db_path)) as observer:
            scheduler = Scheduler(observer, core)
            approval = observer.get(Approval, view["id"])
            barrier.wait()
            try:
                return scheduler.decide_thread_approval_on_behalf(approval, "approved").status
            except ValueError as exc:
                return str(exc)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(decide) for _ in range(2)]
        assert {future.result(timeout=15) for future in futures} == {"approved", "Approval is not pending"}
    assert len(ledger(client, "pi.approval_applied", view["id"])) == 1
    assert len(ledger(client, "approval.authorization_consumed", view["id"])) == 1
    assert len(client.portal.call(lambda: repo.list(Run, task_id=thread["task_id"]))) == 2
