"""Tests for coding dossier git worktrees, repo:<path> lock serialization, and W4g coordination (W4h)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import textwrap

import pytest

from lavender.model import FakeModelClient
from lavender.models import Brief, Budget, Handle, Permissions, Run, Task
from lavender.router import Router
from lavender.router.handles import ResourceLocks
from lavender.router.tools import Tool, resource_key
from lavender.tasks.dossier import DossierCell, dossier_state
from lavender.tasks.worker_runner import WorkerRunner, promote
from lavender.tasks.worktree import (
    WorktreeError,
    branch_name,
    merge,
    prepare,
    repo_resource_key,
    validate_task_id,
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
    (path / "app.py").write_text("line1 = 'base'\nline2 = 'shared'\n", encoding="utf-8")
    (path / "README.md").write_text("# Temp Repo\n", encoding="utf-8")
    _git(path, "add", "app.py", "README.md")
    _git(path, "commit", "-m", "initial commit")
    return path


def _make_coding_task(
    repo,
    repo_path: Path,
    *,
    goal: str = "coding task",
    verify: list[list[str]] | None = None,
    worktree_dir: str | None = None,
    base_branch: str | None = None,
    auto_merge: bool = False,
) -> tuple[Task, Brief, Run]:
    task = repo.add(Task(conversation_id="chat", goal=goal, kind="single_step", one_shot=True))
    coding_ctx: dict = {"repo_path": str(repo_path)}
    if worktree_dir is not None:
        coding_ctx["worktree_dir"] = worktree_dir
    if base_branch is not None:
        coding_ctx["base_branch"] = base_branch
    if auto_merge:
        coding_ctx["auto_merge"] = True
    brief = repo.add(Brief(
        task_id=task.id,
        version=1,
        goal=goal,
        verify=verify or [],
        permissions=Permissions(tools=["read_file", "write_file", "list_dir", "finish"]),
        budget=Budget(),
        context={"coding": coding_ctx},
    ))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    return task, brief, run


async def test_two_dossiers_two_worktrees(repo, tmp_path):
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task_a, _, _ = _make_coding_task(repo, origin_repo, goal="feature alpha")
    task_b, _, _ = _make_coding_task(repo, origin_repo, goal="feature beta")

    wt_a = prepare(origin_repo, task_a, workspace=workspace)
    wt_b = prepare(origin_repo, task_b, workspace=workspace)

    # Idempotent re-prepare returns the same validated worktree and branch.
    wt_a_again = prepare(origin_repo, task_a, workspace=workspace)
    assert wt_a_again.path.resolve() == wt_a.path.resolve()
    assert wt_a.branch == f"lavender/{task_a.id}"
    assert wt_b.branch == f"lavender/{task_b.id}"
    assert wt_a.path.resolve() != wt_b.path.resolve()
    assert wt_a.path.resolve() != origin_repo.resolve()
    assert wt_b.path.resolve() != origin_repo.resolve()
    assert not wt_a.path.resolve().is_relative_to(origin_repo.resolve())
    assert not wt_b.path.resolve().is_relative_to(origin_repo.resolve())

    # Registered in the temp git repo under separate lavender/<task_id> branches.
    listed = _git(origin_repo, "worktree", "list", "--porcelain").stdout
    assert f"refs/heads/{branch_name(task_a)}" in listed
    assert f"refs/heads/{branch_name(task_b)}" in listed

    # Isolated edits in each worktree never leak to the other worktree or main checkout.
    (wt_a / "alpha.py").write_text("ALPHA = 1\n", encoding="utf-8")
    _git(wt_a.path, "add", "alpha.py")
    _git(wt_a.path, "commit", "-m", "add alpha")

    (wt_b / "beta.py").write_text("BETA = 2\n", encoding="utf-8")
    _git(wt_b.path, "add", "beta.py")
    _git(wt_b.path, "commit", "-m", "add beta")

    assert not (wt_a / "beta.py").exists()
    assert not (wt_b / "alpha.py").exists()
    assert not (origin_repo / "alpha.py").exists()
    assert not (origin_repo / "beta.py").exists()

    res_a = await merge(origin_repo, task_a, repo=repo, workspace=workspace)
    res_b = await merge(origin_repo, task_b, repo=repo, workspace=workspace)
    assert res_a.merged and res_b.merged
    assert (origin_repo / "alpha.py").read_text(encoding="utf-8") == "ALPHA = 1\n"
    assert (origin_repo / "beta.py").read_text(encoding="utf-8") == "BETA = 2\n"


async def test_merge_serialized_by_lock(repo, tmp_path, monkeypatch):
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task_a, _, _ = _make_coding_task(repo, origin_repo, goal="first merge")
    task_b, _, _ = _make_coding_task(repo, origin_repo, goal="second merge")

    wt_a = prepare(origin_repo, task_a, workspace=workspace)
    wt_b = prepare(origin_repo, task_b, workspace=workspace)

    (wt_a / "mod_a.py").write_text("A = True\n", encoding="utf-8")
    _git(wt_a.path, "add", "mod_a.py")
    _git(wt_a.path, "commit", "-m", "mod a")

    (wt_b / "mod_b.py").write_text("B = True\n", encoding="utf-8")
    _git(wt_b.path, "add", "mod_b.py")
    _git(wt_b.path, "commit", "-m", "mod b")

    router = Router(repo, FakeModelClient([]), workspace=workspace)

    # Part 1: Concurrent merge() calls serialize strictly on repo:<path> via HandleManager.
    import lavender.tasks.worktree as wt_mod
    real_verify = wt_mod._run_verify_readonly
    active_inside = 0
    max_concurrent = 0
    timeline: list[str] = []
    first_entered = asyncio.Event()

    async def tracked_verify(
        commands,
        workdir,
        *,
        repo_root,
        commit_sha=None,
        workspace=None,
        timeout_s=60,
    ):
        nonlocal active_inside, max_concurrent
        active_inside += 1
        max_concurrent = max(max_concurrent, active_inside)
        timeline.append(f"enter:{Path(workdir).parent.name}")
        first_entered.set()
        try:
            await asyncio.sleep(0.08)
            return await real_verify(
                commands,
                workdir,
                repo_root=repo_root,
                commit_sha=commit_sha,
                workspace=workspace,
                timeout_s=timeout_s,
            )
        finally:
            timeline.append(f"exit:{Path(workdir).parent.name}")
            active_inside -= 1

    monkeypatch.setattr(wt_mod, "_run_verify_readonly", tracked_verify)

    t1 = asyncio.create_task(merge(origin_repo, task_a, repo=repo, workspace=workspace, handles=router.handles))
    await first_entered.wait()
    t2 = asyncio.create_task(merge(origin_repo, task_b, repo=repo, workspace=workspace, handles=router.handles))
    res_a, res_b = await asyncio.gather(t1, t2)

    assert res_a.merged and res_b.merged
    assert max_concurrent == 1
    assert timeline == [
        f"enter:{task_a.id}",
        f"exit:{task_a.id}",
        f"enter:{task_b.id}",
        f"exit:{task_b.id}",
    ]

    # Part 2: Interoperability with Router Handles holding repo:<path>.
    monkeypatch.setattr(wt_mod, "_run_verify_readonly", real_verify)
    task_c, _, _ = _make_coding_task(repo, origin_repo, goal="third merge after handle")
    wt_c = prepare(origin_repo, task_c, workspace=workspace)
    (wt_c / "mod_c.py").write_text("C = True\n", encoding="utf-8")
    _git(wt_c.path, "add", "mod_c.py")
    _git(wt_c.path, "commit", "-m", "mod c")

    handle_started = asyncio.Event()
    release_handle = asyncio.Event()
    events_log: list[str] = []

    async def hold_repo_tool(context, arguments):
        events_log.append("handle_start")
        handle_started.set()
        await release_handle.wait()
        events_log.append("handle_end")
        return "held"

    lock_key = repo_resource_key(origin_repo, workspace=workspace)
    assert lock_key == resource_key(f"repo:{origin_repo}", workspace)
    router.tools["hold_repo"] = Tool(
        name="hold_repo",
        description="Hold repo resource lock",
        parameters={"type": "object", "properties": {}},
        execute=hold_repo_tool,
        resources=lambda _args: [f"repo:{origin_repo}"],
    )
    handle = Handle(
        conversation_id="chat",
        tool_name="hold_repo",
        arguments={},
        resource_keys=[lock_key],
    )
    router.handles.submit(handle)
    await handle_started.wait()

    merge_task = asyncio.create_task(
        merge(origin_repo, task_c, repo=repo, workspace=workspace, handles=router.handles),
    )
    await asyncio.sleep(0.05)
    assert not merge_task.done()
    assert not (origin_repo / "mod_c.py").exists()

    release_handle.set()
    res_c = await asyncio.wait_for(merge_task, 10)
    await router.handles.close()
    assert res_c.merged
    assert (origin_repo / "mod_c.py").exists()
    assert events_log == ["handle_start", "handle_end"]


async def test_conflict_blocks_not_forces(repo, tmp_path):
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task_a, _, _ = _make_coding_task(repo, origin_repo, goal="edit app line 1 A")
    task_b, _, _ = _make_coding_task(repo, origin_repo, goal="edit app line 1 B")

    wt_a = prepare(origin_repo, task_a, workspace=workspace)
    wt_b = prepare(origin_repo, task_b, workspace=workspace)

    (wt_a / "app.py").write_text("line1 = 'from-task-a'\nline2 = 'shared'\n", encoding="utf-8")
    _git(wt_a.path, "add", "app.py")
    _git(wt_a.path, "commit", "-m", "task a edits app.py")

    (wt_b / "app.py").write_text("line1 = 'from-task-b'\nline2 = 'shared'\n", encoding="utf-8")
    _git(wt_b.path, "add", "app.py")
    _git(wt_b.path, "commit", "-m", "task b edits app.py")
    b_sha_before = _git(origin_repo, "rev-parse", f"refs/heads/{wt_b.branch}").stdout.strip()

    first = await merge(origin_repo, task_a, repo=repo, workspace=workspace)
    assert first.merged
    main_sha_after_a = _git(origin_repo, "rev-parse", "HEAD").stdout.strip()

    second = await merge(origin_repo, task_b, repo=repo, workspace=workspace)
    assert second.merged is False
    assert second.conflict is True
    assert second.blocked is True
    assert second.reason == "merge_conflict"
    assert "app.py" in second.conflicts
    assert second.question and "app.py" in second.question

    # Never force, never rebase, never push; main repo left completely clean without MERGE_HEAD.
    assert _git(origin_repo, "rev-parse", "HEAD").stdout.strip() == main_sha_after_a
    assert _git(origin_repo, "rev-parse", f"refs/heads/{wt_b.branch}").stdout.strip() == b_sha_before
    assert not (origin_repo / ".git" / "MERGE_HEAD").exists()
    assert _git(origin_repo, "status", "--porcelain").stdout.strip() == ""
    assert (origin_repo / "app.py").read_text(encoding="utf-8").startswith("line1 = 'from-task-a'")
    assert wt_b.path.is_dir()

    # Dossier state is blocked with question; task is waiting_user; events emitted with core trust.
    assert repo.get(Task, task_b.id).status == "waiting_user"
    cell = dossier_state(repo, task_b)
    assert cell == DossierCell(state="blocked", reason="merge_conflict", question=second.question)
    events = repo.events(conversation_id=task_b.conversation_id)
    assert any(
        e.kind == "dossier.blocked"
        and e.trust == "core"
        and e.payload.get("task_id") == task_b.id
        and e.payload.get("reason") == "merge_conflict"
        and e.payload.get("question") == second.question
        for e in events
    )
    assert any(
        e.kind == "card.inserted"
        and e.trust == "core"
        and e.payload.get("kind") == "task_blocked"
        and e.payload.get("task_id") == task_b.id
        and e.payload.get("question") == second.question
        for e in events
    )


async def test_verify_before_merge(repo, tmp_path):
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    # Commit a failing check script and an initially passing one in main repo.
    (origin_repo / "check.py").write_text(
        "import pathlib, sys\n"
        "sys.exit(0 if 'good' in pathlib.Path('app.py').read_text(encoding='utf-8') else 1)\n",
        encoding="utf-8",
    )
    (origin_repo / "mutating_check.py").write_text(
        "import pathlib\n"
        "pathlib.Path('side_effect.txt').write_text('mutated during verify', encoding='utf-8')\n",
        encoding="utf-8",
    )
    _git(origin_repo, "add", "check.py", "mutating_check.py")
    _git(origin_repo, "commit", "-m", "add verify scripts")
    main_sha = _git(origin_repo, "rev-parse", "HEAD").stdout.strip()

    # Case 1: Failing verify prevents git merge.
    task, _, _ = _make_coding_task(repo, origin_repo, goal="fix app", verify=[["check.py"]])
    wt = prepare(origin_repo, task, workspace=workspace)
    (wt / "app.py").write_text("line1 = 'broken'\n", encoding="utf-8")
    _git(wt.path, "add", "app.py")
    _git(wt.path, "commit", "-m", "broken change")

    failed_res = await merge(origin_repo, task, repo=repo, workspace=workspace)
    assert failed_res.merged is False
    assert failed_res.verify_passed is False
    assert "verify failed" in (failed_res.reason or "")
    assert _git(origin_repo, "rev-parse", "HEAD").stdout.strip() == main_sha
    assert "broken" not in (origin_repo / "app.py").read_text(encoding="utf-8")
    assert any(
        e.kind == "worktree.verify_failed"
        and e.trust == "core"
        and e.payload.get("task_id") == task.id
        for e in repo.events(conversation_id=task.conversation_id)
    )

    # Case 2: Non-read-only verify (mutates files) is rejected before merging.
    (wt / "app.py").write_text("line1 = 'good'\n", encoding="utf-8")
    _git(wt.path, "add", "app.py")
    _git(wt.path, "commit", "-m", "fix app")

    mut_res = await merge(origin_repo, task, repo=repo, workspace=workspace, verify=[["mutating_check.py"]])
    assert mut_res.merged is False
    assert mut_res.verify_passed is False
    assert mut_res.blocked is True
    assert "read-only" in (mut_res.reason or "")
    assert _git(origin_repo, "rev-parse", "HEAD").stdout.strip() == main_sha
    assert not (wt.path / "side_effect.txt").exists()
    assert not (origin_repo / "side_effect.txt").exists()
    assert dossier_state(repo, task).state == "blocked"

    # Case 3: Passing read-only verify unblocks and merges cleanly.
    ok_res = await merge(origin_repo, task, repo=repo, workspace=workspace, verify=[["check.py"]])
    assert ok_res.merged is True
    assert ok_res.verify_passed is True
    assert _git(origin_repo, "rev-parse", "HEAD").stdout.strip() != main_sha
    assert "good" in (origin_repo / "app.py").read_text(encoding="utf-8")
    assert dossier_state(repo, task).state == "waiting"


async def test_coding_worker_runner_worktree_and_shared_coordination(repo, tmp_path):
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    # Seed an accepted artifact into task shared/ from a prior delivered Run,
    # then run a coding Run whose workdir must be its git worktree while shared/
    # stays read-only and promotion accepts artifacts from the worktree.
    coding_worker = tmp_path / "coding_worker.py"
    coding_worker.write_text(textwrap.dedent("""
    import json, pathlib, sys
    ticket = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
    cwd = pathlib.Path.cwd()
    # Confirm we are running in the git worktree, not task root or drafts/.
    assert (cwd / ".git").is_file()
    assert ticket["context"]["coding"]["branch"].startswith("lavender/")
    shared_path = cwd / ticket["context"]["shared"]["path"]
    assert (shared_path / "spec.txt").read_text(encoding="utf-8") == "read-only-spec"
    pathlib.Path("app.py").write_text("line1 = 'worker-updated'\\n", encoding="utf-8")
    pathlib.Path("summary.md").write_text("implemented update\\n", encoding="utf-8")
    print(json.dumps({
        "type": "report",
        "status": "delivered",
        "summary": "updated app",
        "artifacts": ["app.py", "summary.md"],
    }), flush=True)
    """), encoding="utf-8")

    task, brief1, run1 = _make_coding_task(repo, origin_repo, goal="seed spec")
    seed_worker = tmp_path / "seed_worker.py"
    seed_worker.write_text(textwrap.dedent("""
    import json, pathlib
    pathlib.Path("spec.txt").write_text("read-only-spec", encoding="utf-8")
    print(json.dumps({
        "type": "report", "status": "delivered", "summary": "seeded", "artifacts": ["spec.txt"],
    }), flush=True)
    """), encoding="utf-8")
    # Promote spec.txt via a plain Run first, then switch brief to coding dossier.
    plain_task = repo.add(Task(conversation_id="chat", goal="coding with shared", kind="single_step", one_shot=True))
    plain_brief = repo.add(Brief(
        task_id=plain_task.id, version=1, goal="seed",
        permissions=Permissions(tools=["read_file", "write_file", "finish"]),
        budget=Budget(), context={},
    ))
    run_seed = repo.add(Run(task_id=plain_task.id, brief_id=plain_brief.id, status="pending"))
    res_seed = await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(seed_worker)]).run(run_seed), 15,
    )
    assert res_seed.status == "delivered"
    shared_spec = workspace / "tasks" / plain_task.id / "shared" / "spec.txt"
    assert shared_spec.read_text(encoding="utf-8") == "read-only-spec"
    assert stat.S_IMODE(shared_spec.stat().st_mode) & 0o222 == 0

    # Brief v2 configures coding worktree for the same task; W4g shared/ stays read-only & mounts cleanly.
    coding_brief = repo.add(Brief(
        task_id=plain_task.id,
        version=2,
        goal="update code in worktree",
        permissions=Permissions(tools=["read_file", "write_file", "finish"]),
        budget=Budget(),
        context={"coding": {"repo_path": str(origin_repo)}},
    ))
    run_code = repo.add(Run(task_id=plain_task.id, brief_id=coding_brief.id, status="pending"))
    runner = WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(coding_worker)])
    finished_code = await asyncio.wait_for(runner.run(run_code), 15)
    assert finished_code.status == "delivered"

    wt_path = workspace / "tasks" / plain_task.id / "worktree"
    assert (wt_path / ".git").is_file()
    assert (wt_path / "app.py").read_text(encoding="utf-8") == "line1 = 'worker-updated'\n"
    # Unmerged worktree change stays out of main repo until merge(), and spec.txt did NOT leak into worktree.
    assert "worker-updated" not in (origin_repo / "app.py").read_text(encoding="utf-8")
    assert not (wt_path / "spec.txt").exists()
    # Promoted artifacts from coding worktree land in read-only shared/.
    promoted_summary = workspace / "tasks" / plain_task.id / "shared" / "summary.md"
    assert promoted_summary.read_text(encoding="utf-8") == "implemented update\n"
    assert stat.S_IMODE(promoted_summary.stat().st_mode) & 0o222 == 0

    # Refusing .git promotion and spoofed source_dir.
    with pytest.raises(ValueError, match="git metadata"):
        promote(repo, workspace, plain_task, finished_code, [".git"])
    forged_dir = workspace / "tasks" / plain_task.id / "drafts" / run_code.id
    forged_dir.mkdir(parents=True, exist_ok=True)
    (forged_dir / "summary.md").write_text("forged", encoding="utf-8")
    with pytest.raises(ValueError, match="authoritative git worktree"):
        promote(repo, workspace, plain_task, finished_code, ["summary.md"], source_dir=forged_dir)

    # Worker tampering with shared/ fails and restores shared/, while failing Run preserves .git in worktree!
    tamper_worker = tmp_path / "tamper_worker.py"
    tamper_worker.write_text(textwrap.dedent("""
    import json, os, pathlib, stat, sys
    ticket = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
    pathlib.Path("app.py").write_text("dirty-should-rollback\\n", encoding="utf-8")
    shared_file = pathlib.Path(ticket["context"]["shared"]["path"]) / "spec.txt"
    os.chmod(shared_file, stat.S_IWRITE | stat.S_IREAD)
    shared_file.write_text("tampered", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "ok", "artifacts": []}), flush=True)
    """), encoding="utf-8")
    run_tamper = repo.add(Run(task_id=plain_task.id, brief_id=coding_brief.id, status="pending"))
    failed_tamper = await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(tamper_worker)]).run(run_tamper), 15,
    )
    assert failed_tamper.status == "failed"
    assert shared_spec.read_text(encoding="utf-8") == "read-only-spec"
    assert (wt_path / ".git").is_file()
    assert (wt_path / "app.py").read_text(encoding="utf-8") == "line1 = 'worker-updated'\n"


def test_path_safety_rejects_links_and_traversal(repo, tmp_path):
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    task, _, _ = _make_coding_task(repo, origin_repo, goal="safety checks")

    # Path traversal and ADS/drive-relative/overlap checks.
    with pytest.raises(WorktreeError):
        prepare(tmp_path / "repo" / ".." / "repo", task, workspace=workspace)
    with pytest.raises(WorktreeError):
        prepare("repo:stream", task, workspace=workspace)
    with pytest.raises(ValueError):
        prepare(origin_repo, task, workspace=workspace, worktree_dir="../escape")
    with pytest.raises(ValueError, match="outside task boundary"):
        prepare(origin_repo, task, workspace=workspace, worktree_dir=origin_repo / "nested_wt")
    with pytest.raises(WorktreeError, match="overlap git repository"):
        prepare(origin_repo, task, worktree_dir=origin_repo / "nested_wt")

    # Symlink / Windows junction checks (reusing snapshots.py link/reparse detection).
    link_repo = tmp_path / "repo_link"
    created_link = False
    if os.name == "nt":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_repo), str(origin_repo)],
            capture_output=True, text=True,
        )
        created_link = proc.returncode == 0
    else:
        try:
            link_repo.symlink_to(origin_repo, target_is_directory=True)
            created_link = True
        except OSError:
            created_link = False
    if created_link:
        with pytest.raises(WorktreeError):
            prepare(link_repo, task, workspace=workspace)
        target_parent = workspace / "tasks" / task.id
        target_parent.mkdir(parents=True, exist_ok=True)
        outside = tmp_path / "outside_dir"
        outside.mkdir(parents=True, exist_ok=True)
        wt_link = target_parent / "worktree"
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(wt_link), str(outside)], check=True, capture_output=True)
        else:
            wt_link.symlink_to(outside, target_is_directory=True)
        with pytest.raises(ValueError, match="link/reparse"):
            prepare(origin_repo, task, workspace=workspace)


async def test_verify_side_effects_file_empty_dir_and_git_commit_blocked(repo, tmp_path):
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    (origin_repo / "v_write.py").write_text(
        "import pathlib\npathlib.Path('leaked.txt').write_text('bad', encoding='utf-8')\n",
        encoding="utf-8",
    )
    (origin_repo / "v_emptydir.py").write_text(
        "import pathlib\npathlib.Path('empty_side_effect_dir').mkdir()\n",
        encoding="utf-8",
    )
    (origin_repo / "v_git_commit.py").write_text(
        "import subprocess\n"
        "subprocess.run(['git', '-c', 'user.name=Verify', '-c', 'user.email=v@localhost', "
        "'commit', '--allow-empty', '-m', 'verify commit'], check=True)\n",
        encoding="utf-8",
    )
    (origin_repo / "v_ok.py").write_text("print('clean')\n", encoding="utf-8")
    _git(origin_repo, "add", "v_write.py", "v_emptydir.py", "v_git_commit.py", "v_ok.py")
    _git(origin_repo, "commit", "-m", "add side effect checks")

    task, _, _ = _make_coding_task(repo, origin_repo, goal="isolated verify checks")
    wt = prepare(origin_repo, task, workspace=workspace)
    (wt / "feature.py").write_text("FEATURE = 1\n", encoding="utf-8")
    _git(wt.path, "add", "feature.py")
    _git(wt.path, "commit", "-m", "add feature")

    head_before = _git(origin_repo, "rev-parse", "HEAD").stdout.strip()
    branch_before = _git(origin_repo, "rev-parse", f"refs/heads/{wt.branch}").stdout.strip()
    wt_list_before = _git(origin_repo, "worktree", "list", "--porcelain").stdout

    for script in ("v_write.py", "v_emptydir.py", "v_git_commit.py"):
        res = await merge(origin_repo, task, repo=repo, workspace=workspace, verify=[[script]])
        assert res.merged is False
        assert res.verify_passed is False
        assert res.blocked is True
        assert dossier_state(repo, task).state == "blocked"
        assert dossier_state(repo, task).reason == "verify_side_effect"
        assert _git(origin_repo, "status", "--porcelain").stdout.strip() == ""
        assert _git(origin_repo, "rev-parse", "HEAD").stdout.strip() == head_before
        assert _git(origin_repo, "rev-parse", f"refs/heads/{wt.branch}").stdout.strip() == branch_before
        assert _git(origin_repo, "worktree", "list", "--porcelain").stdout == wt_list_before
        assert not (wt.path / "leaked.txt").exists()
        assert not (wt.path / "empty_side_effect_dir").exists()
        assert not (origin_repo / "leaked.txt").exists()
        assert not (origin_repo / "empty_side_effect_dir").exists()

    ok_res = await merge(origin_repo, task, repo=repo, workspace=workspace, verify=[["v_ok.py"]])
    assert ok_res.merged is True
    assert ok_res.verify_passed is True
    assert dossier_state(repo, task).state == "waiting"
    assert (origin_repo / "feature.py").read_text(encoding="utf-8") == "FEATURE = 1\n"


async def test_verify_timeout_checks_side_effects_and_keeps_repo_clean(repo, tmp_path):
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    ready_marker = tmp_path / "dirty_timeout.ready"
    (origin_repo / "v_clean_timeout.py").write_text(
        "import time\ntime.sleep(30)\n", encoding="utf-8",
    )
    (origin_repo / "v_dirty_timeout.py").write_text(
        "import os, pathlib, time\n"
        "pathlib.Path('timeout_empty_dir').mkdir()\n"
        "with open('timeout_file.txt', 'w', encoding='utf-8') as handle:\n"
        "    handle.write('partial')\n"
        "    handle.flush()\n"
        "    os.fsync(handle.fileno())\n"
        f"with open({str(ready_marker)!r}, 'w', encoding='utf-8') as marker:\n"
        "    marker.write('ready')\n"
        "    marker.flush()\n"
        "    os.fsync(marker.fileno())\n"
        "time.sleep(30)\n",
        encoding="utf-8",
    )
    _git(origin_repo, "add", "v_clean_timeout.py", "v_dirty_timeout.py")
    _git(origin_repo, "commit", "-m", "add timeout checks")

    task, _, _ = _make_coding_task(repo, origin_repo, goal="timeout verify checks")
    wt = prepare(origin_repo, task, workspace=workspace)
    (wt / "work.py").write_text("WORK = True\n", encoding="utf-8")
    _git(wt.path, "add", "work.py")
    _git(wt.path, "commit", "-m", "add work")

    head_before = _git(origin_repo, "rev-parse", "HEAD").stdout.strip()
    wt_list_before = _git(origin_repo, "worktree", "list", "--porcelain").stdout

    clean_res = await merge(
        origin_repo, task, repo=repo, workspace=workspace, verify=[["v_clean_timeout.py"]], verify_timeout_s=0.5,
    )
    assert clean_res.merged is False
    assert clean_res.verify_passed is False
    assert clean_res.blocked is False
    assert "timed out" in (clean_res.reason or "")
    assert _git(origin_repo, "status", "--porcelain").stdout.strip() == ""
    assert _git(origin_repo, "rev-parse", "HEAD").stdout.strip() == head_before
    assert _git(origin_repo, "worktree", "list", "--porcelain").stdout == wt_list_before

    dirty_res = await merge(
        origin_repo, task, repo=repo, workspace=workspace, verify=[["v_dirty_timeout.py"]], verify_timeout_s=3.0,
    )
    assert ready_marker.exists()
    assert dirty_res.merged is False
    assert dirty_res.verify_passed is False
    assert dirty_res.blocked is True
    assert "timed out" in (dirty_res.reason or "")
    assert dossier_state(repo, task) == DossierCell(
        state="blocked", reason="verify_side_effect", question=dirty_res.question,
    )
    assert _git(origin_repo, "status", "--porcelain").stdout.strip() == ""
    assert _git(origin_repo, "rev-parse", "HEAD").stdout.strip() == head_before
    assert _git(origin_repo, "worktree", "list", "--porcelain").stdout == wt_list_before
    assert not (wt.path / "timeout_empty_dir").exists()
    assert not (wt.path / "timeout_file.txt").exists()
    assert not (origin_repo / "timeout_empty_dir").exists()
    assert not (origin_repo / "timeout_file.txt").exists()


async def test_dirty_worktree_blocks_and_missing_worktree_refuses_no_repo_fallback(repo, tmp_path):
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    sentinel = tmp_path / "verify_ran_marker.txt"
    (origin_repo / "record_verify.py").write_text(
        f"import pathlib\npathlib.Path({str(sentinel)!r}).write_text('ran', encoding='utf-8')\n",
        encoding="utf-8",
    )
    _git(origin_repo, "add", "record_verify.py")
    _git(origin_repo, "commit", "-m", "add record_verify")

    task, _, _ = _make_coding_task(repo, origin_repo, goal="dirty worktree check")
    wt = prepare(origin_repo, task, workspace=workspace)
    (wt / "committed.py").write_text("X = 1\n", encoding="utf-8")
    _git(wt.path, "add", "committed.py")
    _git(wt.path, "commit", "-m", "commit change")

    # Dirty worktree blocks before verify runs.
    (wt / "uncommitted.txt").write_text("dirty\n", encoding="utf-8")
    dirty_res = await merge(origin_repo, task, repo=repo, workspace=workspace, verify=[["record_verify.py"]])
    assert dirty_res.merged is False
    assert dirty_res.blocked is True
    assert dirty_res.reason == "dirty_worktree"
    assert dirty_res.question
    assert dossier_state(repo, task) == DossierCell(
        state="blocked", reason="dirty_worktree", question=dirty_res.question,
    )
    assert repo.get(Task, task.id).status == "waiting_user"
    assert not sentinel.exists()

    # Removing the worktree leaves branch intact; merge must refuse rather than falling back to repo_root.
    (wt / "uncommitted.txt").unlink()
    _git(origin_repo, "worktree", "remove", str(wt.path))
    with pytest.raises(WorktreeError, match="missing coding worktree"):
        await merge(origin_repo, task, repo=repo, workspace=workspace, verify=[["record_verify.py"]])
    assert not sentinel.exists()


async def test_merge_uses_exact_verified_sha(repo, tmp_path, monkeypatch):
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, _, _ = _make_coding_task(repo, origin_repo, goal="verified sha exactness")
    wt = prepare(origin_repo, task, workspace=workspace)
    (wt / "step.py").write_text("VERSION = 1\n", encoding="utf-8")
    _git(wt.path, "add", "step.py")
    _git(wt.path, "commit", "-m", "verified commit v1")
    sha1 = _git(origin_repo, "rev-parse", f"refs/heads/{wt.branch}").stdout.strip()

    import lavender.tasks.worktree as wt_mod
    real_verify = wt_mod._run_verify_readonly

    async def advance_branch_during_verify(
        commands,
        workdir,
        *,
        repo_root,
        commit_sha=None,
        workspace=None,
        timeout_s=60,
    ):
        outcome = await real_verify(
            commands,
            workdir,
            repo_root=repo_root,
            commit_sha=commit_sha,
            workspace=workspace,
            timeout_s=timeout_s,
        )
        # Advance lavender/<task_id> to sha2 after verify started on sha1.
        (wt / "step.py").write_text("VERSION = 2\n", encoding="utf-8")
        (wt / "unverified_extra.py").write_text("EXTRA = True\n", encoding="utf-8")
        _git(wt.path, "add", "step.py", "unverified_extra.py")
        _git(wt.path, "commit", "-m", "unverified commit v2")
        return outcome

    monkeypatch.setattr(wt_mod, "_run_verify_readonly", advance_branch_during_verify)
    res = await merge(origin_repo, task, repo=repo, workspace=workspace)
    assert res.merged is True
    merged_parent2 = _git(origin_repo, "rev-parse", "HEAD^2").stdout.strip()
    assert merged_parent2 == sha1
    assert (origin_repo / "step.py").read_text(encoding="utf-8") == "VERSION = 1\n"
    assert not (origin_repo / "unverified_extra.py").exists()


async def test_dirty_target_repo_cleanup_emits_dossier_unblocked(repo, tmp_path):
    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, _, _ = _make_coding_task(repo, origin_repo, goal="dirty repo then clean")
    wt = prepare(origin_repo, task, workspace=workspace)
    (wt / "clean.py").write_text("CLEAN = 1\n", encoding="utf-8")
    _git(wt.path, "add", "clean.py")
    _git(wt.path, "commit", "-m", "add clean module")

    dirty_file = origin_repo / "scratch.txt"
    dirty_file.write_text("uncommitted", encoding="utf-8")

    blocked_res = await merge(origin_repo, task, repo=repo, workspace=workspace)
    assert blocked_res.merged is False
    assert blocked_res.blocked is True
    assert blocked_res.reason == "dirty_target_repo"
    assert dossier_state(repo, task).reason == "dirty_target_repo"

    dirty_file.unlink()
    ok_res = await merge(origin_repo, task, repo=repo, workspace=workspace)
    assert ok_res.merged is True
    assert dossier_state(repo, task).state == "waiting"
    assert any(
        e.kind == "dossier.unblocked"
        and e.trust == "core"
        and e.payload.get("task_id") == task.id
        and e.payload.get("reason") == "dirty_target_repo"
        for e in repo.events(conversation_id=task.conversation_id)
    )


async def test_validate_task_id_and_merge_abort_failure(repo, tmp_path, monkeypatch):
    with pytest.raises(WorktreeError):
        validate_task_id("task.")
    with pytest.raises(WorktreeError):
        validate_task_id("task.lock")

    origin_repo = _init_temp_repo(tmp_path / "repo")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task_a, _, _ = _make_coding_task(repo, origin_repo, goal="base change")
    task_b, _, _ = _make_coding_task(repo, origin_repo, goal="conflicting change")
    wt_a = prepare(origin_repo, task_a, workspace=workspace)
    wt_b = prepare(origin_repo, task_b, workspace=workspace)

    (wt_a / "app.py").write_text("line1 = 'A'\n", encoding="utf-8")
    _git(wt_a.path, "add", "app.py")
    _git(wt_a.path, "commit", "-m", "commit A")
    (wt_b / "app.py").write_text("line1 = 'B'\n", encoding="utf-8")
    _git(wt_b.path, "add", "app.py")
    _git(wt_b.path, "commit", "-m", "commit B")

    assert (await merge(origin_repo, task_a, repo=repo, workspace=workspace)).merged is True

    import lavender.tasks.worktree as wt_mod
    real_git_async = wt_mod._run_git_async

    async def broken_abort(repo_dir, *args, check=True):
        if len(args) >= 2 and args[:2] == ("merge", "--abort"):
            return 1, "", "simulated abort failure"
        return await real_git_async(repo_dir, *args, check=check)

    monkeypatch.setattr(wt_mod, "_run_git_async", broken_abort)
    with pytest.raises(WorktreeError, match="merge --abort failed"):
        await merge(origin_repo, task_b, repo=repo, workspace=workspace)
    assert (origin_repo / ".git" / "MERGE_HEAD").exists()
    assert dossier_state(repo, task_b).state == "blocked"
    assert dossier_state(repo, task_b).reason == "merge_abort_failed"
    _git(origin_repo, "merge", "--abort")


async def test_resource_locks_same_owner_waiter_cancel_does_not_release_holder():
    locks = ResourceLocks()
    key = "repo:/tmp/repo"
    waiter_started = asyncio.Event()
    third_acquired = asyncio.Event()
    third_release = asyncio.Event()

    async with locks.acquire([key], owner_id="shared-owner") as holder_token:
        assert holder_token is not None
        assert locks.is_locked(key)

        async def waiter():
            waiter_started.set()
            async with locks.acquire([key], owner_id="shared-owner"):
                pytest.fail("waiter should be cancelled while blocked")

        async def third():
            async with locks.acquire([key], owner_id="other-owner"):
                third_acquired.set()
                await third_release.wait()

        waiter_task = asyncio.create_task(waiter())
        await waiter_started.wait()
        await asyncio.sleep(0.02)
        waiter_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter_task

        # Waiter cancellation must NOT release the active holder's lock even with identical owner_id.
        assert locks.is_locked(key)
        assert locks.owner(key) == holder_token

        third_task = asyncio.create_task(third())
        await asyncio.sleep(0.02)
        assert not third_acquired.is_set()

    # After holder releases cleanly, the third acquirer obtains the lock.
    await asyncio.wait_for(third_acquired.wait(), 2)
    third_release.set()
    await asyncio.wait_for(third_task, 2)
    assert not locks.is_locked(key)

