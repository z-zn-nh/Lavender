import asyncio
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

from lavender.models import Brief, Result, Run, Task
from lavender.models.script import ScriptBrief, ScriptSpec
from lavender.router.workspace import workspace_tools
from lavender.tasks import ScriptRunner, WorkerRunner


SCRIPT = r'''
import pathlib, sys
assert sys.flags.utf8_mode
pathlib.Path(sys.argv[1]).write_text(sys.argv[2])
print(sys.argv[2])
print("\u6807\u51c6\u9519\u8bef", file=sys.stderr)
'''
GOAL = "\u5904\u7406\u4e2d\u6587"
OUTFILE = "\u7ed3\u679c.txt"
ERR = "\u6807\u51c6\u9519\u8bef"


@pytest.fixture
def legacy_console(monkeypatch):
    monkeypatch.setenv("PYTHONUTF8", "0")
    monkeypatch.setenv("PYTHONIOENCODING", "gbk")


async def test_chinese_script_and_router_command(repo, tmp_path, legacy_console, monkeypatch):
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    workspace = tmp_path / "\u5de5\u4f5c\u533a"
    workspace.mkdir()
    script = workspace / "\u811a\u672c.py"
    script.write_text(SCRIPT, encoding="utf-8")
    task = repo.add(Task(conversation_id="chat", goal=GOAL, kind="script", one_shot=True))
    spec = ScriptBrief(script=ScriptSpec(argv=[script.name, OUTFILE, GOAL], timeout_s=10))
    brief = repo.add(Brief(task_id=task.id, version=1, goal=GOAL, context=spec.model_dump(mode="json")))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    assert (await asyncio.wait_for(ScriptRunner(repo, workspace).run(run), 20)).status == "delivered"
    result, = repo.list(Result, task_id=task.id)
    assert result.summary.strip() == GOAL
    assert (workspace / OUTFILE).read_text(encoding="utf-8") == GOAL
    assert (workspace / ".lavender" / "runs" / run.id / "stderr.txt").read_text(encoding="utf-8").strip() == ERR

    tool = next(tool for tool in workspace_tools() if tool.name == "run_command")
    ctx = SimpleNamespace(router=SimpleNamespace(router_workspace=workspace))
    reply = await asyncio.wait_for(tool.execute(ctx, {"argv": ["python", script.name, OUTFILE, GOAL]}), 20)
    assert reply["exit_code"] == 0, reply
    assert reply["stdout"].strip() == GOAL
    assert reply["stderr"].strip() == ERR


async def test_chinese_worker_ticket_report_and_logs(repo, tmp_path, legacy_console):
    script = tmp_path / "worker.py"
    script.write_text(r'''
import json, pathlib, sys
assert sys.flags.utf8_mode
with open(sys.argv[1]) as source:
    goal = json.load(source)["goal"]
name = "\u7ed3\u679c.txt"
pathlib.Path(name).write_text(goal)
print("\u6807\u51c6\u9519\u8bef", file=sys.stderr)
print(json.dumps(dict(type="report", status="delivered", summary=goal, artifacts=[name]), ensure_ascii=False))
''', encoding="utf-8")
    task = repo.add(Task(conversation_id="chat", goal=GOAL, kind="single_step", one_shot=True))
    brief = repo.add(Brief(task_id=task.id, version=1, goal=GOAL))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    runner = WorkerRunner(repo, tmp_path, worker_argv=[sys.executable, str(script)])
    assert (await asyncio.wait_for(runner.run(run), 20)).status == "delivered"
    result, = repo.list(Result, task_id=task.id)
    assert result.summary == GOAL
    assert (tmp_path / "tasks" / task.id / "drafts" / run.id / OUTFILE).read_text(encoding="utf-8") == GOAL
    assert (tmp_path / ".lavender" / "runs" / run.id / "stderr.txt").read_text(encoding="utf-8").strip() == ERR


def test_mojibake_diagnostic_reports_only_ids_from_offline_snapshot(tmp_path):
    snapshot = tmp_path / "snapshot.db"
    db = sqlite3.connect(snapshot)
    with db:
        db.execute("CREATE TABLE tasks(id TEXT, goal TEXT)")
        db.execute("CREATE TABLE results(id TEXT, task_id TEXT, summary TEXT)")
        db.executemany("INSERT INTO tasks VALUES (?, ?)", [("ok", GOAL), ("broken", "a\ufffdb")])
        legacy = "\u4e2d\u6587".encode("utf-8").decode("cp1252")
        db.execute("INSERT INTO results VALUES (?, ?, ?)", ("result", "ok", legacy))
    db.close()
    before = hashlib.sha256(snapshot.read_bytes()).digest()
    script = Path(__file__).resolve().parents[1] / "scripts" / "diagnose_mojibake.py"
    cli = [sys.executable, "-B", str(script), str(snapshot)]
    scan = subprocess.run(cli, cwd=tmp_path, capture_output=True, encoding="utf-8", timeout=10)
    assert scan.returncode == 0, scan.stderr
    findings = [json.loads(row) for row in scan.stdout.splitlines()]
    assert findings == [
        dict(table="tasks", field="goal", id="broken", task_id="broken", reason="replacement-character"),
        dict(table="results", field="summary", id="result", task_id="ok", reason="possible-utf8-as-cp1252"),
    ]
    assert before == hashlib.sha256(snapshot.read_bytes()).digest()
    assert not list(tmp_path.glob("snapshot.db-*"))
    (tmp_path / "snapshot.db-wal").touch()
    blocked = subprocess.run(cli, cwd=tmp_path, capture_output=True, encoding="utf-8", timeout=10)
    assert blocked.returncode == 1
    assert not blocked.stdout
    assert "offline snapshot" in blocked.stderr
