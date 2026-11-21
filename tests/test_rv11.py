"""Escaped value delimiters in CLI diagnostics are still free-text credentials."""

import json
import sys

import pytest

from conftest import external_cli_config

from lavender.models import Brief, Result, Run, Task
from lavender.redaction import redact
from lavender.tasks.worker_runner import WorkerRunner


JSON_DIAGNOSTIC = r'{"diagnostic":"password=\"fixture-private\""}'


@pytest.mark.parametrize("text", [
    JSON_DIAGNOSTIC,
    r"diagnostic password=\'fixture-private\' next=visible",
    r'diagnostic access_token=\"fixture-private" next=visible',
    r"diagnostic api_key=\'fixture-private\', next=visible",
])
def test_escaped_credential_value_delimiters(text):
    expected = text.replace("fixture-private", "[REDACTED]")
    assert redact(text) == expected
    assert redact(expected) == expected


def test_unclosed_escaped_value_masks_through_end_of_text():
    for quote in (r'\"', r"\'"):
        for end in (" next=visible", ", next=visible", "} next=visible", ""):
            text = "password=" + quote + "fixture-private" + end
            expected = "password=" + quote + "[REDACTED]"
            assert redact(text) == expected
            assert redact(expected) == expected


@pytest.mark.parametrize("text, expected", [
    (r'password=\"a secret, x\"', r'password=\"[REDACTED]\"'),
    ('password="a secret"', 'password="[REDACTED]"'),
    (r'''password=\'a secret, "x" {y}\' next=visible''', r"password=\'[REDACTED]\' next=visible"),
    ('''password='a secret, "x" {y}' next=visible''', "password='[REDACTED]' next=visible"),
])
def test_quoted_value_masks_through_matching_quote(text, expected):
    assert redact(text) == expected
    assert redact(expected) == expected


def test_unquoted_value_still_stops_at_text_delimiters():
    for end in (" next=visible", ", next=visible", "} next=visible", ""):
        assert redact("password=fixture-private" + end) == "password=[REDACTED]" + end


async def test_escaped_stdout_credential_absent_from_summary_events_and_logs(repo, tmp_path, monkeypatch):
    stub = tmp_path / "cli.py"
    stub.write_text("import sys\nsys.stdin.read()\n"
                    f"print({JSON_DIAGNOSTIC!r}, flush=True)\n")
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    monkeypatch.setenv("LAVENDER_EXTERNAL_CLIS", external_cli_config("fixture", sys.executable, str(stub)))
    task = repo.add(Task(conversation_id="chat", goal="fixture"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal="fixture",
                          context={"worker": {"kind": "external", "cli": "fixture"}}))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id))
    runner = WorkerRunner(repo, tmp_path / "workspace")
    assert (await runner.run(run)).status == "delivered"
    result, = repo.list(Result, task_id=task.id)
    assert json.loads(result.summary) == {"diagnostic": 'password="[REDACTED]"'}
    events = repo.events()
    progress = [event.payload["message"] for event in events if event.kind == "worker.progress"]
    assert result.summary in progress
    persisted = json.dumps([event.payload for event in events])
    logs = runner.workspace / ".lavender/runs" / run.id
    persisted += "".join(path.read_text(encoding="utf-8") for path in logs.glob("*.txt"))
    assert "fixture-private" not in persisted
    report = json.loads((logs / "stdout.txt").read_text(encoding="utf-8").splitlines()[-1])
    assert report["summary"] == result.summary
