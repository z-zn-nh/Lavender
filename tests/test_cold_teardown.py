"""Tests for W4i: cold teardown guard, warm_unmerged hold, once-only reminder, recoverable trash, and thin ledger."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import errno
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

import pytest

from lavender.db import Repository
from lavender.models import Brief, Budget, Permissions, Result, Run, Task
from lavender.models.common import utcnow
from lavender.router.handles import ResourceLocks
from lavender.router.security import list_trash, restore_trash
from lavender.tasks import Scheduler, promote
from lavender.tasks.archive import ARCHIVE_AFTER, archive_due
from lavender.tasks.dossier import dossier_state
from lavender.tasks.lifecycle import HOT_WINDOW, WARM_WINDOW, evaluate_cold_teardown, stage, sync_dossier_stages
from lavender.tasks.worktree import (
    _branch_exists,
    branch_name,
    find_worktree,
    merge,
    prepare,
    repo_resource_key,
)


_GIT_STRIP = {
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
}


def _git(repo_dir: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k.upper() not in _GIT_STRIP}
    kwargs: dict = {
        "cwd": str(repo_dir),
        "env": env,
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 20,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(["git", "-C", str(repo_dir), *args], **kwargs)
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed ({proc.returncode}): {proc.stderr or proc.stdout}")
    return proc


def _init_temp_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Test User")
    _git(path, "config", "user.email", "test@example.com")
    (path / "app.py").write_text("value = 1\n", encoding="utf-8")
    _git(path, "add", "app.py")
    _git(path, "commit", "-m", "initial commit")
    return path


def _next_utc(after=None):
    now = utcnow()
    if after is not None:
        while now <= after:
            time.sleep(0.001)
            now = utcnow()
    return now


def _make_completed_coding_task(
    repo: Repository,
    repo_path: Path,
    *,
    goal: str = "coding-cold-task",
    summary: str = "coding result summary",
) -> tuple[Task, Brief, Run, Result]:
    task = repo.add(Task(conversation_id="chat", goal=goal, kind="single_step", one_shot=True))
    brief = repo.add(Brief(
        task_id=task.id,
        version=1,
        goal=goal,
        permissions=Permissions(tools=["read_file", "write_file", "finish"]),
        budget=Budget(),
        context={"coding": {"repo_path": str(repo_path), "base_branch": "main"}},
    ))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="running"))
    repo.finish_run(run.id, "delivered")
    res = repo.add(Result(task_id=task.id, run_id=run.id, summary=summary, artifacts=[]))
    viewed_at = _next_utc(res.created_at)
    repo.update_task(task.id, status="completed", viewed_at=viewed_at)
    return repo.get(Task, task.id), brief, repo.get(Run, run.id), res


def _make_completed_daily_task(
    repo: Repository,
    *,
    goal: str = "daily-cold-task",
    summary: str = "daily report ready",
    artifacts: list[str] | None = None,
    context: dict | None = None,
) -> tuple[Task, Brief, Run, Result]:
    task = repo.add(Task(conversation_id="chat", goal=goal, kind="single_step", one_shot=True))
    brief = repo.add(Brief(
        task_id=task.id,
        version=1,
        goal=goal,
        context=context or {},
    ))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="running"))
    repo.finish_run(run.id, "delivered")
    res = repo.add(Result(
        task_id=task.id,
        run_id=run.id,
        summary=summary,
        artifacts=artifacts if artifacts is not None else [],
    ))
    viewed_at = _next_utc(res.created_at)
    repo.update_task(task.id, status="completed", viewed_at=viewed_at)
    return repo.get(Task, task.id), brief, repo.get(Run, run.id), res


async def test_unmerged_commit_holds(repo: Repository, tmp_path: Path) -> None:
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, _, _, _ = _make_completed_coding_task(repo, origin_repo, goal="unmerged feature")
    wt = prepare(origin_repo, task, workspace=workspace)
    _git(wt.path, "config", "user.name", "Worker")
    _git(wt.path, "config", "user.email", "worker@example.com")
    (wt.path / "feature.py").write_text("feature = True\n", encoding="utf-8")
    _git(wt.path, "add", "feature.py")
    _git(wt.path, "commit", "-m", "unmerged feature commit")

    scheduler = Scheduler(repo, workspace)
    assert task.viewed_at is not None
    t_cold = task.viewed_at + WARM_WINDOW + timedelta(minutes=5)
    scheduler.tick(now=t_cold)

    # Unmerged commit must hold in warm_unmerged (W4a blocked) and keep worktree intact.
    assert stage(repo, repo.get(Task, task.id), t_cold) == "warm"
    cell = dossier_state(repo, repo.get(Task, task.id))
    assert cell.state == "blocked"
    assert cell.reason == "warm_unmerged"
    assert wt.path.exists()
    assert (wt.path / "feature.py").exists()
    assert list_trash(workspace) == []

    stage_events = [
        ev for ev in repo.events(conversation_id="chat")
        if ev.kind == "dossier.stage" and ev.payload.get("task_id") == task.id
    ]
    assert [ev.payload["stage"] for ev in stage_events] == ["warm_unmerged"]
    assert "unmerged_commits" in stage_events[-1].payload["hold_reasons"]

    # After lock-serialized merge clears the hold, next tick tears down to cold cleanly.
    merged = await merge(origin_repo, repo.get(Task, task.id), repo=repo, workspace=workspace)
    assert merged.merged is True
    scheduler.tick(now=t_cold + timedelta(seconds=10))
    assert stage(repo, repo.get(Task, task.id), t_cold + timedelta(seconds=10)) == "cold"
    assert dossier_state(repo, repo.get(Task, task.id)).state != "blocked"
    assert not wt.path.exists()
    assert (origin_repo / "feature.py").exists()


def test_dirty_worktree_holds(repo: Repository, tmp_path: Path) -> None:
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, _, _, _ = _make_completed_coding_task(repo, origin_repo, goal="dirty worktree")
    wt = prepare(origin_repo, task, workspace=workspace)
    # No unmerged commit yet, only uncommitted modification and untracked scratch.
    (wt.path / "app.py").write_text("value = 999\n", encoding="utf-8")
    (wt.path / "wip.txt").write_text("uncommitted work\n", encoding="utf-8")

    scheduler = Scheduler(repo, workspace)
    assert task.viewed_at is not None
    t_cold = task.viewed_at + WARM_WINDOW + timedelta(minutes=1)
    scheduler.tick(now=t_cold)

    assert stage(repo, repo.get(Task, task.id), t_cold) == "warm"
    cell = dossier_state(repo, repo.get(Task, task.id))
    assert cell.state == "blocked"
    assert cell.reason == "warm_unmerged"
    assert (wt.path / "wip.txt").read_text(encoding="utf-8") == "uncommitted work\n"
    assert list_trash(workspace) == []

    blocked = [
        ev for ev in repo.events(conversation_id="chat")
        if ev.kind == "dossier.blocked" and ev.payload.get("task_id") == task.id
    ]
    assert len(blocked) == 1
    assert "dirty_worktree" in blocked[0].payload["hold_reasons"]


def test_unarchived_daily_draft_holds(repo: Repository, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, _, run, _ = _make_completed_daily_task(
        repo,
        goal="unpromoted daily report",
        artifacts=["reports/summary.md"],
    )
    draft_file = workspace / "tasks" / task.id / "drafts" / run.id / "reports" / "summary.md"
    draft_file.parent.mkdir(parents=True, exist_ok=True)
    draft_file.write_text("# Delivered draft not yet promoted\n", encoding="utf-8")

    scheduler = Scheduler(repo, workspace)
    assert task.viewed_at is not None
    t_cold = task.viewed_at + WARM_WINDOW + timedelta(minutes=1)
    scheduler.tick(now=t_cold)

    assert stage(repo, repo.get(Task, task.id), t_cold) == "warm"
    cell = dossier_state(repo, repo.get(Task, task.id))
    assert cell.state == "blocked"
    assert cell.reason == "warm_unmerged"
    assert draft_file.exists()
    assert list_trash(workspace) == []


async def test_clean_goes_cold_with_thin_ledger(repo: Repository, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    # 1. Daily dossier with delivered artifact promoted to shared/ + scratch + failed_runs + .lavender run dir.
    daily_task, _, daily_run, daily_res = _make_completed_daily_task(
        repo,
        goal="clean daily task",
        summary="Daily KPI report finalized",
        artifacts=["report.md"],
    )
    draft_dir = workspace / "tasks" / daily_task.id / "drafts" / daily_run.id
    draft_dir.mkdir(parents=True, exist_ok=True)
    (draft_dir / "report.md").write_text("# KPI Report\nOK\n", encoding="utf-8")
    (draft_dir / "scratch.tmp").write_text("intermediate notes\n", encoding="utf-8")
    promote(repo, workspace, daily_task, daily_run, ["report.md"], source_dir=draft_dir)

    failed_dir = workspace / "tasks" / daily_task.id / ".failed_runs" / "run_old"
    failed_dir.mkdir(parents=True, exist_ok=True)
    (failed_dir / "trace.log").write_text("old failure\n", encoding="utf-8")
    snapshots_dir = workspace / "tasks" / daily_task.id / "snapshots"
    snapshots_dir.mkdir(parents=True, exist_ok=True)
    (snapshots_dir / "snap.txt").write_text("snapshot\n", encoding="utf-8")
    runtime_run_dir = workspace / ".lavender" / "runs" / daily_run.id
    runtime_run_dir.mkdir(parents=True, exist_ok=True)
    (runtime_run_dir / "ticket.json").write_text("{}", encoding="utf-8")

    # 2. Coding dossier committed & merged cleanly.
    origin_repo = _init_temp_repo(tmp_path / "repo")
    coding_task, _, coding_run, coding_res = _make_completed_coding_task(
        repo, origin_repo, goal="clean coding task", summary="Merged feature module",
    )
    wt = prepare(origin_repo, coding_task, workspace=workspace)
    _git(wt.path, "config", "user.name", "Worker")
    _git(wt.path, "config", "user.email", "worker@example.com")
    (wt.path / "module.py").write_text("READY = True\n", encoding="utf-8")
    _git(wt.path, "add", "module.py")
    _git(wt.path, "commit", "-m", "add module")
    merge_res = await merge(origin_repo, coding_task, repo=repo, workspace=workspace)
    assert merge_res.merged is True

    scheduler = Scheduler(repo, workspace)
    later = max(daily_task.viewed_at, coding_task.viewed_at) + WARM_WINDOW + timedelta(minutes=2)
    scheduler.tick(now=later)

    # Both dossiers transitioned to cold and left thin ledgers + recoverable trash.
    assert stage(repo, repo.get(Task, daily_task.id), later) == "cold"
    assert stage(repo, repo.get(Task, coding_task.id), later) == "cold"

    # Daily drafts, .failed_runs, snapshots, and .lavender run state were moved out; shared/ remains.
    assert not (workspace / "tasks" / daily_task.id / "drafts").exists()
    assert not failed_dir.exists()
    assert not snapshots_dir.exists()
    assert not runtime_run_dir.exists()
    assert (workspace / "tasks" / daily_task.id / "shared" / "report.md").read_text(encoding="utf-8") == "# KPI Report\nOK\n"

    # Thin ledger exists on disk and in events with result pointer + summary.
    daily_ledger_path = workspace / "tasks" / daily_task.id / "ledger.json"
    assert daily_ledger_path.is_file()
    daily_ledger = json.loads(daily_ledger_path.read_text(encoding="utf-8"))
    assert daily_ledger["result_id"] == daily_res.id
    assert daily_ledger["run_id"] == daily_run.id
    assert daily_ledger["summary"] == "Daily KPI report finalized"
    assert daily_ledger["artifacts"] == ["report.md"]
    assert daily_ledger["shared_artifacts"] == ["report.md"]
    assert daily_ledger["trash_entry_id"] is not None

    # Coding worktree moved to trash cleanly; thin ledger keeps coding/result pointers.
    assert not wt.path.exists()
    coding_ledger_path = workspace / "tasks" / coding_task.id / "ledger.json"
    coding_ledger = json.loads(coding_ledger_path.read_text(encoding="utf-8"))
    assert coding_ledger["result_id"] == coding_res.id
    assert coding_ledger["summary"] == "Merged feature module"
    assert coding_ledger["coding"]["branch"] == branch_name(coding_task.id)
    assert coding_ledger["coding"]["target_branch"] == "main"
    assert coding_ledger["trash_entry_id"] is not None

    teardown_events = [
        ev for ev in repo.events(conversation_id="chat") if ev.kind == "dossier.cold_teardown"
    ]
    assert {ev.payload["task_id"] for ev in teardown_events} == {daily_task.id, coding_task.id}

    trash_entries = {entry["id"]: entry for entry in list_trash(workspace)}
    assert daily_ledger["trash_entry_id"] in trash_entries
    assert coding_ledger["trash_entry_id"] in trash_entries


def test_reminder_once(repo: Repository, tmp_path: Path) -> None:
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, _, _, _ = _make_completed_coding_task(repo, origin_repo, goal="remind once feature")
    wt = prepare(origin_repo, task, workspace=workspace)
    (wt.path / "dirty.txt").write_text("unsaved\n", encoding="utf-8")

    scheduler = Scheduler(repo, workspace)
    base_cold = task.viewed_at + WARM_WINDOW + timedelta(minutes=1)

    # First check triggers hold + exactly one Router reminder.
    scheduler.tick(now=base_cold)
    # Repeated ticks & direct sync_dossier_stages calls must NOT emit duplicate reminders.
    for day_offset in range(1, 5):
        scheduler.tick(now=base_cold + timedelta(days=day_offset))
    sync_dossier_stages(repo, base_cold + timedelta(days=6), workspace=workspace)

    events = repo.events(conversation_id="chat")
    reminders = [
        ev for ev in events
        if ev.kind == "router.reminder" and ev.payload.get("task_id") == task.id
    ]
    replies = [ev for ev in events if ev.kind == "reply.created" and ev.trust == "core"]
    blocked = [
        ev for ev in events
        if ev.kind == "dossier.blocked" and ev.payload.get("task_id") == task.id
    ]
    stage_events = [
        ev for ev in events
        if ev.kind == "dossier.stage" and ev.payload.get("task_id") == task.id
    ]

    assert len(reminders) == 1
    assert len(replies) == 1
    assert reminders[0].payload["reply_event_id"] == replies[0].id
    assert "warm_unmerged" in replies[0].payload["text"]
    assert len(blocked) == 1
    assert [ev.payload["stage"] for ev in stage_events] == ["warm_unmerged"]


async def test_nothing_hard_deleted(repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, _, run, _ = _make_completed_coding_task(repo, origin_repo, goal="zero hard delete")
    wt = prepare(origin_repo, task, workspace=workspace)
    _git(wt.path, "config", "user.name", "Worker")
    _git(wt.path, "config", "user.email", "worker@example.com")
    (wt.path / "kept.py").write_text("SAFE = 1\n", encoding="utf-8")
    _git(wt.path, "add", "kept.py")
    _git(wt.path, "commit", "-m", "kept commit")
    await merge(origin_repo, task, repo=repo, workspace=workspace)

    # Also leave drafts and failed runs on disk to verify all of them move without unlink/rmtree.
    draft_file = workspace / "tasks" / task.id / "drafts" / run.id / "notes.md"
    draft_file.parent.mkdir(parents=True, exist_ok=True)
    draft_file.write_text("important draft notes\n", encoding="utf-8")
    failed_file = workspace / "tasks" / task.id / ".failed_runs" / "r0" / "stderr.log"
    failed_file.parent.mkdir(parents=True, exist_ok=True)
    failed_file.write_text("prior trace\n", encoding="utf-8")

    # Guard against any Python hard-deletion primitives and destructive git flags.
    from lavender.tasks import worktree as worktree_mod

    git_invocations: list[tuple[str, ...]] = []
    orig_git_sync = worktree_mod._run_git_sync

    def spy_git_sync(repo_arg: Path, *args: str, check: bool = True):
        git_invocations.append(tuple(args))
        if ("worktree" in args and "remove" in args and "--force" in args) or (
            "branch" in args and ("-D" in args or "-d" in args)
        ):
            raise AssertionError(f"destructive git command forbidden: {args}")
        return orig_git_sync(repo_arg, *args, check=check)

    def forbid_rmtree(*args, **kwargs):
        raise AssertionError(f"shutil.rmtree must never be called during cold teardown: {args}")

    def forbid_unlink(*args, **kwargs):
        raise AssertionError(f"unlink must never be called during cold teardown: {args}")

    monkeypatch.setattr(worktree_mod, "_run_git_sync", spy_git_sync)
    monkeypatch.setattr(shutil, "rmtree", forbid_rmtree)
    monkeypatch.setattr(os, "unlink", forbid_unlink)
    monkeypatch.setattr(Path, "unlink", forbid_unlink)

    scheduler = Scheduler(repo, workspace)
    t_cold = task.viewed_at + WARM_WINDOW + timedelta(minutes=5)
    scheduler.tick(now=t_cold)

    assert stage(repo, repo.get(Task, task.id), t_cold) == "cold"
    # Branch must NOT be deleted with branch -D.
    assert _branch_exists(origin_repo, branch_name(task.id))
    assert not any("remove" in args and "--force" in args for args in git_invocations)

    # Every file must survive inside recoverable trash and be restorable.
    entries = list_trash(workspace)
    assert len(entries) == 1
    entry_id = entries[0]["id"]
    trash_entry_dir = workspace / ".trash" / entry_id
    assert (trash_entry_dir / "tasks" / task.id / "drafts" / run.id / "notes.md").read_text(encoding="utf-8") == "important draft notes\n"
    assert (trash_entry_dir / "tasks" / task.id / ".failed_runs" / "r0" / "stderr.log").read_text(encoding="utf-8") == "prior trace\n"
    assert (trash_entry_dir / "tasks" / task.id / "worktree" / "kept.py").read_text(encoding="utf-8") == "SAFE = 1\n"

    # Restore monkeypatches before calling restore_trash (which cleans the .trash container after moving back).
    monkeypatch.undo()
    restored = restore_trash(workspace, entry_id)
    assert f"tasks/{task.id}/drafts" in restored["restored"]
    assert draft_file.read_text(encoding="utf-8") == "important draft notes\n"
    assert (wt.path / "kept.py").read_text(encoding="utf-8") == "SAFE = 1\n"


def test_trash_api_lists_and_restores_cold_teardown(tmp_path: Path, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from lavender.model import FakeModelClient
    from lavender.server import create_app

    monkeypatch.delenv("LAVENDER_ROUTER_WORKSPACE", raising=False)
    workspace = tmp_path / "workspace"
    db = tmp_path / "core.db"
    app = create_app(db, FakeModelClient([]), workspace=workspace)
    with TestClient(app) as client:
        async def cold_teardown():
            scheduler = app.state.scheduler
            await scheduler.close()
            task, _, run, _ = _make_completed_daily_task(scheduler.repo)
            draft = workspace / "tasks" / task.id / "drafts" / run.id / "notes.md"
            draft.parent.mkdir(parents=True)
            draft.write_text("keep these notes\n", encoding="utf-8")
            scheduler.tick(now=task.viewed_at + WARM_WINDOW + timedelta(minutes=5))
            return draft

        draft = client.portal.call(cold_teardown)
        assert not draft.exists()
        assert app.state.router.router_workspace != workspace
        trash_response = client.get("/trash")
        assert trash_response.status_code == 200
        entry, = trash_response.json()["entries"]
        assert entry["reason"] == "cold_teardown"
        response = client.post(f"/trash/{entry['id']}/restore")
        assert response.status_code == 200, response.text
        assert draft.read_text(encoding="utf-8") == "keep these notes\n"
        assert client.get("/trash").json()["entries"] == []


def test_draft_in_router_workspace_counts_as_formal(repo: Repository, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    router_ws = workspace / "router-workspace"
    router_ws.mkdir(parents=True)

    task, _, run, _ = _make_completed_daily_task(
        repo, goal="exported to formal dir", artifacts=["briefing.md"],
    )
    draft_file = workspace / "tasks" / task.id / "drafts" / run.id / "briefing.md"
    draft_file.parent.mkdir(parents=True, exist_ok=True)
    draft_file.write_text("final briefing v2\n", encoding="utf-8")

    # Initially router-workspace has stale bytes -> must hold.
    formal_file = router_ws / "briefing.md"
    formal_file.write_text("stale briefing v1\n", encoding="utf-8")
    scheduler = Scheduler(repo, workspace)
    t_cold = task.viewed_at + WARM_WINDOW + timedelta(minutes=1)
    scheduler.tick(now=t_cold)
    assert dossier_state(repo, repo.get(Task, task.id)).reason == "warm_unmerged"

    # Once formal dir matches delivered draft and hold is unblocked -> goes cold.
    formal_file.write_text("final briefing v2\n", encoding="utf-8")
    repo.append_event("chat", "dossier.unblocked", {"task_id": task.id}, "core")
    scheduler.tick(now=t_cold + timedelta(seconds=5))
    assert stage(repo, repo.get(Task, task.id), t_cold + timedelta(seconds=5)) == "cold"
    assert not draft_file.exists()
    assert formal_file.read_text(encoding="utf-8") == "final briefing v2\n"


def test_repo_lock_held_defers_cold_teardown(repo: Repository, tmp_path: Path) -> None:
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, _, _, _ = _make_completed_coding_task(repo, origin_repo, goal="locked repo defer")
    wt = prepare(origin_repo, task, workspace=workspace)

    locks = ResourceLocks()
    lock_key = repo_resource_key(origin_repo, workspace=workspace)
    assert locks.try_acquire("active-merge", [lock_key]) is True

    t_cold = task.viewed_at + WARM_WINDOW + timedelta(minutes=1)
    emitted = sync_dossier_stages(repo, t_cold, workspace=workspace, handles=locks)
    assert emitted == []
    assert wt.path.exists()
    assert dossier_state(repo, repo.get(Task, task.id)).state != "blocked"

    locks.release("active-merge", [lock_key])
    emitted_after = sync_dossier_stages(
        repo, t_cold + timedelta(seconds=1), workspace=workspace, handles=locks,
    )
    assert [ev.payload["stage"] for ev in emitted_after] == ["cold"]
    assert not wt.path.exists()


def test_reparse_or_link_in_draft_refused_and_holds(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, _, run, _ = _make_completed_daily_task(
        repo, goal="link poisoned draft", artifacts=["note.txt"],
    )
    draft_file = workspace / "tasks" / task.id / "drafts" / run.id / "note.txt"
    draft_file.parent.mkdir(parents=True, exist_ok=True)
    draft_file.write_text("safe\n", encoding="utf-8")

    # Simulate a Windows reparse/link on the draft directory via snapshots.is_link_or_reparse.
    from lavender.tasks import snapshots as snapshots_mod

    orig_is_link = snapshots_mod.is_link_or_reparse
    poisoned_resolved = str(draft_file.parent.resolve())
    real_lstat = draft_file.parent.lstat()

    def fake_is_link(info):
        if getattr(info, "st_ino", None) == real_lstat.st_ino and getattr(info, "st_dev", None) == real_lstat.st_dev:
            return True
        return orig_is_link(info)

    monkeypatch.setattr(snapshots_mod, "is_link_or_reparse", fake_is_link)
    monkeypatch.setattr("lavender.tasks.lifecycle.is_link_or_reparse", fake_is_link)

    scheduler = Scheduler(repo, workspace)
    t_cold = task.viewed_at + WARM_WINDOW + timedelta(minutes=1)
    scheduler.tick(now=t_cold)

    assert stage(repo, repo.get(Task, task.id), t_cold) == "warm"
    assert dossier_state(repo, repo.get(Task, task.id)).reason == "warm_unmerged"
    assert draft_file.exists()
    assert list_trash(workspace) == []
    assert poisoned_resolved


def test_stash_holds(repo: Repository, tmp_path: Path) -> None:
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, _, _, _ = _make_completed_coding_task(repo, origin_repo, goal="stashed wip feature")
    wt = prepare(origin_repo, task, workspace=workspace)
    _git(wt.path, "config", "user.name", "Worker")
    _git(wt.path, "config", "user.email", "worker@example.com")
    (wt.path / "app.py").write_text("value = 42\n", encoding="utf-8")
    _git(wt.path, "stash", "push", "-m", "saved work in progress")
    assert _git(wt.path, "status", "--porcelain").stdout.strip() == ""

    scheduler = Scheduler(repo, workspace)
    t_cold = task.viewed_at + WARM_WINDOW + timedelta(minutes=2)
    scheduler.tick(now=t_cold)

    assert stage(repo, repo.get(Task, task.id), t_cold) == "warm"
    assert dossier_state(repo, repo.get(Task, task.id)).reason == "warm_unmerged"
    blocked = [
        ev for ev in repo.events(conversation_id="chat")
        if ev.kind == "dossier.blocked" and ev.payload.get("task_id") == task.id
    ]
    assert blocked and "stash_present" in blocked[-1].payload["hold_reasons"]
    assert wt.path.exists()
    assert list_trash(workspace) == []

    # After clearing stash and unblocking, cold teardown proceeds.
    _git(origin_repo, "stash", "drop")
    repo.append_event("chat", "dossier.unblocked", {"task_id": task.id}, "core")
    scheduler.tick(now=t_cold + timedelta(seconds=5))
    assert stage(repo, repo.get(Task, task.id), t_cold + timedelta(seconds=5)) == "cold"
    assert not wt.path.exists()


async def test_detached_head_holds(repo: Repository, tmp_path: Path) -> None:
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, _, _, _ = _make_completed_coding_task(repo, origin_repo, goal="detached worktree")
    wt = prepare(origin_repo, task, workspace=workspace)
    _git(wt.path, "config", "user.name", "Worker")
    _git(wt.path, "config", "user.email", "worker@example.com")
    (wt.path / "feature.py").write_text("FEATURE = 1\n", encoding="utf-8")
    _git(wt.path, "add", "feature.py")
    _git(wt.path, "commit", "-m", "feature commit")
    assert (await merge(origin_repo, task, repo=repo, workspace=workspace)).merged is True

    # Detach HEAD inside the coding worktree; find_worktree must still match it by path.
    _git(wt.path, "checkout", "--detach", "HEAD")
    found = find_worktree(origin_repo, task, workspace=workspace)
    assert found is not None and found.resolve() == wt.path.resolve()

    scheduler = Scheduler(repo, workspace)
    t_cold = task.viewed_at + WARM_WINDOW + timedelta(minutes=2)
    scheduler.tick(now=t_cold)

    assert stage(repo, repo.get(Task, task.id), t_cold) == "warm"
    assert dossier_state(repo, repo.get(Task, task.id)).reason == "warm_unmerged"
    blocked = [
        ev for ev in repo.events(conversation_id="chat")
        if ev.kind == "dossier.blocked" and ev.payload.get("task_id") == task.id
    ]
    assert blocked and "detached_head" in blocked[-1].payload["hold_reasons"]
    assert wt.path.exists()
    assert list_trash(workspace) == []


def test_show_untracked_files_no_config_still_holds(repo: Repository, tmp_path: Path) -> None:
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, _, _, _ = _make_completed_coding_task(repo, origin_repo, goal="untracked ignored by config")
    wt = prepare(origin_repo, task, workspace=workspace)
    # Hide untracked files in git config; cold teardown check must override this config.
    _git(origin_repo, "config", "status.showUntrackedFiles", "no")
    _git(wt.path, "config", "status.showUntrackedFiles", "no")
    (wt.path / "untracked_notes.txt").write_text("do not lose me\n", encoding="utf-8")
    assert _git(wt.path, "status", "--porcelain").stdout.strip() == ""

    scheduler = Scheduler(repo, workspace)
    t_cold = task.viewed_at + WARM_WINDOW + timedelta(minutes=2)
    scheduler.tick(now=t_cold)

    assert stage(repo, repo.get(Task, task.id), t_cold) == "warm"
    assert dossier_state(repo, repo.get(Task, task.id)).reason == "warm_unmerged"
    blocked = [
        ev for ev in repo.events(conversation_id="chat")
        if ev.kind == "dossier.blocked" and ev.payload.get("task_id") == task.id
    ]
    assert blocked and "dirty_worktree" in blocked[-1].payload["hold_reasons"]
    assert (wt.path / "untracked_notes.txt").read_text(encoding="utf-8") == "do not lose me\n"
    assert list_trash(workspace) == []


async def test_external_worktree_holds(repo: Repository, tmp_path: Path) -> None:
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, _, _, _ = _make_completed_coding_task(repo, origin_repo, goal="external wt")

    # Prepare outside workspace (under repo_root.parent/.lavender-worktrees/<slug>/<task_id>).
    wt = prepare(origin_repo, task)
    assert not wt.path.resolve().is_relative_to(workspace.resolve())
    _git(wt.path, "config", "user.name", "Worker")
    _git(wt.path, "config", "user.email", "worker@example.com")
    (wt.path / "ext.py").write_text("EXT = 1\n", encoding="utf-8")
    _git(wt.path, "add", "ext.py")
    _git(wt.path, "commit", "-m", "ext commit")
    assert (await merge(origin_repo, task, repo=repo)).merged is True

    scheduler = Scheduler(repo, workspace)
    t_cold = task.viewed_at + WARM_WINDOW + timedelta(minutes=2)
    scheduler.tick(now=t_cold)

    assert stage(repo, repo.get(Task, task.id), t_cold) == "warm"
    assert dossier_state(repo, repo.get(Task, task.id)).reason == "warm_unmerged"
    blocked = [
        ev for ev in repo.events(conversation_id="chat")
        if ev.kind == "dossier.blocked" and ev.payload.get("task_id") == task.id
    ]
    assert blocked and "external_worktree" in blocked[-1].payload["hold_reasons"]
    assert wt.path.exists()
    assert list_trash(workspace) == []


async def test_manifest_write_failure_rolls_back_all_and_removes_empty_shell(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, _, run, _ = _make_completed_coding_task(repo, origin_repo, goal="atomic manifest rollback")
    wt = prepare(origin_repo, task, workspace=workspace)
    _git(wt.path, "config", "user.name", "Worker")
    _git(wt.path, "config", "user.email", "worker@example.com")
    (wt.path / "kept.py").write_text("KEEP = True\n", encoding="utf-8")
    _git(wt.path, "add", "kept.py")
    _git(wt.path, "commit", "-m", "kept")
    assert (await merge(origin_repo, task, repo=repo, workspace=workspace)).merged is True

    draft_file = workspace / "tasks" / task.id / "drafts" / run.id / "note.txt"
    draft_file.parent.mkdir(parents=True, exist_ok=True)
    draft_file.write_text("must stay intact\n", encoding="utf-8")

    orig_replace = os.replace

    def fail_manifest_replace(src, dst):
        if Path(dst).parent.name == ".manifest" and Path(dst).suffix == ".json":
            raise OSError("simulated disk full during manifest replace")
        return orig_replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_manifest_replace)

    scheduler = Scheduler(repo, workspace)
    t_cold = task.viewed_at + WARM_WINDOW + timedelta(minutes=2)
    scheduler.tick(now=t_cold)

    # All moves (drafts + git worktree) must roll back cleanly, leaving no manifestless trash entry.
    assert stage(repo, repo.get(Task, task.id), t_cold) == "warm"
    assert dossier_state(repo, repo.get(Task, task.id)).reason == "warm_unmerged"
    assert draft_file.read_text(encoding="utf-8") == "must stay intact\n"
    assert (wt.path / "kept.py").read_text(encoding="utf-8") == "KEEP = True\n"
    assert _git(wt.path, "status", "--porcelain").stdout.strip() == ""
    assert list_trash(workspace) == []
    trash_root = workspace / ".trash"
    if trash_root.exists():
        leftovers = [p for p in trash_root.iterdir() if p.name != ".manifest"]
        assert leftovers == []
    manifest_dir = trash_root / ".manifest"
    if manifest_dir.exists():
        assert list(manifest_dir.iterdir()) == []


async def test_restore_trash_preserves_working_git_status(repo: Repository, tmp_path: Path) -> None:
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, _, run, _ = _make_completed_coding_task(repo, origin_repo, goal="restore git status")
    wt = prepare(origin_repo, task, workspace=workspace)
    _git(wt.path, "config", "user.name", "Worker")
    _git(wt.path, "config", "user.email", "worker@example.com")
    (wt.path / "mod.py").write_text("MOD = 1\n", encoding="utf-8")
    _git(wt.path, "add", "mod.py")
    _git(wt.path, "commit", "-m", "add mod")
    assert (await merge(origin_repo, task, repo=repo, workspace=workspace)).merged is True

    scheduler = Scheduler(repo, workspace)
    t_cold = task.viewed_at + WARM_WINDOW + timedelta(minutes=2)
    scheduler.tick(now=t_cold)
    assert stage(repo, repo.get(Task, task.id), t_cold) == "cold"
    assert not wt.path.exists()

    # While in trash, git worktree list remains valid and points to the trash path (not pruned).
    entries = list_trash(workspace)
    assert len(entries) == 1
    entry_id = entries[0]["id"]
    wt_in_trash = workspace / ".trash" / entry_id / "tasks" / task.id / "worktree"
    assert _git(wt_in_trash, "status", "--porcelain").stdout.strip() == ""
    wt_list_in_trash = _git(origin_repo, "worktree", "list", "--porcelain").stdout
    assert "prunable" not in wt_list_in_trash

    # After restore_trash, wt.path is back and `git status` + `git worktree list` both work cleanly.
    restored = restore_trash(workspace, entry_id)
    assert f"tasks/{task.id}/worktree" in restored["restored"]
    assert (wt.path / "mod.py").read_text(encoding="utf-8") == "MOD = 1\n"
    assert _git(wt.path, "status", "--porcelain").stdout.strip() == ""
    wt_list_after = _git(origin_repo, "worktree", "list", "--porcelain").stdout
    assert "prunable" not in wt_list_after
    assert str(wt.path.resolve()).replace("\\", "/") in wt_list_after.replace("\\", "/")


async def test_unblock_does_not_bounce_back_to_hot(repo: Repository, tmp_path: Path) -> None:
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    # Case A: Completed task without viewed_at, archived via 24h quiet window, held in warm_unmerged, then merged.
    task = repo.add(Task(conversation_id="chat", goal="unviewed coding", kind="single_step", one_shot=True))
    brief = repo.add(Brief(
        task_id=task.id,
        version=1,
        goal="unviewed coding",
        permissions=Permissions(tools=["read_file", "write_file", "finish"]),
        budget=Budget(),
        context={"coding": {"repo_path": str(origin_repo), "base_branch": "main"}},
    ))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="running"))
    repo.finish_run(run.id, "delivered")
    res = repo.add(Result(task_id=task.id, run_id=run.id, summary="unviewed done", artifacts=[]))
    repo.update_task(task.id, status="completed")

    wt = prepare(origin_repo, task, workspace=workspace)
    _git(wt.path, "config", "user.name", "Worker")
    _git(wt.path, "config", "user.email", "worker@example.com")
    (wt.path / "feat.py").write_text("FEAT = 1\n", encoding="utf-8")
    _git(wt.path, "add", "feat.py")
    _git(wt.path, "commit", "-m", "feat")

    t_archive = res.created_at + ARCHIVE_AFTER + timedelta(minutes=5)
    assert archive_due(repo, t_archive) == [task.id]
    scheduler = Scheduler(repo, workspace)
    t_cold = t_archive + WARM_WINDOW + timedelta(minutes=5)
    scheduler.tick(now=t_cold)
    assert stage(repo, repo.get(Task, task.id), t_cold) == "warm"
    assert dossier_state(repo, repo.get(Task, task.id)).reason == "warm_unmerged"

    # Merge resolves the hold (emits dossier.unblocked + worktree.merged at utcnow()).
    t_unblock = t_cold + timedelta(seconds=10)
    assert (await merge(origin_repo, repo.get(Task, task.id), repo=repo, workspace=workspace)).merged is True
    # Must NOT bounce back to hot!
    assert stage(repo, repo.get(Task, task.id), t_unblock) == "cold"
    scheduler.tick(now=t_unblock)
    assert stage(repo, repo.get(Task, task.id), t_unblock) == "cold"
    assert repo.get(Task, task.id).archived_at is not None

    # Case B: persisted_stage == "warm_unmerged" inside WARM_WINDOW must return "warm" (not "hot") after unblock.
    task2, _, _, res2 = _make_completed_daily_task(repo, goal="early warm_unmerged")
    repo.update_task(task2.id, viewed_at=None, archived_at=None)
    t_warm = res2.created_at + HOT_WINDOW + timedelta(hours=1)
    repo.append_event("chat", "dossier.blocked", {"task_id": task2.id, "reason": "warm_unmerged"}, "core")
    repo.append_event(
        "chat",
        "dossier.stage",
        {"task_id": task2.id, "stage": "warm_unmerged", "previous_stage": "warm", "at": t_warm.isoformat()},
        "core",
    )
    repo.append_event("chat", "dossier.unblocked", {"task_id": task2.id, "reason": "warm_unmerged"}, "core")
    assert stage(repo, repo.get(Task, task2.id), t_warm + timedelta(minutes=5)) == "warm"


def test_cross_volume_exdev_holds(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, _, run, _ = _make_completed_daily_task(repo, goal="exdev task", artifacts=[])
    draft_file = workspace / "tasks" / task.id / "drafts" / run.id / "scratch.txt"
    draft_file.parent.mkdir(parents=True, exist_ok=True)
    draft_file.write_text("cross volume draft\n", encoding="utf-8")

    orig_replace = os.replace

    def raise_exdev(src, dst):
        if ".trash" in Path(dst).parts and Path(dst).parent.name != ".manifest":
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return orig_replace(src, dst)

    monkeypatch.setattr(os, "replace", raise_exdev)

    scheduler = Scheduler(repo, workspace)
    t_cold = task.viewed_at + WARM_WINDOW + timedelta(minutes=2)
    scheduler.tick(now=t_cold)

    assert stage(repo, repo.get(Task, task.id), t_cold) == "warm"
    assert dossier_state(repo, repo.get(Task, task.id)).reason == "warm_unmerged"
    blocked = [
        ev for ev in repo.events(conversation_id="chat")
        if ev.kind == "dossier.blocked" and ev.payload.get("task_id") == task.id
    ]
    assert blocked and "cross_device_exdev" in blocked[-1].payload["hold_reasons"]
    assert draft_file.read_text(encoding="utf-8") == "cross volume draft\n"
    assert list_trash(workspace) == []


def test_missing_target_branch_holds(repo: Repository, tmp_path: Path) -> None:
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task = repo.add(Task(conversation_id="chat", goal="missing target", kind="single_step", one_shot=True))
    brief = repo.add(Brief(
        task_id=task.id,
        version=1,
        goal="missing target",
        permissions=Permissions(tools=["read_file", "write_file", "finish"]),
        budget=Budget(),
        context={"coding": {"repo_path": str(origin_repo), "base_branch": "deleted-branch"}},
    ))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="running"))
    repo.finish_run(run.id, "delivered")
    res = repo.add(Result(task_id=task.id, run_id=run.id, summary="done", artifacts=[]))
    viewed_at = _next_utc(res.created_at)
    repo.update_task(task.id, status="completed", viewed_at=viewed_at)
    task = repo.get(Task, task.id)

    scheduler = Scheduler(repo, workspace)
    t_cold = task.viewed_at + WARM_WINDOW + timedelta(minutes=1)
    scheduler.tick(now=t_cold)

    assert stage(repo, repo.get(Task, task.id), t_cold) == "warm"
    assert dossier_state(repo, repo.get(Task, task.id)).reason == "warm_unmerged"
    blocked = [
        ev for ev in repo.events(conversation_id="chat")
        if ev.kind == "dossier.blocked" and ev.payload.get("task_id") == task.id
    ]
    assert blocked and "missing_target_branch" in blocked[-1].payload["hold_reasons"]


def test_evaluate_cold_teardown_checks_active_task_and_run(repo: Repository, tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    active_task = repo.add(Task(conversation_id="chat", goal="still running", kind="single_step", one_shot=True))
    brief = repo.add(Brief(task_id=active_task.id, version=1, goal="still running", context={}))
    repo.add(Run(task_id=active_task.id, brief_id=brief.id, status="running"))

    report = evaluate_cold_teardown(repo, active_task, workspace=workspace)
    assert report.hold is True
    assert "active_task" in report.reasons
    assert "active_run" in report.reasons

    # Completed task with a lingering pending/running run must also hold.
    repo.update_task(active_task.id, status="completed", viewed_at=utcnow())
    report2 = evaluate_cold_teardown(repo, repo.get(Task, active_task.id), workspace=workspace)
    assert report2.hold is True
    assert "active_run" in report2.reasons


def test_cold_teardown_archives_and_restores_snapshot_meta_sidecar(
    repo: Repository, tmp_path: Path,
) -> None:
    from lavender.router.security import purge_trash
    from lavender.tasks.snapshots import (
        SNAPSHOT_FORMAT_VERSION,
        _snapshot_version,
        draft_matches_snapshot,
        rollback_directory,
        set_readonly,
        snapshot_directory,
        snapshot_meta_path,
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, brief, run, _ = _make_completed_daily_task(
        repo,
        goal="sidecar cold lifecycle",
        artifacts=[],
    )
    # Second run whose snapshot dir was removed earlier, leaving an orphan sidecar.
    orphan_run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="running"))
    repo.finish_run(orphan_run.id, "failed")

    draft_dir = workspace / "tasks" / task.id / "drafts" / run.id
    draft_dir.mkdir(parents=True, exist_ok=True)
    app_file = draft_dir / "app.py"
    app_file.write_text("v1\n", encoding="utf-8")

    # Empty-of-attachments v2 snapshot: without its sidecar it would degrade to legacy v1
    # and silently ignore newly created attachments/ entries on compare/rollback.
    snapshot_dir = workspace / ".lavender" / "snapshots" / run.id
    snapshot_directory(draft_dir, snapshot_dir)
    repo.update_run(run.id, snapshot_ref=f".lavender/snapshots/{run.id}")
    # Include a read-only file inside the snapshot to verify purge_trash handles Windows ACL/attrs.
    set_readonly(snapshot_dir / "app.py")

    meta_file = snapshot_meta_path(snapshot_dir)
    assert meta_file.is_file()
    assert _snapshot_version(snapshot_dir) == SNAPSHOT_FORMAT_VERSION

    orphan_snap = workspace / ".lavender" / "snapshots" / orphan_run.id
    orphan_meta = snapshot_meta_path(orphan_snap)
    orphan_meta.write_text(json.dumps({"version": SNAPSHOT_FORMAT_VERSION}) + "\n", encoding="utf-8")

    scheduler = Scheduler(repo, workspace)
    t_cold = task.viewed_at + WARM_WINDOW + timedelta(minutes=2)
    scheduler.tick(now=t_cold)

    assert stage(repo, repo.get(Task, task.id), t_cold) == "cold"
    # Neither snapshot dir nor either sidecar may stay behind after cold teardown.
    assert not snapshot_dir.exists()
    assert not meta_file.exists()
    assert not orphan_meta.exists()

    entries = list_trash(workspace)
    assert len(entries) == 1
    manifest = entries[0]
    manifest_paths = {item["path"]: item for item in manifest["files"]}
    snap_rel = f".lavender/snapshots/{run.id}"
    meta_rel = f".lavender/snapshots/{run.id}.snapshot-meta.json"
    orphan_meta_rel = f".lavender/snapshots/{orphan_run.id}.snapshot-meta.json"
    assert snap_rel in manifest_paths and manifest_paths[snap_rel]["type"] == "dir"
    assert meta_rel in manifest_paths and manifest_paths[meta_rel]["type"] == "file"
    assert orphan_meta_rel in manifest_paths and manifest_paths[orphan_meta_rel]["type"] == "file"

    ledger = json.loads((workspace / "tasks" / task.id / "ledger.json").read_text(encoding="utf-8"))
    assert meta_rel in ledger["trashed_paths"]

    # Restore from trash and confirm restored snapshot preserves v2 semantics (not legacy v1).
    restored = restore_trash(workspace, manifest["id"])
    assert snap_rel in restored["restored"]
    assert meta_rel in restored["restored"]
    assert snapshot_dir.is_dir()
    assert meta_file.is_file()
    assert _snapshot_version(snapshot_dir) == SNAPSHOT_FORMAT_VERSION

    workdir = tmp_path / "verify_restore_v2"
    workdir.mkdir(parents=True)
    (workdir / "app.py").write_text("v1\n", encoding="utf-8")
    (workdir / "attachments").mkdir()
    (workdir / "attachments" / "unexpected.txt").write_text("dirty\n", encoding="utf-8")
    assert not draft_matches_snapshot(workdir, snapshot_dir)
    failed_dir = workdir / ".failed_runs" / "check"
    assert rollback_directory(workdir, snapshot_dir, failed_dir)
    assert not (workdir / "attachments").exists()
    assert (failed_dir / "attachments" / "unexpected.txt").is_file()

    # Re-archive into trash and purge -> no orphan sidecar remains anywhere.
    task2, _, run2, _ = _make_completed_daily_task(repo, goal="purge sidecar cleanup", artifacts=[])
    snap2 = workspace / ".lavender" / "snapshots" / run2.id
    snapshot_directory(workdir, snap2)
    set_readonly(snap2 / "app.py")
    meta2 = snapshot_meta_path(snap2)
    t_cold2 = task2.viewed_at + WARM_WINDOW + timedelta(minutes=2)
    scheduler.tick(now=t_cold2)
    assert not meta2.exists()
    trash_entries2 = list_trash(workspace)
    assert len(trash_entries2) == 1
    purged = purge_trash(workspace, 7, now=t_cold2.timestamp() + 10 * 86400)
    assert purged == [trash_entries2[0]["id"]]
    assert list_trash(workspace) == []
    assert sorted((workspace / ".lavender" / "snapshots").glob("*.snapshot-meta.json")) == sorted([meta_file, orphan_meta])


def test_cold_teardown_validates_sidecar_and_rolls_back_sidecar_on_exdev(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lavender.tasks.snapshots import snapshot_directory, snapshot_meta_path

    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    # 1. Hard-linked (unsafe) sidecar triggers validation hold before touching disk.
    task1, _, run1, _ = _make_completed_daily_task(repo, goal="unsafe sidecar", artifacts=[])
    src_dir = tmp_path / "src1"
    src_dir.mkdir()
    (src_dir / "a.txt").write_text("hello\n", encoding="utf-8")
    snap1 = workspace / ".lavender" / "snapshots" / run1.id
    snapshot_directory(src_dir, snap1)
    meta1 = snapshot_meta_path(snap1)
    extra_link = tmp_path / "sidecar_hardlink.json"
    os.link(meta1, extra_link)

    report = evaluate_cold_teardown(repo, task1, workspace=workspace)
    assert report.hold is True
    assert "unsafe_draft_path" in report.reasons

    # 2. EXDEV while moving sidecar rolls back the already-moved snapshot directory too.
    task2, _, run2, _ = _make_completed_daily_task(repo, goal="exdev sidecar", artifacts=[])
    snap2 = workspace / ".lavender" / "snapshots" / run2.id
    snapshot_directory(src_dir, snap2)
    meta2 = snapshot_meta_path(snap2)

    orig_replace = os.replace

    def fail_on_sidecar_replace(src, dst):
        if Path(src) == meta2 and ".trash" in Path(dst).parts:
            raise OSError(errno.EXDEV, "Invalid cross-device link on sidecar")
        return orig_replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_on_sidecar_replace)
    scheduler = Scheduler(repo, workspace)
    t_cold = task2.viewed_at + WARM_WINDOW + timedelta(minutes=2)
    scheduler.tick(now=t_cold)

    assert stage(repo, repo.get(Task, task2.id), t_cold) == "warm"
    assert snap2.is_dir() and (snap2 / "a.txt").is_file()
    assert meta2.is_file()
    assert list_trash(workspace) == []


def test_restore_trash_collision_keeps_snapshot_sidecar_paired(
    repo: Repository, tmp_path: Path,
) -> None:
    from lavender.tasks.snapshots import SNAPSHOT_FORMAT_VERSION, _snapshot_version, snapshot_directory, snapshot_meta_path

    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, _, run, _ = _make_completed_daily_task(repo, goal="restore collision sidecar", artifacts=[])
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "note.txt").write_text("v1\n", encoding="utf-8")
    snap = workspace / ".lavender" / "snapshots" / run.id
    snapshot_directory(src_dir, snap)
    meta = snapshot_meta_path(snap)

    scheduler = Scheduler(repo, workspace)
    scheduler.tick(now=task.viewed_at + WARM_WINDOW + timedelta(minutes=2))
    entry_id = list_trash(workspace)[0]["id"]

    # Create a colliding directory at the original snapshot path before restoring.
    snap.mkdir(parents=True, exist_ok=True)
    restored = restore_trash(workspace, entry_id)

    restored_snap_rels = [
        r for r in restored["restored"]
        if r.startswith(f".lavender/snapshots/{run.id}.restored-") and not r.endswith(".snapshot-meta.json")
    ]
    assert len(restored_snap_rels) == 1
    restored_snap = workspace / restored_snap_rels[0]
    assert restored_snap.is_dir()
    assert snapshot_meta_path(restored_snap).is_file()
    assert _snapshot_version(restored_snap) == SNAPSHOT_FORMAT_VERSION
    assert not meta.exists()


def test_restore_trash_sidecar_only_collision_picks_mutually_free_pair(
    repo: Repository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lavender.router import security as sec
    from lavender.tasks.snapshots import (
        SNAPSHOT_FORMAT_VERSION,
        _snapshot_version,
        snapshot_directory,
        snapshot_meta_path,
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, _, run, _ = _make_completed_daily_task(repo, goal="sidecar-only collision", artifacts=[])
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "note.txt").write_text("v1\n", encoding="utf-8")
    snap = workspace / ".lavender" / "snapshots" / run.id
    snapshot_directory(src_dir, snap)
    meta = snapshot_meta_path(snap)

    scheduler = Scheduler(repo, workspace)
    scheduler.tick(now=task.viewed_at + WARM_WINDOW + timedelta(minutes=2))
    entries = list_trash(workspace)
    assert len(entries) == 1
    manifest = entries[0]
    meta_rel = f".lavender/snapshots/{run.id}.snapshot-meta.json"
    snap_rel = f".lavender/snapshots/{run.id}"
    meta_entry = next(item for item in manifest["files"] if item["path"] == meta_rel)
    assert meta_entry["kind"] == sec.SNAPSHOT_META_KIND
    assert meta_entry["snapshot_path"] == snap_rel

    # Only the sidecar path collides (snapshot directory path itself is free).
    meta.parent.mkdir(parents=True, exist_ok=True)
    meta.write_text('{"sentinel": true}\n', encoding="utf-8")
    # Also occupy the first `.restored-<stamp>` sidecar candidate to test multi-step paired avoidance.
    fixed_stamp = "20261127-120000-000000"
    monkeypatch.setattr(sec, "_stamp", lambda: fixed_stamp)
    first_meta_collision = snap.with_name(f"{snap.name}.restored-{fixed_stamp}.snapshot-meta.json")
    first_meta_collision.write_text('{"sentinel2": true}\n', encoding="utf-8")

    restored = restore_trash(workspace, manifest["id"])
    # Original snapshot path must NOT be used because its sidecar slot was occupied.
    assert not snap.exists()
    assert meta.read_text(encoding="utf-8") == '{"sentinel": true}\n'
    assert first_meta_collision.read_text(encoding="utf-8") == '{"sentinel2": true}\n'

    expected_snap_rel = f".lavender/snapshots/{run.id}.restored-{fixed_stamp}-1"
    expected_meta_rel = f"{expected_snap_rel}.snapshot-meta.json"
    assert expected_snap_rel in restored["restored"]
    assert expected_meta_rel in restored["restored"]
    restored_snap = workspace / expected_snap_rel
    assert restored_snap.is_dir()
    assert (restored_snap / "note.txt").read_text(encoding="utf-8") == "v1\n"
    assert snapshot_meta_path(restored_snap).is_file()
    assert _snapshot_version(restored_snap) == SNAPSHOT_FORMAT_VERSION


def test_cold_teardown_collects_non_run_id_snapshot_ref_and_sidecar(
    repo: Repository, tmp_path: Path,
) -> None:
    from lavender.router import security as sec
    from lavender.tasks.lifecycle import _normalize_snapshot_ref
    from lavender.tasks.snapshots import (
        SNAPSHOT_FORMAT_VERSION,
        _snapshot_version,
        snapshot_directory,
        snapshot_meta_path,
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    # Verify normalization helper handles leading `./`, backslashes, trailing slashes, and rejects escapes.
    assert _normalize_snapshot_ref(".lavender/snapshots/custom-a") == ("snapshots", "custom-a")
    assert _normalize_snapshot_ref("./.lavender/snapshots/custom-b") == ("snapshots", "custom-b")
    assert _normalize_snapshot_ref(".\\.lavender\\snapshots\\custom-c\\") == ("snapshots", "custom-c")
    assert _normalize_snapshot_ref(".lavender/shared_snapshots/shared-a") == ("shared_snapshots", "shared-a")
    for bad in (
        "",
        "../outside",
        "/.lavender/snapshots/abs",
        "C:\\.lavender\\snapshots\\drive",
        ".lavender/snapshots/../escape",
        ".lavender/snapshots/nested/extra",
        "lavender/snapshots/missing-dot",
    ):
        assert _normalize_snapshot_ref(bad) is None

    task, brief, run1, _ = _make_completed_daily_task(repo, goal="custom snapshot_ref", artifacts=[])
    run2 = repo.add(Run(task_id=task.id, brief_id=brief.id, status="running"))
    repo.finish_run(run2.id, "delivered")
    run3 = repo.add(Run(task_id=task.id, brief_id=brief.id, status="running"))
    repo.finish_run(run3.id, "delivered")
    viewed_at = _next_utc(run3.created_at)
    repo.update_task(task.id, viewed_at=viewed_at)
    task = repo.get(Task, task.id)

    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "data.txt").write_text("payload\n", encoding="utf-8")

    snap1 = workspace / ".lavender" / "snapshots" / "custom-snap-1"
    snap2 = workspace / ".lavender" / "snapshots" / "dot-prefix-2"
    snap3 = workspace / ".lavender" / "shared_snapshots" / "custom-shared-3"
    for snap in (snap1, snap2, snap3):
        snapshot_directory(src_dir, snap)

    repo.update_run(run1.id, snapshot_ref=".lavender/snapshots/custom-snap-1")
    repo.update_run(run2.id, snapshot_ref="./.lavender/snapshots/dot-prefix-2")
    repo.update_run(run3.id, snapshot_ref=".\\.lavender\\shared_snapshots\\custom-shared-3")

    scheduler = Scheduler(repo, workspace)
    t_cold = task.viewed_at + WARM_WINDOW + timedelta(minutes=2)
    scheduler.tick(now=t_cold)

    assert stage(repo, repo.get(Task, task.id), t_cold) == "cold"
    for snap in (snap1, snap2, snap3):
        assert not snap.exists()
        assert not snapshot_meta_path(snap).exists()

    entries = list_trash(workspace)
    assert len(entries) == 1
    manifest = entries[0]
    by_path = {item["path"]: item for item in manifest["files"]}
    expected_snaps = [
        ".lavender/snapshots/custom-snap-1",
        ".lavender/snapshots/dot-prefix-2",
        ".lavender/shared_snapshots/custom-shared-3",
    ]
    for srel in expected_snaps:
        mrel = f"{srel}.snapshot-meta.json"
        assert srel in by_path and by_path[srel]["type"] == "dir"
        assert mrel in by_path and by_path[mrel]["type"] == "file"
        assert by_path[mrel]["kind"] == sec.SNAPSHOT_META_KIND
        assert by_path[mrel]["snapshot_path"] == srel

    restored = restore_trash(workspace, manifest["id"])
    for srel in expected_snaps:
        assert srel in restored["restored"]
        assert f"{srel}.snapshot-meta.json" in restored["restored"]
        assert _snapshot_version(workspace / srel) == SNAPSHOT_FORMAT_VERSION



