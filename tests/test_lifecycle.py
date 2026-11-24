"""Tests for W4d: Hot / warm / cold dossier lifecycle classification and unified feedback admission."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import json
import sys
import time
from pathlib import Path

import pytest

from test_pi_rpc_worker import FAKE_PI

from lavender.constants import HOT_HOURS, WARM_DAYS
from lavender.db import Repository
from lavender.model import FakeModelClient
from lavender.models import Approval, Brief, Feedback, Result, Run, Task
from lavender.models.common import utcnow
from lavender.router import Router
from lavender.router.tools import ToolContext, TurnState
from lavender.tasks import Scheduler
from lavender.tasks.lifecycle import HOT_WINDOW, WARM_WINDOW, stage, sync_dossier_stages
from lavender.tasks.archive import archive_due
from lavender.tasks.tools import worker_task_tools


def _next_utc(after=None):
    now = utcnow()
    if after is not None:
        while now <= after:
            time.sleep(0.001)
            now = utcnow()
    return now


def _configure_unsandboxed_pi(tmp_path: Path, monkeypatch, mode: str) -> None:
    fake = tmp_path / "fake_pi.py"
    fake.write_text(FAKE_PI, encoding="utf-8")
    monkeypatch.setenv("LAVENDER_PI_RPC_ARGV", json.dumps([sys.executable, "-B", str(fake), mode]))
    monkeypatch.setenv("LAVENDER_PI_PRICES", '{"input": 2, "output": 8, "cacheRead": 0.5}')
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    monkeypatch.setenv("LAVENDER_PI_RPC_ALLOW_UNSANDBOXED", "1")
    monkeypatch.setenv("LAVENDER_PI_SEED_HOME", str(tmp_path / "empty-pi-test-seed"))
    monkeypatch.delenv("LAVENDER_PI_PROVIDER", raising=False)
    monkeypatch.delenv("LAVENDER_PI_MODEL", raising=False)


def _stage_events(repo: Repository, task_id: str, conversation_id: str = "chat"):
    return [
        event for event in repo.events(conversation_id=conversation_id)
        if event.kind == "dossier.stage" and event.payload.get("task_id") == task_id
    ]


def _make_completed_task(
    repo: Repository,
    *,
    conversation_id: str = "chat",
    goal: str = "done",
    with_result: bool = True,
    viewed: bool = False,
) -> tuple[Task, Brief, Run]:
    task = repo.add(Task(conversation_id=conversation_id, goal=goal, kind="single_step", one_shot=True))
    brief = repo.add(Brief(task_id=task.id, version=1, goal=goal))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="running"))
    repo.finish_run(run.id, "delivered")
    latest = repo.get(Run, run.id).created_at
    if with_result:
        res = repo.add(Result(task_id=task.id, run_id=run.id, summary=f"result for {goal}"))
        latest = max(latest, res.created_at)
    changes: dict = {"status": "completed"}
    if viewed:
        changes["viewed_at"] = _next_utc(latest)
    repo.update_task(task.id, **changes)
    return repo.get(Task, task.id), brief, repo.get(Run, run.id)


def test_hot_to_warm_after_view_or_24h(repo: Repository) -> None:
    assert HOT_HOURS == 24
    assert WARM_DAYS == 7

    # 1. Unviewed completed dossier stays hot for < 24h, moves to warm at +24h.
    quiet_task, _, _ = _make_completed_task(repo, goal="quiet-24h")
    base = utcnow()
    assert stage(repo, quiet_task, base) == "hot"
    assert stage(repo, quiet_task, base + HOT_WINDOW - timedelta(seconds=1)) == "hot"
    assert stage(repo, quiet_task, base + HOT_WINDOW + timedelta(seconds=1)) == "warm"

    # 2. Viewed completed dossier moves to warm immediately.
    viewed_task, brief, _ = _make_completed_task(repo, goal="viewed-now", viewed=True)
    assert viewed_task.viewed_at is not None
    assert stage(repo, viewed_task, viewed_task.viewed_at) == "warm"

    # 3. A newer delivery after viewed_at pulls it back to hot until viewed again or +24h.
    _next_utc(viewed_task.viewed_at)
    run2 = repo.add(Run(task_id=viewed_task.id, brief_id=brief.id, status="running"))
    repo.finish_run(run2.id, "delivered")
    res2 = repo.add(Result(task_id=viewed_task.id, run_id=run2.id, summary="newer delivery"))
    later = utcnow()
    assert stage(repo, repo.get(Task, viewed_task.id), later) == "hot"
    assert stage(repo, repo.get(Task, viewed_task.id), later + HOT_WINDOW + timedelta(seconds=5)) == "warm"

    # Re-viewing after the newer delivery returns to warm immediately.
    reviewed_at = _next_utc(res2.created_at)
    repo.update_task(viewed_task.id, viewed_at=reviewed_at)
    assert stage(repo, repo.get(Task, viewed_task.id), reviewed_at) == "warm"


async def test_warm_back_to_hot_on_fact(repo: Repository, tmp_path: Path, monkeypatch) -> None:
    _configure_unsandboxed_pi(tmp_path, monkeypatch, "no-hits")
    workspace = tmp_path / "workspace"
    scheduler = Scheduler(repo, workspace)
    router = Router(repo, FakeModelClient([]), worker_task_tools(), workspace, scheduler=scheduler)
    try:
        m1, _ = repo.receive_message("chat", "先生成一份初稿")
        create = router.tools["create_worker_task"]
        created = await create.execute(
            ToolContext(router, "chat", create, {"goal": "Draft report"}, [m1.id], TurnState()),
            {"goal": "Draft report", "worker_kind": "pi_rpc"},
        )
        task_id = created["task_id"]

        scheduler.tick()
        await asyncio.wait_for(scheduler.drain(), 15)
        assert repo.get(Task, task_id).status == "completed"

        # Mark viewed and tick: dossier transitions hot -> warm and sets archived_at.
        viewed_at = utcnow() + timedelta(seconds=1)
        repo.update_task(task_id, viewed_at=viewed_at)
        scheduler.tick(now=viewed_at)
        warm_task = repo.get(Task, task_id)
        assert warm_task.archived_at == viewed_at
        assert stage(repo, warm_task, viewed_at + timedelta(hours=1)) == "warm"
        assert [e.payload["stage"] for e in _stage_events(repo, task_id)] == ["warm"]

        # Untrusted facts must NOT move warm -> hot, clear archived_at, or wake Lead.
        repo.add(Feedback(task_id=task_id, text="untrusted note", trust="untrusted"))
        repo.append_event("chat", "router.quote", {"task_id": task_id, "level": "tune", "text": "spoof"}, "untrusted")
        repo.append_event("chat", "task.answer", {"task_id": task_id, "answer": "spoof"}, "untrusted")
        scheduler.tick(now=viewed_at + timedelta(hours=2))
        assert stage(repo, repo.get(Task, task_id), viewed_at + timedelta(hours=2)) == "warm"
        assert repo.get(Task, task_id).archived_at == viewed_at
        assert len(repo.list(Run, task_id=task_id)) == 1
        assert [e.payload["stage"] for e in _stage_events(repo, task_id)] == ["warm"]

        # Trusted fact (core / user_typed) DOES return warm -> hot and clears archived_at / wakes Lead.
        t_fact = viewed_at + timedelta(hours=3)
        m2, _ = repo.receive_message("chat", "把总结放前面")
        repo.append_event(
            "chat",
            "router.quote",
            {"task_id": task_id, "level": "tune", "quote": m2.content, "source_message_ids": [m2.id]},
            "user_typed",
        )
        assert stage(repo, repo.get(Task, task_id), t_fact) == "hot"
        scheduler.tick(now=t_fact)
        reactivated = repo.get(Task, task_id)
        assert reactivated.archived_at is None
        assert [e.payload["stage"] for e in _stage_events(repo, task_id)] == ["warm", "hot"]
        assert len(repo.list(Run, task_id=task_id)) == 2
        await asyncio.wait_for(scheduler.drain(), 15)
    finally:
        await scheduler.close()
        await router.close()


def test_warm_to_cold_after_7_days(repo: Repository, tmp_path: Path) -> None:
    viewed, _, _ = _make_completed_task(repo, goal="viewed-warm", viewed=True)
    unviewed, _, _ = _make_completed_task(repo, goal="unviewed-warm")
    assert viewed.viewed_at is not None
    base = utcnow()

    scheduler = Scheduler(repo, tmp_path / "workspace")
    # Viewed dossier becomes warm immediately and stays warm until +7d.
    scheduler.tick(now=base)
    assert stage(repo, repo.get(Task, viewed.id), viewed.viewed_at + WARM_WINDOW - timedelta(minutes=1)) == "warm"
    assert stage(repo, repo.get(Task, unviewed.id), base + HOT_WINDOW - timedelta(minutes=1)) == "hot"

    # After 24h: unviewed enters warm; viewed is still warm until +7d.
    t_warm = base + HOT_WINDOW + timedelta(minutes=1)
    scheduler.tick(now=t_warm)
    assert stage(repo, repo.get(Task, unviewed.id), t_warm) == "warm"
    assert stage(repo, repo.get(Task, viewed.id), t_warm) == "warm"

    # At +7d from view: viewed transitions to cold while unviewed stays warm until +24h + 7d.
    t_viewed_cold = viewed.viewed_at + WARM_WINDOW + timedelta(seconds=1)
    scheduler.tick(now=t_viewed_cold)
    assert stage(repo, repo.get(Task, viewed.id), t_viewed_cold) == "cold"
    assert stage(repo, repo.get(Task, unviewed.id), t_viewed_cold) == "warm"

    # At +24h + 7d from last activity: unviewed also transitions to cold.
    t_unviewed_cold = base + HOT_WINDOW + WARM_WINDOW + timedelta(seconds=1)
    scheduler.tick(now=t_unviewed_cold)
    assert stage(repo, repo.get(Task, unviewed.id), t_unviewed_cold) == "cold"
    assert [e.payload["stage"] for e in _stage_events(repo, viewed.id)] == ["warm", "cold"]
    assert [e.payload["stage"] for e in _stage_events(repo, unviewed.id)] == ["warm", "cold"]


def test_waiting_user_and_failed_stay_hot(repo: Repository, tmp_path: Path) -> None:
    now = utcnow()
    waiting = repo.add(Task(conversation_id="chat", goal="Needs answer", status="waiting_user", kind="single_step"))
    failed = repo.add(Task(conversation_id="chat", goal="Errored", status="failed", kind="single_step"))
    open_task = repo.add(Task(conversation_id="chat", goal="Running later", status="open", kind="single_step"))
    for item in (waiting, failed, open_task):
        repo.add(Brief(task_id=item.id, version=1, goal=item.goal))
        repo.update_task(item.id, viewed_at=now)

    far_future = now + timedelta(days=365)
    scheduler = Scheduler(repo, tmp_path / "workspace")
    scheduler.tick(now=far_future)
    for item in (waiting, failed, open_task):
        loaded = repo.get(Task, item.id)
        assert loaded.archived_at is None
        assert stage(repo, loaded, far_future) == "hot"
        assert _stage_events(repo, item.id) == []


def test_transition_events_idempotent(repo: Repository, tmp_path: Path) -> None:
    base = utcnow()
    task, _, _ = _make_completed_task(repo, goal="idempotent")
    scheduler = Scheduler(repo, tmp_path / "workspace")

    # Repeated ticks while hot emit zero events.
    scheduler.tick(now=base + timedelta(minutes=1))
    scheduler.tick(now=base + timedelta(hours=2))
    assert _stage_events(repo, task.id) == []

    # Repeated ticks in warm emit only ONE warm transition event.
    scheduler.tick(now=base + HOT_WINDOW + timedelta(minutes=1))
    scheduler.tick(now=base + HOT_WINDOW + timedelta(hours=1))
    scheduler.tick(now=base + HOT_WINDOW + timedelta(days=2))
    assert [e.payload["stage"] for e in _stage_events(repo, task.id)] == ["warm"]

    # Repeated ticks in cold emit only ONE cold transition event.
    scheduler.tick(now=base + HOT_WINDOW + WARM_WINDOW + timedelta(minutes=1))
    scheduler.tick(now=base + HOT_WINDOW + WARM_WINDOW + timedelta(days=5))
    assert [e.payload["stage"] for e in _stage_events(repo, task.id)] == ["warm", "cold"]


def test_hot_dossiers_for_router(repo: Repository) -> None:
    hot_waiting = repo.add(Task(conversation_id="chat", goal="hot-waiting", status="waiting_user", kind="single_step"))
    hot_recent, _, _ = _make_completed_task(repo, conversation_id="chat", goal="hot-recent")
    warm_viewed, _, _ = _make_completed_task(repo, conversation_id="chat", goal="warm-viewed", viewed=True)
    base = utcnow()
    cancelled = repo.add(Task(conversation_id="chat", goal="cancelled", status="cancelled", kind="single_step"))
    background = repo.add(Task(conversation_id="chat", goal="background", status="open", kind="background"))
    child = repo.add(Task(
        conversation_id="chat", parent_task_id=hot_waiting.id, goal="child", status="open", kind="single_step",
    ))
    other_conv = repo.add(Task(conversation_id="other", goal="other-conv", status="waiting_user", kind="single_step"))
    for t in (hot_waiting, cancelled, background, child, other_conv):
        repo.add(Brief(task_id=t.id, version=1, goal=t.goal))

    hot_chat = repo.hot_dossiers("chat", now=base + timedelta(hours=1))
    assert {t.id for t in hot_chat} == {hot_waiting.id, hot_recent.id}
    assert {t.id for t in repo.hot_dossiers("other", now=base + timedelta(hours=1))} == {other_conv.id}

    # After 24h quiet, hot_recent moves to warm and drops out of hot_dossiers.
    hot_later = repo.hot_dossiers("chat", now=base + HOT_WINDOW + timedelta(minutes=1))
    assert [t.id for t in hot_later] == [hot_waiting.id]
    assert warm_viewed.id not in {t.id for t in hot_chat}


async def test_archived_and_give_feedback_admission_unified(
    repo: Repository, tmp_path: Path, monkeypatch,
) -> None:
    _configure_unsandboxed_pi(tmp_path, monkeypatch, "no-hits")
    now = utcnow()
    scheduler = Scheduler(repo, tmp_path / "workspace", now=lambda: now)
    router = Router(repo, FakeModelClient([]), worker_task_tools(), tmp_path / "workspace", scheduler=scheduler)
    try:
        m1, _ = repo.receive_message("chat", "完成测试任务")
        create = router.tools["create_worker_task"]
        created = await create.execute(
            ToolContext(router, "chat", create, {"goal": "Task 1"}, [m1.id], TurnState()),
            {"goal": "Task 1", "worker_kind": "pi_rpc"},
        )
        task_id = created["task_id"]
        scheduler.tick(now=now)
        await asyncio.wait_for(scheduler.drain(), 15)

        # Mark viewed -> archived_at set in warm window.
        viewed_time = utcnow() + timedelta(seconds=1)
        now = viewed_time
        repo.update_task(task_id, viewed_at=viewed_time)
        scheduler.tick(now=now)
        assert repo.get(Task, task_id).archived_at == viewed_time

        feedback_tool = router.tools["give_feedback"]
        m_rev, _ = repo.receive_message("chat", "算了忽略")
        repo.classify(m_rev.id, "revoke", revoke_scope="*")
        m2, _ = repo.receive_message("chat", "顺便补一份摘要")
        m3, _ = repo.receive_message("chat", "改输出 JSON 报告")
        repo.classify(m3.id, "new_work")
        repo.append_event("chat", "task.cancel_requested", {"message_id": m3.id, "task_ids": [task_id]}, "untrusted")

        # 1. Untrusted / unanchored tune, legacy untrusted, overturn, and revoked turn are rejected
        #    and must NOT clear archived_at.
        with pytest.raises(ValueError, match="archived"):
            await feedback_tool.execute(
                ToolContext(router, "chat", feedback_tool, {}, [], TurnState()),
                {"task_id": task_id, "text": "Router note only", "level": "tune"},
            )
        with pytest.raises(ValueError, match="archived"):
            await feedback_tool.execute(
                ToolContext(router, "chat", feedback_tool, {}, [m2.id], TurnState()),
                {"task_id": task_id, "text": "Legacy untrusted"},
            )
        with pytest.raises(ValueError, match="archived"):
            await feedback_tool.execute(
                ToolContext(router, "chat", feedback_tool, {}, [m3.id], TurnState()),
                {"task_id": task_id, "text": "Overturn warm archived", "level": "overturn"},
            )
        with pytest.raises(ValueError):
            await feedback_tool.execute(
                ToolContext(router, "chat", feedback_tool, {}, [m_rev.id], TurnState()),
                {"task_id": task_id, "text": "Revoked turn", "level": "turn"},
            )
        assert repo.get(Task, task_id).archived_at == viewed_time

        # 2. Valid user_typed tune on warm archived dossier succeeds, unarchives, and wakes Lead.
        tune_res = await feedback_tool.execute(
            ToolContext(router, "chat", feedback_tool, {}, [m2.id], TurnState()),
            {"task_id": task_id, "text": "Also attach summary", "level": "tune"},
        )
        assert tune_res["level"] == "tune"
        assert repo.get(Task, task_id).archived_at is None
        arrival = next(e.created_at for e in repo.events() if e.id == tune_res["event_id"])
        scheduler.tick(now=arrival + timedelta(milliseconds=2999))
        assert len(repo.list(Run, task_id=task_id)) == 1
        scheduler.tick(now=arrival + timedelta(seconds=3))
        assert len(repo.list(Run, task_id=task_id)) == 2
        await asyncio.wait_for(scheduler.drain(), 15)

        # 3. Re-archive and advance past WARM_DAYS into cold: even user_typed turn must be rejected.
        cold_base = utcnow() + timedelta(seconds=1)
        repo.update_task(task_id, viewed_at=cold_base)
        scheduler.tick(now=cold_base)
        now = cold_base + WARM_WINDOW + timedelta(minutes=1)
        scheduler.tick(now=now)
        assert stage(repo, repo.get(Task, task_id), now) == "cold"

        m4, _ = repo.receive_message("chat", "冷态再修改")
        with pytest.raises(ValueError, match="archived"):
            await feedback_tool.execute(
                ToolContext(router, "chat", feedback_tool, {}, [m4.id], TurnState()),
                {"task_id": task_id, "text": "Too late", "level": "turn"},
            )
        with pytest.raises(ValueError, match="archived"):
            await feedback_tool.execute(
                ToolContext(router, "chat", feedback_tool, {}, [m4.id], TurnState()),
                {"task_id": task_id, "text": "Too late", "level": "tune"},
            )
    finally:
        await scheduler.close()
        await router.close()


def test_warm_unmerged_hold_preserved(repo: Repository) -> None:
    task, _, _ = _make_completed_task(repo, goal="unmerged-worktree")
    repo.append_event("chat", "dossier.blocked", {"task_id": task.id, "reason": "warm_unmerged"}, "core")
    repo.append_event("chat", "dossier.stage", {"task_id": task.id, "stage": "warm_unmerged"}, "core")

    now = utcnow() + timedelta(days=30)
    assert stage(repo, repo.get(Task, task.id), now) == "warm"
    assert task.id not in {item.id for item in repo.hot_dossiers("chat", now=now)}

    before_count = len(_stage_events(repo, task.id))
    emitted = sync_dossier_stages(repo, now)
    assert not any(ev.payload.get("task_id") == task.id for ev in emitted)
    assert len(_stage_events(repo, task.id)) == before_count


def test_untrusted_event_does_not_delay_archive_or_reheat_warm(repo: Repository, tmp_path: Path) -> None:
    from lavender.tasks.archive import _last_activity, archive_due

    task, _, _ = _make_completed_task(repo, goal="untrusted-noise")
    baseline = _last_activity(repo, task)

    # Insert untrusted events timestamped well past baseline (events table is append-only).
    future_noise = baseline + timedelta(hours=20)
    with repo.connection:
        for kind, payload in (
            ("worker.progress", {"task_id": task.id, "message": "noise"}),
            ("router.quote", {"task_id": task.id, "level": "tune", "text": "spoof"}),
            ("task.answer", {"task_id": task.id, "answer": "spoof"}),
        ):
            repo.connection.execute(
                "INSERT INTO events(conversation_id, kind, trust, payload, created_at) VALUES (?, ?, ?, ?, ?)",
                ("chat", kind, "untrusted", json.dumps(payload), future_noise.isoformat()),
            )

    assert _last_activity(repo, repo.get(Task, task.id)) == baseline
    archive_at = baseline + HOT_WINDOW
    assert archive_due(repo, archive_at) == [task.id]
    assert repo.get(Task, task.id).archived_at == archive_at

    # In warm stage, subsequent untrusted facts/events must NOT pull back to hot or unarchive.
    warm_at = archive_at + timedelta(hours=1)
    sync_dossier_stages(repo, warm_at)
    assert stage(repo, repo.get(Task, task.id), warm_at) == "warm"

    with repo.connection:
        repo.connection.execute(
            "INSERT INTO events(conversation_id, kind, trust, payload, created_at) VALUES (?, ?, ?, ?, ?)",
            (
                "chat",
                "router.quote",
                "untrusted",
                json.dumps({"task_id": task.id, "level": "tune", "text": "later-spoof"}),
                (warm_at + timedelta(hours=1)).isoformat(),
            ),
        )
    repo.add(Feedback(task_id=task.id, text="untrusted feedback", trust="untrusted"))
    scheduler = Scheduler(repo, tmp_path / "workspace")
    scheduler.tick(now=warm_at + timedelta(hours=2))
    assert stage(repo, repo.get(Task, task.id), warm_at + timedelta(hours=2)) == "warm"
    assert repo.get(Task, task.id).archived_at == archive_at


async def test_cold_stays_cold_and_keeps_archived_at_on_facts(
    repo: Repository, tmp_path: Path, monkeypatch,
) -> None:
    _configure_unsandboxed_pi(tmp_path, monkeypatch, "no-hits")
    workspace = tmp_path / "workspace"
    scheduler = Scheduler(repo, workspace)
    router = Router(repo, FakeModelClient([]), worker_task_tools(), workspace, scheduler=scheduler)
    try:
        m1, _ = repo.receive_message("chat", "生成归档报告")
        create = router.tools["create_worker_task"]
        created = await create.execute(
            ToolContext(router, "chat", create, {"goal": "Cold report"}, [m1.id], TurnState()),
            {"goal": "Cold report", "worker_kind": "pi_rpc"},
        )
        task_id = created["task_id"]
        scheduler.tick()
        await asyncio.wait_for(scheduler.drain(), 15)

        viewed_at = utcnow() + timedelta(seconds=1)
        repo.update_task(task_id, viewed_at=viewed_at)
        scheduler.tick(now=viewed_at)
        t_cold = viewed_at + WARM_WINDOW + timedelta(minutes=1)
        scheduler.tick(now=t_cold)
        assert stage(repo, repo.get(Task, task_id), t_cold) == "cold"
        assert repo.get(Task, task_id).archived_at == viewed_at

        # Also test an unpersisted completed dossier already past cold expiry.
        unpersisted, _, _ = _make_completed_task(repo, goal="unpersisted-cold")
        t_unpersisted_cold = utcnow() + HOT_WINDOW + WARM_WINDOW + timedelta(days=1)

        # Inject user_typed and core facts AFTER cold threshold (insert directly to respect append-only trigger).
        m2, _ = repo.receive_message("chat", "冷态后追加用户指示")
        with repo.connection:
            repo.connection.execute(
                "INSERT INTO events(conversation_id, kind, trust, payload, created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    "chat",
                    "router.quote",
                    "user_typed",
                    json.dumps(
                        {"task_id": task_id, "level": "tune", "quote": m2.content, "source_message_ids": [m2.id]}
                    ),
                    (t_cold + timedelta(hours=1)).isoformat(),
                ),
            )
            repo.connection.execute(
                "INSERT INTO events(conversation_id, kind, trust, payload, created_at) VALUES (?, ?, ?, ?, ?)",
                (
                    "chat",
                    "router.quote",
                    "user_typed",
                    json.dumps(
                        {"task_id": unpersisted.id, "level": "tune", "quote": m2.content, "source_message_ids": [m2.id]}
                    ),
                    (t_unpersisted_cold + timedelta(hours=1)).isoformat(),
                ),
            )
        repo.append_event("chat", "task.answer", {"task_id": task_id, "answer": "late answer"}, "user_typed")
        repo.add(Feedback(task_id=task_id, text="late feedback", trust="user_typed"))
        repo.append_event("chat", "pi.subscription_update", {"task_id": task_id}, "core")

        t_after = t_cold + timedelta(hours=2)
        scheduler.tick(now=t_after)
        loaded = repo.get(Task, task_id)
        assert stage(repo, loaded, t_after) == "cold"
        assert loaded.archived_at == viewed_at
        assert [e.payload["stage"] for e in _stage_events(repo, task_id)] == ["warm", "cold"]
        assert len(repo.list(Run, task_id=task_id)) == 1

        assert stage(repo, repo.get(Task, unpersisted.id), t_unpersisted_cold + timedelta(hours=2)) == "cold"
    finally:
        await scheduler.close()
        await router.close()


def test_completed_ignores_core_subscription_update_staying_warm(repo: Repository, tmp_path: Path) -> None:
    from lavender.tasks.lifecycle import has_unread_fact

    task, _, _ = _make_completed_task(repo, goal="completed-sub-update")
    base = utcnow()
    scheduler = Scheduler(repo, tmp_path / "workspace")
    scheduler.tick(now=base + HOT_WINDOW + timedelta(seconds=1))
    assert stage(repo, repo.get(Task, task.id), base + HOT_WINDOW + timedelta(seconds=1)) == "warm"
    archived_at = repo.get(Task, task.id).archived_at
    assert archived_at is not None

    # Core background events (pi.subscription_update / pi.approval_applied / pi.steer)
    # must NOT count as unread facts for completed dossiers or pull warm back to hot.
    repo.append_event("chat", "pi.subscription_update", {"task_id": task.id, "scheduled_for": "2026-11-22T00:00:00Z"}, "core")
    repo.append_event("chat", "pi.approval_applied", {"task_id": task.id, "approval_id": "a1", "outcome": "applied"}, "core")
    repo.append_event("chat", "pi.steer", {"task_id": task.id, "steer_id": "s1", "text": "steer"}, "core")
    repo.add(Feedback(task_id=task.id, text="core note", trust="core"))
    assert has_unread_fact(repo, repo.get(Task, task.id)) is False

    later = base + HOT_WINDOW + timedelta(hours=2)
    scheduler.tick(now=later)
    assert stage(repo, repo.get(Task, task.id), later) == "warm"
    assert repo.get(Task, task.id).archived_at == archived_at
    assert [e.payload["stage"] for e in _stage_events(repo, task.id)] == ["warm"]


def test_warm_unmerged_resumes_after_unblock(repo: Repository, tmp_path: Path) -> None:
    task, _, _ = _make_completed_task(repo, goal="unblocked-worktree", viewed=True)
    assert task.viewed_at is not None
    repo.append_event("chat", "dossier.blocked", {"task_id": task.id, "reason": "warm_unmerged"}, "core")
    repo.append_event("chat", "dossier.stage", {"task_id": task.id, "stage": "warm_unmerged"}, "core")

    scheduler = Scheduler(repo, tmp_path / "workspace")
    t_held = task.viewed_at + timedelta(days=30)
    scheduler.tick(now=t_held)
    assert stage(repo, repo.get(Task, task.id), t_held) == "warm"
    assert [e.payload["stage"] for e in _stage_events(repo, task.id)] == ["warm_unmerged"]

    # Unblocking restores normal lifecycle transitions instead of freezing permanently on warm_unmerged.
    repo.append_event("chat", "dossier.unblocked", {"task_id": task.id}, "core")
    scheduler.tick(now=t_held + timedelta(seconds=1))
    assert stage(repo, repo.get(Task, task.id), t_held + timedelta(seconds=1)) == "cold"
    assert [e.payload["stage"] for e in _stage_events(repo, task.id)] == ["warm_unmerged", "cold"]


def test_other_holds_not_cleared_by_stage_events(repo: Repository, tmp_path: Path) -> None:
    from lavender.tasks.dossier import dossier_state

    task, _, _ = _make_completed_task(repo, goal="explicit-hold", viewed=True)
    assert task.viewed_at is not None
    repo.append_event("chat", "dossier.blocked", {"task_id": task.id, "reason": "dirty_worktree"}, "core")
    assert dossier_state(repo, repo.get(Task, task.id)).state == "blocked"
    assert dossier_state(repo, repo.get(Task, task.id)).reason == "dirty_worktree"

    # A plain dossier.stage event (even if appended externally) must not wipe an explicit hold.
    repo.append_event("chat", "dossier.stage", {"task_id": task.id, "stage": "warm"}, "core")
    cell = dossier_state(repo, repo.get(Task, task.id))
    assert cell.state == "blocked"
    assert cell.reason == "dirty_worktree"

    # sync_dossier_stages / scheduler.tick must also avoid emitting stage events while held.
    before = len(_stage_events(repo, task.id))
    scheduler = Scheduler(repo, tmp_path / "workspace")
    scheduler.tick(now=task.viewed_at + timedelta(days=10))
    assert len(_stage_events(repo, task.id)) == before
    assert dossier_state(repo, repo.get(Task, task.id)).reason == "dirty_worktree"

    # Explicit unblock clears it and allows lifecycle transitions to proceed.
    repo.append_event("chat", "dossier.unblocked", {"task_id": task.id}, "core")
    scheduler.tick(now=task.viewed_at + timedelta(days=10, seconds=1))
    assert stage(repo, repo.get(Task, task.id), task.viewed_at + timedelta(days=10, seconds=1)) == "cold"
    assert _stage_events(repo, task.id)[-1].payload["stage"] == "cold"


def test_scheduler_tick_reads_events_once_per_conversation_independent_of_task_count(
    repo: Repository, tmp_path: Path, monkeypatch,
) -> None:
    from lavender.tasks import scheduler as scheduler_module

    # Create 2 conversations with 16 tasks across mixed states.
    for idx in range(15):
        if idx % 3 == 0:
            _make_completed_task(repo, conversation_id="conv_a", goal=f"completed-{idx}", viewed=(idx % 2 == 0))
        elif idx % 3 == 1:
            t = repo.add(Task(conversation_id="conv_a", goal=f"waiting-{idx}", status="waiting_user", kind="single_step"))
            b = repo.add(Brief(task_id=t.id, version=1, goal=t.goal, context={"worker": {"kind": "pi_rpc"}}))
            r = repo.add(Run(task_id=t.id, brief_id=b.id, status="running"))
            repo.finish_run(r.id, "stuck")
        else:
            t = repo.add(Task(conversation_id="conv_a", goal=f"open-{idx}", status="open", kind="single_step"))
            repo.add(Brief(task_id=t.id, version=1, goal=t.goal))
    _make_completed_task(repo, conversation_id="conv_b", goal="conv-b-done")

    scheduler = Scheduler(repo, tmp_path / "workspace")

    event_calls: list[str | None] = []
    sync_calls = 0
    json_extract_queries = 0

    orig_events = Repository.events
    orig_sync = scheduler_module.sync_dossier_stages
    orig_execute = repo.connection.execute

    def counted_events(self, after=0, conversation_id=None, limit=None):
        event_calls.append(conversation_id)
        return orig_events(self, after, conversation_id=conversation_id, limit=limit)

    def counted_sync(*args, **kwargs):
        nonlocal sync_calls
        sync_calls += 1
        return orig_sync(*args, **kwargs)

    class _CountingConnProxy:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, sql, *args, **kwargs):
            nonlocal json_extract_queries
            if "json_extract" in sql:
                json_extract_queries += 1
            return orig_execute(sql, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._conn, name)

        def __enter__(self):
            return self._conn.__enter__()

        def __exit__(self, exc_type, exc, tb):
            return self._conn.__exit__(exc_type, exc, tb)

    monkeypatch.setattr(Repository, "events", counted_events)
    monkeypatch.setattr(scheduler_module, "sync_dossier_stages", counted_sync)
    monkeypatch.setattr(repo, "connection", _CountingConnProxy(repo.connection))

    scheduler.tick(now=utcnow() + timedelta(hours=1))

    assert sync_calls == 1
    assert json_extract_queries == 0
    assert event_calls == ["conv_a", "conv_b"]


def _install_clock(monkeypatch, initial):
    from lavender.db import repository as repo_module
    from lavender.tasks import lifecycle as lifecycle_module
    from lavender.tasks import scheduler as scheduler_module

    state = [initial]

    def clock():
        return state[0]

    def advance(target_or_delta):
        if isinstance(target_or_delta, timedelta):
            state[0] = state[0] + target_or_delta
        else:
            state[0] = target_or_delta
        return state[0]

    monkeypatch.setattr(repo_module, "utcnow", clock)
    monkeypatch.setattr(lifecycle_module, "utcnow", clock)
    monkeypatch.setattr(scheduler_module, "utcnow", clock)
    return clock, advance


def _complete_at_clock(repo: Repository, clock, *, goal: str = "timed-done") -> Task:
    t = clock()
    task = repo.add(Task(conversation_id="chat", goal=goal, kind="single_step", one_shot=True, created_at=t))
    brief = repo.add(Brief(task_id=task.id, version=1, goal=goal, created_at=t))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="running", created_at=t))
    repo.finish_run(run.id, "delivered")
    repo.add(Result(task_id=task.id, run_id=run.id, summary=f"result for {goal}", created_at=t))
    repo.update_task(task.id, status="completed")
    return repo.get(Task, task.id)


def test_cancelled_cold_stays_cold_across_ticks_with_real_clock(
    repo: Repository, tmp_path: Path, monkeypatch,
) -> None:
    t0 = utcnow()
    clock, advance = _install_clock(monkeypatch, t0)
    task = repo.add(Task(conversation_id="chat", goal="cancelled-cold", kind="single_step", one_shot=True, created_at=t0))
    repo.add(Brief(task_id=task.id, version=1, goal=task.goal, created_at=t0))
    repo.update_task(task.id, status="cancelled")

    scheduler = Scheduler(repo, tmp_path / "workspace", now=clock)

    # First tick happens after cold window; archive_due writes task.updated at real clock >= cold.
    t_late = advance(HOT_WINDOW + WARM_WINDOW + timedelta(hours=1))
    scheduler.tick()
    assert repo.get(Task, task.id).archived_at == t_late
    assert stage(repo, repo.get(Task, task.id), clock()) == "cold"
    assert [e.payload["stage"] for e in _stage_events(repo, task.id)] == ["cold"]

    # Subsequent ticks must keep cancelled cold (never bounce back to warm on archive_due's task.updated).
    advance(timedelta(minutes=5))
    scheduler.tick()
    assert stage(repo, repo.get(Task, task.id), clock()) == "cold"

    advance(timedelta(hours=2))
    scheduler.tick()
    assert stage(repo, repo.get(Task, task.id), clock()) == "cold"
    assert [e.payload["stage"] for e in _stage_events(repo, task.id)] == ["cold"]


def test_pending_workspace_delivery_approval_prevents_archive(repo: Repository, monkeypatch) -> None:
    t0 = utcnow()
    clock, _ = _install_clock(monkeypatch, t0)
    task = _complete_at_clock(repo, clock, goal="pending-delivery")
    repo.add(Approval(conversation_id=task.conversation_id, task_id=task.id,
                      tool_name="workspace_delivery", arguments={}, action_tiers=[]))
    repo.update_task(task.id, viewed_at=t0 - timedelta(days=2))
    archived = archive_due(repo, t0 + timedelta(days=3))
    assert task.id not in archived
    assert repo.get(Task, task.id).archived_at is None


def test_delayed_archive_due_does_not_postpone_completed_cold(
    repo: Repository, tmp_path: Path, monkeypatch,
) -> None:
    t0 = utcnow()
    clock, advance = _install_clock(monkeypatch, t0)
    task = _complete_at_clock(repo, clock, goal="delayed-archive")
    scheduler = Scheduler(repo, tmp_path / "workspace", now=clock)

    # Scheduler misses ticks for 3 days, then runs archive_due at t0 + 3d (writes task.updated at t0 + 3d).
    t_delayed = advance(timedelta(days=3))
    scheduler.tick()
    assert repo.get(Task, task.id).archived_at == t_delayed
    assert stage(repo, repo.get(Task, task.id), clock()) == "warm"

    # Cold deadline remains t0 + HOT_WINDOW + WARM_WINDOW, NOT t_delayed + WARM_WINDOW.
    advance(t0 + HOT_WINDOW + WARM_WINDOW - timedelta(seconds=1))
    scheduler.tick()
    assert stage(repo, repo.get(Task, task.id), clock()) == "warm"

    advance(t0 + HOT_WINDOW + WARM_WINDOW)
    scheduler.tick()
    assert stage(repo, repo.get(Task, task.id), clock()) == "cold"
    assert [e.payload["stage"] for e in _stage_events(repo, task.id)] == ["warm", "cold"]


def test_unpersisted_cold_completed_ignores_pi_subscription_update_with_real_clock(
    repo: Repository, monkeypatch,
) -> None:
    t0 = utcnow()
    clock, advance = _install_clock(monkeypatch, t0)
    task = _complete_at_clock(repo, clock, goal="unpersisted-cold-sub-update")
    assert _stage_events(repo, task.id) == []

    advance(HOT_WINDOW + WARM_WINDOW + timedelta(hours=1))
    ev = repo.append_event("chat", "pi.subscription_update", {"task_id": task.id, "scheduled_for": clock().isoformat()}, "core")
    repo.append_event("chat", "pi.approval_applied", {"task_id": task.id, "approval_id": "a1", "outcome": "applied"}, "core")
    repo.append_event("chat", "pi.steer", {"task_id": task.id, "steer_id": "s1", "text": "steer"}, "core")
    assert ev.created_at == clock()

    assert stage(repo, repo.get(Task, task.id), clock()) == "cold"


def test_completed_within_24h_ignores_background_core_events_for_archive(
    repo: Repository, monkeypatch,
) -> None:
    from lavender.tasks.archive import archive_due

    t0 = utcnow()
    clock, advance = _install_clock(monkeypatch, t0)
    task = _complete_at_clock(repo, clock, goal="24h-core-noise")

    advance(timedelta(hours=12))
    repo.append_event("chat", "pi.subscription_update", {"task_id": task.id, "scheduled_for": clock().isoformat()}, "core")
    repo.append_event("chat", "pi.approval_applied", {"task_id": task.id, "approval_id": "a1", "outcome": "applied"}, "core")
    repo.append_event("chat", "pi.steer", {"task_id": task.id, "steer_id": "s1", "text": "steer"}, "core")
    repo.add(Feedback(task_id=task.id, text="core bg", trust="core", created_at=clock()))

    advance(t0 + HOT_WINDOW - timedelta(seconds=1))
    assert archive_due(repo, clock()) == []

    t_archive = advance(t0 + HOT_WINDOW)
    assert archive_due(repo, clock()) == [task.id]
    assert repo.get(Task, task.id).archived_at == t_archive


