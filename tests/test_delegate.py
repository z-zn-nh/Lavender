"""Tests for W4k: one-layer Lead delegation, fanout cap, W4g promotion, inbox facts, and global slots."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import textwrap
from datetime import timedelta

import pytest

from conftest import until
from lavender.db import Repository
from lavender.constants import (
    MAX_DELEGATE_FANOUT,
    MAX_DELEGATE_FANOUT_LIMIT,
    MIN_DELEGATE_FANOUT,
    max_delegate_fanout,
    validate_max_delegate_fanout,
)
from lavender.model import ChatResponse, ToolCall
from lavender.models import Approval, Brief, Result, Run, Task, Usage
from lavender.models.common import Budget, utcnow
from lavender.tasks import DelegationError, Scheduler, delegate_tasks
from lavender.tasks.delegate import OUTLINE_TOOL, active_delegated_children, is_delegated_child, on_child_finished
from lavender.tasks.snapshots import set_readonly
from lavender.tasks.worker_runner import WorkerRunner, _Outcome
from lavender.worker.pi_rpc import parse_control_command, parse_delegate_command


@pytest.fixture(autouse=True)
def pass_fixture_signals(monkeypatch):
    worker_env = WorkerRunner._worker_env

    def fixture_env(self, brief, **kwargs):
        env = worker_env(self, brief, **kwargs)
        for key in ("LAVENDER_DELEGATE_MARKERS", "LAVENDER_SLOW_PARENT_SIGNAL"):
            if key in os.environ:
                env[key] = os.environ[key]
        return env

    monkeypatch.setattr(WorkerRunner, "_worker_env", fixture_env)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


FAKE_DELEGATE_PI = r'''
import json
import os
from pathlib import Path
import sys
import time

mode = sys.argv[1]
args = sys.argv[2:]
assert args[args.index("--mode") + 1] == "rpc"
session_dir = Path(args[args.index("--session-dir") + 1])
session = (
    Path(args[args.index("--session") + 1])
    if "--session" in args
    else session_dir / "2026-11-21T00-00-00-000Z_delegate-session.jsonl"
)
resumed = "--session" in args
if not resumed:
    with session.open("x", encoding="utf-8") as handle:
        handle.write('{"type":"session","id":"delegate-session"}\n')

usage = dict(
    input=100,
    output=20,
    cacheRead=0,
    cacheWrite=0,
    totalTokens=120,
    cost=dict(input=1, output=1, cacheRead=0, cacheWrite=0, total=2, totalFromProvider=True),
)
messages = []


def emit(kind, **fields):
    print(json.dumps(dict(type=kind, **fields)), flush=True)


def response(command, data=None, *, error=None):
    emit(
        "response",
        id=command["id"],
        command=command["type"],
        success=error is None,
        **({"error": error} if error is not None else {}),
        **({"data": data} if data is not None else {}),
    )


def turn(text):
    msg = dict(
        role="assistant",
        content=[dict(type="text", text=text)],
        api="openai-responses",
        provider="fake",
        model="fake",
        usage=usage,
        stopReason="stop",
        timestamp=1795143673898,
    )
    messages.append(msg)
    emit("message_end", message=msg)
    emit("turn_end", message=msg, toolResults=[])


def write_control(payload):
    ctrl = Path(".lavender/pi-control.jsonl")
    ctrl.parent.mkdir(parents=True, exist_ok=True)
    with ctrl.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload) + "\n")


for raw in sys.stdin:
    req = json.loads(raw)
    if req["type"] == "prompt":
        response(req, {"disposition": "started"})
        emit("agent_start")
        emit("turn_start")
        Path("prompts.jsonl").open("a", encoding="utf-8").write(req["message"] + "\n")
        if mode == "lead-two-children" and not resumed:
            write_control(
                {
                    "cmd": "delegate",
                    "request_id": "req-two",
                    "children": [
                        {"key": "alpha", "goal": "Write alpha note"},
                        {"key": "beta", "goal": "Write beta note"},
                    ],
                }
            )
            turn('LAVENDER_REPORT {"status":"delivered","summary":"delegated 2 children"}')
            emit("agent_end", messages=messages, willRetry=False)
            emit("agent_settled", aborted=False)
        elif mode == "lead-two-children" and resumed:
            # Verify shared/delegates/ exists and read its files during Lead wake turn.
            delegates_dir = Path("shared/delegates")
            found = sorted(p.relative_to("shared").as_posix() for p in delegates_dir.rglob("*") if p.is_file())
            summary = "synthesized:" + ",".join(found)
            Path("final.txt").write_text(summary, encoding="utf-8")
            turn("LAVENDER_REPORT " + json.dumps({
                "status": "delivered",
                "summary": summary,
                "artifacts": ["final.txt"],
            }))
            emit("agent_end", messages=messages, willRetry=False)
            emit("agent_settled", aborted=False)
        elif mode == "child-attempt":
            write_control(
                {
                    "cmd": "delegate",
                    "request_id": "req-nested",
                    "children": [{"key": "grand", "goal": "Nested work"}],
                }
            )
            turn('LAVENDER_REPORT {"status":"delivered","summary":"child finished"}')
            emit("agent_end", messages=messages, willRetry=False)
            emit("agent_settled", aborted=False)
        elif mode == "over-fanout":
            write_control(
                {
                    "cmd": "delegate",
                    "request_id": "req-over",
                    "children": [{"goal": f"Sub {i}"} for i in range(6)],
                }
            )
            turn('LAVENDER_REPORT {"status":"delivered","summary":"fanout requested"}')
            emit("agent_end", messages=messages, willRetry=False)
            emit("agent_settled", aborted=False)
        elif mode == "lead-stuck-then-wake" and not resumed:
            write_control(
                {
                    "cmd": "delegate",
                    "request_id": "req-stuck",
                    "children": [
                        {"key": "good", "goal": "Write alpha note"},
                        {"key": "bad", "goal": "Write beta note"},
                    ],
                }
            )
            turn('LAVENDER_REPORT {"status":"stuck","question":"Waiting for delegated children"}')
            emit("agent_end", messages=messages, willRetry=False)
            emit("agent_settled", aborted=False)
        elif mode == "lead-stuck-then-wake" and resumed:
            turn('LAVENDER_REPORT {"status":"delivered","summary":"handled child results"}')
            emit("agent_end", messages=messages, willRetry=False)
            emit("agent_settled", aborted=False)
        elif mode == "slow-parent":
            write_control(
                {
                    "cmd": "delegate",
                    "request_id": "req-concurrent",
                    "children": [{"key": "fast", "goal": "Finish while parent runs"}],
                }
            )
            child_done = Path(os.environ["LAVENDER_SLOW_PARENT_SIGNAL"])
            deadline = time.monotonic() + 10.0
            while not child_done.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            turn('LAVENDER_REPORT {"status":"delivered","summary":"parent done after child"}')
            emit("agent_end", messages=messages, willRetry=False)
            emit("agent_settled", aborted=False)
'''


def _configure_unsandboxed_delegate_pi(tmp_path: Path, monkeypatch, mode: str) -> None:
    fake = tmp_path / "fake_delegate_pi.py"
    fake.write_text(FAKE_DELEGATE_PI, encoding="utf-8")
    monkeypatch.setenv("LAVENDER_PI_RPC_ARGV", json.dumps([sys.executable, "-B", str(fake), mode]))
    monkeypatch.setenv("LAVENDER_PI_PRICES", '{"input": 2, "output": 8, "cacheRead": 0.5}')
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    monkeypatch.setenv("LAVENDER_PI_RPC_ALLOW_UNSANDBOXED", "1")
    monkeypatch.setenv("LAVENDER_PI_SEED_HOME", str(tmp_path / "empty-pi-test-seed"))
    monkeypatch.delenv("LAVENDER_PI_PROVIDER", raising=False)
    monkeypatch.delenv("LAVENDER_PI_MODEL", raising=False)


def _write_worker_script(tmp_path: Path, name: str, source: str) -> Path:
    path = tmp_path / name
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return path


def _make_lead_task(repo, goal: str = "Coordinate split task", *, worker_kind: str = "pi_rpc"):
    task = repo.add(Task(conversation_id="chat", goal=goal, kind="single_step", one_shot=True))
    ctx = {"worker": {"kind": worker_kind}} if worker_kind else {}
    brief = repo.add(Brief(task_id=task.id, version=1, goal=goal, context=ctx))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    return task, brief, run


def _approve_outline(repo, lead):
    # These W4k cases start after approval, not at the Run that paused for it.
    approval = repo.add(Approval(conversation_id=lead.conversation_id, task_id=lead.id,
                                 tool_name=OUTLINE_TOOL, action_tiers=[],
                                 arguments={"draft": "Plan\nDelegate\nReview"}))
    repo.decide_approval(approval.id, "approved")


def test_pi_rpc_parse_delegate_control_commands():
    cmd, event = parse_control_command({
        "cmd": "delegate",
        "request_id": "req-1",
        "children": [
            {"id": "step-a", "goal": "Inspect module A", "verify": [["pytest", "-q"]]},
            {"name": "step-b", "goal": "Inspect module B", "handoff_note": "Check edge cases"},
        ],
    })
    assert cmd == "delegate"
    assert event.request_id == "req-1"
    assert [c.key for c in event.children] == ["step-a", "step-b"]
    assert event.children[0].verify == [["pytest", "-q"]]
    assert event.children[1].handoff_note == "Check edge cases"

    with pytest.raises(ValueError, match="goal"):
        parse_delegate_command({"cmd": "delegate", "children": [{"goal": "   "}]})
    with pytest.raises(ValueError, match="children"):
        parse_delegate_command({"cmd": "delegate"})


async def test_lead_delegates_children(repo, tmp_path, monkeypatch):
    _configure_unsandboxed_delegate_pi(tmp_path, monkeypatch, "lead-two-children")
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    # Each child process spawns its own `python -m lavender.worker`, reading single_child_model.json from index 0.
    single_child_script = tmp_path / "single_child_model.json"
    single_child_script.write_text(
        json.dumps([
            ChatResponse(
                tool_calls=[
                    ToolCall(
                        name="write_file",
                        arguments={"path": "out/note.txt", "content": "isolated child draft content"},
                    )
                ],
                usage=Usage(input_tokens=5, output_tokens=5),
            ).model_dump(mode="json"),
            ChatResponse(
                tool_calls=[
                    ToolCall(
                        name="finish",
                        arguments={
                            "status": "delivered",
                            "summary": "subtask complete",
                            "artifacts": ["out/note.txt"],
                        },
                    )
                ],
                usage=Usage(input_tokens=5, output_tokens=5),
            ).model_dump(mode="json"),
        ]),
        encoding="utf-8",
    )
    monkeypatch.setenv("LAVENDER_WORKER_MODEL", f"fake:{single_child_script}")

    lead, _, lead_run = _make_lead_task(repo, "Split into two isolated sub-workers")
    _approve_outline(repo, lead)
    scheduler = Scheduler(repo, workspace)
    try:
        scheduler.tick()

        await asyncio.wait_for(scheduler.drain(), 15.0)
        child_facts = _delegate_facts(repo, lead.id)
        assert len(child_facts) == 2
        assert repo.list(Run, task_id=lead.id, status="delivered") == [repo.get(Run, lead_run.id)]
        scheduler.tick(max(fact.created_at for fact in child_facts) + timedelta(seconds=3))
        await asyncio.wait_for(scheduler.drain(), 15.0)
    finally:
        await scheduler.close()

    children = repo.list(Task, parent_task_id=lead.id)
    assert len(children) == 2
    for child in children:
        assert child.kind == "single_step"
        assert child.one_shot is True
        assert child.parent_task_id == lead.id
        assert child.step_id is not None and child.step_id.startswith("delegate:req-two:")
        assert child.status == "completed"
        assert is_delegated_child(repo, child)
        c_runs = repo.list(Run, task_id=child.id)
        assert len(c_runs) == 1
        assert c_runs[0].status == "delivered"

        # Independent W4g draft cell under tasks/<child_id>/drafts/<child_run_id>/
        draft_dir = workspace / "tasks" / child.id / "drafts" / c_runs[0].id
        assert (draft_dir / "out" / "note.txt").is_file()

        # W4g shared promotion in child's shared/ AND parent's shared/delegates/<child_id>/
        child_shared = workspace / "tasks" / child.id / "shared" / "out" / "note.txt"
        parent_shared = workspace / "tasks" / lead.id / "shared" / "delegates" / child.id / "out" / "note.txt"
        assert child_shared.is_file()
        assert parent_shared.is_file()
        assert child_shared.read_bytes() == parent_shared.read_bytes()
        mode_bits = stat.S_IMODE(parent_shared.lstat().st_mode)
        assert not (mode_bits & stat.S_IWUSR)

    # Confirm draft cells were distinct directories
    drafts = {
        (workspace / "tasks" / c.id / "drafts" / repo.list(Run, task_id=c.id)[0].id).resolve()
        for c in children
    }
    assert len(drafts) == 2

    # Confirm Lead woke and synthesized both promoted delegate files
    lead_final_result = repo.list(Result, task_id=lead.id)[-1]
    assert "synthesized:" in lead_final_result.summary
    for c in children:
        assert f"delegates/{c.id}/out/note.txt" in lead_final_result.summary


async def test_child_cannot_delegate(repo, tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    lead, _, _ = _make_lead_task(repo, "Parent Lead", worker_kind="")
    runner = WorkerRunner(repo, workspace)

    # Create one child task under Lead.
    res = runner.request_delegate(lead.id, [{"key": "child1", "goal": "Do subtask"}])
    child_id = res["children"][0]["task_id"]

    # 1. Direct core request from a child task must be rejected (one layer only).
    with pytest.raises(DelegationError, match="one layer only"):
        runner.request_delegate(child_id, [{"key": "grand", "goal": "Should fail"}])
    assert repo.list(Task, parent_task_id=child_id) == []
    rejected = [
        e for e in repo.events(conversation_id="chat")
        if e.kind == "delegate.rejected" and e.trust == "core" and e.payload.get("task_id") == child_id
    ]
    assert len(rejected) == 1
    assert "one layer only" in rejected[0].payload["reason"]

    # 2. Pi RPC control-file delegate emitted by a child task is also rejected by core.
    _configure_unsandboxed_delegate_pi(tmp_path, monkeypatch, "child-attempt")
    child2 = repo.add(Task(
        conversation_id="chat",
        goal="Child running Pi",
        kind="single_step",
        one_shot=True,
        parent_task_id=lead.id,
        step_id="delegate:manual:0",
    ))
    child2_brief = repo.add(Brief(
        task_id=child2.id,
        version=1,
        goal="Child running Pi",
        context={"worker": {"kind": "pi_rpc"}, "delegate": {"parent_task_id": lead.id}},
    ))
    child2_run = repo.add(Run(task_id=child2.id, brief_id=child2_brief.id, status="pending"))
    finished = await asyncio.wait_for(WorkerRunner(repo, workspace).run(child2_run), 15.0)
    assert finished.status == "delivered"
    assert repo.list(Task, parent_task_id=child2.id) == []
    rejected_pi = [
        e for e in repo.events(conversation_id="chat")
        if e.kind == "delegate.rejected" and e.trust == "core" and e.payload.get("task_id") == child2.id
    ]
    assert len(rejected_pi) == 1
    assert "one layer only" in rejected_pi[0].payload["reason"]


async def test_fanout_cap(repo, tmp_path, monkeypatch):
    # Constant bounds & validation tests
    assert MIN_DELEGATE_FANOUT == 1
    assert MAX_DELEGATE_FANOUT >= 3
    assert MAX_DELEGATE_FANOUT <= MAX_DELEGATE_FANOUT_LIMIT
    assert validate_max_delegate_fanout(MAX_DELEGATE_FANOUT) == MAX_DELEGATE_FANOUT

    for bad in (0, -1, MAX_DELEGATE_FANOUT_LIMIT + 1, True, "5"):
        with pytest.raises(ValueError, match="MAX_DELEGATE_FANOUT"):
            validate_max_delegate_fanout(bad)  # type: ignore[arg-type]

    assert max_delegate_fanout({"LAVENDER_MAX_DELEGATE_FANOUT": "3"}) == 3
    with pytest.raises(ValueError, match="MAX_DELEGATE_FANOUT"):
        max_delegate_fanout({"LAVENDER_MAX_DELEGATE_FANOUT": "0"})
    with pytest.raises(ValueError, match="MAX_DELEGATE_FANOUT"):
        max_delegate_fanout({"LAVENDER_MAX_DELEGATE_FANOUT": "999"})

    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    lead, _, _ = _make_lead_task(repo, "Lead fanout check", worker_kind="")
    runner = WorkerRunner(repo, workspace)

    # Empty split rejected
    with pytest.raises(DelegationError, match="at least one"):
        runner.request_delegate(lead.id, [])
    assert repo.list(Task, parent_task_id=lead.id) == []

    # Exceeding MAX_DELEGATE_FANOUT rejected
    too_many = [{"key": f"k{i}", "goal": f"Subtask {i}"} for i in range(MAX_DELEGATE_FANOUT + 1)]
    with pytest.raises(DelegationError, match="MAX_DELEGATE_FANOUT"):
        runner.request_delegate(lead.id, too_many)
    assert repo.list(Task, parent_task_id=lead.id) == []

    # Control-file delegate > MAX_DELEGATE_FANOUT rejected cleanly
    monkeypatch.setenv("LAVENDER_MAX_DELEGATE_FANOUT", "5")
    _configure_unsandboxed_delegate_pi(tmp_path, monkeypatch, "over-fanout")
    pi_lead, _, pi_run = _make_lead_task(repo, "Pi over-fanout")
    finished = await asyncio.wait_for(WorkerRunner(repo, workspace).run(pi_run), 15.0)
    assert finished.status == "delivered"
    assert repo.list(Task, parent_task_id=pi_lead.id) == []
    rejected = [
        e for e in repo.events(conversation_id="chat")
        if e.kind == "delegate.rejected" and e.trust == "core" and e.payload.get("task_id") == pi_lead.id
    ]
    assert len(rejected) == 1
    assert rejected[0].payload["requested_count"] == 6
    assert rejected[0].payload["max_fanout"] == 5


async def test_child_results_arrive_as_inbox_facts(repo, tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    # Use a custom child worker script for deterministic delayed + failure vs delivery behavior,
    # while Lead is a genuine Pi RPC dossier that sticks waiting for children then wakes on inbox facts.
    _configure_unsandboxed_delegate_pi(tmp_path, monkeypatch, "lead-stuck-then-wake")

    child_script = _write_worker_script(tmp_path, "mixed_child.py", """
        import json, pathlib, sys, time
        ticket = json.load(open(sys.argv[1], encoding="utf-8"))
        key = ticket["context"]["delegate"]["key"]
        if key == "good":
            pathlib.Path("reports").mkdir(parents=True, exist_ok=True)
            pathlib.Path("reports/alpha.txt").write_text("alpha payload", encoding="utf-8")
            print(json.dumps({
                "type": "report",
                "status": "delivered",
                "summary": "alpha succeeded",
                "artifacts": ["reports/alpha.txt"],
            }), flush=True)
        else:
            # Delay slightly longer so we also verify Lead waits for all children to complete.
            time.sleep(0.15)
            pathlib.Path("bad.txt").write_text("should never promote", encoding="utf-8")
            print(json.dumps({
                "type": "report",
                "status": "failed",
                "reason": "beta hit deterministic error",
                "retryable": False,
            }), flush=True)
    """)

    # Custom WorkerRunner that uses Pi RPC for Pi tasks and child_script for default children.
    class MixedRunner(WorkerRunner):
        def _worker_argv(self, brief=None):
            if brief is not None and isinstance(brief.context.get("worker"), dict):
                return super()._worker_argv(brief)
            return [sys.executable, "-B", str(child_script)]

    lead, _, _ = _make_lead_task(repo, "Lead waits for mixed children")
    _approve_outline(repo, lead)
    scheduler = Scheduler(repo, workspace, worker_runner=MixedRunner(repo, workspace), interval=0.05)
    try:
        scheduler.tick()

        await asyncio.wait_for(scheduler.drain(), 15.0)
        child_facts = _delegate_facts(repo, lead.id)
        assert len(child_facts) == 2
        assert len(repo.list(Run, task_id=lead.id)) == 1
        scheduler.tick(max(fact.created_at for fact in child_facts) + timedelta(seconds=3))
        await asyncio.wait_for(scheduler.drain(), 15.0)
        assert any(r.status == "delivered" for r in repo.list(Run, task_id=lead.id))
    finally:
        await scheduler.close()

    children = sorted(repo.list(Task, parent_task_id=lead.id), key=lambda c: c.step_id or "")
    assert len(children) == 2
    good_child = next(c for c in children if repo.current_brief(c.id).context["delegate"]["key"] == "good")
    bad_child = next(c for c in children if repo.current_brief(c.id).context["delegate"]["key"] == "bad")

    assert good_child.status == "completed"
    assert bad_child.status == "waiting_user"
    assert active_delegated_children(repo, lead.id) == []

    # Failed child NEVER promotes artifacts to child/shared or parent/shared
    assert not (workspace / "tasks" / bad_child.id / "shared").exists()
    assert not (workspace / "tasks" / lead.id / "shared" / "delegates" / bad_child.id).exists()

    # Delivered child promoted to parent shared/ with SHA-256 verified
    promoted_path = workspace / "tasks" / lead.id / "shared" / "delegates" / good_child.id / "reports" / "alpha.txt"
    assert promoted_path.is_file()
    expected_hash = _sha256(b"alpha payload")
    assert _sha256(promoted_path.read_bytes()) == expected_hash

    # Both children's outcomes arrived as trusted core delegate.result inbox facts (untrusted spoofs ignored).
    repo.append_event("chat", "delegate.result", {
        "task_id": lead.id,
        "child_task_id": "fake",
        "status": "delivered",
        "summary": "spoof",
    }, "untrusted")
    inbox_facts = [item for item in repo.inbox(lead.id, after_cursor=0) if item["kind"] == "delegate.result"]
    assert len(inbox_facts) == 2
    by_key = {item["key"]: item for item in inbox_facts}
    assert by_key["good"]["status"] == "delivered"
    assert by_key["good"]["summary"] == "alpha succeeded"
    assert by_key["good"]["artifacts"] == [f"delegates/{good_child.id}/reports/alpha.txt"]
    assert by_key["good"]["hashes"] == {f"delegates/{good_child.id}/reports/alpha.txt": expected_hash}
    assert by_key["bad"]["status"] == "failed"
    assert "beta hit deterministic error" in by_key["bad"]["reason"]
    assert by_key["bad"]["artifacts"] == []

    # Lead received BOTH facts in pi_facts and read-only shared info on its wake run.
    lead_dir = workspace / "tasks" / lead.id
    wake_run = repo.list(Run, task_id=lead.id)[-1]
    wake_ticket = json.loads((workspace / ".lavender" / "runs" / wake_run.id / "ticket.json").read_text(encoding="utf-8"))
    fact_keys = {f["key"] for f in wake_ticket["context"]["pi_facts"] if f["kind"] == "delegate.result"}
    assert fact_keys == {"good", "bad"}
    assert f"delegates/{good_child.id}/reports/alpha.txt" in wake_ticket["context"]["shared"]["files"]
    assert wake_ticket["context"]["shared"]["read_only"] is True
    assert lead_dir.exists()


async def _wait_fs(predicate, timeout: float = 10.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.02)


async def test_children_respect_global_slots(repo, tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    markers = tmp_path / "markers"
    markers.mkdir(parents=True)
    monkeypatch.setenv("LAVENDER_DELEGATE_MARKERS", str(markers))

    gate_worker = _write_worker_script(tmp_path, "gate_child.py", """
        import json, os, pathlib, sys, time
        ticket = json.load(open(sys.argv[1], encoding="utf-8"))
        key = ticket["context"]["delegate"]["key"]
        markers = pathlib.Path(os.environ["LAVENDER_DELEGATE_MARKERS"])
        (markers / f"{key}.started").write_text(key, encoding="utf-8")
        with (markers / "order.log").open("a", encoding="utf-8") as handle:
            handle.write(key + "\\n")
        release = markers / f"{key}.release"
        deadline = time.monotonic() + 15.0
        while not release.exists():
            if time.monotonic() > deadline:
                print(json.dumps({"type": "report", "status": "failed", "reason": "timeout"}), flush=True)
                sys.exit(0)
            time.sleep(0.02)
        print(json.dumps({"type": "report", "status": "delivered", "summary": f"ok:{key}", "artifacts": []}), flush=True)
    """)

    # Also start an unrelated active single_step task holding 1 of the 3 global slots.
    other_worker = _write_worker_script(tmp_path, "other_slot_worker.py", """
        import json, os, pathlib, sys, time
        markers = pathlib.Path(os.environ["LAVENDER_DELEGATE_MARKERS"])
        (markers / "other.started").write_text("other", encoding="utf-8")
        release = markers / "other.release"
        deadline = time.monotonic() + 15.0
        while not release.exists():
            if time.monotonic() > deadline:
                sys.exit(1)
            time.sleep(0.02)
        print(json.dumps({"type": "report", "status": "delivered", "summary": "other ok", "artifacts": []}), flush=True)
    """)

    other_task = repo.add(Task(conversation_id="chat", goal="other slot", kind="single_step", one_shot=True))
    other_brief = repo.add(Brief(
        task_id=other_task.id,
        version=1,
        goal="other slot",
        context={"worker": {"kind": "external", "cli": "mock"}},
    ))
    other_run = repo.add(Run(task_id=other_task.id, brief_id=other_brief.id, status="pending"))

    class SlotRunner(WorkerRunner):
        def _worker_argv(self, brief=None):
            if brief is not None and isinstance(brief.context.get("delegate"), dict):
                return [sys.executable, "-B", str(gate_worker)]
            return [sys.executable, "-B", str(other_worker)]

    runner = SlotRunner(repo, workspace, worker_argv=[sys.executable])
    scheduler = Scheduler(repo, workspace, worker_runner=runner, max_active_workers=3)
    try:
        lead, _, lead_run = _make_lead_task(repo, "Lead slot test", worker_kind="")
        # Lead has already finished its delegation turn so only `other_task` + delegated children compete for slots.
        repo.finish_run(lead_run.id, "delivered")
        repo.update_task(lead.id, status="completed")
        # Delegate 4 children while `other` occupies 1 slot -> at most 2 children can run initially (1 + 2 == 3).
        specs = [{"key": f"c{i}", "goal": f"Child {i}"} for i in range(4)]
        runner.request_delegate(lead.id, specs)

        scheduler.tick()
        # Wait for 3 tasks (other + c0 + c1) to start.
        await _wait_fs(lambda: len(list(markers.glob("*.started"))) == 3, timeout=10.0)
        await asyncio.sleep(0.1)
        started_names = sorted(p.stem.removesuffix(".started") for p in markers.glob("*.started"))
        assert started_names == ["c0", "c1", "other"]
        # c2 and c3 MUST still be pending behind the global W4j slot cap of 3.
        children = sorted(repo.list(Task, parent_task_id=lead.id), key=lambda c: c.step_id or "")
        assert repo.list(Run, task_id=children[2].id)[-1].status == "pending"
        assert repo.list(Run, task_id=children[3].id)[-1].status == "pending"

        # Release other and c0 -> c2 and c3 spawn cleanly without exceeding 3 concurrent slots.
        (markers / "other.release").write_text("go", encoding="utf-8")
        (markers / "c0.release").write_text("go", encoding="utf-8")
        await _wait_fs(lambda: (markers / "c2.started").exists() and (markers / "c3.started").exists(), timeout=10.0)
        (markers / "c1.release").write_text("go", encoding="utf-8")
        (markers / "c2.release").write_text("go", encoding="utf-8")
        (markers / "c3.release").write_text("go", encoding="utf-8")
        await asyncio.wait_for(scheduler.drain(), 10.0)
    finally:
        for name in ("other", "c0", "c1", "c2", "c3"):
            (markers / f"{name}.release").write_text("go", encoding="utf-8")
        await scheduler.close()

    order = (markers / "order.log").read_text(encoding="utf-8").splitlines()
    assert set(order[:2]) == {"c0", "c1"}
    assert set(order[2:]) == {"c2", "c3"}
    assert all(repo.get(Task, c.id).status == "completed" for c in children)


async def test_delegate_parent_running_defers_shared_promotion_safely(repo, tmp_path, monkeypatch):
    """Child finishing while Lead is mid-run must not trigger read-only shared/ tamper detection."""
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    signal_file = tmp_path / "child_finished.flag"
    monkeypatch.setenv("LAVENDER_SLOW_PARENT_SIGNAL", str(signal_file))
    _configure_unsandboxed_delegate_pi(tmp_path, monkeypatch, "slow-parent")

    fast_child = _write_worker_script(tmp_path, "fast_child.py", """
        import json, pathlib
        pathlib.Path("artifact.txt").write_text("concurrent child bytes", encoding="utf-8")
        print(json.dumps({
            "type": "report",
            "status": "delivered",
            "summary": "fast child ok",
            "artifacts": ["artifact.txt"],
        }), flush=True)
    """)

    class ConcurrentRunner(WorkerRunner):
        def _worker_argv(self, brief=None):
            if brief is not None and isinstance(brief.context.get("worker"), dict):
                return super()._worker_argv(brief)
            return [sys.executable, "-B", str(fast_child)]

    lead, _, _ = _make_lead_task(repo, "Concurrent Lead")
    _approve_outline(repo, lead)
    # Pre-seed parent shared/ so _capture_shared_baseline creates a baseline snapshot for Lead.
    existing_shared = workspace / "tasks" / lead.id / "shared"
    existing_shared.mkdir(parents=True)
    (existing_shared / "seed.txt").write_text("seed", encoding="utf-8")

    runner = ConcurrentRunner(repo, workspace)
    scheduler = Scheduler(repo, workspace, worker_runner=runner, interval=0.05)
    scheduler.start()
    try:
        # Signal Lead once child task completes.
        await until(
            repo,
            lambda: len(repo.list(Task, parent_task_id=lead.id)) == 1
            and repo.list(Task, parent_task_id=lead.id)[0].status == "completed",
        )
        child = repo.list(Task, parent_task_id=lead.id)[0]
        assert not _delegate_facts(repo, lead.id)
        assert [t.id for t in active_delegated_children(repo, lead.id)] == [child.id]
        signal_file.write_text("done", encoding="utf-8")

        # Wait for Lead to finish cleanly without shared/ tamper failure.
        await until(
            repo,
            lambda: repo.get(Task, lead.id).status == "completed",
        )
        first_run = repo.list(Run, task_id=lead.id)[0]
        assert first_run.status == "delivered"

        # Deferred parent promotion must now be present on disk as read-only!
        promoted = existing_shared / "delegates" / child.id / "artifact.txt"
        assert promoted.is_file()
        assert promoted.read_text(encoding="utf-8") == "concurrent child bytes"
        assert (existing_shared / "seed.txt").read_text(encoding="utf-8") == "seed"
    finally:
        signal_file.write_text("done", encoding="utf-8")
        await scheduler.close()


def test_delegate_rejects_unsafe_verify(repo, tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)
    lead, _, _ = _make_lead_task(repo, "Unsafe verify guard", worker_kind="")

    for bad_verify in (
        [["../escape.py"]],
        [[str(tmp_path / "abs.py")]],
        [[".lavender/internal.py"]],
        [["pytest", "-q"]],
    ):
        with pytest.raises(DelegationError, match="verify"):
            delegate_tasks(
                repo,
                lead.id,
                [{"key": "bad", "goal": "Check safety", "verify": bad_verify}],
                workspace=workspace,
            )
    assert repo.list(Task, parent_task_id=lead.id) == []


def test_delegate_control_uses_run_brief_verify_and_clamps_each_budget(repo, tmp_path):
    lead = repo.add(Task(conversation_id="chat", goal="Lead"))
    approved = repo.add(Brief(task_id=lead.id, version=1, goal=lead.goal,
                              verify=[["pytest", "-q"], ["checks.py"]],
                              budget=Budget(max_tokens=100, max_cost_usd=3, max_seconds=10)))
    run = repo.add(Run(task_id=lead.id, brief_id=approved.id, status="running"))
    repo.version_brief(approved, verify=[["pytest", "new-tests"]])
    runner = WorkerRunner(repo, tmp_path)

    for verify in ([["pytest", "-q", "other-tests"]], [["pytest", "new-tests"]],
                   [["pytest", "-q"], ["pytest", "-q"]]):
        event = parse_delegate_command({"cmd": "delegate", "children": [{"goal": "child", "verify": verify}]})
        with pytest.raises(DelegationError, match="subset"):
            runner._handle_delegate_event(lead, run, event)
    assert repo.list(Task, parent_task_id=lead.id) == []

    _approve_outline(repo, lead)
    event = parse_delegate_command({"cmd": "delegate", "children": [
        {"goal": "empty", "budget": {}},
        {"goal": "clamped", "verify": [["checks.py"]],
         "budget": {"max_tokens": 200, "max_cost_usd": None, "max_seconds": 4}},
    ]})
    created = runner._handle_delegate_event(lead, run, event)["children"]
    empty, clamped = [repo.get(Brief, item["brief_id"]) for item in created]
    assert empty.verify == []
    assert empty.budget == approved.budget
    assert clamped.verify == [["checks.py"]]
    assert clamped.budget == Budget(max_tokens=100, max_cost_usd=3, max_seconds=4)


def test_delegate_fanout_applies_across_requests(repo, tmp_path):
    parent, _, run = _make_lead_task(repo)
    runner = WorkerRunner(repo, tmp_path)
    specs = [{"goal": "one"}, {"goal": "two"}]
    options = {"max_fanout": 3, "parent_run_id": run.id}
    first = runner.request_delegate(parent.id, specs, request_id="first", **options)
    repeated = runner.request_delegate(parent.id, specs, request_id="first", **options)
    assert repeated["deduplicated"] and repeated["children"] == first["children"]
    with pytest.raises(DelegationError, match=r"2 active \+ 2 requested"):
        runner.request_delegate(parent.id, specs, request_id="second", **options)
    assert len(repo.list(Task, parent_task_id=parent.id)) == 2
    child = first["children"][0]
    finished = repo.finish_run(child["run_id"], "cancelled")
    on_child_finished(repo, tmp_path, repo.get(Task, child["task_id"]), finished, status="cancelled")
    assert len(runner.request_delegate(parent.id, specs, request_id="second", **options)["children"]) == 2


def _delegate_facts(repo, parent_id):
    return [e for e in repo.events(conversation_id="chat")
            if e.kind == "delegate.result" and e.trust == "core" and e.payload["task_id"] == parent_id]


def _make_child(repo, lead):
    record, = delegate_tasks(repo, lead.id, [{"goal": "child"}])["children"]
    return repo.get(Task, record["task_id"]), repo.get(Run, record["run_id"])


def _seed_delivered_child(repo, workspace, lead, paths):
    child, run = _make_child(repo, lead)
    for path in paths:
        dest = workspace / "tasks" / child.id / "shared" / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"new")
        set_readonly(dest)
    run = repo.finish_run(run.id, "delivered")
    repo.add(Result(task_id=child.id, run_id=run.id, summary="done", artifacts=paths))
    child = repo.update_task(child.id, status="completed")
    return child, run


@pytest.mark.parametrize("blocker", ["run.failed", "pi.owner_unconfirmed", "prefix-conflict"])
def test_delegate_promotion_blocks_unsafe_source_or_target(repo, tmp_path, blocker):
    lead, _, _ = _make_lead_task(repo)
    child, run = _seed_delivered_child(repo, tmp_path, lead, ["nested/a.txt"])
    dest = tmp_path / "tasks" / lead.id / "shared" / "delegates" / child.id
    if blocker == "prefix-conflict":
        dest.mkdir(parents=True)
        (dest / "nested").write_bytes(b"existing parent file")
    else:
        run_id = run.id if blocker == "run.failed" else "another-run"
        repo.append_event("chat", blocker, {"task_id": child.id, "run_id": run_id}, "core")

    fact = on_child_finished(repo, tmp_path, child, run, status="delivered", artifacts=["nested/a.txt"])
    assert fact.payload["status"] == "failed"
    assert "promotion failed" in fact.payload["reason"]
    assert fact.payload["artifacts"] == [] and fact.payload["hashes"] == {}
    if blocker == "prefix-conflict":
        assert (dest / "nested").read_bytes() == b"existing parent file"
    else:
        assert not dest.exists()
    assert active_delegated_children(repo, lead.id) == []


def test_delegate_promotion_rollback_restores_backups_and_reports_failure(repo, tmp_path, monkeypatch):
    lead, _, _ = _make_lead_task(repo)
    names = ["a.txt", "b.txt"]
    child, run = _seed_delivered_child(repo, tmp_path, lead, names)
    dest = tmp_path / "tasks" / lead.id / "shared" / "delegates" / child.id
    dest.mkdir(parents=True)
    for name in names:
        (dest / name).write_bytes(b"previous")
        set_readonly(dest / name)
    original_replace = os.replace

    def fail_second(src, dst):
        if Path(dst) == dest / "b.txt" and Path(src).name.startswith(".promote-"):
            raise OSError("injected replace failure")
        return original_replace(src, dst)

    monkeypatch.setattr(os, "replace", fail_second)
    fact = on_child_finished(repo, tmp_path, child, run, status="delivered", artifacts=names)
    assert fact.payload["status"] == "failed"
    assert "injected replace failure" in fact.payload["reason"]
    assert fact.payload["hashes"] == {}
    assert sorted(p.name for p in dest.iterdir()) == names
    for path in dest.iterdir():
        assert path.read_bytes() == b"previous"
        assert not (path.stat().st_mode & stat.S_IWUSR)


async def test_delegate_replays_unpublished_promotion_from_database(repo, tmp_path, monkeypatch):
    lead, _, lead_run = _make_lead_task(repo)
    repo.start_run(lead_run.id, utcnow())
    child, run = _seed_delivered_child(repo, tmp_path, lead, ["a.txt"])
    on_child_finished(repo, tmp_path, child, run, status="delivered", artifacts=["a.txt"])
    path = f"delegates/{child.id}/a.txt"
    target = tmp_path / "tasks" / lead.id / "shared" / path
    assert not target.exists() and not _delegate_facts(repo, lead.id)
    repo.finish_run(lead_run.id, "stuck")
    repo.update_task(lead.id, status="waiting_user")

    reopened = Repository(tmp_path / "core.db")
    scheduler = Scheduler(reopened, tmp_path)
    monkeypatch.setattr(scheduler, "_spawn_pending", lambda: None)
    try:
        scheduler.tick()
        assert target.read_bytes() == b"new"
        fact, = _delegate_facts(reopened, lead.id)
        assert fact.payload["status"] == "delivered"
        assert fact.payload["artifacts"] == [path]
        assert fact.payload["hashes"] == {path: _sha256(target.read_bytes())}
        assert active_delegated_children(reopened, lead.id) == []
        assert not reopened.list(Run, task_id=lead.id, status="pending")
        scheduler.tick(fact.created_at + timedelta(seconds=3))
        assert len(reopened.list(Run, task_id=lead.id, status="pending")) == 1
        assert _delegate_facts(reopened, lead.id) == [fact]
    finally:
        await scheduler.close()
        reopened.close()


@pytest.mark.parametrize("stop", ["pending", "running", "pi-stopped"])
async def test_delegate_termination_wakes_lead(repo, tmp_path, monkeypatch, stop):
    lead, _, lead_run = _make_lead_task(repo)
    repo.finish_run(lead_run.id, "stuck")
    repo.update_task(lead.id, status="waiting_user")
    child, run = _make_child(repo, lead)
    worker = _write_worker_script(tmp_path, "wait_worker.py", """
        from pathlib import Path
        import time
        Path('started').touch()
        time.sleep(60)
    """)
    runner = WorkerRunner(repo, tmp_path, worker_argv=[sys.executable, "-B", str(worker)])
    scheduler = Scheduler(repo, tmp_path, worker_runner=runner)
    try:
        if stop == "running":
            scheduler._spawn(run)
            marker = tmp_path / "tasks" / child.id / "drafts" / run.id / "started"
            await _wait_fs(marker.is_file)
        monkeypatch.setattr(scheduler, "_spawn_pending", lambda: None)
        if stop == "pi-stopped":
            repo.start_run(run.id, utcnow())
            runner._fail(run, child, "stopped by user", _Outcome(stopped=True), False, False)
            scheduler.tick()
        else:
            assert await scheduler.cancel_run(child.id)
        fact, = _delegate_facts(repo, lead.id)
        assert fact.payload["status"] == ("failed" if stop == "pi-stopped" else "cancelled")
        assert fact.payload["child_run_id"] == run.id
        assert active_delegated_children(repo, lead.id) == []
        assert not repo.list(Run, task_id=lead.id, status="pending")
        scheduler.tick(fact.created_at + timedelta(seconds=3))
        assert len(repo.list(Run, task_id=lead.id, status="pending")) == 1
    finally:
        await scheduler.close()


async def test_delegate_event_requires_pi_control(repo, tmp_path):
    lead, _, run = _make_lead_task(repo, worker_kind="")
    worker = _write_worker_script(tmp_path, "unexpected_delegate.py", """
        import json
        print(json.dumps({"type": "delegate", "children": [{"goal": "should not run"}]}))
    """)
    finished = await WorkerRunner(repo, tmp_path, worker_argv=[sys.executable, "-B", str(worker)]).run(run)
    assert finished.status == "failed"
    assert repo.list(Task, parent_task_id=lead.id) == []
    assert any(e.kind == "run.failed" and "Unexpected Pi delegate event" in e.payload["reason"]
               for e in repo.events(conversation_id="chat"))
