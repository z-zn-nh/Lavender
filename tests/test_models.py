import json

import pytest
from pydantic import ValidationError

from lavender.models import Budget, Permissions, Ticket, worker_event_adapter


@pytest.mark.parametrize("payload", [
    {"type": "progress", "message": "Working", "fraction": 0.5},
    {"type": "usage", "usage": {"input_tokens": 10, "output_tokens": 2}},
    {"type": "side_effect", "action": "send", "resource_key": "account:mail"},
    {"type": "report", "status": "delivered", "summary": "Done", "artifacts": ["draft.md"]},
    {"type": "report", "status": "stuck", "question": "Which title?", "handoff_ref": "draft.md"},
    {"type": "report", "status": "failed", "reason": "File is missing"},
])
def test_worker_json_lines(payload):
    event = worker_event_adapter.validate_json(json.dumps(payload) + "\n")
    assert worker_event_adapter.validate_json(event.model_dump_json()) == event


@pytest.mark.parametrize("payload", [
    {"type": "report", "status": "stuck"},
    {"type": "report", "status": "failed", "reason": ""},
    {"type": "report", "status": "delivered", "summary": "Done", "question": "oops"},
    {"type": "usage", "usage": {"input_tokens": -1}},
    {"type": "progress", "message": "Working", "fraction": 1.1},
])
def test_invalid_worker_events_are_rejected(payload):
    with pytest.raises(ValidationError):
        worker_event_adapter.validate_python(payload)


def test_ticket_roundtrip():
    ticket = Ticket(goal="Write a draft", verify=[["verify.py"], ["pytest", "-q"]],
                    permissions=Permissions(write_paths=["draft.md"]),
                    budget=Budget(max_tokens=1000), context={"feedback": "Be concise"})
    assert Ticket.model_validate_json(ticket.model_dump_json()) == ticket
