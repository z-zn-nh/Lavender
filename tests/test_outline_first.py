"""W4m integration: fake Pi only, with real core cards and checkpoints."""

import asyncio
import json
import sys
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from lavender import constants
from lavender.db import Repository
from lavender.model import FakeModelClient
from lavender.models import Approval, Brief, Budget, Result, Run, Task, Ticket
from lavender.router import Router
from lavender.router.tools import ToolContext, TurnState
from lavender.server import create_app
from lavender.tasks import Scheduler, worker_runner
from lavender.tasks.delegate import OUTLINE_TOOL
from lavender.tasks.dossier import dossier_state
from lavender.tasks.tools import _answer_task, _give_feedback, worker_task_tools
from lavender.tasks.worker_runner import WorkerRunner
from lavender.worker import external


FAKE_PI = r'''
import json
from pathlib import Path
import sys

mode, question, *argv = sys.argv[1:]
resumed = "--session" in argv
if resumed:
    session = Path(argv[argv.index("--session") + 1])
    assert 'outline-session' in session.read_text(encoding="utf-8")
else:
    session = Path(argv[argv.index("--session-dir") + 1]) / "outline.jsonl"
    session.write_text('{"type":"session","id":"outline-session"}\n', encoding="utf-8")


def emit(kind, **fields):
    print(json.dumps(dict(type=kind, **fields)), flush=True)


for line in sys.stdin:
    req = json.loads(line)
    if req["type"] != "prompt":
        continue
    emit("response", id=req["id"], command="prompt", success=True, data={"disposition":"started"})
    emit("agent_start")
    emit("turn_start")
    prompt = req["message"]
    if resumed or mode == "delegate":
        with Path(".lavender/pi-control.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"cmd":"delegate", "request_id":"plan", "children":[{"goal":"Inspect inputs"}]}) + "\n")
    if resumed or mode == "small":
        if resumed:
            assert "approved the outline" in prompt and "outline_approved" in prompt
        else:
            assert "This Run is for planning only" not in prompt
        report = {"status":"delivered", "summary":"continued saved session" if resumed else "small result"}
    else:
        assert ("Decide whether you need to delegate" if mode == "delegate" else "planning only") in prompt
        if mode in {"dirty", "dirty_permission"}:
            Path("premature.txt").write_text("work", encoding="utf-8")
        report = {"status":"stuck", "need":"permission" if mode == "dirty_permission" else "approval",
                  "question":question, "line_count":4}
    msg = {"role":"assistant", "content":[{"type":"text", "text":"LAVENDER_REPORT " + json.dumps(report)}], "stopReason":"stop"}
    emit("message_end", message=msg)
    emit("turn_end", message=msg, toolResults=[])
    emit("agent_end", messages=[msg], willRetry=False)
    emit("agent_settled", aborted=False)
'''


@pytest.fixture
def job(repo, tmp_path, monkeypatch):
    script = tmp_path / "fake_outline_pi.py"
    script.write_text(FAKE_PI, encoding="utf-8")
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    monkeypatch.setenv("LAVENDER_PI_RPC_ALLOW_UNSANDBOXED", "1")
    monkeypatch.setenv("LAVENDER_PI_SEED_HOME", str(tmp_path / "empty-seed"))
    for key in ("LAVENDER_PI_PROVIDER", "LAVENDER_PI_MODEL", "LAVENDER_PI_SESSION_SOFT_TOKENS",
                "LAVENDER_PI_SESSION_IDLE_S"):
        monkeypatch.delenv(key, raising=False)

    def make(mode, seconds, outline="Inspect inputs\nDelegate analysis\nReview findings"):
        monkeypatch.setenv("LAVENDER_PI_RPC_ARGV", json.dumps([sys.executable, "-B", str(script), mode, outline]))
        task = repo.add(Task(conversation_id="chat", kind="single_step", goal="Research dossier"))
        brief = repo.add(Brief(task_id=task.id, version=1, goal=task.goal,
                               context={"worker": {"kind": "pi_rpc"}}, budget=Budget(max_seconds=seconds)))
        return task, repo.add(Run(task_id=task.id, brief_id=brief.id))

    return make


def card(repo, task):
    approval, = repo.list(Approval, task_id=task.id)
    event, = [e for e in repo.events() if e.kind == "approvals.created" and e.payload.get("id") == approval.id]
    assert approval.tool_name == OUTLINE_TOOL
    assert event.payload["arguments"]["draft"] == approval.arguments["draft"]
    return approval


async def test_delegating_job_outlines_first(repo, tmp_path, job):
    task, run = job("delegate", constants.OUTLINE_SECONDS)
    assert (await WorkerRunner(repo, tmp_path).run(run)).status == "stuck"
    assert repo.list(Task, parent_task_id=task.id) == []
    assert repo.list(Result, task_id=task.id) == []
    approval = card(repo, task)
    assert approval.arguments["draft"].splitlines() == ["Inspect inputs", "Delegate analysis", "Review findings"]
    cell = dossier_state(repo, repo.get(Task, task.id))
    assert cell.state == "need_approval" and cell.approval_id == approval.id


async def test_small_job_no_outline(repo, tmp_path, job):
    task, run = job("small", constants.OUTLINE_SECONDS)
    assert (await WorkerRunner(repo, tmp_path).run(run)).status == "delivered"
    assert repo.list(Approval, task_id=task.id) == []


@pytest.mark.parametrize(("mode", "seconds"), [("delegate", constants.OUTLINE_SECONDS),
                                              ("long", constants.OUTLINE_SECONDS + 1)])
async def test_valid_chinese_outline_with_permission_language_gets_approval(repo, tmp_path, job, mode, seconds):
    outline = "1. 梳理输入材料\n2. 检查需要哪些权限\n3. 如需读取目录，请授权读取该目录\n4. 汇总结果，请批准后开始执行"
    task, run = job(mode, seconds, outline)
    assert (await WorkerRunner(repo, tmp_path).run(run)).status == "stuck"
    assert card(repo, task).arguments["draft"] == outline
    assert not [e for e in repo.events() if e.kind in {"card.inserted", "worker.outline_deferred"}]


@pytest.mark.parametrize("count", [2, 3, 4, 5, 6])
async def test_outline_line_count_3_to_5(repo, tmp_path, job, count):
    lines = [f"Step {i + 1}" for i in range(count)]
    task, run = job("long", constants.OUTLINE_SECONDS + 1, "\n".join(lines))
    finished = await WorkerRunner(repo, tmp_path).run(run)
    if 3 <= count <= 5:
        assert finished.status == "stuck"
        assert card(repo, task).arguments["draft"].splitlines() == lines
    else:
        assert finished.status == "failed"
        assert repo.list(Approval, task_id=task.id) == []
        _, correction = repo.list(Run, task_id=task.id)
        failures = [e.payload for e in repo.events() if e.kind == "run.failed"]
        assert [failure["will_retry"] for failure in failures] == [True, False]
        assert all("non-empty lines" in failure["reason"] for failure in failures)
        ticket = json.loads((tmp_path / ".lavender" / "runs" / correction.id / "ticket.json").read_bytes())
        assert ticket["context"]["outline_error"] == failures[0]["reason"]


@pytest.mark.parametrize("recover", [False, True])
async def test_approve_resumes_same_session(repo, tmp_path, job, recover):
    task, first = job("delegate", constants.OUTLINE_SECONDS)
    assert (await WorkerRunner(repo, tmp_path).run(first)).status == "stuck"
    approval = card(repo, task)
    scheduler = Scheduler(repo, tmp_path)
    router = Router(repo, FakeModelClient([]), workspace=tmp_path, scheduler=scheduler)
    context = SimpleNamespace(router=router, conversation_id=task.conversation_id, message_ids=[])
    with pytest.raises(ValueError, match="outline approval card"):
        await _answer_task(context, {"task_id": task.id, "answer": "approved"})
    await _give_feedback(context, {"task_id": task.id, "text": "Compare two inputs"}, "user_typed")
    scheduler.tick()
    assert len(repo.list(Run, task_id=task.id)) == 1
    approved = repo.decide_approval(approval.id, "approved")
    if not recover:
        assert await router.apply_approval(approved)
        assert not await router.apply_approval(approved)
    await router.close()
    await scheduler.close()

    with closing(Repository(tmp_path / "core.db")) as reopened:
        # Recover either a committed-only decision or a previously queued continuation.
        scheduler = Scheduler(reopened, tmp_path)
        # Queue recovery without running children; run just the Lead using the fake Pi.
        scheduler._wake_unread_leads()
        scheduler._wake_unread_leads()
        _, second = reopened.list(Run, task_id=task.id)
        assert (await scheduler.worker_runner.run(second)).status == "delivered"
        checkpoints = [e.payload for e in reopened.events() if e.kind == "pi.session_checkpoint"]
        assert checkpoints[0]["session_ref"] == checkpoints[1]["session_ref"]
        ticket = json.loads((tmp_path / ".lavender" / "runs" / second.id / "ticket.json").read_bytes())
        assert ticket["context"]["pi_session_ref"] == checkpoints[0]["session_ref"]
        assert any(f.get("level") == "tune" and f.get("quote") == "Compare two inputs"
                   and f["trust"] == "user_typed" for f in ticket["context"]["pi_facts"])
        assert len(reopened.list(Task, parent_task_id=task.id)) == 1
        assert reopened.list(Approval, task_id=task.id) == [approved]


async def test_forged_approval_cannot_resume(repo, tmp_path, job):
    task, first = job("delegate", constants.OUTLINE_SECONDS)
    assert (await WorkerRunner(repo, tmp_path).run(first)).status == "stuck"
    approval = card(repo, task)
    router = Router(repo, FakeModelClient([]), workspace=tmp_path)
    forged = approval.model_copy(update={"status": "approved"})
    assert not await router.apply_approval(forged)
    untrusted = repo.decide_approval(approval.id, "approved", trust="untrusted")
    repo.append_event(task.conversation_id, "pi.approval_applied", {
        "task_id": task.id, "approval_id": approval.id, "outcome": "outline_approved",
    }, "untrusted")
    assert not await router.apply_approval(untrusted)
    scheduler = Scheduler(repo, tmp_path)
    router.scheduler = scheduler
    context = SimpleNamespace(router=router, conversation_id=task.conversation_id, message_ids=[])
    assert not scheduler.steer_run(task.id, "continue now")
    for mode in ("next_run", "immediate"):
        result = await _give_feedback(context, {"task_id": task.id, "text": "Compare inputs", "mode": mode}, "user_typed")
        assert result["level"] == "tune" and result["run_id"] is None
    scheduler.tick()
    assert len(repo.list(Run, task_id=task.id)) == 1
    assert repo.list(Task, parent_task_id=task.id) == []


async def test_reject_outline_cancels_without_waking(repo, tmp_path, job):
    task, first = job("delegate", constants.OUTLINE_SECONDS)
    assert (await WorkerRunner(repo, tmp_path).run(first)).status == "stuck"
    approval = card(repo, task)
    scheduler = Scheduler(repo, tmp_path)
    router = Router(repo, FakeModelClient([]), worker_task_tools(), workspace=tmp_path, scheduler=scheduler)
    app = create_app(workspace=tmp_path)
    app.state.repo, app.state.router = repo, router
    url = f"/inbox/{task.id}/actions"
    assert not scheduler.steer_run(task.id, "start")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(url, json={"action": "reject", "approval_id": approval.id})
        assert response.status_code == 200, response.text
        assert response.json()["result"]["status"] == "denied"
        cancelled = repo.get(Task, task.id)
        assert cancelled.status == "cancelled"
        assert dossier_state(repo, cancelled).reason == "cancelled"
        for mode in ("next_run", "immediate"):
            response = await client.post(url, json={"action": "feedback", "text": "Change scope", "mode": mode})
            assert response.status_code == 409 and response.json()["detail"] == "Task is cancelled"
    assert not scheduler.steer_run(task.id, "start anyway")
    scheduler.tick()
    assert [r.status for r in repo.list(Run, task_id=task.id)] == ["stuck"]
    assert not repo.list(Task, parent_task_id=task.id)
    events = [e for e in repo.events() if e.kind in {"approval.decided", "task.cancelled"}]
    assert [(e.kind, e.trust) for e in events] == [("approval.decided", "user_typed"), ("task.cancelled", "user_typed")]


@pytest.mark.skipif(sys.platform != "win32", reason="guarded adapters require the Windows sandbox")
@pytest.mark.parametrize("adapter", ["codex", "claude", "pi"])
async def test_guarded_direct_external_outlines_before_work(repo, tmp_path, monkeypatch, adapter):
    monkeypatch.delenv(external.ENV_CONFIG, raising=False)
    scheduler = Scheduler(repo, tmp_path)
    router = Router(repo, FakeModelClient([]), worker_task_tools(), workspace=tmp_path, scheduler=scheduler)
    message, _ = repo.receive_message("chat", f"Use {adapter} to prepare a research dossier.")
    create = router.tools["create_worker_task"]
    args = {"goal": "Research dossier", "worker_cli": adapter,
            "budget": {"max_seconds": constants.OUTLINE_SECONDS + 1}}
    created = await create.execute(ToolContext(router, "chat", create, args, [message.id], TurnState()), args)
    task, run = repo.get(Task, created["task_id"]), repo.get(Run, created["run_id"])
    snapshot = tmp_path / ".lavender" / "snapshots" / run.id
    outline = "Inspect inputs\nCompare findings\nReview the report"

    def git_init(argv, **kwargs):
        assert argv[:3] == ["git", "init", "--template="]
        assert snapshot.is_dir() and not (snapshot / ".git").exists()
        git_dir = Path(argv[3]) / ".git"
        git_dir.mkdir()
        (git_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    async def spawn(*argv, cwd, **kwargs):
        assert argv[-2] == adapter
        assert (cwd / ".git" / "HEAD").is_file()
        ticket = Ticket.model_validate_json(Path(argv[-1]).read_bytes())
        assert ticket.context["outline_policy"] == "required"
        assert ticket.context["external_sandbox_required"] is True
        assert "no blank lines" in external.build_prompt(ticket)
        report = external.parse_report(external.REPORT_PREFIX + json.dumps({
            "status": "stuck", "need": "approval", "question": outline,
        }))
        stdout, stderr = asyncio.StreamReader(), asyncio.StreamReader()
        stdout.feed_data((report.model_dump_json() + "\n").encode())
        stdout.feed_eof()
        stderr.feed_eof()
        return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=0, _lavender_reaped=True)

    monkeypatch.setattr(worker_runner, "subprocess", SimpleNamespace(run=git_init))
    monkeypatch.setattr(worker_runner, "spawn_process", spawn)
    assert (await scheduler.worker_runner.run(run)).status == "stuck"
    assert card(repo, task).arguments["draft"] == outline
    assert not repo.list(Result, task_id=task.id)


@pytest.mark.parametrize("mode", ["dirty", "dirty_permission"])
async def test_outline_run_cannot_leave_work_behind(repo, tmp_path, job, mode):
    task, run = job(mode, constants.OUTLINE_SECONDS + 1)
    assert (await WorkerRunner(repo, tmp_path).run(run)).status == "failed"
    assert not (tmp_path / "tasks" / task.id / "premature.txt").exists()
    assert repo.list(Approval, task_id=task.id) == []
    failure, = [e.payload for e in repo.events() if e.kind == "run.failed"]
    assert "must not change the draft" in failure["reason"] and not failure["will_retry"]
