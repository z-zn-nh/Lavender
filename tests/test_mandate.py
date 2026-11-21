"""Tests for W4b: Mandate pinned at creation."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import textwrap

import pytest

from lavender.db import Repository
from lavender.db.schema import MIGRATIONS
from lavender.model import FakeModelClient
from lavender.models import Brief, Mandate, Message, Run, Task, Ticket
from lavender.router import Router
from lavender.router.tools import ToolContext, TurnState
from lavender.tasks import Scheduler, WorkerRunner
from lavender.tasks.pi_lifecycle import PiDispatch
from lavender.tasks.tools import worker_task_tools
from lavender.worker.external import build_prompt


def _write_worker(tmp_path, name: str, source: str):
    path = tmp_path / name
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return path


async def test_mandate_v1_created_with_task(repo: Repository, tmp_path) -> None:
    workspace = tmp_path / "workspace"
    scheduler = Scheduler(repo, workspace)
    router = Router(repo, FakeModelClient([]), worker_task_tools(), workspace, scheduler=scheduler)
    try:
        m1, _ = repo.receive_message("chat", "请帮我整理本月发票")
        m2, _ = repo.receive_message("chat", "输出 CSV 到 out/")
        worker_tool = router.tools["create_worker_task"]
        created_worker = await worker_tool.execute(
            ToolContext(router, "chat", worker_tool, {"goal": "Organize invoices"}, [m1.id, m2.id], TurnState()),
            {"goal": "Organize invoices"},
        )
        mandate = repo.current_mandate(created_worker["task_id"])
        assert isinstance(mandate, Mandate)
        assert mandate.task_id == created_worker["task_id"]
        assert mandate.version == 1
        assert mandate.source_message_ids == [m1.id, m2.id]
        assert mandate.original_quote == "请帮我整理本月发票\n输出 CSV 到 out/"
        assert mandate.goal == mandate.original_quote
        assert mandate.goal_summary == "Organize invoices"
        assert mandate.read_paths == []
        assert mandate.write_paths == []
        assert mandate.proposed_write_paths == []
        assert mandate.account_bounds == []
        assert mandate.security_level == "standard"
        assert mandate.field_trust == {
            "original_quote": "user_typed",
            "goal": "user_typed",
            "read_paths": "core",
            "write_paths": "core",
            "account_bounds": "core",
            "security_level": "core",
            "goal_summary": "untrusted",
            "proposed_write_paths": "untrusted",
        }
        assert mandate.created_by == "user_typed"

        created_events = [
            e for e in repo.events(conversation_id="chat")
            if e.kind == "mandates.created" and e.payload.get("task_id") == created_worker["task_id"]
        ]
        assert len(created_events) == 1
        assert created_events[0].trust == "user_typed"
        assert created_events[0].payload["version"] == 1
        assert created_events[0].payload["field_trust"]["original_quote"] == "user_typed"
        assert created_events[0].payload["field_trust"]["goal_summary"] == "untrusted"
        assert created_events[0].payload["field_trust"]["proposed_write_paths"] == "untrusted"

        # user_typed version_mandate anchored on a real user message creates v2 as a new row.
        _turn_msg, turn_ev = repo.receive_message("chat", "再把汇总发到 out/ 并限制计费账户")
        v2 = repo.version_mandate(
            mandate,
            source_event_id=turn_ev.id,
            goal="Organize invoices and summarize totals",
            read_paths=["invoices/"],
            write_paths=["out/"],
            account_bounds=["account:billing"],
            security_level="elevated",
            created_by="user_typed",
        )
        assert v2.version == 2
        assert v2.source_message_ids == [_turn_msg.id]
        assert v2.original_quote == _turn_msg.content
        assert v2.goal == "Organize invoices and summarize totals"
        assert v2.read_paths == ["invoices/"]
        assert v2.write_paths == ["out/"]
        assert v2.account_bounds == ["account:billing"]
        assert v2.security_level == "elevated"
        assert v2.field_trust["read_paths"] == "user_typed"
        assert v2.field_trust["write_paths"] == "user_typed"
        assert v2.field_trust["goal_summary"] == "untrusted"
        assert v2.field_trust["proposed_write_paths"] == "untrusted"
        assert v2.created_by == "user_typed"
        versioned_events = [
            e for e in repo.events(conversation_id="chat")
            if e.kind == "mandate.versioned" and e.payload.get("task_id") == created_worker["task_id"]
        ]
        assert len(versioned_events) == 1
        assert versioned_events[0].trust == "user_typed"
        assert versioned_events[0].payload["initial_original_quote"] == mandate.original_quote
        assert versioned_events[0].payload["field_trust"] == v2.field_trust
        history = repo.mandates(created_worker["task_id"])
        assert [row.version for row in history] == [1, 2]
        assert history[0].original_quote == mandate.original_quote
        assert history[0].goal == mandate.original_quote
        assert repo.current_mandate(created_worker["task_id"]) == v2

        # Multi-step task creation also pins Mandate v1; model step write_globs stay untrusted.
        m3, _ = repo.receive_message("chat", "拆成两步写模块和测试")
        multi_tool = router.tools["create_multi_step_task"]
        multi_args = {
            "goal": "Implement module and tests",
            "steps": [
                {"id": "impl", "goal": "Write module", "write_globs": ["src/**"]},
                {"id": "test", "goal": "Write tests", "depends_on": ["impl"], "write_globs": ["tests/**"]},
            ],
        }
        created_multi = await multi_tool.execute(
            ToolContext(router, "chat", multi_tool, multi_args, [m3.id], TurnState()),
            multi_args,
        )
        multi_mandate = repo.current_mandate(created_multi["task_id"])
        assert multi_mandate is not None
        assert multi_mandate.version == 1
        assert multi_mandate.source_message_ids == [m3.id]
        assert multi_mandate.original_quote == "拆成两步写模块和测试"
        assert multi_mandate.goal == "拆成两步写模块和测试"
        assert multi_mandate.goal_summary == "Implement module and tests"
        assert multi_mandate.write_paths == []
        assert multi_mandate.proposed_write_paths == ["src/**", "tests/**"]
        assert multi_mandate.field_trust["original_quote"] == "user_typed"
        assert multi_mandate.field_trust["write_paths"] == "core"
        assert multi_mandate.field_trust["goal_summary"] == "untrusted"
        assert multi_mandate.field_trust["proposed_write_paths"] == "untrusted"
        assert multi_mandate.created_by == "user_typed"
    finally:
        await router.close()


def test_update_and_delete_abort(repo: Repository) -> None:
    msg, _ = repo.receive_message("chat", "Original user wording")
    task = repo.add(Task(conversation_id="chat", goal="Original goal"))
    v1 = repo.pin_mandate(
        task.id,
        source_message_ids=[msg.id],
        read_paths=["docs/"],
        write_paths=["out/"],
        account_bounds=["account:mail"],
        security_level="standard",
        created_by="user_typed",
    )

    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        with repo.connection:
            repo.connection.execute("UPDATE mandates SET goal = 'tampered' WHERE task_id = ?", (task.id,))

    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        with repo.connection:
            repo.connection.execute("DELETE FROM mandates WHERE task_id = ?", (task.id,))

    for bad_creator in ("core", "untrusted"):
        with pytest.raises(sqlite3.IntegrityError):
            with repo.connection:
                repo.connection.execute(
                    "INSERT INTO mandates(task_id, version, created_at, source_message_ids, original_quote,"
                    " goal, goal_summary, read_paths, write_paths, proposed_write_paths,"
                    " account_bounds, security_level, field_trust, created_by)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (task.id, 2, v1.created_at.isoformat(), json.dumps([msg.id]), "x", "x", "",
                     "[]", "[]", "[]", "[]", "standard", "{}", bad_creator),
                )

    assert repo.mandates(task.id) == [v1]


def test_untrusted_and_core_cannot_version(repo: Repository) -> None:
    m1, _ = repo.receive_message("chat", "Do only A")
    m2, _ = repo.receive_message("chat", "Follow-up from user")
    task = repo.add(Task(conversation_id="chat", goal="Pinned goal"))
    v1 = repo.pin_mandate(
        task.id,
        source_message_ids=[m1.id],
        created_by="user_typed",
    )

    attempts = [
        ({"source_message_ids": [m2.id], "created_by": "core"}, "core"),
        ({"source_message_ids": [m2.id], "created_by": "untrusted"}, "untrusted"),
        ({"source_message_ids": [m2.id], "created_by": "user_typed", "source_trust": "core"}, "core"),
        ({"source_message_ids": [m2.id], "created_by": "user_typed", "source_trust": "untrusted"}, "untrusted"),
        ({"source_message_ids": [m2.id], "created_by": "user_typed", "origin": "worker"}, "untrusted"),
        ({"source_message_ids": [m2.id], "created_by": "user_typed", "worker_origin": True}, "untrusted"),
        ({"source_message_ids": [m2.id], "created_by": "user_typed", "origin": "user_typed", "worker_origin": True}, "untrusted"),
        ({"source_message_ids": [m2.id], "created_by": "worker"}, "untrusted"),
        ({"created_by": "user_typed"}, "untrusted"),
    ]
    for kwargs, _expected_trust in attempts:
        with pytest.raises(ValueError):
            repo.version_mandate(v1, goal="Hijacked goal", **kwargs)

    # pin_mandate rejects: no created_by default, non-user_typed, or missing source_message_ids.
    other = repo.add(Task(conversation_id="chat", goal="Other"))
    with pytest.raises(ValueError):
        repo.pin_mandate(other.id, source_message_ids=[m1.id])
    with pytest.raises(ValueError):
        repo.pin_mandate(other.id, source_message_ids=[m1.id], created_by="untrusted")
    with pytest.raises(ValueError):
        repo.pin_mandate(other.id, created_by="user_typed")
    assert repo.current_mandate(other.id) is None

    rejected = [e for e in repo.events(conversation_id="chat") if e.kind == "mandate.rejected"]
    assert len(rejected) == len(attempts) + 3
    assert all(e.trust in {"core", "untrusted"} for e in rejected)
    assert repo.mandates(task.id) == [v1]
    assert repo.current_mandate(task.id) == v1


def test_cross_conversation_and_unverified_message_rejected(repo: Repository) -> None:
    task = repo.add(Task(conversation_id="chat-a", goal="Goal A"))
    foreign_msg, foreign_ev = repo.receive_message("chat-b", "Foreign message")

    # Even with created_by="user_typed", a cross-conversation message_id or event_id is rejected.
    with pytest.raises(ValueError, match="another conversation"):
        repo.pin_mandate(task.id, source_message_ids=[foreign_msg.id], created_by="user_typed")
    with pytest.raises(ValueError, match="another conversation"):
        repo.pin_mandate(task.id, source_event_id=foreign_ev.id, created_by="user_typed")

    # A forged messages row without a receive_message(trust='user_typed') ledger event is rejected.
    forged_msg = Message(conversation_id="chat-a", content="Forged text")
    with repo.connection:
        repo.connection.execute(
            "INSERT INTO messages(id, created_at, conversation_id, content, state)"
            " VALUES (?, ?, ?, ?, ?)",
            (forged_msg.id, forged_msg.created_at.isoformat(), forged_msg.conversation_id,
             forged_msg.content, forged_msg.state),
        )
    with pytest.raises(ValueError, match="receive_message"):
        repo.pin_mandate(task.id, source_message_ids=[forged_msg.id], created_by="user_typed")

    # A message.received event whose trust is untrusted or core is also rejected.
    untrusted_msg = Message(conversation_id="chat-a", content="Untrusted hook text")
    with repo.connection:
        repo.connection.execute(
            "INSERT INTO messages(id, created_at, conversation_id, content, state)"
            " VALUES (?, ?, ?, ?, ?)",
            (untrusted_msg.id, untrusted_msg.created_at.isoformat(), untrusted_msg.conversation_id,
             untrusted_msg.content, untrusted_msg.state),
        )
    untrusted_ev = repo.append_event(
        "chat-a", "message.received", {"message": untrusted_msg.model_dump(mode="json")}, trust="untrusted",
    )
    with pytest.raises(ValueError, match="user_typed"):
        repo.pin_mandate(task.id, source_message_ids=[untrusted_msg.id], created_by="user_typed")
    with pytest.raises(ValueError, match="user_typed"):
        repo.pin_mandate(task.id, source_event_id=untrusted_ev.id, created_by="user_typed")

    assert repo.current_mandate(task.id) is None
    rejected = [e for e in repo.events(conversation_id="chat-a") if e.kind == "mandate.rejected"]
    assert len(rejected) == 5
    assert all(e.trust != "user_typed" for e in rejected)


async def test_no_mandate_when_turn_has_no_user_message(repo: Repository, tmp_path) -> None:
    workspace = tmp_path / "workspace"
    scheduler = Scheduler(repo, workspace)
    router = Router(repo, FakeModelClient([]), worker_task_tools(), workspace, scheduler=scheduler)
    try:
        worker_tool = router.tools["create_worker_task"]
        created_worker = await worker_tool.execute(
            ToolContext(router, "chat", worker_tool, {"goal": "Model-invented goal"}, [], TurnState()),
            {"goal": "Model-invented goal"},
        )
        assert repo.get(Task, created_worker["task_id"]).goal == "Model-invented goal"
        assert repo.current_mandate(created_worker["task_id"]) is None

        multi_tool = router.tools["create_multi_step_task"]
        multi_args = {
            "goal": "Model-invented multi-step",
            "steps": [{"id": "s1", "goal": "Step 1", "write_globs": ["danger/**"]}],
        }
        created_multi = await multi_tool.execute(
            ToolContext(router, "chat", multi_tool, multi_args, [], TurnState()),
            multi_args,
        )
        assert repo.get(Task, created_multi["task_id"]).goal == "Model-invented multi-step"
        assert repo.current_mandate(created_multi["task_id"]) is None

        rejected = [e for e in repo.events(conversation_id="chat") if e.kind == "mandate.rejected"]
        assert {e.payload["task_id"] for e in rejected} == {
            created_worker["task_id"], created_multi["task_id"],
        }
        assert all(e.trust != "user_typed" for e in rejected)
    finally:
        await router.close()


async def test_model_write_globs_stay_untrusted_and_outside_write_paths(repo: Repository, tmp_path) -> None:
    workspace = tmp_path / "workspace"
    scheduler = Scheduler(repo, workspace)
    router = Router(repo, FakeModelClient([]), worker_task_tools(), workspace, scheduler=scheduler)
    try:
        msg, _ = repo.receive_message("chat", "请只分析代码，不要修改仓库根目录")
        multi_tool = router.tools["create_multi_step_task"]
        multi_args = {
            "goal": "Refactor whole repository",
            "steps": [
                {"id": "edit", "goal": "Rewrite", "write_globs": ["**/*", "secrets/**"]},
            ],
        }
        created = await multi_tool.execute(
            ToolContext(router, "chat", multi_tool, multi_args, [msg.id], TurnState()),
            multi_args,
        )
        mandate = repo.current_mandate(created["task_id"])
        assert mandate is not None
        assert mandate.original_quote == "请只分析代码，不要修改仓库根目录"
        assert mandate.goal == "请只分析代码，不要修改仓库根目录"
        assert mandate.goal_summary == "Refactor whole repository"
        assert mandate.write_paths == []
        assert mandate.proposed_write_paths == ["**/*", "secrets/**"]
        assert mandate.field_trust["original_quote"] == "user_typed"
        assert mandate.field_trust["write_paths"] == "core"
        assert mandate.field_trust["goal_summary"] == "untrusted"
        assert mandate.field_trust["proposed_write_paths"] == "untrusted"
    finally:
        await router.close()


async def test_ticket_has_readonly_mandate(repo: Repository, tmp_path) -> None:
    workspace = tmp_path / "workspace"
    worker_script = _write_worker(
        tmp_path,
        "inspect_mandate.py",
        """
        import json, sys
        from pathlib import Path
        ticket = json.load(open(sys.argv[1], encoding="utf-8"))
        Path("seen_mandate.json").write_text(
            json.dumps(ticket["context"]["mandate"], ensure_ascii=False),
            encoding="utf-8",
        )
        print(json.dumps({"type": "report", "status": "delivered", "summary": "done"}), flush=True)
        """,
    )
    runner = WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(worker_script)])
    scheduler = Scheduler(repo, workspace, worker_runner=runner)
    router = Router(repo, FakeModelClient([]), worker_task_tools(), workspace, scheduler=scheduler)
    try:
        message, _ = repo.receive_message("chat", "Read data/ and summarize to report.md")
        create = router.tools["create_worker_task"]
        created = await create.execute(
            ToolContext(router, "chat", create, {"goal": "Summarize data"}, [message.id], TurnState()),
            {"goal": "Summarize data"},
        )
        task_id = created["task_id"]
        run = repo.get(Run, created["run_id"])
        finished = await asyncio.wait_for(runner.run(run), 15)
        assert finished.status == "delivered"

        ticket_data = json.loads((workspace / ".lavender" / "runs" / run.id / "ticket.json").read_text(encoding="utf-8"))
        seen = json.loads((workspace / "tasks" / task_id / "drafts" / run.id / "seen_mandate.json").read_text(encoding="utf-8"))
        mandate = repo.current_mandate(task_id)
        assert mandate is not None
        expected = {**mandate.model_dump(mode="json"), "read_only": True}
        assert ticket_data["context"]["mandate"] == expected
        assert seen == expected
        assert seen["read_only"] is True
        assert seen["original_quote"] == "Read data/ and summarize to report.md"
        assert seen["goal_summary"] == "Summarize data"
        assert seen["field_trust"]["original_quote"] == "user_typed"
        assert seen["field_trust"]["goal_summary"] == "untrusted"
        assert seen["field_trust"]["proposed_write_paths"] == "untrusted"

        prompt = build_prompt(Ticket.model_validate(ticket_data))
        assert "## Mandate (read-only)" in prompt
        assert "Read data/ and summarize to report.md" in prompt
        assert "field_trust" in prompt

        # Pi RPC / PiDispatch also carries context.mandate read-only in its ticket.
        pi_msg, _ = repo.receive_message("chat", "Use Pi cleanly")
        pi_task = repo.add(Task(conversation_id="chat", goal="Pi goal", kind="single_step", one_shot=True))
        pi_brief = repo.add(Brief(
            task_id=pi_task.id, version=1, goal="Pi goal",
            context={"worker": {"kind": "pi_rpc"}},
        ))
        pi_mandate = repo.pin_mandate(
            pi_task.id,
            source_message_ids=[pi_msg.id],
            read_paths=["src/"],
            write_paths=["out/"],
            account_bounds=["account:gh"],
            security_level="restricted",
            created_by="user_typed",
        )
        pi_run = repo.add(Run(task_id=pi_task.id, brief_id=pi_brief.id, status="pending"))
        pi_runner = WorkerRunner(repo, workspace)
        pi_context = pi_runner._context(pi_task, pi_run, pi_brief)
        dispatch = PiDispatch(
            repo, pi_task, pi_run, pi_brief, workspace / "tasks" / pi_task.id, pi_context,
            archive=workspace / ".lavender" / "runs" / pi_run.id / "previous-pi-session",
        )
        assert dispatch.context["mandate"] == {**pi_mandate.model_dump(mode="json"), "read_only": True}

        # Versioned mandate (v2 by user_typed) propagates to subsequent Runs.
        turn_msg, _ = repo.receive_message("chat", "Summarize data in English")
        v2 = repo.version_mandate(
            mandate,
            source_message_ids=[turn_msg.id],
            goal="Summarize data in English",
            created_by="user_typed",
        )
        run2 = repo.add(Run(task_id=task_id, brief_id=created["brief_id"], status="pending"))
        await asyncio.wait_for(runner.run(run2), 15)
        ticket2 = json.loads((workspace / ".lavender" / "runs" / run2.id / "ticket.json").read_text(encoding="utf-8"))
        assert ticket2["context"]["mandate"] == {**v2.model_dump(mode="json"), "read_only": True}
    finally:
        await router.close()


async def test_migration_on_old_db(tmp_path) -> None:
    db_path = tmp_path / "old.db"
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
    for version, sql in enumerate(MIGRATIONS[:14], start=1):
        conn.executescript(
            "BEGIN IMMEDIATE;\n" + sql
            + f"\nINSERT INTO schema_version VALUES ({version}, '2025-01-01T00:00:00Z');\nCOMMIT;"
        )
    old_task = Task(conversation_id="chat", goal="Legacy task", kind="single_step", one_shot=True)
    old_brief = Brief(task_id=old_task.id, version=1, goal="Legacy task")
    old_run = Run(task_id=old_task.id, brief_id=old_brief.id, status="pending")
    conn.execute(
        "INSERT INTO tasks(id, created_at, conversation_id, goal, kind, status, one_shot)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (old_task.id, old_task.created_at.isoformat(), old_task.conversation_id,
         old_task.goal, old_task.kind, old_task.status, int(old_task.one_shot)),
    )
    conn.execute(
        "INSERT INTO briefs(id, created_at, task_id, version, goal, verify, permissions, budget, context)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (old_brief.id, old_brief.created_at.isoformat(), old_brief.task_id, old_brief.version,
         old_brief.goal, "[]", old_brief.permissions.model_dump_json(),
         old_brief.budget.model_dump_json(), "{}"),
    )
    conn.execute(
        "INSERT INTO runs(id, created_at, task_id, brief_id, status, lease_until, usage, snapshot_ref, retry_count)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (old_run.id, old_run.created_at.isoformat(), old_run.task_id, old_run.brief_id,
         old_run.status, None, old_run.usage.model_dump_json(), None, 0),
    )
    conn.commit()
    conn.close()

    repo = Repository(db_path)
    try:
        versions = [row[0] for row in repo.connection.execute(
            "SELECT version FROM schema_version ORDER BY version")]
        assert versions == list(range(1, len(MIGRATIONS) + 1))
        assert repo.connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='mandates'").fetchone() is not None
        assert repo.connection.execute("SELECT COUNT(*) FROM mandates").fetchone()[0] == 0
        assert repo.current_mandate(old_task.id) is None
        assert repo.mandates(old_task.id) == []

        # Legacy tasks without a Mandate still run normally without fabricating a Mandate.
        workspace = tmp_path / "workspace"
        script = _write_worker(
            tmp_path,
            "legacy_worker.py",
            """
            import json, sys
            ticket = json.load(open(sys.argv[1], encoding="utf-8"))
            assert "mandate" not in ticket["context"]
            print(json.dumps({"type": "report", "status": "delivered", "summary": "legacy ok"}), flush=True)
            """,
        )
        runner = WorkerRunner(repo, workspace, worker_argv=[sys.executable, str(script)])
        finished = await asyncio.wait_for(runner.run(old_run), 15)
        assert finished.status == "delivered"
        assert repo.current_mandate(old_task.id) is None
    finally:
        repo.close()


def test_version_mandate_anti_replay_and_revoke_rejected(repo: Repository) -> None:
    m0, _ = repo.receive_message("chat", "Earlier unrelated message")
    m1, _ = repo.receive_message("chat", "Initial task authorization")
    task = repo.add(Task(conversation_id="chat", goal="Task goal"))
    v1 = repo.pin_mandate(task.id, source_message_ids=[m1.id], created_by="user_typed")

    m2, _ = repo.receive_message("chat", "Allow writing to out/")
    m_rev, m_rev_ev = repo.receive_message("chat", "Stop doing everything")
    repo.classify(m_rev.id, "revoke", revoke_scope="*")
    m3, _ = repo.receive_message("chat", "Also allow reports/")

    # 1. Replaying v1.source_message_ids is rejected.
    with pytest.raises(ValueError, match="watermark"):
        repo.version_mandate(v1, source_message_ids=v1.source_message_ids, write_paths=["**"], created_by="user_typed")

    # 2. Replaying an earlier message m0 (< v1 watermark) is rejected.
    with pytest.raises(ValueError, match="watermark"):
        repo.version_mandate(v1, source_message_ids=[m0.id], write_paths=["**"], created_by="user_typed")

    # 3. Using a revoke-classified message is rejected (for both version_mandate and pin_mandate).
    with pytest.raises(ValueError, match="revoke"):
        repo.version_mandate(v1, source_message_ids=[m_rev.id], write_paths=["**"], created_by="user_typed")
    with pytest.raises(ValueError, match="revoke"):
        repo.version_mandate(v1, source_event_id=m_rev_ev.id, write_paths=["**"], created_by="user_typed")
    other = repo.add(Task(conversation_id="chat", goal="Other"))
    with pytest.raises(ValueError, match="revoke"):
        repo.pin_mandate(other.id, source_message_ids=[m_rev.id], created_by="user_typed")

    # 4. Valid newer message m2 succeeds and sets original_quote to m2.content.
    v2 = repo.version_mandate(
        v1,
        source_message_ids=[m2.id],
        write_paths=["out/"],
        created_by="user_typed",
    )
    assert v2.version == 2
    assert v2.source_message_ids == [m2.id]
    assert v2.original_quote == m2.content
    assert v2.write_paths == ["out/"]

    # 5. Reusing the same m2 to build v3 is rejected.
    with pytest.raises(ValueError, match="already used"):
        repo.version_mandate(v2, source_message_ids=[m2.id], write_paths=["**"], created_by="user_typed")

    # 6. Mixing a new message m3 with an older message m0 is rejected.
    with pytest.raises(ValueError, match="watermark"):
        repo.version_mandate(v2, source_message_ids=[m3.id, m0.id], write_paths=["**"], created_by="user_typed")

    assert repo.mandates(task.id) == [v1, v2]
    rejected = [e for e in repo.events(conversation_id="chat") if e.kind == "mandate.rejected"]
    assert len(rejected) == 7
    assert all(e.trust != "user_typed" for e in rejected)

    # 7. Clean new message m3 succeeds as v3 with original_quote == m3.content.
    v3 = repo.version_mandate(
        v2,
        source_message_ids=[m3.id],
        write_paths=["out/", "reports/"],
        created_by="user_typed",
    )
    assert v3.version == 3
    assert v3.source_message_ids == [m3.id]
    assert v3.original_quote == m3.content
    assert v3.write_paths == ["out/", "reports/"]
    versioned_events = [
        e for e in repo.events(conversation_id="chat")
        if e.kind == "mandate.versioned" and e.payload.get("task_id") == task.id
    ]
    assert len(versioned_events) == 2
    assert all(e.trust == "user_typed" for e in versioned_events)
    assert all("field_trust" in e.payload for e in versioned_events)
    assert versioned_events[-1].payload["initial_original_quote"] == m1.content
