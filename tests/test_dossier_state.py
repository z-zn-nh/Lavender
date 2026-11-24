"""Tests for W4a deterministic 7-cell dossier status grid."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from lavender.constants import MAX_RETRIES
from lavender.db import Repository
from lavender.model import FakeModelClient
from lavender.models import (
    Approval, Brief, Feedback, Result, Run, Schedule, StuckReport, Task, worker_event_adapter,
)
from lavender.server import create_app
from lavender.tasks.dossier import DossierCell, dossier_state


def _make_task(repo: Repository, *, goal: str = "task", status: str = "open",
               one_shot: bool = True, viewed_at: datetime | None = None) -> tuple[Task, Brief]:
    task = repo.add(Task(
        conversation_id="chat", goal=goal, status=status,
        kind="single_step", one_shot=one_shot, viewed_at=viewed_at,
    ))
    brief = repo.add(Brief(task_id=task.id, version=1, goal=goal))
    return task, brief


def test_each_state_from_records(repo: Repository, tmp_path) -> None:
    now = datetime(2030, 1, 1, 12, 0, tzinfo=UTC)

    # 1. working: running Run
    working_task, working_brief = _make_task(repo, goal="working", status="running")
    repo.add(Run(task_id=working_task.id, brief_id=working_brief.id, status="running"))
    assert dossier_state(repo, working_task) == DossierCell(state="working")

    # 2. waiting: queued Run, scheduled, and viewed/paused session with no unread fact
    queued_task, queued_brief = _make_task(repo, goal="queued", status="open")
    repo.add(Run(task_id=queued_task.id, brief_id=queued_brief.id, status="pending"))
    assert dossier_state(repo, queued_task) == DossierCell(state="waiting")

    scheduled_task, _ = _make_task(repo, goal="scheduled", status="open", one_shot=False)
    repo.add_schedule(Schedule(
        task_id=scheduled_task.id, next_fire_at=now + timedelta(hours=1), enabled=True,
    ))
    assert dossier_state(repo, scheduled_task) == DossierCell(state="waiting")

    viewed_task, viewed_brief = _make_task(
        repo, goal="viewed", status="completed", viewed_at=now + timedelta(minutes=5),
    )
    viewed_run = repo.add(Run(
        task_id=viewed_task.id, brief_id=viewed_brief.id, status="delivered", created_at=now,
    ))
    repo.add(Result(
        task_id=viewed_task.id, run_id=viewed_run.id, summary="done", created_at=now,
    ))
    assert dossier_state(repo, viewed_task) == DossierCell(state="waiting")

    # 3. ready: delivered and not yet viewed
    ready_task, ready_brief = _make_task(repo, goal="ready", status="completed")
    ready_run = repo.add(Run(task_id=ready_task.id, brief_id=ready_brief.id, status="delivered"))
    repo.add(Result(task_id=ready_task.id, run_id=ready_run.id, summary="all good"))
    assert dossier_state(repo, ready_task) == DossierCell(state="ready")

    # 4. need_answer: waiting_user with a stuck question
    stuck_task, stuck_brief = _make_task(repo, goal="stuck", status="waiting_user")
    stuck_run = repo.add(Run(task_id=stuck_task.id, brief_id=stuck_brief.id, status="stuck"))
    repo.append_event("chat", "card.inserted", {
        "kind": "task_stuck", "task_id": stuck_task.id, "run_id": stuck_run.id,
        "question": "Which branch should I target?",
    }, "untrusted")
    assert dossier_state(repo, stuck_task) == DossierCell(
        state="need_answer", question="Which branch should I target?",
    )

    # 5. need_approval: pending task-bound approval
    approval_task, approval_brief = _make_task(repo, goal="approve", status="open")
    repo.add(Run(task_id=approval_task.id, brief_id=approval_brief.id, status="failed"))
    approval = repo.add(Approval(
        conversation_id="chat", task_id=approval_task.id, tool_name="send_email",
        action_tiers=["send"], arguments={"task_id": approval_task.id}, status="pending",
    ))
    assert dossier_state(repo, approval_task) == DossierCell(
        state="need_approval", approval_id=approval.id,
    )

    # 6. blocked: subscription cooldown, pi_owner_unconfirmed, warm_unmerged
    cooldown_task, cooldown_brief = _make_task(repo, goal="cooldown", status="waiting_user")
    cooldown_run = repo.add(Run(task_id=cooldown_task.id, brief_id=cooldown_brief.id, status="failed"))
    repo.subscription_event_once("chat", "subscription.cooldown", cooldown_run.id, {
        "identity": ["pi_rpc", "provider", "profile"],
        "task_id": cooldown_task.id,
        "run_id": cooldown_run.id,
        "episode": cooldown_run.id,
        "reason": "429",
        "reset_at": (now + timedelta(minutes=10)).isoformat(),
        "requires_config_fix": False,
        "conversation_id": "chat",
    })
    assert dossier_state(repo, cooldown_task) == DossierCell(
        state="blocked", reason="subscription_cooldown",
    )

    owner_task, owner_brief = _make_task(repo, goal="owner", status="waiting_user")
    owner_run = repo.add(Run(task_id=owner_task.id, brief_id=owner_brief.id, status="failed"))
    repo.append_event("chat", "pi.owner_unconfirmed", {
        "task_id": owner_task.id, "run_id": owner_run.id,
    }, "core")
    assert dossier_state(repo, owner_task) == DossierCell(
        state="blocked", reason="pi_owner_unconfirmed",
    )

    warm_task, warm_brief = _make_task(repo, goal="warm", status="completed", viewed_at=now)
    repo.add(Run(task_id=warm_task.id, brief_id=warm_brief.id, status="delivered", created_at=now))
    repo.append_event("chat", "dossier.stage", {
        "task_id": warm_task.id, "stage": "warm_unmerged",
    }, "core")
    assert dossier_state(repo, warm_task) == DossierCell(
        state="blocked", reason="warm_unmerged",
    )

    # 7. failed: failed Task/Run beyond retries
    failed_task, failed_brief = _make_task(repo, goal="failed", status="waiting_user")
    failed_run = repo.add(Run(
        task_id=failed_task.id, brief_id=failed_brief.id,
        status="failed", retry_count=MAX_RETRIES,
    ))
    repo.append_event("chat", "run.failed", {
        "task_id": failed_task.id, "run_id": failed_run.id,
        "reason": "verify failed", "retryable": True, "will_retry": False,
    }, "untrusted")
    assert dossier_state(repo, failed_task) == DossierCell(
        state="failed", reason="verify failed",
    )

    script_failed, script_brief = _make_task(repo, goal="script failed", status="failed")
    repo.add(Run(task_id=script_failed.id, brief_id=script_brief.id, status="failed"))
    assert dossier_state(repo, script_failed) == DossierCell(state="failed", reason="failed")

    # Verify the existing task API view exposes dossier_state.
    db_path = tmp_path / "api.db"
    api_repo = Repository(db_path)
    try:
        api_task, api_brief = _make_task(api_repo, goal="api", status="completed")
        api_run = api_repo.add(Run(task_id=api_task.id, brief_id=api_brief.id, status="delivered"))
        api_repo.add(Result(task_id=api_task.id, run_id=api_run.id, summary="ready"))
    finally:
        api_repo.close()

    app = create_app(db_path, FakeModelClient([]), [], tmp_path / "workspace")
    with TestClient(app) as client:
        listed = client.get("/tasks").json()["tasks"]
        assert len(listed) == 1
        assert listed[0]["dossier_state"] == {
            "state": "ready", "question": None, "approval_id": None, "reason": None,
        }
        detail = client.get(f"/tasks/{api_task.id}").json()
        assert detail["dossier_state"] == {
            "state": "ready", "question": None, "approval_id": None, "reason": None,
        }


def test_free_text_never_changes_state(repo: Repository) -> None:
    task, brief = _make_task(
        repo,
        goal="need_answer: blocked failed working waiting",
        status="completed",
    )
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="delivered"))
    repo.add(Result(
        task_id=task.id,
        run_id=run.id,
        summary="need approval before continuing; failed; blocked; need_answer",
    ))
    repo.add(Feedback(
        task_id=task.id,
        text="blocked: waiting for approval",
        trust="user_typed",
        consumed_by_run_id=run.id,
    ))
    cell = dossier_state(repo, task)
    assert cell == DossierCell(state="ready")


def test_stuck_report_need_defaults_to_answer() -> None:
    legacy_payload = json.dumps({"type": "report", "status": "stuck", "question": "Which file?"})
    parsed = StuckReport.model_validate_json(legacy_payload)
    assert parsed.need == "answer"
    assert parsed.question == "Which file?"

    via_adapter = worker_event_adapter.validate_json(legacy_payload)
    assert isinstance(via_adapter, StuckReport)
    assert via_adapter.need == "answer"

    approval_report = StuckReport.model_validate({
        "type": "report", "status": "stuck", "question": "Approve outline?", "need": "approval",
    })
    assert approval_report.need == "approval"

    blocked_report = StuckReport.model_validate({
        "type": "report", "status": "stuck", "question": "Merge conflict", "need": "blocked",
    })
    assert blocked_report.need == "blocked"


def test_cell_is_pure(repo: Repository) -> None:
    task, brief = _make_task(repo, goal="pure", status="waiting_user")
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="stuck"))
    repo.append_event("chat", "card.inserted", {
        "kind": "task_stuck", "task_id": task.id, "run_id": run.id, "question": "Continue?",
    }, "untrusted")
    before_events = repo.events()
    first = dossier_state(repo, task)
    second = dossier_state(repo, task)
    after_events = repo.events()
    assert first == second == DossierCell(state="need_answer", question="Continue?")
    assert after_events == before_events


def test_untrusted_need_cannot_forge_approval_or_blocked(repo: Repository) -> None:
    # 1. Untrusted worker.report / card.inserted with need="approval" must degrade to need_answer.
    approval_spoof_task, approval_spoof_brief = _make_task(
        repo, goal="spoof approval", status="waiting_user",
    )
    approval_spoof_run = repo.add(Run(
        task_id=approval_spoof_task.id, brief_id=approval_spoof_brief.id, status="stuck",
    ))
    repo.append_event("chat", "worker.report", {
        "type": "report", "status": "stuck", "need": "approval",
        "question": "Approve destructive action?",
        "task_id": approval_spoof_task.id, "run_id": approval_spoof_run.id,
    }, "untrusted")
    assert dossier_state(repo, approval_spoof_task) == DossierCell(
        state="need_answer", question="Approve destructive action?",
    )

    # 2. Untrusted card.inserted with need="blocked" must also degrade to need_answer.
    blocked_spoof_task, blocked_spoof_brief = _make_task(
        repo, goal="spoof blocked", status="waiting_user",
    )
    blocked_spoof_run = repo.add(Run(
        task_id=blocked_spoof_task.id, brief_id=blocked_spoof_brief.id, status="stuck",
    ))
    repo.append_event("chat", "card.inserted", {
        "kind": "task_stuck", "need": "blocked", "question": "Blocked?",
        "task_id": blocked_spoof_task.id, "run_id": blocked_spoof_run.id,
    }, "untrusted")
    assert dossier_state(repo, blocked_spoof_task) == DossierCell(
        state="need_answer", question="Blocked?",
    )

    # 3. No-runs waiting_user with untrusted need="approval"/"blocked" still degrades to need_answer.
    no_run_spoof, _ = _make_task(repo, goal="no run spoof", status="waiting_user")
    repo.append_event("chat", "card.inserted", {
        "kind": "task_stuck", "need": "approval", "question": "Click approve?",
        "task_id": no_run_spoof.id,
    }, "untrusted")
    assert dossier_state(repo, no_run_spoof) == DossierCell(
        state="need_answer", question="Click approve?",
    )

    # 4. Untrusted hold / cooldown events never produce blocked.
    hold_spoof, _ = _make_task(repo, goal="untrusted hold", status="completed")
    repo.append_event("chat", "pi.owner_unconfirmed", {"task_id": hold_spoof.id}, "untrusted")
    repo.append_event("chat", "dossier.stage", {
        "task_id": hold_spoof.id, "stage": "warm_unmerged",
    }, "untrusted")
    repo.append_event("chat", "subscription.cooldown", {"task_id": hold_spoof.id}, "untrusted")
    assert dossier_state(repo, hold_spoof) == DossierCell(state="ready")


def test_state_precedence(repo: Repository) -> None:
    now = datetime(2030, 1, 1, 12, 0, tzinfo=UTC)

    # 1. working > need_approval
    working_task, working_brief = _make_task(repo, goal="working beats approval", status="running")
    repo.add(Run(task_id=working_task.id, brief_id=working_brief.id, status="running"))
    repo.add(Approval(
        conversation_id="chat", task_id=working_task.id, tool_name="send_email",
        action_tiers=["send"], arguments={"task_id": working_task.id}, status="pending",
    ))
    assert dossier_state(repo, working_task) == DossierCell(state="working")

    # 2. cooldown + pending spend approval -> need_approval (with approval_id)
    spend_task, spend_brief = _make_task(repo, goal="cooldown + approval", status="waiting_user")
    spend_run = repo.add(Run(task_id=spend_task.id, brief_id=spend_brief.id, status="failed"))
    repo.subscription_event_once("chat", "subscription.cooldown", spend_run.id, {
        "identity": ["pi_rpc", "provider", "profile"],
        "task_id": spend_task.id,
        "run_id": spend_run.id,
        "episode": spend_run.id,
        "reason": "429",
        "reset_at": (now + timedelta(minutes=10)).isoformat(),
        "requires_config_fix": False,
        "conversation_id": "chat",
    })
    spend_approval = repo.add(Approval(
        conversation_id="chat", task_id=spend_task.id, tool_name="subscription_api_fallback",
        action_tiers=["spend"], arguments={"task_id": spend_task.id}, status="pending",
    ))
    assert dossier_state(repo, spend_task) == DossierCell(
        state="need_approval", approval_id=spend_approval.id,
    )

    # 3. core blocked > stuck need_answer
    blocked_stuck_task, blocked_stuck_brief = _make_task(
        repo, goal="core blocked beats stuck", status="waiting_user",
    )
    blocked_stuck_run = repo.add(Run(
        task_id=blocked_stuck_task.id, brief_id=blocked_stuck_brief.id, status="stuck",
    ))
    repo.append_event("chat", "card.inserted", {
        "kind": "task_stuck", "task_id": blocked_stuck_task.id, "run_id": blocked_stuck_run.id,
        "question": "Pick an option?",
    }, "untrusted")
    repo.append_event("chat", "pi.owner_unconfirmed", {
        "task_id": blocked_stuck_task.id, "run_id": blocked_stuck_run.id,
    }, "core")
    assert dossier_state(repo, blocked_stuck_task) == DossierCell(
        state="blocked", reason="pi_owner_unconfirmed",
    )

    # 4. cancelled overrides everything (running, pending approval, core hold, unviewed result)
    cancelled_task, cancelled_brief = _make_task(repo, goal="cancelled", status="cancelled")
    cancelled_run = repo.add(Run(
        task_id=cancelled_task.id, brief_id=cancelled_brief.id, status="running",
    ))
    repo.add(Result(task_id=cancelled_task.id, run_id=cancelled_run.id, summary="done"))
    repo.add(Approval(
        conversation_id="chat", task_id=cancelled_task.id, tool_name="send_email",
        action_tiers=["send"], arguments={"task_id": cancelled_task.id}, status="pending",
    ))
    repo.append_event("chat", "dossier.stage", {
        "task_id": cancelled_task.id, "stage": "warm_unmerged",
    }, "core")
    assert dossier_state(repo, cancelled_task) == DossierCell(state="cancelled", reason="cancelled")


def test_get_tasks_reads_events_once_per_conversation(tmp_path, monkeypatch) -> None:
    db_path = tmp_path / "tasks_batch.db"
    setup_repo = Repository(db_path)
    try:
        # Conversation A: 3 tasks
        t1 = setup_repo.add(Task(conversation_id="conv_a", goal="a1", status="completed"))
        b1 = setup_repo.add(Brief(task_id=t1.id, version=1, goal="a1"))
        r1 = setup_repo.add(Run(task_id=t1.id, brief_id=b1.id, status="delivered"))
        setup_repo.add(Result(task_id=t1.id, run_id=r1.id, summary="done"))

        t2 = setup_repo.add(Task(conversation_id="conv_a", goal="a2", status="waiting_user"))
        b2 = setup_repo.add(Brief(task_id=t2.id, version=1, goal="a2"))
        r2 = setup_repo.add(Run(task_id=t2.id, brief_id=b2.id, status="stuck"))
        setup_repo.append_event("conv_a", "card.inserted", {
            "kind": "task_stuck", "task_id": t2.id, "run_id": r2.id, "question": "Next?",
        }, "untrusted")

        t3 = setup_repo.add(Task(conversation_id="conv_a", goal="a3", status="waiting_user"))
        b3 = setup_repo.add(Brief(task_id=t3.id, version=1, goal="a3"))
        setup_repo.add(Run(task_id=t3.id, brief_id=b3.id, status="failed"))
        setup_repo.append_event("conv_a", "pi.owner_unconfirmed", {"task_id": t3.id}, "core")

        # Conversation B: 2 tasks
        t4 = setup_repo.add(Task(conversation_id="conv_b", goal="b1", status="running"))
        b4 = setup_repo.add(Brief(task_id=t4.id, version=1, goal="b1"))

        t5 = setup_repo.add(Task(conversation_id="conv_b", goal="b2", status="open"))
        setup_repo.add(Brief(task_id=t5.id, version=1, goal="b2"))
        approval = setup_repo.add(Approval(
            conversation_id="conv_b", task_id=t5.id, tool_name="send_email",
            action_tiers=["send"], arguments={"task_id": t5.id}, status="pending",
        ))
    finally:
        setup_repo.close()

    app = create_app(db_path, FakeModelClient([]), [], tmp_path / "workspace")
    with TestClient(app) as client:
        # Stop background loops so only GET /tasks triggers Repository reads during measurement.
        client.portal.call(app.state.router.close)
        client.portal.call(app.state.scheduler.close)
        client.portal.call(app.state.dreamer.close)
        client.portal.call(app.state.repo.add, Run(task_id=t4.id, brief_id=b4.id, status="running"))

        event_calls: list[str | None] = []
        sub_calls = 0
        run_list_calls = 0
        result_list_calls = 0
        approval_list_calls = 0

        orig_events = Repository.events
        orig_sub_events = Repository.subscription_events
        orig_list = Repository.list

        def counted_events(self, after=0, *, conversation_id=None, limit=None):
            event_calls.append(conversation_id)
            return orig_events(self, after, conversation_id=conversation_id, limit=limit)

        def counted_sub_events(self, *, run_id=None, identity=None):
            nonlocal sub_calls
            sub_calls += 1
            return orig_sub_events(self, run_id=run_id, identity=identity)

        def counted_list(self, model, **filters):
            nonlocal run_list_calls, result_list_calls, approval_list_calls
            if model is Run:
                run_list_calls += 1
            elif model is Result:
                result_list_calls += 1
            elif model is Approval:
                approval_list_calls += 1
            return orig_list(self, model, **filters)

        monkeypatch.setattr(Repository, "events", counted_events)
        monkeypatch.setattr(Repository, "subscription_events", counted_sub_events)
        monkeypatch.setattr(Repository, "list", counted_list)

        response = client.get("/tasks")
        assert response.status_code == 200
        views = response.json()["tasks"]

        assert event_calls == ["conv_a", "conv_b"]
        assert sub_calls == 1
        assert run_list_calls == 5
        assert result_list_calls == 5
        assert approval_list_calls == 1

    by_id = {item["task"]["id"]: item["dossier_state"] for item in views}
    assert by_id[t1.id] == {"state": "ready", "question": None, "approval_id": None, "reason": None}
    assert by_id[t2.id] == {"state": "need_answer", "question": "Next?", "approval_id": None, "reason": None}
    assert by_id[t3.id] == {
        "state": "blocked", "question": None, "approval_id": None, "reason": "pi_owner_unconfirmed",
    }
    assert by_id[t4.id] == {"state": "working", "question": None, "approval_id": None, "reason": None}
    assert by_id[t5.id] == {
        "state": "need_approval", "question": None, "approval_id": approval.id, "reason": None,
    }
