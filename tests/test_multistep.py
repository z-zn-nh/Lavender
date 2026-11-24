import asyncio
import json
import sys
import textwrap

import pytest

from lavender.models import Brief, Budget, Result, Run, Task
from lavender.models.multistep import MultiStepBrief, globs_overlap, matches
from lavender.tasks import Scheduler
from lavender.tasks.worker_runner import WorkerRunner

STEP_WORKER = """
import json, os, pathlib, sys, time
ticket = json.load(open(sys.argv[1], encoding="utf-8"))
step = ticket["context"]["step"]
sid = step["id"]
markers = pathlib.Path(os.environ["MARKERS"])
markers.mkdir(exist_ok=True)
(markers / sid).write_text("x")
wait_for = {"a": "c", "c": "a"}.get(sid)
if wait_for:
    deadline = time.time() + 10
    while not (markers / wait_for).exists():
        if time.time() > deadline:
            print(json.dumps({"type": "report", "status": "failed", "reason": "not parallel"}), flush=True)
            sys.exit(0)
        time.sleep(0.05)
seen = sorted(str(p.as_posix()) for p in pathlib.Path(".").rglob("out.txt"))
pathlib.Path(sid).mkdir(exist_ok=True)
pathlib.Path(sid, "out.txt").write_text(f"{sid} saw {seen} inputs={sorted(step['inputs'])}", encoding="utf-8")
pathlib.Path("stray.txt").write_text(sid)
if sid == "b" and pathlib.Path("a/old.txt").exists():
    pathlib.Path("a/old.txt").unlink()
print(json.dumps({"type": "report", "status": "delivered", "summary": f"step {sid} done",
                  "artifacts": [f"{sid}/out.txt"]}), flush=True)
"""


def make_parent(repo, steps, goal="build"):
    task = repo.add(Task(conversation_id="chat", goal=goal, kind="multi_step", one_shot=True))
    brief = repo.add(Brief(task_id=task.id, version=1, goal=goal, budget=Budget(),
                           context=MultiStepBrief.model_validate({"steps": steps}).model_dump(mode="json")))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    return task, run


async def wait_status(repo, task_id, statuses, timeout=30):
    async with asyncio.timeout(timeout):
        while repo.get(Task, task_id).status not in statuses:
            await asyncio.sleep(0.05)


def scheduler_for(repo, tmp_path, monkeypatch, source=STEP_WORKER):
    script = tmp_path / "step_worker.py"
    script.write_text(textwrap.dedent(source), encoding="utf-8")
    monkeypatch.setenv("MARKERS", str(tmp_path / "markers"))
    runner = WorkerRunner(repo, tmp_path / "workspace", worker_argv=[sys.executable, str(script)])
    return Scheduler(repo, tmp_path / "workspace", worker_runner=runner, interval=0.02)


STEPS = [
    {"id": "a", "goal": "write a", "write_globs": ["a/**"]},
    {"id": "c", "goal": "write c", "write_globs": ["c/**"]},
    {"id": "b", "goal": "combine", "depends_on": ["a", "c"], "write_globs": ["b/**", "a/old.txt"]},
]


async def test_parallel_steps_merge_by_write_globs(repo, tmp_path, monkeypatch):
    with pytest.raises(Exception):
        MultiStepBrief.model_validate({"steps": STEPS})  # a/** and a/old.txt overlap
    steps = [dict(STEPS[0]), dict(STEPS[1]), {**STEPS[2], "write_globs": ["b/**"]}]
    task, run = make_parent(repo, steps)
    scheduler = scheduler_for(repo, tmp_path, monkeypatch)
    scheduler.start()
    try:
        await wait_status(repo, task.id, {"completed", "waiting_user"})
    finally:
        await scheduler.close()
    assert repo.get(Task, task.id).status == "completed"
    parent_dir = tmp_path / "workspace" / "tasks" / task.id
    assert sorted(p.relative_to(parent_dir).as_posix() for p in parent_dir.rglob("*") if p.is_file()) == [
        "a/out.txt", "b/out.txt", "c/out.txt"]
    b_text = (parent_dir / "b" / "out.txt").read_text(encoding="utf-8")
    assert "a/out.txt" in b_text and "c/out.txt" in b_text and "inputs=['a', 'c']" in b_text
    result, = repo.list(Result, task_id=task.id)
    assert "[a] step a done" in result.summary and "[b] step b done" in result.summary
    assert result.artifacts == ["a/out.txt", "c/out.txt", "b/out.txt"]
    merges = [e for e in repo.events() if e.kind == "step.merged"]
    assert all(e.trust == "core" for e in merges)
    assert all(e.payload["out_of_scope"] == ["stray.txt"] for e in merges)
    children = repo.list(Task, parent_task_id=task.id)
    assert sorted(c.step_id for c in children) == ["a", "b", "c"]
    assert all(c.status == "completed" for c in children)


async def test_deletes_inside_globs_are_merged(repo, tmp_path, monkeypatch):
    steps = [{"id": "b", "goal": "clean", "write_globs": ["a/old.txt", "b/**"]}]
    task, run = make_parent(repo, steps)
    parent_dir = tmp_path / "workspace" / "tasks" / task.id
    (parent_dir / "a").mkdir(parents=True)
    (parent_dir / "a" / "old.txt").write_text("old")
    scheduler = scheduler_for(repo, tmp_path, monkeypatch)
    scheduler.start()
    try:
        await wait_status(repo, task.id, {"completed", "waiting_user"})
    finally:
        await scheduler.close()
    assert not (parent_dir / "a" / "old.txt").exists()
    merge_event, = [e for e in repo.events() if e.kind == "step.merged"]
    assert merge_event.trust == "core"
    assert merge_event.payload["deleted"] == ["a/old.txt"]


async def test_invalid_table_fails_without_retry(repo, tmp_path, monkeypatch):
    task = repo.add(Task(conversation_id="chat", goal="x", kind="multi_step", one_shot=True))
    brief = repo.add(Brief(task_id=task.id, version=1, goal="x", context={"steps": []}))
    repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    scheduler = scheduler_for(repo, tmp_path, monkeypatch)
    scheduler.start()
    try:
        await wait_status(repo, task.id, {"waiting_user"})
    finally:
        await scheduler.close()
    assert any(e.kind == "card.inserted" and e.payload["kind"] == "task_failed" for e in repo.events())


async def test_cancel_parent_cancels_children(repo, tmp_path, monkeypatch):
    slow = "import time\ntime.sleep(30)\n"
    task, run = make_parent(repo, [{"id": "a", "goal": "slow", "write_globs": ["a/**"]}])
    scheduler = scheduler_for(repo, tmp_path, monkeypatch, slow)
    scheduler.start()
    try:
        async with asyncio.timeout(15):
            while not repo.list(Task, parent_task_id=task.id):
                await asyncio.sleep(0.05)
        await scheduler.cancel_task(task.id)
    finally:
        await scheduler.close()
    child, = repo.list(Task, parent_task_id=task.id)
    assert child.status == "cancelled"
    assert repo.get(Task, task.id).status == "cancelled"


def test_graph_validation():
    with pytest.raises(Exception, match="cycle"):
        MultiStepBrief.model_validate({"steps": [
            {"id": "a", "goal": "x", "depends_on": ["b"], "write_globs": ["a/*"]},
            {"id": "b", "goal": "x", "depends_on": ["a"], "write_globs": ["b/*"]}]})
    with pytest.raises(Exception, match="unknown"):
        MultiStepBrief.model_validate({"steps": [{"id": "a", "goal": "x", "depends_on": ["z"], "write_globs": ["a"]}]})
    with pytest.raises(Exception):
        MultiStepBrief.model_validate({"steps": [{"id": "a", "goal": "x", "write_globs": ["../etc"]}]})
    table = MultiStepBrief.model_validate({"steps": [
        {"id": "z", "goal": "x", "depends_on": ["a"], "write_globs": ["z.md"]},
        {"id": "a", "goal": "x", "write_globs": ["src/a/**"]}]})
    assert table.order() == ["a", "z"]


def test_glob_helpers():
    assert globs_overlap("src/**", "src/a/*.py")
    assert globs_overlap("a/old.txt", "a/**")
    assert not globs_overlap("docs/*.md", "src/**")
    assert not globs_overlap("a.md", "b.md")
    assert matches("src/x/y.py", ["src/**/*.py"])
    assert matches("src/y.py", ["src/**/*.py"])
    assert not matches("src/y.txt", ["src/**/*.py"])
    assert matches("docs/a.md", ["docs/*.md"])
    assert not matches("docs/sub/a.md", ["docs/*.md"])
