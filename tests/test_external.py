import asyncio
import json
import sys
import textwrap

import pytest

from conftest import external_cli_config
from lavender.models import (
    Brief, Budget, DeliveredReport, FailedReport, Permissions, Result, Run, StuckReport, Task, Ticket,
)
from lavender.tasks.worker_runner import WorkerRunner
from lavender.worker import external
from lavender.worker.external import build_prompt, external_main, parse_report, registry

FAKE_CLI = """
import sys, pathlib
prompt = sys.stdin.read()
pathlib.Path("prompt.txt").write_text(prompt, encoding="utf-8")
print("thinking...", flush=True)
mode = sys.argv[1]
if mode == "report":
    print('LAVENDER_REPORT {"status": "delivered", "summary": "made it", "artifacts": ["prompt.txt"]}')
elif mode == "stuck":
    print('LAVENDER_REPORT {"status": "stuck", "question": "which port?"}')
elif mode == "plain":
    print("all done")
else:
    print("boom")
    sys.exit(3)
"""


def ticket(**context):
    return Ticket(goal="fix the bug", verify=[["pytest", "-q"]], permissions=Permissions(),
                  budget=Budget(), context=context)


def env_for(tmp_path, mode):
    script = tmp_path / "fake_cli.py"
    script.write_text(textwrap.dedent(FAKE_CLI), encoding="utf-8")
    # Protocol tests also run inside restricted CI hosts; native isolation is
    # exercised separately in test_sandbox.py with the default-on setting.
    return {"LAVENDER_EXTERNAL_CLIS": external_cli_config("fake", sys.executable, str(script), mode),
            "LAVENDER_EXTERNAL_SANDBOX": "0"}


async def run_main(tmp_path, monkeypatch, mode, **context):
    path = tmp_path / "ticket.json"
    path.write_text(ticket(**context).model_dump_json(), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    events = []
    report = await external_main(["fake", str(path)], write=events.append, env=env_for(tmp_path, mode))
    return report, events


@pytest.mark.parametrize("mode,kind", [("report", DeliveredReport), ("stuck", StuckReport),
                                       ("plain", DeliveredReport), ("fail", FailedReport)])
async def test_external_main_maps_cli_outcomes(tmp_path, monkeypatch, mode, kind):
    report, events = await run_main(tmp_path, monkeypatch, mode, feedback=["use port 8080"])
    assert isinstance(report, kind)
    assert events[-1] is report
    assert any(getattr(e, "message", "") == "thinking..." for e in events)
    prompt = (tmp_path / "prompt.txt").read_text(encoding="utf-8")
    assert "fix the bug" in prompt and "pytest -q" in prompt and "use port 8080" in prompt
    if mode == "report":
        assert report.artifacts == ["prompt.txt"]
    if mode == "plain":
        assert report.summary == "thinking...\nall done"
    if mode == "fail":
        assert "exited with 3" in report.reason


async def test_unknown_cli_and_missing_binary(tmp_path, monkeypatch):
    path = tmp_path / "ticket.json"
    path.write_text(ticket().model_dump_json(), encoding="utf-8")
    events = []
    report = await external_main(["nope", str(path)], write=events.append, env={})
    assert isinstance(report, FailedReport) and "unknown external CLI" in report.reason
    env = {"LAVENDER_EXTERNAL_CLIS": external_cli_config("ghost", "definitely-not-a-cli-xyz")}
    report = await external_main(["ghost", str(path)], write=events.append, env=env)
    assert isinstance(report, FailedReport) and "not found" in report.reason


def test_registry_and_parse():
    assert {"codex", "claude", "pi"} <= set(registry({}))
    assert registry({"LAVENDER_EXTERNAL_CLIS": external_cli_config("x", "x", "-p")})["x"].argv == ("x", "-p")
    assert registry({"LAVENDER_EXTERNAL_CLIS": '{"codex": ["x", "-p"]}'})["codex"].argv == ("x", "-p")
    with pytest.raises(ValueError):
        registry({"LAVENDER_EXTERNAL_CLIS": '{"x": []}'})
    assert isinstance(parse_report('LAVENDER_REPORT {"status": "failed", "reason": "no"}'), FailedReport)
    prompt = build_prompt(ticket(epitaph={"dead_ends": ["tried X"], "side_effects": []},
                                 step={"id": "a", "write_globs": ["a/**"]}))
    assert "tried X" in prompt and '"write_globs"' in prompt and "LAVENDER_REPORT" in prompt


async def test_worker_runner_runs_external_cli_from_brief(repo, tmp_path, monkeypatch):
    for key, value in env_for(tmp_path, "report").items():
        monkeypatch.setenv(key, value)
    task = repo.add(Task(conversation_id="chat", goal="g", kind="single_step", one_shot=True))
    brief = repo.add(Brief(task_id=task.id, version=1, goal="g",
                           context={"worker": {"kind": "external", "cli": "fake"}}))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    runner = WorkerRunner(repo, tmp_path / "workspace")
    assert runner._worker_argv(brief)[1:5] == ["-I", "-m", "lavender.worker.external", "fake"]
    finished = await asyncio.wait_for(runner.run(run), 30)
    assert finished.status == "delivered"
    result, = repo.list(Result, task_id=task.id)
    assert result.summary == "made it"
    assert (tmp_path / "workspace" / "tasks" / task.id / "drafts" / run.id / "prompt.txt").exists()


async def test_stderr_is_bounded_and_separate_from_report_protocol(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    source = ('import sys; sys.stdin.read(); sys.stderr.write("x"*100000); '
              'sys.stderr.write("\\nloader failure\\n"); print("normal stdout"); sys.exit(17)')
    report = await asyncio.wait_for(external.run_cli([sys.executable, "-c", source], "", lambda e: None,
                                                    progress_s=10, sandbox=False), 10)
    assert isinstance(report, FailedReport)
    assert "exited with 17" in report.reason and "stderr:" in report.reason
    assert "loader failure" in report.reason and "stdout: normal stdout" in report.reason
    assert len(report.reason) < 5000


async def test_stderr_only_descendant_is_reaped_after_leader_exits(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    child = ("from pathlib import Path; import sys,time\n"
             "while True:\n"
             " with Path('heartbeat').open('a') as f: f.write('x')\n"
             " time.sleep(.02)\n")
    source = ("import pathlib,subprocess,sys,time; sys.stdin.read(); "
              f"subprocess.Popen([sys.executable,'-c',{child!r}], "
              "stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=sys.stderr)\n"
              "while not pathlib.Path('heartbeat').exists(): time.sleep(.02)\n"
              "print('LAVENDER_REPORT {\"status\":\"delivered\",\"summary\":\"done\"}',flush=True)\n")
    report = await asyncio.wait_for(external.run_cli([sys.executable, "-c", source], "", lambda e: None,
                                                    progress_s=10, sandbox=False, exit_idle_s=.3), 10)
    assert isinstance(report, DeliveredReport), report
    heartbeat = tmp_path / "heartbeat"
    size = heartbeat.stat().st_size
    await asyncio.sleep(.2)
    assert heartbeat.stat().st_size == size
