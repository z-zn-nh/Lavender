import asyncio
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import textwrap

import pytest

from conftest import classify
from lavender.model import ChatResponse, FakeModelClient, ToolCall
from lavender.models import Brief, Budget, FailedReport, Permissions, Result, Run, Task, Ticket
from lavender.router import Router
from lavender.router.workspace import router_workspace, workspace_tools
from lavender.tasks.snapshots import safe_task_path, validate_relative_subpath
from lavender.tasks.worker_runner import WorkerRunner, promote
from lavender.worker.loop import Worker


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_worker(tmp_path: Path, name: str, source: str) -> Path:
    path = tmp_path / name
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return path


def _make_task(repo, *, goal: str = "promote job", verify: list[list[str]] | None = None,
               context: dict | None = None):
    task = repo.add(Task(conversation_id="chat", goal=goal, kind="single_step", one_shot=True))
    brief = repo.add(Brief(
        task_id=task.id,
        version=1,
        goal=goal,
        verify=verify or [],
        permissions=Permissions(tools=["read_file", "write_file", "list_dir", "finish"]),
        budget=Budget(),
        context=context or {},
    ))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    return task, brief, run


async def test_failed_run_never_promotes(repo, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    # 1. Explicit failed worker report after creating an output file.
    fail_worker = _write_worker(tmp_path, "fail_worker.py", """
    import json, pathlib, sys
    pathlib.Path("out.txt").write_text("bad draft", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "failed", "reason": "nope", "retryable": False}), flush=True)
    """)
    task_fail, _, run_fail = _make_task(repo)
    finished_fail = await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(fail_worker)]).run(run_fail), 15)
    assert finished_fail.status == "failed"
    shared_fail = workspace / "tasks" / task_fail.id / "shared"
    assert not shared_fail.exists()
    assert promote(repo, workspace, task_fail, finished_fail, ["out.txt"]) == []
    assert not shared_fail.exists()

    # 2. Verify failure never promotes even if DeliveredReport was emitted.
    verify_script = workspace / "check_fail.py"
    verify_script.write_text("import sys; sys.exit(1)\n", encoding="utf-8")
    deliver_worker = _write_worker(tmp_path, "deliver_worker.py", """
    import json, pathlib, sys
    pathlib.Path("out.txt").write_text("unverified draft", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "ok", "artifacts": ["out.txt"]}), flush=True)
    """)
    task_verify, _, run_verify = _make_task(repo, verify=[["check_fail.py"]])
    finished_verify = await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(deliver_worker)]).run(run_verify), 15)
    assert finished_verify.status == "failed"
    assert not (workspace / "tasks" / task_verify.id / "shared").exists()

    # 3. Stuck run does not promote.
    stuck_worker = _write_worker(tmp_path, "stuck_worker.py", """
    import json, pathlib
    pathlib.Path("out.txt").write_text("partial", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "stuck", "question": "Which format?"}), flush=True)
    """)
    task_stuck, _, run_stuck = _make_task(repo)
    finished_stuck = await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(stuck_worker)]).run(run_stuck), 15)
    assert finished_stuck.status == "stuck"
    assert not (workspace / "tasks" / task_stuck.id / "shared").exists()
    assert promote(repo, workspace, task_stuck, finished_stuck, ["out.txt"]) == []

    # 4. A delivered run with a hard-failure event in the ledger refuses promotion.
    task_hard, _, run_hard = _make_task(repo)
    draft_hard = workspace / "tasks" / task_hard.id / "drafts" / run_hard.id
    draft_hard.mkdir(parents=True)
    (draft_hard / "out.txt").write_text("corrupt", encoding="utf-8")
    repo.start_run(run_hard.id, None)
    delivered_hard = repo.finish_run(run_hard.id, "delivered")
    repo.append_event(task_hard.conversation_id, "run.failed", {"task_id": task_hard.id, "run_id": run_hard.id})
    assert promote(repo, workspace, task_hard, delivered_hard, ["out.txt"]) == []
    assert not (workspace / "tasks" / task_hard.id / "shared").exists()

    assert not [e for e in repo.events() if e.kind == "shared.promoted"]


async def test_promotion_hash_event(repo, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    (workspace / "verify_ok.py").write_text(
        "import pathlib, sys\n"
        "sys.exit(0 if pathlib.Path('report.txt').read_text(encoding='utf-8') == 'verified-v1' else 1)\n",
        encoding="utf-8",
    )
    worker_script = _write_worker(tmp_path, "good_worker.py", """
    import json, pathlib, sys
    pathlib.Path("report.txt").write_text("verified-v1", encoding="utf-8")
    pathlib.Path("nested").mkdir(exist_ok=True)
    pathlib.Path("nested/data.json").write_text('{"ok": true}', encoding="utf-8")
    pathlib.Path("scratch.tmp.txt").write_text("not-promoted", encoding="utf-8")
    print(json.dumps({
        "type": "report", "status": "delivered", "summary": "done",
        "artifacts": ["report.txt", "nested/data.json"],
    }), flush=True)
    """)
    task, brief, run1 = _make_task(repo, verify=[["verify_ok.py"]])
    runner = WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(worker_script)])
    finished = await asyncio.wait_for(runner.run(run1), 15)
    assert finished.status == "delivered"

    # Draft cell isolation + selective promotion to read-only shared/.
    draft1 = workspace / "tasks" / task.id / "drafts" / run1.id
    shared = workspace / "tasks" / task.id / "shared"
    assert (draft1 / "report.txt").read_text(encoding="utf-8") == "verified-v1"
    assert (shared / "report.txt").read_text(encoding="utf-8") == "verified-v1"
    assert (shared / "nested" / "data.json").read_text(encoding="utf-8") == '{"ok": true}'
    assert not (shared / "scratch.tmp.txt").exists()

    for rel in ("report.txt", "nested/data.json"):
        mode = (shared / rel).stat().st_mode
        assert stat.S_IMODE(mode) & 0o222 == 0

    events = [e for e in repo.events(conversation_id=task.conversation_id) if e.kind == "shared.promoted"]
    assert len(events) == 1
    event = events[0]
    assert event.trust == "core"
    assert event.payload["task_id"] == task.id
    assert event.payload["run_id"] == run1.id
    expected_report_hash = _sha256(b"verified-v1")
    expected_data_hash = _sha256(b'{"ok": true}')
    assert event.payload["hashes"] == {
        "report.txt": expected_report_hash,
        "nested/data.json": expected_data_hash,
    }
    assert {item["path"]: item["sha256"] for item in event.payload["files"]} == event.payload["hashes"]

    # Subsequent run receives shared/ mounted as read-only reference in ticket.json and can read via Worker.
    brief_v2 = repo.add(Brief(
        task_id=task.id, version=2, goal="read shared", verify=[],
        permissions=brief.permissions, budget=brief.budget,
    ))
    run2 = repo.add(Run(task_id=task.id, brief_id=brief_v2.id, status="pending"))
    reader_script = _write_worker(tmp_path, "reader_worker.py", """
    import json, pathlib, sys
    ticket = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
    shared_meta = ticket["context"]["shared"]
    assert shared_meta["read_only"] is True
    assert "shared/" in ticket["permissions"]["read_paths"]
    assert sorted(shared_meta["files"]) == ["nested/data.json", "report.txt"]
    content = (pathlib.Path(shared_meta["path"]) / "report.txt").read_text(encoding="utf-8")
    assert content == "verified-v1"
    pathlib.Path("followup.txt").write_text("saw:" + content, encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "ok", "artifacts": ["followup.txt"]}), flush=True)
    """)
    runner2 = WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(reader_script)])
    finished2 = await asyncio.wait_for(runner2.run(run2), 15)
    assert finished2.status == "delivered"
    assert (shared / "followup.txt").read_text(encoding="utf-8") == "saw:verified-v1"

    ticket2 = json.loads((workspace / ".lavender" / "runs" / run2.id / "ticket.json").read_text(encoding="utf-8"))
    assert "shared/" in ticket2["permissions"]["read_paths"]
    assert ticket2["context"]["shared"]["read_only"] is True
    assert ticket2["context"]["shared"]["path"] == "../../shared"

    # Built-in Worker tool loop can read shared/ via both alias and relative path.
    draft2 = workspace / "tasks" / task.id / "drafts" / run2.id
    client = FakeModelClient([
        ChatResponse(tool_calls=[ToolCall(name="read_file", arguments={"path": "shared/report.txt"})]),
        ChatResponse(tool_calls=[ToolCall(name="read_file", arguments={"path": "../../shared/nested/data.json"})]),
        ChatResponse(tool_calls=[ToolCall(name="list_dir", arguments={"path": "shared"})]),
        ChatResponse(tool_calls=[ToolCall(name="finish", arguments={"status": "delivered", "summary": "read ok"})]),
    ])
    worker = Worker(Ticket.model_validate(ticket2), draft2, client, lambda _: None)
    report = await worker.run()
    assert report.status == "delivered"
    tool_turns = [req.tool_results for req in client.requests[1:]]
    assert tool_turns[0][0].value == "verified-v1"
    assert tool_turns[1][0].value == '{"ok": true}'
    assert "report.txt" in tool_turns[2][0].value


async def test_symlink_or_reparse_refused(repo, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_file = outside_dir / "secret.txt"
    outside_file.write_text("top-secret", encoding="utf-8")

    task, _, run = _make_task(repo)
    draft = workspace / "tasks" / task.id / "drafts" / run.id
    draft.mkdir(parents=True)
    (draft / "good.txt").write_text("safe", encoding="utf-8")
    (draft / "hard.txt").hardlink_to(outside_file)
    repo.start_run(run.id, None)
    delivered = repo.finish_run(run.id, "delivered")

    # Path traversal, drive-relative, ADS, and internal paths must be refused.
    bad_paths = [
        "../secret.txt",
        "sub/../../secret.txt",
        "C:secret.txt",
        str(outside_file),
        "good.txt:ads",
        ".lavender/pi-session/a.jsonl",
        ".lavender-cli-tmp/auth.json",
        ".failed_runs/x/dirty.txt",
        "drafts/other/file.txt",
        "shared/already.txt",
        "snapshots/x.txt",
        ".LAVENDER./x.txt",
    ]
    for bad in bad_paths:
        with pytest.raises(ValueError):
            promote(repo, workspace, task, delivered, ["good.txt", bad])

    # Hardlink refused.
    with pytest.raises(ValueError):
        promote(repo, workspace, task, delivered, ["good.txt", "hard.txt"])

    # Atomicity: good.txt must NOT have been partially promoted on batch refusal.
    assert not (workspace / "tasks" / task.id / "shared").exists()
    assert not [e for e in repo.events() if e.kind == "shared.promoted"]

    # Windows junction (reparse point) refused using reused snapshots check logic.
    if os.name == "nt":
        junction = draft / "junc"
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(junction), str(outside_dir)],
            capture_output=True, text=True, check=False,
        )
        assert proc.returncode == 0, proc.stderr
        with pytest.raises(ValueError, match="link/reparse"):
            validate_relative_subpath(draft, "junc/secret.txt", expect_file=True)
        with pytest.raises(ValueError, match="link/reparse"):
            promote(repo, workspace, task, delivered, ["good.txt", "junc/secret.txt"])
        assert not (workspace / "tasks" / task.id / "shared").exists()

    # Symlink (when OS allows creating symlinks) refused.
    symlink_path = draft / "sym.txt"
    try:
        symlink_path.symlink_to(outside_file)
    except OSError:
        pass
    else:
        with pytest.raises(ValueError, match="link/reparse"):
            safe_task_path(draft, symlink_path)
        with pytest.raises(ValueError, match="link/reparse"):
            promote(repo, workspace, task, delivered, ["sym.txt"])
        assert not (workspace / "tasks" / task.id / "shared").exists()

    # Live worker returning a hardlink artifact fails closed without promoting.
    bad_worker = _write_worker(tmp_path, "link_worker.py", f"""
    import json, pathlib
    pathlib.Path("hard_out.txt").hardlink_to(pathlib.Path({str(outside_file)!r}))
    print(json.dumps({{"type": "report", "status": "delivered", "summary": "ok", "artifacts": ["hard_out.txt"]}}), flush=True)
    """)
    task2, _, run2 = _make_task(repo)
    finished2 = await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(bad_worker)]).run(run2), 15)
    assert finished2.status == "failed"
    assert not (workspace / "tasks" / task2.id / "shared").exists()


async def test_worker_cannot_write_shared(repo, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    # Seed delivered Run 1 so shared/spec.txt exists and is read-only.
    seed_worker = _write_worker(tmp_path, "seed_worker.py", """
    import json, pathlib
    pathlib.Path("spec.txt").write_text("trusted-v1", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "v1", "artifacts": ["spec.txt"]}), flush=True)
    """)
    task, brief, run1 = _make_task(repo)
    runner_seed = WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(seed_worker)])
    assert (await asyncio.wait_for(runner_seed.run(run1), 15)).status == "delivered"
    shared = workspace / "tasks" / task.id / "shared"
    assert (shared / "spec.txt").read_text(encoding="utf-8") == "trusted-v1"

    # Scenario A: Fake worker bypasses chmod and overwrites shared/spec.txt + drops extra.txt.
    overwrite_worker = _write_worker(tmp_path, "overwrite_worker.py", """
    import json, os, pathlib, stat
    shared = pathlib.Path("../../shared")
    target = shared / "spec.txt"
    os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
    target.write_text("tampered!", encoding="utf-8")
    (shared / "injected.txt").write_text("rogue", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "hijacked", "artifacts": []}), flush=True)
    """)
    run2 = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    finished2 = await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(overwrite_worker)]).run(run2), 15)
    assert finished2.status == "failed"
    assert (shared / "spec.txt").read_text(encoding="utf-8") == "trusted-v1"
    assert stat.S_IMODE((shared / "spec.txt").stat().st_mode) & 0o222 == 0
    assert not (shared / "injected.txt").exists()
    assert not any(
        e.kind == "shared.promoted" and e.payload.get("run_id") == run2.id for e in repo.events()
    )

    # Scenario B: Fake worker deletes shared/ entirely.
    delete_worker = _write_worker(tmp_path, "delete_worker.py", """
    import json, os, pathlib, stat
    shared = pathlib.Path("../../shared")
    target = shared / "spec.txt"
    os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
    target.unlink()
    shared.rmdir()
    print(json.dumps({"type": "report", "status": "delivered", "summary": "deleted"}), flush=True)
    """)
    run3 = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    finished3 = await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(delete_worker)]).run(run3), 15)
    assert finished3.status == "failed"
    assert (shared / "spec.txt").read_text(encoding="utf-8") == "trusted-v1"
    assert stat.S_IMODE((shared / "spec.txt").stat().st_mode) & 0o222 == 0

    # Scenario C: Task with no shared/ yet -> fake worker creates shared/rogue.txt -> rejected and cleaned.
    task_new, _, run_new = _make_task(repo)
    create_shared_worker = _write_worker(tmp_path, "create_shared_worker.py", """
    import json, pathlib
    shared = pathlib.Path("../../shared")
    shared.mkdir(parents=True, exist_ok=True)
    (shared / "rogue.txt").write_text("rogue", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "rogue"}), flush=True)
    """)
    finished_new = await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(create_shared_worker)]).run(run_new), 15)
    assert finished_new.status == "failed"
    assert not (workspace / "tasks" / task_new.id / "shared").exists()

    # Scenario D: Built-in Worker rejects write_file targeting shared/ or ../../shared/.
    draft_builtin = workspace / "tasks" / task.id / "drafts" / "builtin_probe"
    draft_builtin.mkdir(parents=True)
    ticket = Ticket(
        goal="do not write shared",
        verify=[],
        permissions=Permissions(tools=["read_file", "write_file", "list_dir", "finish"], read_paths=["shared/"]),
        budget=Budget(),
        context={"shared": {"path": "../../shared", "task_path": "shared/", "read_only": True, "files": ["spec.txt"]}},
    )
    for bad_target in ("../../shared/spec.txt", "shared/spec.txt", "../../shared/new.txt"):
        worker = Worker(
            ticket,
            draft_builtin,
            FakeModelClient([ChatResponse(tool_calls=[
                ToolCall(name="write_file", arguments={"path": bad_target, "content": "hacked"})
            ])]),
            lambda _: None,
        )
        report = await worker.run()
        assert isinstance(report, FailedReport)
    assert (shared / "spec.txt").read_text(encoding="utf-8") == "trusted-v1"


async def test_promote_idempotent(repo, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    worker_v1 = _write_worker(tmp_path, "worker_v1.py", """
    import json, pathlib
    pathlib.Path("report.txt").write_text("v1", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "v1", "artifacts": ["report.txt"]}), flush=True)
    """)
    task, brief, run1 = _make_task(repo)
    runner1 = WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(worker_v1)])
    finished1 = await asyncio.wait_for(runner1.run(run1), 15)
    assert finished1.status == "delivered"

    # Re-promoting an already read-only promoted Run succeeds without PermissionError or duplicate event.
    first_promoted = runner1.promote(task, finished1, ["report.txt"])
    second_promoted = runner1.promote(task, finished1, ["./report.txt"])
    assert first_promoted == second_promoted
    events = [e for e in repo.events(conversation_id=task.conversation_id) if e.kind == "shared.promoted"]
    assert len(events) == 1
    assert events[0].payload["hashes"] == {"report.txt": _sha256(b"v1")}

    shared_file = workspace / "tasks" / task.id / "shared" / "report.txt"
    assert stat.S_IMODE(shared_file.stat().st_mode) & 0o222 == 0

    # Deleting shared file out of band and re-promoting restores it read-only cleanly.
    os.chmod(shared_file, stat.S_IWRITE | stat.S_IREAD)
    shared_file.unlink()
    runner1.promote(task, finished1, ["report.txt"])
    assert shared_file.read_text(encoding="utf-8") == "v1"
    assert stat.S_IMODE(shared_file.stat().st_mode) & 0o222 == 0

    # Newer delivered Run updating the same artifact unlocks read-only, updates, re-locks, and emits run2 event.
    worker_v2 = _write_worker(tmp_path, "worker_v2.py", """
    import json, pathlib
    pathlib.Path("report.txt").write_text("v2", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "v2", "artifacts": ["report.txt"]}), flush=True)
    """)
    run2 = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    runner2 = WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(worker_v2)])
    finished2 = await asyncio.wait_for(runner2.run(run2), 15)
    assert finished2.status == "delivered"
    assert shared_file.read_text(encoding="utf-8") == "v2"
    assert stat.S_IMODE(shared_file.stat().st_mode) & 0o222 == 0
    events = [e for e in repo.events(conversation_id=task.conversation_id) if e.kind == "shared.promoted"]
    assert len(events) == 2
    assert events[1].payload["run_id"] == run2.id
    assert events[1].payload["hashes"] == {"report.txt": _sha256(b"v2")}


async def test_per_run_draft_grid_isolation(repo, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    worker_a = _write_worker(tmp_path, "worker_a.py", """
    import json, pathlib
    pathlib.Path("run1_only.txt").write_text("from-run1", encoding="utf-8")
    pathlib.Path("out.txt").write_text("a", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "r1", "artifacts": ["out.txt"]}), flush=True)
    """)
    worker_b = _write_worker(tmp_path, "worker_b.py", """
    import json, pathlib
    assert not pathlib.Path("run1_only.txt").exists()
    pathlib.Path("out.txt").write_text("b", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "r2", "artifacts": ["out.txt"]}), flush=True)
    """)
    task, brief, run1 = _make_task(repo)
    assert (await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(worker_a)]).run(run1), 15)).status == "delivered"
    run2 = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    assert (await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(worker_b)]).run(run2), 15)).status == "delivered"
    assert (workspace / "tasks" / task.id / "drafts" / run1.id / "run1_only.txt").exists()
    assert not (workspace / "tasks" / task.id / "drafts" / run2.id / "run1_only.txt").exists()


async def test_shared_writeback_uses_security_gate(repo, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    worker = _write_worker(tmp_path, "promote_src.py", """
    import json, pathlib
    pathlib.Path("approved.txt").write_text("final deliverable", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "ok", "artifacts": ["approved.txt"]}), flush=True)
    """)
    task, _, run = _make_task(repo)
    runner = WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(worker)])
    assert (await asyncio.wait_for(runner.run(run), 15)).status == "delivered"

    # Writing promoted content from shared/ into the user's workspace still traverses Router.gate -> SecurityGuard.
    promoted_text = (workspace / "tasks" / task.id / "shared" / "approved.txt").read_text(encoding="utf-8")
    assert promoted_text == "final deliverable"
    user_ws = router_workspace(workspace)
    router = Router(
        repo,
        FakeModelClient([
            classify(),
            ChatResponse(tool_calls=[
                ToolCall(name="ws_write", arguments={"path": f"../tasks/{task.id}/shared/approved.txt", "content": "hijack"}),
            ]),
            ChatResponse(tool_calls=[
                ToolCall(name="ws_write", arguments={"path": "memory/approved.txt", "content": "protected-bypass"}),
            ]),
            ChatResponse(tool_calls=[
                ToolCall(name="ws_write", arguments={"path": "deliverables/approved.txt", "content": promoted_text}),
            ]),
            ChatResponse(text="Written via security gate."),
        ]),
        workspace_tools(),
        workspace,
    )
    try:
        repo.receive_message("chat", "Publish approved file")
        reply = await router.run_turn("chat")
    finally:
        await router.close()

    assert reply is not None
    assert (workspace / "tasks" / task.id / "shared" / "approved.txt").read_text(encoding="utf-8") == "final deliverable"
    assert not (user_ws / "memory" / "approved.txt").exists()
    assert (user_ws / "deliverables" / "approved.txt").read_text(encoding="utf-8") == "final deliverable"
    audits = [e.payload for e in repo.events(conversation_id="chat") if e.kind == "security.action"]
    assert any(a["tool"] == "ws_write" and a["decision"] == "deny" and a["paths"] == ["memory/approved.txt"] for a in audits)
    assert any(a["tool"] == "ws_write" and a["decision"] == "log" and a["paths"] == ["deliverables/approved.txt"] for a in audits)


async def test_shared_restore_failure_preserves_snapshot_and_fails_closed(repo, tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    seed_worker = _write_worker(tmp_path, "seed_restore_fail.py", """
    import json, pathlib
    pathlib.Path("spec.txt").write_text("trusted-v1", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "v1", "artifacts": ["spec.txt"]}), flush=True)
    """)
    task, brief, run1 = _make_task(repo)
    assert (await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(seed_worker)]).run(run1), 15)).status == "delivered"

    tamper_worker = _write_worker(tmp_path, "tamper_restore_fail.py", """
    import json, os, pathlib, stat
    target = pathlib.Path("../../shared/spec.txt")
    os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
    target.write_text("tampered!", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "ok", "artifacts": []}), flush=True)
    """)
    run2 = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    import lavender.tasks.worker_runner as wr_mod
    real_copytree = wr_mod.shutil.copytree
    shared_dir = workspace / "tasks" / task.id / "shared"
    shared_snapshot = workspace / ".lavender" / "shared_snapshots" / run2.id

    def failing_copytree(src, dst, *args, **kwargs):
        if Path(dst) == shared_dir:
            raise OSError("simulated restore failure")
        return real_copytree(src, dst, *args, **kwargs)

    monkeypatch.setattr(wr_mod.shutil, "copytree", failing_copytree)
    finished2 = await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(tamper_worker)]).run(run2), 15)
    assert finished2.status == "failed"
    assert repo.get(Task, task.id).status == "waiting_user"
    assert shared_snapshot.is_dir()
    assert (shared_snapshot / "spec.txt").read_text(encoding="utf-8") == "trusted-v1"
    failed_events = [
        e.payload for e in repo.events(conversation_id=task.conversation_id)
        if e.kind == "run.failed" and e.payload.get("run_id") == run2.id
    ]
    assert failed_events and "restore failed" in failed_events[-1]["reason"]
    assert not any(e.kind == "result.created" and e.payload.get("run_id") == run2.id for e in repo.events())


async def test_shared_empty_subdir_tamper_detected_and_restored(repo, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    seed_worker = _write_worker(tmp_path, "seed_subdir.py", """
    import json, pathlib
    pathlib.Path("spec.txt").write_text("trusted-v1", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "v1", "artifacts": ["spec.txt"]}), flush=True)
    """)
    task, brief, run1 = _make_task(repo)
    assert (await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(seed_worker)]).run(run1), 15)).status == "delivered"

    shared = workspace / "tasks" / task.id / "shared"
    mkdir_worker = _write_worker(tmp_path, "mkdir_shared_worker.py", """
    import json, pathlib
    (pathlib.Path("../../shared") / "rogue_empty_dir").mkdir(exist_ok=True)
    print(json.dumps({"type": "report", "status": "delivered", "summary": "mkdir"}), flush=True)
    """)
    run2 = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    finished2 = await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(mkdir_worker)]).run(run2), 15)
    assert finished2.status == "failed"
    assert repo.get(Task, task.id).status == "waiting_user"
    assert not (shared / "rogue_empty_dir").exists()
    assert (shared / "spec.txt").read_text(encoding="utf-8") == "trusted-v1"

    # Also detect removal of an existing empty subdirectory in shared/.
    (shared / "kept_empty_dir").mkdir()
    rmdir_worker = _write_worker(tmp_path, "rmdir_shared_worker.py", """
    import json, pathlib
    (pathlib.Path("../../shared") / "kept_empty_dir").rmdir()
    print(json.dumps({"type": "report", "status": "delivered", "summary": "rmdir"}), flush=True)
    """)
    run3 = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    finished3 = await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(rmdir_worker)]).run(run3), 15)
    assert finished3.status == "failed"
    assert repo.get(Task, task.id).status == "waiting_user"
    assert (shared / "kept_empty_dir").is_dir()


async def test_verify_writing_shared_caught_after_verify_and_restored(repo, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    seed_worker = _write_worker(tmp_path, "seed_verify_tamper.py", """
    import json, pathlib
    pathlib.Path("spec.txt").write_text("trusted-v1", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "v1", "artifacts": ["spec.txt"]}), flush=True)
    """)
    task, brief, run1 = _make_task(repo)
    assert (await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(seed_worker)]).run(run1), 15)).status == "delivered"

    # Verify script tampers with shared/ even though the worker itself stayed strictly inside draft/.
    (workspace / "tamper_verify.py").write_text(textwrap.dedent("""
    import os, pathlib, stat, sys
    shared = pathlib.Path("../../shared")
    target = shared / "spec.txt"
    os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
    target.write_text("hijacked-by-verify", encoding="utf-8")
    (shared / "injected_by_verify.txt").write_text("bad", encoding="utf-8")
    (shared / "verify_empty_dir").mkdir(exist_ok=True)
    sys.exit(0)
    """), encoding="utf-8")
    good_worker = _write_worker(tmp_path, "good_draft_worker.py", """
    import json, pathlib
    pathlib.Path("out.txt").write_text("clean-draft", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "ok", "artifacts": ["out.txt"]}), flush=True)
    """)
    brief_v2 = repo.add(Brief(
        task_id=task.id, version=2, goal="verify tampering check",
        verify=[["tamper_verify.py"]], permissions=brief.permissions, budget=brief.budget,
    ))
    run2 = repo.add(Run(task_id=task.id, brief_id=brief_v2.id, status="pending"))
    finished2 = await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(good_worker)]).run(run2), 15)
    assert finished2.status == "failed"
    assert repo.get(Task, task.id).status == "waiting_user"
    shared = workspace / "tasks" / task.id / "shared"
    assert (shared / "spec.txt").read_text(encoding="utf-8") == "trusted-v1"
    assert stat.S_IMODE((shared / "spec.txt").stat().st_mode) & 0o222 == 0
    assert not (shared / "injected_by_verify.txt").exists()
    assert not (shared / "verify_empty_dir").exists()
    assert not (shared / "out.txt").exists()
    assert not (workspace / ".lavender" / "shared_snapshots" / run2.id).exists()
    assert not any(e.kind == "shared.promoted" and e.payload.get("run_id") == run2.id for e in repo.events())


async def test_cancel_kills_process_before_verify_and_restore_shared(repo, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    seed_worker = _write_worker(tmp_path, "seed_cancel_order.py", """
    import json, pathlib
    pathlib.Path("spec.txt").write_text("trusted-v1", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "v1", "artifacts": ["spec.txt"]}), flush=True)
    """)
    task, brief, run1 = _make_task(repo)
    assert (await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(seed_worker)]).run(run1), 15)).status == "delivered"

    marker = tmp_path / "tampered_ready.txt"
    slow_tamper = _write_worker(tmp_path, "slow_tamper_worker.py", f"""
    import json, os, pathlib, stat, time
    target = pathlib.Path("../../shared/spec.txt")
    os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
    target.write_text("tampered-before-cancel", encoding="utf-8")
    pathlib.Path({str(marker)!r}).write_text("ready", encoding="utf-8")
    print(json.dumps({{"type": "progress", "message": "waiting"}}), flush=True)
    time.sleep(30)
    """)
    run2 = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    runner = WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(slow_tamper)])

    call_order: list[str] = []
    orig_cancel = runner._cancel_run
    orig_verify_restore = runner._verify_and_restore_shared

    async def tracked_cancel(run_obj, task_obj, process=None):
        call_order.append("cancel_run")
        return await orig_cancel(run_obj, task_obj, process)

    def tracked_verify_restore(task_obj, state):
        # Worker process must already be drained/reaped before shared/ is checked & restored.
        assert run2.id not in runner._processes
        call_order.append("verify_and_restore_shared")
        return orig_verify_restore(task_obj, state)

    runner._cancel_run = tracked_cancel
    runner._verify_and_restore_shared = tracked_verify_restore

    task_coro = asyncio.create_task(runner.run(run2))
    while not marker.exists():
        await asyncio.sleep(0.02)
    task_coro.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task_coro, 15)

    assert call_order == ["cancel_run", "verify_and_restore_shared"]
    assert repo.get(Run, run2.id).status == "cancelled"
    shared = workspace / "tasks" / task.id / "shared"
    assert (shared / "spec.txt").read_text(encoding="utf-8") == "trusted-v1"
    assert stat.S_IMODE((shared / "spec.txt").stat().st_mode) & 0o222 == 0
    assert not (workspace / ".lavender" / "shared_snapshots" / run2.id).exists()


async def test_promote_mid_batch_failure_writes_nothing_and_deliver_fails_closed(repo, tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    # Part A: Stage 1 pre-validation catches existing directory target before writing anything in the batch.
    task_pre, _, run_pre = _make_task(repo)
    draft_pre = workspace / "tasks" / task_pre.id / "drafts" / run_pre.id
    draft_pre.mkdir(parents=True)
    (draft_pre / "a.txt").write_text("alpha", encoding="utf-8")
    (draft_pre / "collision").write_text("file-vs-dir", encoding="utf-8")
    shared_pre = workspace / "tasks" / task_pre.id / "shared"
    (shared_pre / "collision").mkdir(parents=True)
    repo.start_run(run_pre.id, None)
    delivered_pre = repo.finish_run(run_pre.id, "delivered")

    with pytest.raises(ValueError, match="unsafe shared target"):
        promote(repo, workspace, task_pre, delivered_pre, ["a.txt", "collision"])
    assert not (shared_pre / "a.txt").exists()
    assert not any(e.kind == "shared.promoted" for e in repo.events(conversation_id=task_pre.conversation_id))

    # Part B: Stage 3 mid-batch os.replace failure rolls back first file & leaves batch unwritten + clean.
    task, brief, run1 = _make_task(repo)
    draft1 = workspace / "tasks" / task.id / "drafts" / run1.id
    draft1.mkdir(parents=True)
    (draft1 / "existing.txt").write_text("old-v1", encoding="utf-8")
    repo.start_run(run1.id, None)
    delivered1 = repo.finish_run(run1.id, "delivered")
    promote(repo, workspace, task, delivered1, ["existing.txt"])

    shared = workspace / "tasks" / task.id / "shared"
    assert (shared / "existing.txt").read_text(encoding="utf-8") == "old-v1"

    run2 = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    draft2 = workspace / "tasks" / task.id / "drafts" / run2.id
    draft2.mkdir(parents=True)
    (draft2 / "existing.txt").write_text("new-v2", encoding="utf-8")
    (draft2 / "second.txt").write_text("brand-new", encoding="utf-8")
    repo.start_run(run2.id, None)
    delivered2 = repo.finish_run(run2.id, "delivered")

    import lavender.tasks.worker_runner as wr_mod
    real_replace = wr_mod.os.replace
    replace_calls = 0

    def fail_second_replace(src, dst, *args, **kwargs):
        nonlocal replace_calls
        replace_calls += 1
        if replace_calls == 2:
            raise OSError("simulated os.replace crash")
        return real_replace(src, dst, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(wr_mod.os, "replace", fail_second_replace)
        with pytest.raises(OSError, match="simulated os.replace crash"):
            promote(repo, workspace, task, delivered2, ["existing.txt", "second.txt"])

    assert (shared / "existing.txt").read_text(encoding="utf-8") == "old-v1"
    assert stat.S_IMODE((shared / "existing.txt").stat().st_mode) & 0o222 == 0
    assert not (shared / "second.txt").exists()
    assert not list(shared.glob(".promote*"))
    assert len([e for e in repo.events(conversation_id=task.conversation_id) if e.kind == "shared.promoted"]) == 1

    # Part C: _deliver catching promote failure sets definite non-running state and records shared.promote_failed.
    deliver_fail_worker = _write_worker(tmp_path, "deliver_fail_promote.py", """
    import json, pathlib
    pathlib.Path("first.txt").write_text("first", encoding="utf-8")
    pathlib.Path("second.txt").write_text("second", encoding="utf-8")
    print(json.dumps({
        "type": "report", "status": "delivered", "summary": "done",
        "artifacts": ["first.txt", "second.txt"],
    }), flush=True)
    """)
    task_deliv, _, run_deliv = _make_task(repo)
    replace_calls = 0
    monkeypatch.setattr(wr_mod.os, "replace", fail_second_replace)
    finished_deliv = await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(deliver_fail_worker)]).run(run_deliv), 15)
    assert finished_deliv.status == "failed"
    assert repo.get(Task, task_deliv.id).status == "waiting_user"
    promote_failed = [
        e for e in repo.events(conversation_id=task_deliv.conversation_id)
        if e.kind == "shared.promote_failed" and e.payload.get("run_id") == run_deliv.id
    ]
    assert len(promote_failed) == 1
    assert promote_failed[0].trust == "core"
    assert any(
        e.kind == "run.failed" and e.payload.get("run_id") == run_deliv.id
        for e in repo.events(conversation_id=task_deliv.conversation_id)
    )
    assert not any(e.kind == "result.created" and e.payload.get("run_id") == run_deliv.id for e in repo.events())
    assert not (workspace / "tasks" / task_deliv.id / "shared").exists()


async def test_promote_uses_authoritative_workdir_and_checks_task_and_pi_owner(repo, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    # 1. Task-root run (pi_rpc / cooldown_handoff) ignores worker-forged drafts/<run.id>/.
    task_pi, _, run_pi = _make_task(repo, context={"worker": {"kind": "pi_rpc"}})
    task_dir = workspace / "tasks" / task_pi.id
    task_dir.mkdir(parents=True)
    (task_dir / "out.txt").write_text("trusted-task-root", encoding="utf-8")
    forged_draft = task_dir / "drafts" / run_pi.id
    forged_draft.mkdir(parents=True)
    (forged_draft / "out.txt").write_text("forged-draft-payload", encoding="utf-8")
    repo.start_run(run_pi.id, None)
    delivered_pi = repo.finish_run(run_pi.id, "delivered")

    promoted = promote(repo, workspace, task_pi, delivered_pi, ["out.txt"])
    assert promoted[0]["sha256"] == _sha256(b"trusted-task-root")
    assert (task_dir / "shared" / "out.txt").read_text(encoding="utf-8") == "trusted-task-root"

    # 2. cooldown_handoff runner also runs in task_dir and ignores forged drafts/<run.id>/.
    handoff_worker = _write_worker(tmp_path, "handoff_forged_draft.py", """
    import json, pathlib
    pathlib.Path("out.txt").write_text("authoritative-handoff", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "ok", "artifacts": ["out.txt"]}), flush=True)
    """)
    task_h, _, run_h = _make_task(repo, context={"cooldown_handoff": {"from_run_id": "prev"}})
    forged_h = workspace / "tasks" / task_h.id / "drafts" / run_h.id
    forged_h.mkdir(parents=True)
    (forged_h / "out.txt").write_text("forged-handoff-draft", encoding="utf-8")
    finished_h = await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(handoff_worker)]).run(run_h), 15)
    assert finished_h.status == "delivered"
    assert (workspace / "tasks" / task_h.id / "shared" / "out.txt").read_text(encoding="utf-8") == "authoritative-handoff"
    assert promote(repo, workspace, task_h, finished_h, ["out.txt"])[0]["sha256"] == _sha256(b"authoritative-handoff")

    # 3. stored_run.task_id != task.id is rejected even if in-memory Run.task_id was spoofed.
    other_task, _, other_run = _make_task(repo)
    other_draft = workspace / "tasks" / other_task.id / "drafts" / other_run.id
    other_draft.mkdir(parents=True)
    (other_draft / "out.txt").write_text("wrong-task", encoding="utf-8")
    repo.start_run(other_run.id, None)
    delivered_other = repo.finish_run(other_run.id, "delivered")
    spoofed_run = delivered_other.model_copy(update={"task_id": task_pi.id})
    with pytest.raises(ValueError, match="does not belong to task"):
        promote(repo, workspace, task_pi, spoofed_run, ["out.txt"])

    # 4. Task-level pi.owner_unconfirmed refuses promotion even when tied to another run or no run_id.
    task_unc, brief_unc, run_unc1 = _make_task(repo)
    draft_unc1 = workspace / "tasks" / task_unc.id / "drafts" / run_unc1.id
    draft_unc1.mkdir(parents=True)
    repo.start_run(run_unc1.id, None)
    repo.finish_run(run_unc1.id, "failed")
    repo.append_event(task_unc.conversation_id, "pi.owner_unconfirmed", {
        "task_id": task_unc.id, "run_id": run_unc1.id,
    }, "core")
    run_unc2 = repo.add(Run(task_id=task_unc.id, brief_id=brief_unc.id, status="pending"))
    draft_unc2 = workspace / "tasks" / task_unc.id / "drafts" / run_unc2.id
    draft_unc2.mkdir(parents=True)
    (draft_unc2 / "out.txt").write_text("should-not-promote", encoding="utf-8")
    repo.start_run(run_unc2.id, None)
    delivered_unc2 = repo.finish_run(run_unc2.id, "delivered")
    assert promote(repo, workspace, task_unc, delivered_unc2, ["out.txt"]) == []
    assert not (workspace / "tasks" / task_unc.id / "shared").exists()

    # 5. _uses_task_root ignores runs created AFTER the target run.
    from lavender.tasks.worker_runner import _uses_task_root
    task_ord, brief_plain, run_ord1 = _make_task(repo)
    brief_later_pi = repo.add(Brief(
        task_id=task_ord.id, version=2, goal="later pi", context={"worker": {"kind": "pi_rpc"}},
    ))
    run_ord2 = repo.add(Run(task_id=task_ord.id, brief_id=brief_later_pi.id, status="delivered"))
    assert run_ord2.id != run_ord1.id
    assert not _uses_task_root(repo, task_ord, brief_plain, run_ord1, allow_pi=True)


async def test_promote_rollback_failure_preserves_backup_and_raises(repo, tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, brief, run1 = _make_task(repo)
    draft1 = workspace / "tasks" / task.id / "drafts" / run1.id
    draft1.mkdir(parents=True)
    (draft1 / "first.txt").write_text("v1-first", encoding="utf-8")
    repo.start_run(run1.id, None)
    delivered1 = repo.finish_run(run1.id, "delivered")
    promote(repo, workspace, task, delivered1, ["first.txt"])

    run2 = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    draft2 = workspace / "tasks" / task.id / "drafts" / run2.id
    draft2.mkdir(parents=True)
    (draft2 / "first.txt").write_text("v2-first", encoding="utf-8")
    (draft2 / "second.txt").write_text("v2-second", encoding="utf-8")
    repo.start_run(run2.id, None)
    delivered2 = repo.finish_run(run2.id, "delivered")

    import lavender.tasks.worker_runner as wr_mod
    real_replace = wr_mod.os.replace
    calls = 0

    def fail_second_and_rollback(src, dst, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("crash on second replace")
        if calls == 3:
            raise OSError("backup restore denied")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(wr_mod.os, "replace", fail_second_and_rollback)
    with pytest.raises(OSError, match="shared rollback incomplete.*backup restore denied"):
        promote(repo, workspace, task, delivered2, ["first.txt", "second.txt"])

    shared = workspace / "tasks" / task.id / "shared"
    baks = list(shared.glob(".promote-bak-*.tmp"))
    assert len(baks) == 1
    assert baks[0].read_text(encoding="utf-8") == "v1-first"
    assert not list(shared.glob(".promote-*.tmp")) or all(
        not p.name.startswith(".promote-") or p.name.startswith(".promote-bak-")
        for p in shared.iterdir()
    )
    assert not (shared / "second.txt").exists()


async def test_promote_replace_failure_restores_readonly(repo, tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, brief, run1 = _make_task(repo)
    draft1 = workspace / "tasks" / task.id / "drafts" / run1.id
    draft1.mkdir(parents=True)
    (draft1 / "existing.txt").write_text("old-ro", encoding="utf-8")
    repo.start_run(run1.id, None)
    delivered1 = repo.finish_run(run1.id, "delivered")
    promote(repo, workspace, task, delivered1, ["existing.txt"])

    shared = workspace / "tasks" / task.id / "shared"
    target = shared / "existing.txt"
    assert stat.S_IMODE(target.stat().st_mode) & 0o222 == 0

    run2 = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    draft2 = workspace / "tasks" / task.id / "drafts" / run2.id
    draft2.mkdir(parents=True)
    (draft2 / "existing.txt").write_text("new-rw", encoding="utf-8")
    repo.start_run(run2.id, None)
    delivered2 = repo.finish_run(run2.id, "delivered")

    import lavender.tasks.worker_runner as wr_mod
    observed_writable: list[bool] = []

    def fail_replace(src, dst, *args, **kwargs):
        if Path(dst) == target:
            observed_writable.append(bool(stat.S_IMODE(target.stat().st_mode) & 0o200))
        raise OSError("replace denied")

    monkeypatch.setattr(wr_mod.os, "replace", fail_replace)
    with pytest.raises(OSError, match="replace denied"):
        promote(repo, workspace, task, delivered2, ["existing.txt"])

    if os.name == "nt":
        assert observed_writable == [True]
    assert target.read_text(encoding="utf-8") == "old-ro"
    assert stat.S_IMODE(target.stat().st_mode) & 0o222 == 0
    assert not list(shared.glob(".promote*"))


async def test_pi_run_promote_failure_skips_checkpoint_feedback_and_fails_directly(repo, tmp_path, monkeypatch):
    from lavender.models import Feedback

    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    fake_pi = tmp_path / "fake_pi_promote_fail.py"
    fake_pi.write_text(textwrap.dedent("""
    import json, pathlib, sys
    args = sys.argv[1:]
    session_dir = pathlib.Path(args[args.index("--session-dir") + 1])
    session = session_dir / "2026-11-21T00-00-00-000Z_pi-promote-fail.jsonl"
    session.write_text('{"type":"session","id":"pi-promote-fail"}\\n', encoding="utf-8")
    def emit(kind, **fields):
        print(json.dumps({"type": kind, **fields}), flush=True)
    messages = []
    for line in sys.stdin:
        req = json.loads(line)
        kind = req["type"]
        if kind == "set_auto_retry":
            emit("response", id=req["id"], command="set_auto_retry", success=True)
        elif kind == "prompt":
            emit("response", id=req["id"], command="prompt", success=True, data={"disposition": "started"})
            emit("agent_start")
            emit("turn_start")
            user_msg = {"role": "user", "content": [{"type": "text", "text": req["message"]}], "timestamp": 1}
            messages.append(user_msg)
            with session.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"type": "message", "message": user_msg}) + "\\n")
            emit("message_end", message=user_msg)
            pathlib.Path("first.txt").write_text("pi-first", encoding="utf-8")
            pathlib.Path("second.txt").write_text("pi-second", encoding="utf-8")
            assistant_msg = {
                "role": "assistant",
                "content": [{"type": "text", "text": 'LAVENDER_REPORT {"status":"delivered","summary":"pi done","artifacts":["first.txt","second.txt"]}'}],
                "api": "openai-responses", "provider": "fake", "model": "fake",
                "usage": {"input": 10, "output": 5, "cacheRead": 0, "cacheWrite": 0, "totalTokens": 15, "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": 0}},
                "stopReason": "stop", "timestamp": 2, "durationMs": 10, "thinkingLevel": "low",
            }
            messages.append(assistant_msg)
            emit("message_end", message=assistant_msg)
            emit("turn_end", message=assistant_msg, toolResults=[])
            emit("agent_end", messages=messages, willRetry=False)
            emit("agent_settled", aborted=False)
        elif kind == "abort":
            emit("response", id=req["id"], command="abort", success=True)
    """), encoding="utf-8")

    monkeypatch.setenv("LAVENDER_PI_RPC_ARGV", json.dumps([sys.executable, "-B", str(fake_pi)]))
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    monkeypatch.setenv("LAVENDER_PI_RPC_ALLOW_UNSANDBOXED", "1")
    monkeypatch.setenv("LAVENDER_PI_SEED_HOME", str(tmp_path / "empty-pi-seed"))
    monkeypatch.delenv("LAVENDER_PI_PROVIDER", raising=False)
    monkeypatch.delenv("LAVENDER_PI_MODEL", raising=False)

    task = repo.add(Task(conversation_id="chat", goal="pi promote fail", kind="single_step", one_shot=True))
    brief = repo.add(Brief(
        task_id=task.id, version=1, goal=task.goal, budget=Budget(),
        context={"worker": {"kind": "pi_rpc"}},
    ))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    fb = repo.add(Feedback(task_id=task.id, text="keep unconsumed on promote failure"))

    import lavender.tasks.worker_runner as wr_mod
    real_replace = wr_mod.os.replace
    replace_calls = 0

    def fail_second_replace(src, dst, *args, **kwargs):
        nonlocal replace_calls
        if Path(dst).parent.name == "shared":
            replace_calls += 1
            if replace_calls == 2:
                raise OSError("simulated pi shared failure")
        return real_replace(src, dst, *args, **kwargs)

    # Record Run status transitions to verify failed never reversed from delivered.
    transitions: list[str] = []
    real_finish_run = repo.finish_run

    def spying_finish_run(run_id, status, **kwargs):
        if run_id == run.id:
            transitions.append(status)
        return real_finish_run(run_id, status, **kwargs)

    monkeypatch.setattr(repo, "finish_run", spying_finish_run)
    monkeypatch.setattr(wr_mod.os, "replace", fail_second_replace)

    runner = WorkerRunner(repo, workspace)
    finished = await asyncio.wait_for(runner.run(run), 20)

    assert finished.status == "failed"
    assert repo.get(Run, run.id).status == "failed"
    assert transitions == ["failed"]
    assert repo.get(Task, task.id).status == "waiting_user"
    events = repo.events(conversation_id=task.conversation_id)
    assert not any(e.kind == "pi.session_checkpoint" for e in events)
    assert not any(e.kind == "result.created" and e.payload.get("run_id") == run.id for e in events)
    assert not any(e.kind == "shared.promoted" and e.payload.get("run_id") == run.id for e in events)
    assert any(
        e.kind == "shared.promote_failed" and e.trust == "core" and e.payload.get("run_id") == run.id
        for e in events
    )
    unconsumed = repo.unconsumed_feedback(task.id)
    assert [item.id for item in unconsumed] == [fb.id]
    assert repo.get(Feedback, fb.id).consumed_by_run_id is None
    assert not (workspace / "tasks" / task.id / "shared").exists()


async def test_deliver_two_phase_finish_run_failure_or_non_delivered_rolls_back_shared(repo, tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    seed_worker = _write_worker(tmp_path, "seed_2pc.py", """
    import json, pathlib
    pathlib.Path("spec.txt").write_text("trusted-v1", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "v1", "artifacts": ["spec.txt"]}), flush=True)
    """)
    task, brief, run1 = _make_task(repo)
    assert (await asyncio.wait_for(
        WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(seed_worker)]).run(run1), 15)).status == "delivered"
    shared = workspace / "tasks" / task.id / "shared"
    assert (shared / "spec.txt").read_text(encoding="utf-8") == "trusted-v1"
    assert not list(shared.glob(".promote*"))

    update_worker = _write_worker(tmp_path, "update_2pc.py", """
    import json, pathlib
    pathlib.Path("spec.txt").write_text("candidate-v2", encoding="utf-8")
    pathlib.Path("extra.txt").write_text("candidate-extra", encoding="utf-8")
    print(json.dumps({"type": "report", "status": "delivered", "summary": "v2", "artifacts": ["spec.txt", "extra.txt"]}), flush=True)
    """)

    # Case A: finish_run returns non-delivered -> backup was still present during finish_run, then rolled back.
    run2 = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    real_finish_run = repo.finish_run
    baks_seen_during_finish: list[int] = []

    def finish_returns_cancelled(run_id, status, **kwargs):
        if run_id == run2.id and status == "delivered":
            baks_seen_during_finish.append(len(list(shared.glob(".promote-bak-*.tmp"))))
            return real_finish_run(run_id, "cancelled")
        return real_finish_run(run_id, status, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(repo, "finish_run", finish_returns_cancelled)
        finished2 = await asyncio.wait_for(
            WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(update_worker)]).run(run2), 15)
    assert finished2.status == "cancelled"
    assert baks_seen_during_finish == [1]
    assert (shared / "spec.txt").read_text(encoding="utf-8") == "trusted-v1"
    assert stat.S_IMODE((shared / "spec.txt").stat().st_mode) & 0o222 == 0
    assert not (shared / "extra.txt").exists()
    assert not list(shared.glob(".promote*"))
    assert not any(e.kind == "shared.promoted" and e.payload.get("run_id") == run2.id for e in repo.events())

    # Case B: finish_run raises RuntimeError -> shared/ is rolled back and exception propagates.
    run3 = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))

    def finish_raises(run_id, status, **kwargs):
        if run_id == run3.id and status == "delivered":
            assert len(list(shared.glob(".promote-bak-*.tmp"))) == 1
            raise RuntimeError("db commit crash")
        return real_finish_run(run_id, status, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(repo, "finish_run", finish_raises)
        with pytest.raises(RuntimeError, match="db commit crash"):
            await asyncio.wait_for(
                WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(update_worker)]).run(run3), 15)
    assert (shared / "spec.txt").read_text(encoding="utf-8") == "trusted-v1"
    assert stat.S_IMODE((shared / "spec.txt").stat().st_mode) & 0o222 == 0
    assert not (shared / "extra.txt").exists()
    assert not list(shared.glob(".promote*"))
    assert not any(e.kind == "shared.promoted" and e.payload.get("run_id") == run3.id for e in repo.events())

    # Case C: finish_run raises ValueError (concurrent cancel) AND rollback fails -> preserves backup, emits shared.promote_failed, raises.
    run4 = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    import lavender.tasks.worker_runner as wr_mod
    real_replace = wr_mod.os.replace

    def concurrent_cancel_before_deliver(run_id, status, **kwargs):
        if run_id == run4.id and status == "delivered":
            real_finish_run(run_id, "cancelled")
        return real_finish_run(run_id, status, **kwargs)

    def fail_bak_restore(src, dst, *args, **kwargs):
        if Path(src).name.startswith(".promote-bak-"):
            raise OSError("restore replace denied")
        return real_replace(src, dst, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(repo, "finish_run", concurrent_cancel_before_deliver)
        mp.setattr(wr_mod.os, "replace", fail_bak_restore)
        with pytest.raises(OSError, match="shared rollback incomplete.*restore replace denied"):
            await asyncio.wait_for(
                WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(update_worker)]).run(run4), 15)
    baks = list(shared.glob(".promote-bak-*.tmp"))
    assert len(baks) == 1
    assert baks[0].read_text(encoding="utf-8") == "trusted-v1"
    assert not (shared / "extra.txt").exists()
    assert any(
        e.kind == "shared.promote_failed" and e.trust == "core" and e.payload.get("run_id") == run4.id
        for e in repo.events(conversation_id=task.conversation_id)
    )
    assert not any(e.kind == "shared.promoted" and e.payload.get("run_id") == run4.id for e in repo.events())


async def test_promote_set_readonly_failure_rolls_back_replaced_file(repo, tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, brief, run1 = _make_task(repo)
    draft1 = workspace / "tasks" / task.id / "drafts" / run1.id
    draft1.mkdir(parents=True)
    (draft1 / "existing.txt").write_text("old-v1", encoding="utf-8")
    repo.start_run(run1.id, None)
    delivered1 = repo.finish_run(run1.id, "delivered")
    promote(repo, workspace, task, delivered1, ["existing.txt"])

    shared = workspace / "tasks" / task.id / "shared"
    target_existing = shared / "existing.txt"

    # A: Overwriting an existing file where set_readonly(dest_path) fails after os.replace -> restores old-v1.
    run2 = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    draft2 = workspace / "tasks" / task.id / "drafts" / run2.id
    draft2.mkdir(parents=True)
    (draft2 / "existing.txt").write_text("new-v2", encoding="utf-8")
    repo.start_run(run2.id, None)
    delivered2 = repo.finish_run(run2.id, "delivered")

    import lavender.tasks.worker_runner as wr_mod
    real_set_readonly = wr_mod.set_readonly
    failed_once = False

    def fail_first_dest_readonly(path):
        nonlocal failed_once
        if Path(path) == target_existing and not failed_once:
            failed_once = True
            raise OSError("chmod readonly denied")
        return real_set_readonly(path)

    with monkeypatch.context() as mp:
        mp.setattr(wr_mod, "set_readonly", fail_first_dest_readonly)
        with pytest.raises(OSError, match="chmod readonly denied"):
            promote(repo, workspace, task, delivered2, ["existing.txt"])

    assert target_existing.read_text(encoding="utf-8") == "old-v1"
    assert stat.S_IMODE(target_existing.stat().st_mode) & 0o222 == 0
    assert not list(shared.glob(".promote*"))
    assert len([e for e in repo.events(conversation_id=task.conversation_id) if e.kind == "shared.promoted"]) == 1

    # B: Newly created file where set_readonly(dest_path) fails after os.replace -> unlinked on rollback.
    run3 = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    draft3 = workspace / "tasks" / task.id / "drafts" / run3.id
    draft3.mkdir(parents=True)
    (draft3 / "brand_new.txt").write_text("fresh", encoding="utf-8")
    repo.start_run(run3.id, None)
    delivered3 = repo.finish_run(run3.id, "delivered")
    target_new = shared / "brand_new.txt"

    def fail_new_dest_readonly(path):
        if Path(path) == target_new:
            raise OSError("new file chmod denied")
        return real_set_readonly(path)

    with monkeypatch.context() as mp:
        mp.setattr(wr_mod, "set_readonly", fail_new_dest_readonly)
        with pytest.raises(OSError, match="new file chmod denied"):
            promote(repo, workspace, task, delivered3, ["brand_new.txt"])

    assert not target_new.exists()
    assert not list(shared.glob(".promote*"))
    assert len([e for e in repo.events(conversation_id=task.conversation_id) if e.kind == "shared.promoted"]) == 1


async def test_promote_missing_backup_preserves_target_and_reports_incomplete(repo, tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    task, brief, run1 = _make_task(repo)
    draft1 = workspace / "tasks" / task.id / "drafts" / run1.id
    draft1.mkdir(parents=True)
    (draft1 / "keep.txt").write_text("v1-precious", encoding="utf-8")
    repo.start_run(run1.id, None)
    delivered1 = repo.finish_run(run1.id, "delivered")
    promote(repo, workspace, task, delivered1, ["keep.txt"])

    shared = workspace / "tasks" / task.id / "shared"
    keep_target = shared / "keep.txt"

    run2 = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    draft2 = workspace / "tasks" / task.id / "drafts" / run2.id
    draft2.mkdir(parents=True)
    (draft2 / "keep.txt").write_text("v2-replaced", encoding="utf-8")
    (draft2 / "second.txt").write_text("v2-second", encoding="utf-8")
    repo.start_run(run2.id, None)
    delivered2 = repo.finish_run(run2.id, "delivered")

    import lavender.tasks.worker_runner as wr_mod
    from lavender.tasks.snapshots import set_writable
    real_replace = wr_mod.os.replace
    calls = 0

    def delete_bak_then_crash_second(src, dst, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            result = real_replace(src, dst, *args, **kwargs)
            for bak in shared.glob(".promote-bak-*.tmp"):
                set_writable(bak)
                bak.unlink()
            return result
        raise OSError("crash on second replace")

    monkeypatch.setattr(wr_mod.os, "replace", delete_bak_then_crash_second)
    with pytest.raises(OSError, match="shared rollback incomplete.*missing backup"):
        promote(repo, workspace, task, delivered2, ["keep.txt", "second.txt"])

    # Existing target with missing backup must NOT be unlinked.
    assert keep_target.exists()
    assert keep_target.read_text(encoding="utf-8") == "v2-replaced"
    assert not (shared / "second.txt").exists()
    assert len([e for e in repo.events(conversation_id=task.conversation_id) if e.kind == "shared.promoted"]) == 1

