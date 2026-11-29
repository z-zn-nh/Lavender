"""Free-text credential assignments must be scrubbed before adapter output."""

import asyncio
import json
import sys

import pytest

from conftest import external_cli_config

from lavender.models import Brief, DeliveredReport, FailedReport, Result, Run, Task
from lavender.redaction import redact
from lavender.tasks import worker_runner
from lavender.tasks.worker_runner import WorkerRunner
from lavender.worker import external


@pytest.mark.parametrize("form", ['diagnostic {{"{key}":"{value}"}}', '{key}={value}',
                                  '{key}: {value}', "diagnostic '{key}' = '{value}'"])
def test_text_credential_keys_match_structured_redaction(form):
    for key in ("token", "Access_Token", "REFRESH_TOKEN", "api_key", "apikey", "Secret",
                "PASSWORD", "Authorization", "cOoKiE", "id-token", "auth_token", "OPENAI_API_KEY"):
        text = form.format(key=key, value="fixture-private")
        expected = form.format(key=key, value="[REDACTED]")
        assert redact(text) == expected
        assert redact(expected) == expected


def test_text_redaction_consumes_quoted_values_and_auth_schemes():
    cases = [
        ('password="fixture secret with spaces"', 'password="[REDACTED]"'),
        (r'''{"password":"fixture\"private"}''', '{"password":"[REDACTED]"}'),
        ("secret='fixture\\'private'", "secret='[REDACTED]'"),
        ('password="fixture private', 'password="[REDACTED]'),
        ('Authorization: Bearer fixture-private', 'Authorization: [REDACTED]'),
        ('Authorization: Bearer [REDACTED]', 'Authorization: [REDACTED]'),
        ('authorization=Basic fixture-private', 'authorization=[REDACTED]'),
        ('{"cookie":"session=fixture-private; other=fixture-private"}', '{"cookie":"[REDACTED]"}'),
    ]
    for text, expected in cases:
        assert redact(text) == expected
        assert redact(expected) == expected


def test_text_redaction_preserves_noncredential_keys_and_filenames():
    text = 'token_count=7 not-password=visible mysecret=visible sk-utils.py src/sk-utils.py'
    assert redact(text) == text


def diagnostic():
    # Fabricated values only. Includes a JSON fragment inside ordinary text.
    return ('CLI diagnostic {"password":"fixture-private-json"}; '
            'password=fixture-private-assignment; "access_token": "fixture-private-access"; '
            'Authorization: Bearer fixture-private-bearer')


@pytest.mark.parametrize("exit_code", [7, 0], ids=["failure-reason", "empty-stdout-summary"])
async def test_adapter_stderr_is_redacted_before_return(tmp_path, monkeypatch, exit_code):
    monkeypatch.chdir(tmp_path)
    events = []
    source = ("import sys; sys.stdin.read(); "
              f"print({diagnostic()!r}, file=sys.stderr); sys.exit({exit_code})")
    report = await asyncio.wait_for(external.run_cli(
        [sys.executable, "-I", "-c", source], "", events.append,
        progress_s=10, sandbox=False), 10)
    assert isinstance(report, FailedReport if exit_code else DeliveredReport)
    text = report.reason if exit_code else report.summary
    assert "fixture-private" not in text and text.count("[REDACTED]") == 4
    assert "CLI diagnostic" in text
    assert all("fixture-private" not in event.model_dump_json() for event in events)


@pytest.mark.parametrize("mode", ["failure", "empty_stdout", "stdout_summary"])
async def test_cli_credentials_absent_from_reasons_summaries_logs_and_events(repo, tmp_path, monkeypatch, mode):
    stub = tmp_path / "cli.py"
    stdout = "" if mode == "empty_stdout" else diagnostic()
    if mode == "stdout_summary":
        # A non-protocol JSON log becomes free text; its arbitrary field must
        # not bypass assignment scrubbing when used as progress or summary.
        stdout = json.dumps({"diagnostic": "password=fixture-private-stdout"})
    stub.write_text("import sys\nsys.stdin.read()\n"
                    + (f"print({stdout!r}, flush=True)\n" if stdout else "")
                    + f"print({diagnostic()!r}, file=sys.stderr)\n"
                    + f"sys.exit({7 if mode == 'failure' else 0})\n")
    monkeypatch.setattr(worker_runner, "MAX_RETRIES", 0)
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    monkeypatch.setenv("LAVENDER_EXTERNAL_CLIS", external_cli_config("fixture", sys.executable, str(stub)))
    task = repo.add(Task(conversation_id="chat", goal="fixture"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal="fixture",
                          context={"worker": {"kind": "external", "cli": "fixture"}}))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id))
    runner = WorkerRunner(repo, tmp_path / "workspace")
    assert (await runner.run(run)).status == ("failed" if mode == "failure" else "delivered")
    events = repo.events()
    report, = [event.payload for event in events if event.kind == "worker.report"]
    text = report["reason" if mode == "failure" else "summary"]
    assert "[REDACTED]" in text and "fixture-private" not in text
    if mode == "failure":
        assert "stderr:" in text and "stdout:" in text
        failure, = [event.payload for event in events if event.kind == "run.failed"]
        assert failure["reason"] == text
    else:
        result, = repo.list(Result, task_id=task.id)
        assert result.summary == text
    if stdout:
        assert any("[REDACTED]" in event.payload["message"]
                   for event in events if event.kind == "worker.progress")
    persisted = json.dumps([event.payload for event in events])
    logs = runner.workspace / ".lavender/runs" / run.id
    persisted += "".join(path.read_text(encoding="utf-8") for path in logs.glob("*.txt"))
    assert "fixture-private" not in persisted
    log_report = json.loads((logs / "stdout.txt").read_text(encoding="utf-8").splitlines()[-1])
    assert {key: value for key, value in report.items() if key not in {"task_id", "run_id"}} == log_report
    assert report["task_id"] == task.id and report["run_id"] == run.id
