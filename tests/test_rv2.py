"""Regressions from the independent re-review of b9e8a24 and 4b4d802."""

import asyncio
import json
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from conftest import external_cli_config
from fastapi.testclient import TestClient

from lavender.db import Repository
from lavender.db.schema import MIGRATIONS, migrate
from lavender.model import FakeModelClient
from lavender.models import Approval, Brief, Budget, Run, Task
from lavender.server import create_app
from lavender.tasks import Scheduler
from lavender.tasks.multistep import _files
from lavender.tasks.runner import ScriptRunner
from lavender.tasks.worker_runner import WorkerRunner
from lavender.worker import external

from test_fix07 import setup_step


@pytest.mark.parametrize("cancelled", [True, False])
async def test_retry_parent_after_stuck_child_cancel(repo, tmp_path, cancelled):
    parent, brief, table, runner = setup_step(repo, tmp_path)
    child = runner._start_step(parent, brief, table, table.steps[0])
    child_run, = repo.list(Run, task_id=child.id)
    repo.finish_run(child_run.id, "stuck")
    repo.update_task(child.id, status="waiting_user")
    scheduler = Scheduler(repo, tmp_path)
    if cancelled:
        await scheduler.cancel_task(child.id)
    runner._resume_failed_children(parent)
    runs = repo.list(Run, task_id=child.id)
    assert repo.get(Run, child_run.id).status == "stuck"
    if cancelled:
        assert repo.get(Task, child.id).status == "open"
        assert len(runs) == 2 and runs[-1].status == "pending"
        runner._resume_failed_children(parent)
        assert repo.list(Run, task_id=child.id) == runs
    else:
        assert repo.get(Task, child.id).status == "waiting_user"
        assert runs == [repo.get(Run, child_run.id)]


async def test_multistep_default_relative_workspace(repo, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    parent, brief, table, _ = setup_step(repo, Path("."))
    parent_dir = Path("tasks") / parent.id
    (parent_dir / "seed.txt").write_text("seed")
    assert set(_files(parent_dir)) == {"seed.txt"}
    worker = tmp_path / "worker.py"
    worker.write_text(
        'from pathlib import Path\n'
        'assert Path("seed.txt").read_text() == "seed"\n'
        'Path("out").mkdir()\n'
        'Path("out/result.txt").write_text("done")\n'
        'print(\'{"type":"report","status":"delivered","summary":"done"}\', flush=True)\n'
    )
    run = repo.add(Run(task_id=parent.id, brief_id=brief.id))
    scheduler = Scheduler(repo, worker_runner=WorkerRunner(
        repo, worker_argv=[sys.executable, str(worker)]), interval=0.02)
    scheduler.start()
    try:
        async with asyncio.timeout(15):
            while repo.get(Task, parent.id).status not in {"completed", "waiting_user"}:
                await asyncio.sleep(0.02)
        assert scheduler.last_error is None
        assert repo.get(Run, run.id).status == "delivered"
        assert (parent_dir / "out/result.txt").read_text() == "done"
    finally:
        await scheduler.close()


async def wait_until(predicate):
    async with asyncio.timeout(15):
        while not predicate():
            await asyncio.sleep(0.02)


async def test_external_error_kills_descendants_after_parent_exit(tmp_path, monkeypatch):
    release, stop, heartbeat = [tmp_path / name for name in ("release", "stop", "heartbeat")]
    child = (
        "import pathlib,time\n"
        f"release,stop,heartbeat = map(pathlib.Path, {[str(release), str(stop), str(heartbeat)]!r})\n"
        "heartbeat.write_text('started')\n"
        "deadline = time.monotonic() + 15\n"
        "while not release.exists() and not stop.exists() and time.monotonic() < deadline:\n"
        " time.sleep(0.02)\n"
        "print('x' * 70000, flush=True)\n"
        "while not stop.exists() and time.monotonic() < deadline:\n"
        " with heartbeat.open('a') as stream: stream.write('x')\n"
        " time.sleep(0.02)\n"
    )
    source = ("import pathlib,subprocess,sys,time\n"
              "sys.stdin.read()\n"
              f"subprocess.Popen([sys.executable,'-c',{child!r}], "
              "stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr)\n"
              f"while not pathlib.Path({str(heartbeat)!r}).exists(): time.sleep(0.02)\n")
    spawn = asyncio.create_subprocess_exec
    processes = []

    async def record(*args, **kwargs):
        process = await spawn(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", record)
    running = asyncio.create_task(external.run_cli(
        [sys.executable, "-c", source], "", lambda event: None, progress_s=10, sandbox=False))
    try:
        await wait_until(lambda: processes and processes[0].returncode == 0)
        assert heartbeat.exists(), "the descendant must start before its parent exits"
        release.touch()
        try:
            await asyncio.wait_for(asyncio.shield(running), 3)
        except ValueError:
            pass
        # Windows may close the entire job as the CLI exits; POSIX retains the
        # pipe until the oversized descendant line triggers adapter cleanup.
        size = heartbeat.stat().st_size
        await asyncio.sleep(0.2)
        assert heartbeat.stat().st_size == size
    finally:
        stop.touch()
        release.touch()
        await asyncio.gather(running, return_exceptions=True)


@pytest.mark.parametrize("exited", [True, False])
async def test_posix_tree_kill_uses_recorded_group_and_forwards_term(monkeypatch, exited):
    import lavender.tasks.runner as module
    calls = []
    monkeypatch.setattr(module, "os", SimpleNamespace(
        name="posix", killpg=lambda pid, sig: calls.append((pid, sig)),
        getpgid=Mock(side_effect=ProcessLookupError)))
    monkeypatch.setattr(module, "signal", SimpleNamespace(SIGTERM=15, SIGKILL=9))
    process = Mock(pid=12345, returncode=0 if exited else None)
    process.wait = AsyncMock(return_value=0)
    await ScriptRunner._kill_tree(None, process)
    assert calls[-1] == (12345, 9)
    if not exited:
        assert calls[0] == (12345, 15)


async def test_external_main_posix_term_cancels_cli(tmp_path, monkeypatch):
    from lavender.models import Ticket
    path = tmp_path / "ticket.json"
    path.write_text(Ticket(goal="g", verify=[], permissions={}, budget={}, context={}).model_dump_json())
    loop = asyncio.get_running_loop()
    handlers = {}
    removed = []
    monkeypatch.setattr(loop, "add_signal_handler", lambda sig, fn: handlers.__setitem__(sig, fn))
    monkeypatch.setattr(loop, "remove_signal_handler", lambda sig: removed.append(sig))
    monkeypatch.setattr(external, "os", SimpleNamespace(name="posix"))
    monkeypatch.setattr(external, "resolve", lambda argv: argv)

    async def cli(*args, **kwargs):
        assert signal.SIGTERM in handlers, "adapter must handle core termination"
        handlers[signal.SIGTERM]()
        await asyncio.sleep(0)

    monkeypatch.setattr(external, "run_cli", cli)
    task = asyncio.create_task(external.external_main(
        ["fake", str(path)], env={"LAVENDER_EXTERNAL_CLIS": external_cli_config("fake", "fake")}, write=lambda e: None))
    with pytest.raises(asyncio.CancelledError):
        await task
    assert removed == [signal.SIGTERM]


@pytest.mark.parametrize("mode", ["cancel", "timeout"])
async def test_core_stops_external_cli_writes(repo, tmp_path, monkeypatch, mode):
    # This legacy tree-kill fixture intentionally writes outside the task directory.
    # test_sandbox.py covers the restricted child tree with workspace-local markers.
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    stop, heartbeat = tmp_path / "stop", tmp_path / "heartbeat"
    # Ignore TERM so the regression also requires the adapter's hard group kill.
    source = (
        "import pathlib,signal,sys,time\n"
        "sys.stdin.read()\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"stop, heartbeat = pathlib.Path({str(stop)!r}), pathlib.Path({str(heartbeat)!r})\n"
        "while not stop.exists():\n"
        " with heartbeat.open('a') as stream: stream.write('x')\n"
        " print('working', flush=True)\n"
        " time.sleep(0.02)\n"
    )
    monkeypatch.setenv("LAVENDER_EXTERNAL_CLIS", external_cli_config("fake", sys.executable, "-c", source))
    task = repo.add(Task(conversation_id="default", goal="g", kind="single_step"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal="g", budget=Budget(max_seconds=3),
                           context={"worker": {"kind": "external", "cli": "fake"}}))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id))
    runner = WorkerRunner(repo, tmp_path / "workspace")
    running = asyncio.create_task(runner.run(run))
    try:
        await wait_until(heartbeat.exists)
        if mode == "cancel":
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(asyncio.shield(running), 10)
        else:
            assert (await asyncio.wait_for(asyncio.shield(running), 12)).status == "failed"
        size = heartbeat.stat().st_size
        await asyncio.sleep(0.3)
        assert heartbeat.stat().st_size == size
    finally:
        stop.touch()
        if not running.done():
            running.cancel()
        await asyncio.gather(running, return_exceptions=True)


def render_chat(events):
    node = shutil.which("node")
    assert node is not None, "Node is required to verify the migrated approval card"
    client = Path(__file__).resolve().parents[1] / "client"
    script = r'''
const fs = require('fs'), ts = require('typescript'), Module = require('module');
const React = require('react'), {renderToStaticMarkup} = require('react-dom/server');
const mod = new Module(require('path').resolve('src/Chat.cjs'), module);
mod.filename = require('path').resolve('src/Chat.cjs'); mod.paths = module.paths;
mod.require = name => name === './api' ? {} : require(name);
mod._compile(ts.transpileModule(fs.readFileSync('src/Chat.tsx', 'utf8'),
  {compilerOptions:{jsx:ts.JsxEmit.ReactJSX,module:ts.ModuleKind.CommonJS}}).outputText, mod.filename);
process.stdout.write(renderToStaticMarkup(React.createElement(mod.exports.default,
  {events:JSON.parse(fs.readFileSync(0,'utf8')),onOpenTask(){}})));
'''
    result = subprocess.run([node, "--single-threaded", "-e", script], cwd=client,
                            input=json.dumps(events), capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    return result.stdout


@pytest.mark.parametrize("version", [6, 7])
@pytest.mark.parametrize("action,status", [("approve", "approved"), ("reject", "denied")])
def test_migrated_approval_card_visible_and_actionable(tmp_path, version, action, status):
    path = tmp_path / "legacy.db"
    db = sqlite3.connect(path)
    for sql in MIGRATIONS[:6]:
        db.executescript(sql)
    db.execute("CREATE TABLE schema_version(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
    db.executemany("INSERT INTO schema_version VALUES (?, 'now')", [(i,) for i in range(1, 7)])
    task = Task(conversation_id="other", goal="foreign task")
    approval = Approval(conversation_id="default", tool_name="send", action_tiers=["send"],
                        arguments={"to": "Alice", "task_id": task.id}, task_id=task.id)
    # Preserve valid task-level and conversation-level approvals as controls.
    controls = [Approval(conversation_id="other", tool_name="send", action_tiers=["send"], task_id=task.id),
                Approval(conversation_id="default", tool_name="normal", action_tiers=["send"])]
    for row in [task, approval, *controls]:
        values = Repository._values(None, row)
        table = "tasks" if isinstance(row, Task) else "approvals"
        db.execute(f'INSERT INTO {table} ({",".join(values)}) VALUES ({",".join("?" for _ in values)})',
                   list(values.values()))
        if isinstance(row, Approval):
            db.execute("INSERT INTO events(conversation_id,kind,trust,payload,created_at) "
                       "VALUES (?, 'approvals.created', 'untrusted', ?, ?)",
                       (row.conversation_id, row.model_dump_json(), row.created_at.isoformat()))
    if version == 7:
        db.executescript(MIGRATIONS[6])
        db.execute("INSERT INTO schema_version VALUES (7, 'now')")
    db.commit()
    original = db.execute("SELECT * FROM events ORDER BY id").fetchall()
    cursor = original[-1][0]
    db.close()

    app = create_app(path, FakeModelClient([]), [], tmp_path)
    with TestClient(app) as client:
        events = client.get("/events").json()["events"]
        html = render_chat(events)
        assert "Alice" in html and html.count(">Approve<") == 2 and html.count(">Reject<") == 2
        replay = client.get("/events", params={"after": cursor}).json()["events"]
        assert "Alice" in render_chat(replay), "an existing event cursor must receive the repair"
        url = f"/conversations/default/approvals/{approval.id}/actions"
        assert client.post(url.replace("/default/", "/other/"), json={"action": action}).status_code == 409
        response = client.post(url, json={"action": action})
        assert response.status_code == 200 and response.json()["status"] == status
        html = render_chat(client.get("/events").json()["events"])
        assert f">{status}<" in html and html.count(">Approve<") == 1

    repo = Repository(path)
    try:
        assert [tuple(row) for row in repo.connection.execute("SELECT * FROM events WHERE id <= ?", (cursor,))] == original
        assert repo.get(Approval, controls[0].id).task_id == task.id
        count = len(repo.events())
        migrate(repo.connection)
        assert len(repo.events()) == count
    finally:
        repo.close()
