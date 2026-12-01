"""W4l contract tests: only local fixture processes, no vendor CLI or model."""
import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from lavender.models import Approval, Brief, Budget, Run, Task, Ticket
from lavender.tasks.delegate import OUTSOURCE_TOOL, apply_outsourcing_approval, delegate_tasks
from lavender.tasks.scheduler import Scheduler
from lavender.tasks.worker_runner import WorkerRunner
from lavender.worker import external


def declaration(argv, **overrides):
    return {**dict.fromkeys(external.CAPABILITY_FIELDS, False), "argv": argv, **overrides}


def test_every_adapter_declares_four_flags():
    assert set(external.CAPABILITY_FIELDS) == {
        "supports_resume", "supports_steer", "supports_usage", "supports_pre_tool_hook",
    }
    for adapter in external.registry({}).values():
        assert all(type(getattr(adapter, flag)) is bool for flag in external.CAPABILITY_FIELDS)
    with pytest.raises(ValueError, match="four capabilities"):
        external.registry({external.ENV_CONFIG: '{"fixture":["fixture"]}'})
    for flag in external.CAPABILITY_FIELDS:
        for invalid in (None, 1, "false"):
            entry = declaration(["fixture"], **{flag: invalid})
            with pytest.raises(ValueError, match=flag):
                external.registry({external.ENV_CONFIG: json.dumps({"fixture": entry})})
        entry.pop(flag)
        with pytest.raises(ValueError, match="four capabilities"):
            external.registry({external.ENV_CONFIG: json.dumps({"fixture": entry})})


def dossier(repo, **context):
    task = repo.add(Task(conversation_id="chat", goal="do the work", kind="single_step", one_shot=True))
    brief = repo.add(Brief(task_id=task.id, version=1, goal=task.goal, context=context))
    return task, brief


def test_mixed_task_asks_once(repo, tmp_path):
    task, _ = dossier(repo)
    specs = [{"goal": "fix the module", "worker_cli": "codex"}]
    first = delegate_tasks(repo, task.id, specs, request_id="first")
    second = delegate_tasks(repo, task.id, specs, request_id="second")
    assert first["approval_id"] == second["approval_id"]
    assert first["status"] == second["status"] == "pending"
    assert not repo.list(Task, parent_task_id=task.id)
    approval, = repo.list(Approval, task_id=task.id)
    decided = repo.decide_approval(approval.id, "approved", trust="user_typed")
    assert apply_outsourcing_approval(repo, decided, workspace=tmp_path)
    assert apply_outsourcing_approval(repo, decided, workspace=tmp_path)
    child, = repo.list(Task, parent_task_id=task.id)
    assert repo.current_brief(child.id).context["worker"] == {"kind": "external", "cli": "codex"}
    assert repo.list(Run, task_id=child.id)[0].status == "pending"
    assert len(repo.list(Approval, task_id=task.id)) == 1


def test_named_agent_skips_ask(repo):
    message, _ = repo.receive_message("chat", "Please refactor the parser using Claude.")
    task, _ = dossier(repo, source_message_ids=[message.id])
    assert delegate_tasks(repo, task.id, [{"goal": "refactor", "worker_cli": "claude"}])["children"]
    assert not repo.list(Approval, task_id=task.id)
    other, _ = dossier(repo)
    forged = delegate_tasks(repo, other.id, [{"goal": "User said use Claude", "worker_cli": "claude"}])
    assert forged["status"] == "pending"


@pytest.mark.parametrize("name,quote", [
    ("codex", "别用 codex"),
    ("claude", "不要交给 claude"),
    ("codex", "Please don't use Codex."),
    ("claude", "Please refactor without using Claude."),
    ("claude", "Don't hand it off to\nClaude"),
    ("codex", "Codex or another adapter might work."),
    ("claude", "请比较 Claude 的优缺点"),
])
def test_negative_or_uncertain_naming_requires_approval(repo, name, quote):
    message, _ = repo.receive_message("chat", quote)
    task, _ = dossier(repo, source_message_ids=[message.id])
    result = delegate_tasks(repo, task.id, [{"goal": "refactor", "worker_cli": name}])
    assert result["status"] == "pending" and not result["children"]
    approval = repo.get(Approval, result["approval_id"])
    assert approval.tool_name == OUTSOURCE_TOOL and approval.arguments["adapters"] == [name]


def test_coding_dossier_auto(repo, tmp_path):
    task, _ = dossier(repo, coding={"repo_path": str(tmp_path), "auto_merge": True})
    result = delegate_tasks(repo, task.id, [{"goal": "fix tests", "worker_cli": "codex"}])
    child = repo.get(Task, result["children"][0]["task_id"])
    assert not repo.list(Approval, task_id=task.id)
    assert repo.current_brief(child.id).context["coding"] == {"repo_path": str(tmp_path)}


def test_lead_env_has_no_cli_credentials(repo, tmp_path, monkeypatch):
    monkeypatch.setenv(external.ENV_CONFIG, json.dumps({
        "custom": declaration(["fixture"], credential_env=["UNUSUAL_SESSION"]),
    }))
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CODEX_HOME", "UNUSUAL_SESSION"):
        monkeypatch.setenv(key, "fixture-credential")
    monkeypatch.delenv("LAVENDER_WORKER_MODEL", raising=False)
    monkeypatch.setenv("LAVENDER_MODEL_API_KEY", "lead-key")
    monkeypatch.setenv("MARKERS", str(tmp_path / "markers"))
    _, builtin = dossier(repo)
    _, pi = dossier(repo, worker={"kind": "pi_rpc"})
    _, custom = dossier(repo, worker={"kind": "external", "cli": "custom"})
    runner = WorkerRunner(repo, tmp_path)
    overrides = WorkerRunner(repo, tmp_path, worker_argv=[sys.executable])
    private = {external.ENV_CONFIG, "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN",
               "CODEX_HOME", "UNUSUAL_SESSION"}
    for env in (runner._worker_env(builtin), runner._worker_env(pi), overrides._worker_env(builtin)):
        assert not env.keys() & private
    assert overrides._worker_env(builtin)["MARKERS"] == str(tmp_path / "markers")
    assert "LAVENDER_MODEL_API_KEY" not in overrides._worker_env(builtin)
    assert runner._worker_env(builtin)["LAVENDER_MODEL_API_KEY"] == "lead-key"
    selected = runner._worker_env(custom)
    assert selected["UNUSUAL_SESSION"] == "fixture-credential"
    assert not selected.keys() & (private - {"UNUSUAL_SESSION", external.ENV_CONFIG})
    assert "LAVENDER_MODEL_API_KEY" not in selected


@pytest.mark.parametrize("lowercase_proxy", [False, True])
def test_worker_env_keeps_runtime_and_scopes_claude_git_bash(repo, tmp_path, monkeypatch, lowercase_proxy):
    keys = {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"}
    if lowercase_proxy:
        keys = {key.lower() for key in keys}
    keys |= {"SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS",
             "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)",
             "COMMONPROGRAMW6432", "ALLUSERSPROFILE", "PUBLIC", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS"}
    for key in keys:
        monkeypatch.setenv(key, "runtime-fixture")
    monkeypatch.setenv("CLAUDE_CODE_GIT_BASH_PATH", str(tmp_path / "bash.exe"))
    runner = WorkerRunner(repo, tmp_path)
    for name in (None, "pi_rpc", "codex", "claude"):
        context = ({"worker": {"kind": "pi_rpc"}} if name == "pi_rpc" else
                   {"worker": {"kind": "external", "cli": name}} if name else {})
        _, brief = dossier(repo, **context)
        env = {key.upper(): value for key, value in runner._worker_env(brief).items()}
        assert all(env[key.upper()] == "runtime-fixture" for key in keys)
        assert ("CLAUDE_CODE_GIT_BASH_PATH" in env) == (name == "claude")


def test_claude_gateway_env_is_scoped_to_credentialed_threads(repo, tmp_path, monkeypatch):
    from lavender.tasks.thread_backends import CLAUDE, CODEX

    key, url = "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL"
    monkeypatch.setenv(key, "fixture-key")
    monkeypatch.setenv(url, "https://anthropic-gateway.invalid")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "fixture-token")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "fixture-oauth")
    runner = WorkerRunner(repo, tmp_path)
    _, claude = dossier(repo, worker={"kind": CLAUDE})
    _, codex = dossier(repo, worker={"kind": CODEX})
    env = runner._worker_env(claude)
    assert (env[key], env[url]) == ("fixture-key", "https://anthropic-gateway.invalid")
    assert not {"ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"} & env.keys()
    assert not {key, url} & runner._worker_env(claude, credentials=False).keys()
    assert not {key, url} & runner._worker_env(codex).keys()
    monkeypatch.delenv(key)
    assert url not in runner._worker_env(claude)


def fixture_worker(repo, tmp_path, monkeypatch, source):
    script = tmp_path / "fixture.py"
    script.write_text(source, encoding="utf-8")
    monkeypatch.setenv(external.ENV_CONFIG, json.dumps({"fixture": declaration([sys.executable, str(script)])}))
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    task, brief = dossier(repo, worker={"kind": "external", "cli": "fixture"}, handoff_note="handoff marker")
    scheduler = Scheduler(repo, tmp_path / "workspace")
    return task, brief, scheduler


def queue(repo, task, brief):
    return repo.add(Run(task_id=task.id, brief_id=brief.id))


async def test_no_resume_starts_fresh_with_shared_handoff_and_unread_inbox(repo, tmp_path, monkeypatch):
    task, brief, scheduler = fixture_worker(repo, tmp_path, monkeypatch, '''
import sys
prompt = sys.stdin.read()
if "new answer" in prompt:
    print('LAVENDER_REPORT {"status":"delivered","summary":"continued"}')
else:
    print('LAVENDER_REPORT {"status":"stuck","question":"which version?"}')
''')
    runner = scheduler.worker_runner
    shared = runner.shared_dir(task)
    shared.mkdir(parents=True)
    (shared / "reference.txt").write_text("reference", encoding="utf-8")
    first = await runner.run(queue(repo, task, brief))
    assert first.status == "stuck"
    repo.append_event(task.conversation_id, "task.answer", {"task_id": task.id, "answer": "new answer"}, "user_typed")
    second = await runner.run(queue(repo, task, brief))
    assert second.status == "delivered"
    path = runner.workspace / ".lavender" / "runs" / second.id / "ticket.json"
    ticket = Ticket.model_validate_json(path.read_bytes())
    assert "pi_session_ref" not in ticket.context
    assert ticket.context["shared"]["read_only"] and ticket.context["shared"]["files"] == ["reference.txt"]
    assert ticket.context["handoff_note"] == "handoff marker"
    assert any(item.get("answer") == "new answer" for item in ticket.context["inbox"])
    assert not repo.inbox(task.id)


@pytest.mark.parametrize("stop", [False, True])
async def test_no_steer_queues_tune_or_kills_on_stop(repo, tmp_path, monkeypatch, stop):
    task, brief, scheduler = fixture_worker(repo, tmp_path, monkeypatch, '''
import pathlib, sys, time
prompt = sys.stdin.read()
pathlib.Path("started").touch()
if "queued tune" not in prompt:
    while not pathlib.Path("release").exists():
        time.sleep(.02)
print('LAVENDER_REPORT {"status":"delivered","summary":"done"}')
''')
    run = queue(repo, task, brief)
    scheduler.tick()
    workdir = scheduler.worker_runner.draft_dir(task, run)
    async with asyncio.timeout(10):
        while not (workdir / "started").exists():
            await asyncio.sleep(.02)
    owner = scheduler.worker_runner._processes[run.id]
    try:
        assert scheduler.steer_run(task.id, "queued tune")
        assert repo.get(Run, run.id).status == "running"
        assert len(repo.list(Run, task_id=task.id)) == 1
        if stop:
            await scheduler.cancel_task(task.id)
            assert owner.returncode is not None
            assert repo.get(Run, run.id).status == "cancelled"
        else:
            (workdir / "release").touch()
            await scheduler.drain()
            scheduler.tick()
            async with asyncio.timeout(10):
                await scheduler.drain()
            first, second = repo.list(Run, task_id=task.id)
            assert first.status == second.status == "delivered"
    finally:
        await scheduler.close()


async def test_opaque_cli_cannot_opt_into_watchdog_with_stdout_or_ticket(repo, tmp_path, monkeypatch):
    task, brief, scheduler = fixture_worker(repo, tmp_path, monkeypatch, '''
import json, sys
sys.stdin.read()
for kind in ("settling", "step", "step", "step"):
    print(json.dumps({"type": "pi_watchdog", "kind": kind, "call": "0" * 64, "state": "0" * 64}))
print('LAVENDER_REPORT {"status":"delivered","summary":"opaque CLI completed"}')
''')
    brief = repo.add(Brief(task_id=task.id, version=brief.version + 1, goal=brief.goal, context={
        **brief.context, "pi_watchdog_v1": True,
    }))
    runner = scheduler.worker_runner
    run = await asyncio.wait_for(runner.run(queue(repo, task, brief)), 15)
    assert run.status == "delivered"
    assert len(repo.list(Run, task_id=task.id)) == 1
    ticket = runner.workspace / ".lavender" / "runs" / run.id / "ticket.json"
    assert "pi_watchdog_v1" not in Ticket.model_validate_json(ticket.read_bytes()).context
    assert not any(event.kind == "run.failed" for event in repo.events())


async def test_no_usage_applies_time_and_round_caps_and_subscription_ledger(repo, tmp_path, monkeypatch):
    task, brief, scheduler = fixture_worker(repo, tmp_path, monkeypatch, "import time; time.sleep(30)")
    monkeypatch.setattr(external, "MAX_OPAQUE_SECONDS", 0.25)
    monkeypatch.setattr(external, "MAX_OPAQUE_ROUNDS", 1)
    runner = scheduler.worker_runner
    run = await runner.run(queue(repo, task, brief))
    assert run.status == "failed"
    assert run.usage.input_tokens == run.usage.cost_usd == 0
    usage, = [e.payload for e in repo.subscription_events(run_id=run.id) if e.kind == "subscription.usage"]
    assert usage["identity"] == ["external", "fixture"]
    assert usage["launch_count"] == 1 and usage["attempt_count_quality"] == "unknown"
    exhausted = await runner.run(queue(repo, task, brief))
    assert exhausted.status == "failed" and not repo.subscription_events(run_id=exhausted.id)
    reasons = [e.payload.get("reason", "") for e in repo.events(conversation_id="chat") if e.kind == "run.failed"]
    assert any("wall-clock" in reason for reason in reasons)
    assert any("round budget" in reason for reason in reasons)


async def test_parallel_external_children_preserve_parent_promotions(repo, tmp_path, monkeypatch):
    from lavender.tasks import worker_runner

    monkeypatch.setenv(external.ENV_CONFIG, json.dumps({
        "fixture": declaration(["fixture"], supports_pre_tool_hook=True),
    }))
    message, _ = repo.receive_message("chat", "Use fixture for both subtasks.")
    parent, _ = dossier(repo, source_message_ids=[message.id])
    request = delegate_tasks(repo, parent.id, [
        {"goal": name, "worker_cli": "fixture"} for name in ("first", "second")
    ])
    assert len(request["children"]) == 2
    runs = [repo.get(Run, child["run_id"]) for child in request["children"]]
    runner = WorkerRunner(repo, tmp_path / "workspace")
    shared = runner.shared_dir(parent)
    shared.mkdir(parents=True)
    (shared / "initial.txt").write_text("initial", encoding="utf-8")
    started = {key: asyncio.Event() for key in ("first", "second")}
    pending_reports = {}

    async def spawn(*argv, cwd, **kwargs):
        ticket = Ticket.model_validate_json(Path(argv[-1]).read_bytes())
        assert ticket.context["shared"]["files"] == ["initial.txt"]
        path = cwd / ticket.context["shared"]["path"]
        assert (path / "initial.txt").read_text(encoding="utf-8") == "initial"
        output = f"{ticket.goal}.txt"
        (cwd / output).write_text(ticket.goal, encoding="utf-8")
        stdout, stderr = asyncio.StreamReader(), asyncio.StreamReader()
        stderr.feed_eof()
        pending_reports[ticket.goal] = (stdout, external.DeliveredReport(summary=ticket.goal, artifacts=[output]))
        started[ticket.goal].set()
        return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=0, _lavender_reaped=True)

    def deliver(name):
        stdout, report = pending_reports[name]
        stdout.feed_data(report.model_dump_json().encode() + b"\n")
        stdout.feed_eof()

    promoted = [shared / "delegates" / run.task_id / f"{name}.txt"
                for run, name in zip(runs, ("first", "second"), strict=True)]
    monkeypatch.setattr(worker_runner, "spawn_process", spawn)
    async with asyncio.timeout(10), asyncio.TaskGroup() as tasks:
        first, second = [tasks.create_task(runner.run(run)) for run in runs]
        await asyncio.gather(*(event.wait() for event in started.values()))
        deliver("first")
        assert (await first).status == "delivered"
        assert promoted[0].read_text(encoding="utf-8") == "first"
        assert not second.done()
        deliver("second")
        assert (await second).status == "delivered"
    assert (shared / "initial.txt").read_text(encoding="utf-8") == "initial"
    assert [path.read_text(encoding="utf-8") for path in promoted] == ["first", "second"]
    facts = [e.payload for e in repo.events(conversation_id=parent.conversation_id)
             if e.kind == "delegate.result" and e.payload.get("task_id") == parent.id]
    assert [(fact["child_run_id"], fact["status"]) for fact in facts] == [(run.id, "delivered") for run in runs]


@pytest.mark.skipif(sys.platform != "win32", reason="existing Windows sandbox boundary")
async def test_missing_git_fails_external_run_without_launch(repo, tmp_path, monkeypatch):
    from lavender.tasks import worker_runner

    message, _ = repo.receive_message("chat", "Use codex for this.")
    parent, _ = dossier(repo, source_message_ids=[message.id])
    request = delegate_tasks(repo, parent.id, [{"goal": "work", "worker_cli": "codex"}])
    run = repo.get(Run, request["children"][0]["run_id"])
    runner = WorkerRunner(repo, tmp_path / "workspace")

    def missing_git(*args, **kwargs):
        assert args[0][:2] == ["git", "init"]
        raise FileNotFoundError("git executable missing")

    async def unexpected_launch(*args, **kwargs):
        pytest.fail("worker launched without Git worktree")

    monkeypatch.setattr(worker_runner, "subprocess", SimpleNamespace(run=missing_git))
    monkeypatch.setattr(worker_runner, "spawn_process", unexpected_launch)
    assert (await runner.run(run)).status == "failed"
    failure, = [event.payload for event in repo.events(conversation_id=parent.conversation_id)
                if event.kind == "run.failed" and event.payload["run_id"] == run.id]
    assert failure["reason"] == "git executable missing" and not failure["retryable"]


@pytest.mark.skipif(sys.platform != "win32", reason="existing Windows sandbox boundary")
async def test_no_pre_tool_hook_uses_worktree_sandbox_and_post_verify(repo, tmp_path, monkeypatch):
    from lavender.tasks import worker_runner

    task, brief = dossier(repo, worker={"kind": "external", "cli": "codex"}, coding={"repo_path": str(tmp_path)})
    request = delegate_tasks(repo, task.id, [{"goal": "code", "worker_cli": "codex"}])
    child = repo.get(Task, request["children"][0]["task_id"])
    run, = repo.list(Run, task_id=child.id)
    runner = WorkerRunner(repo, tmp_path / "workspace")
    workdir = runner.workspace / "tasks" / child.id / "worktree"
    steps = []

    def prepare(source, scoped_task, **kwargs):
        assert source == tmp_path and scoped_task.id == child.id
        steps.append("worktree")
        return SimpleNamespace(path=workdir, repo_path=source, branch="child", base_branch="main", resource_key="repo")

    async def fake_cli(argv, prompt, write, **kwargs):
        assert kwargs["sandbox"] is True
        steps.append("sandbox")
        return external.DeliveredReport(summary="done")

    async def spawn(*argv, cwd, env, **kwargs):
        assert cwd == workdir
        report = await external.external_main(["codex", argv[-1]], env=env, write=lambda _: None)
        stdout, stderr = asyncio.StreamReader(), asyncio.StreamReader()
        stdout.feed_data(report.model_dump_json().encode() + b"\n")
        stdout.feed_eof()
        stderr.feed_eof()
        return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=0, _lavender_reaped=True)

    async def verify(brief, cwd, timeout, *, is_coding):
        assert cwd == workdir and is_coding
        steps.append("verify")
        return False, "trusted verify rejected fixture"

    monkeypatch.setattr(worker_runner, "prepare_coding_worktree", prepare)
    monkeypatch.setattr(worker_runner, "spawn_process", spawn)
    monkeypatch.setattr(runner, "_verify", verify)
    monkeypatch.setattr(external, "resolve", list)
    monkeypatch.setattr(external, "run_cli", fake_cli)
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    await runner._attempt(run, child, repo.get(Brief, run.brief_id))
    assert steps == ["worktree", "sandbox", "verify"]
