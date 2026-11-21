"""Worker report escapes: transport fidelity, presentation, and file isolation."""

import asyncio
import json

import pytest

from lavender.model import ChatRequest, FakeModelClient
from lavender.model.openai_compat import parse_sse, to_response
from lavender.models import DeliveredReport, ProgressEvent, Result, worker_event_adapter
from lavender.redaction import redact, redact_line
from lavender.tasks import WorkerRunner
from lavender.worker import Worker

from test_llm_worker import make_ticket
from test_worker import make_task


def streamed_call(name, arguments):
    """Use the real SSE and tool-argument parsers, including split escapes."""
    encoded = json.dumps(arguments, ensure_ascii=False)
    chunks = [{"choices": [{"delta": {"tool_calls": [{
        "index": 0, "function": {"name": name if index == 0 else "", "arguments": char},
    }]}}]} for index, char in enumerate(encoded)]
    chunks.append({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})
    lines = [b"data: " + json.dumps(chunk).encode() + b"\n" for chunk in chunks]
    folded = parse_sse([*lines, b"data: [DONE]\n"])
    assert folded["calls"][0]["arguments"] == encoded
    return to_response(ChatRequest(phase="act", role="worker", conversation_id="worker",
                                   messages=[]), folded)


@pytest.mark.parametrize("summary", ["一致：\n1. 洗衣服\n2. 整理", r"一致：\n1. 洗衣服\n2. 整理"])
def test_transport_redaction_and_storage_do_not_add_escapes(repo, summary):
    response = streamed_call("finish", {"status": "delivered", "summary": summary})
    parsed = response.tool_calls[0].arguments["summary"]
    assert parsed == summary
    assert redact(parsed) == summary
    report = DeliveredReport(summary=parsed)
    serialized = redact_line(report.model_dump_json())
    assert "\n" not in serialized  # One JSON object per stdout line.
    assert worker_event_adapter.validate_json(serialized).summary == summary
    task, _, run = make_task(repo)
    result = Result(task_id=task.id, run_id=run.id, summary=summary)
    repo.record_result(result, "result.created", {"result": result.model_dump(mode="json")})
    assert repo.get(Result, result.id).summary == summary
    assert repo.events()[-1].payload["result"]["summary"] == summary


NORMALIZED = [
    (r"一致：\n1. 洗衣服\n2. 整理", "一致：\n1. 洗衣服\n2. 整理"),
    (r"Done:\r\n1. wash\r\n2. tidy", "Done:\r\n1. wash\r\n2. tidy"),
    (r"Done:\n\t- wash\n\t- tidy", "Done:\n\t- wash\n\t- tidy"),
    (r"Done:\n1. wash\tchecked\n2. tidy", "Done:\n1. wash\tchecked\n2. tidy"),
]
UNCHANGED = [
    "Done:\n1. wash" + r"\n2. tidy\tchecked",
    "Done:\r\n1. wash" + r"\n2. tidy",
    "Done:\r1. wash" + r"\n2. tidy",
    "Path:\n" + r"C:\new\tmp",
    r"Saved to C:\new\tmp",
    r"Done:\n1. saved to C:\new\tmp\n2. checked",
    r"Done:\n1. saved to \\server\new\tmp\n2. checked",
    r"A literal \n and \t in prose",
    r"Done\tchecked",  # A tab alone is insufficient evidence.
    r"```text\n1. wash\n2. tidy\n```",
    r"~~~text\n1. wash\n2. tidy\n~~~",
    r"Done:\n1. example `x\n`\n2. checked",
    "    example\\n1. wash\\n2. tidy",  # Indented code.
]


@pytest.mark.parametrize(("summary", "expected"), NORMALIZED + [(s, s) for s in UNCHANGED])
async def test_finish_summary_normalizes_only_unambiguous_display_lists(tmp_path, summary, expected):
    arguments = {"status": "delivered", "summary": summary,
                 "artifacts": [r"C:\new\tmp.txt"], "handoff_ref": r"new\notes\tmp"}
    response = streamed_call("finish", arguments)
    events = []
    report = await Worker(make_ticket(), tmp_path, FakeModelClient([response]), events.append).run()
    assert isinstance(report, DeliveredReport)
    assert report.summary == expected
    assert report.artifacts == arguments["artifacts"]
    assert report.handoff_ref == arguments["handoff_ref"]
    assert response.tool_calls[0].arguments == arguments
    assert worker_event_adapter.validate_json(redact_line(events[-1].model_dump_json())).summary == expected


@pytest.mark.parametrize(("message", "expected"), [NORMALIZED[0], (UNCHANGED[3], UNCHANGED[3])])
def test_builtin_progress_uses_the_same_display_boundary(tmp_path, message, expected):
    events = []
    worker = Worker(make_ticket(), tmp_path, FakeModelClient([]), events.append)
    event = ProgressEvent(message=message, fraction=0.5)
    worker._emit(event)
    assert events[0].message == expected
    assert events[0].fraction == 0.5
    assert event.message == message


async def test_builtin_subprocess_result_card_and_write_file_are_isolated(repo, tmp_path, monkeypatch):
    summary, expected = NORMALIZED[0]
    content = r"一致：\n1. 洗衣服\tchecked\r\n2. 整理"
    responses = [
        streamed_call("write_file", {"path": r"new\tmp.txt", "content": content}),
        streamed_call("finish", {"status": "delivered", "summary": summary,
                                  "artifacts": [r"new\tmp.txt"]}),
    ]
    model_path = tmp_path / "model.json"
    model_path.write_text(json.dumps([r.model_dump(mode="json") for r in responses]), encoding="utf-8")
    monkeypatch.setenv("LAVENDER_WORKER_MODEL", f"fake:{model_path}")
    task, _, run = make_task(repo)
    workspace = tmp_path / "workspace"
    finished = await asyncio.wait_for(WorkerRunner(repo, workspace).run(run), 15)
    assert finished.status == "delivered"
    assert (workspace / "tasks" / task.id / "drafts" / run.id / r"new\tmp.txt").read_bytes() == content.encode("utf-8")
    result, = repo.list(Result, task_id=task.id)
    assert result.summary == expected
    assert result.artifacts == [r"new\tmp.txt"]
    created, = [event for event in repo.events() if event.kind == "result.created"]
    assert created.payload["result"]["summary"] == expected
    assert created.payload["card"]["summary"] == expected
    report, = [event for event in repo.events() if event.kind == "worker.report"]
    assert report.payload["summary"] == expected
