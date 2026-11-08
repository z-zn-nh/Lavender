"""Regressions for review 06a: output limits and the read-before-send gate."""

import json
from pathlib import Path

import pytest

from lavender.model import ChatResponse, ToolCall
from lavender.models import Approval, Handle
from lavender.router import Tool
from lavender.router.tools import ApprovalRequired, ToolContext, TurnState

from conftest import classify, until


async def test_06a_1_spill_failure_keeps_external_read_gate(core, repo, tmp_path, monkeypatch):
    async def read(context, arguments):
        return "private" * 2000

    sent = []

    async def send(context, arguments):
        sent.append(True)

    reader = Tool("read", read, read_path_arg="path")
    sender = Tool("send", send, network=True)
    router = core([], [reader, sender])
    turn = TurnState()

    def fail_write(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_text", fail_write)
    with pytest.raises(OSError, match="disk full"):
        await router.execute_fast(ToolContext(router, "chat", reader,
                                             {"path": str(tmp_path / "private")}, [], turn))
    assert turn.read_outside_workspace
    with pytest.raises(ApprovalRequired):
        await router.execute_fast(ToolContext(router, "chat", sender, {}, [], turn))
    assert not sent
    assert repo.list(Approval)[0].action_tiers == ["send"]


@pytest.mark.parametrize("sizes", [[2900, 2900, 2900, 2900, 1000], [12000, 1]])
async def test_06a_2_turn_limit_stays_exhausted(core, sizes):
    router = core([])
    turn = TurnState()
    values = [router._clip_output("x" * size, turn) for size in sizes]
    for value, size in zip(values[-2:], sizes[-2:]):
        assert isinstance(value, dict) and value["truncated"]
        assert json.loads(Path(value["full"]).read_text(encoding="utf-8")) == "x" * size
    assert turn.output_chars >= 10000
    # Exhaustion belongs to this turn only.
    assert router._clip_output("next", TurnState()) == "next"


async def test_06a_3_slow_result_is_saved_and_reused(core, repo):
    async def slow(context, arguments):
        return "S" * 12000

    router = core([classify(), ChatResponse(tool_calls=[ToolCall(name="slow")]),
                   ChatResponse(text="done")], [Tool("slow", slow, slow=True)])
    repo.receive_message("chat", "run")
    await router.run_turn("chat")
    await until(repo, lambda: repo.list(Handle)[0].status == "completed")
    handle = repo.list(Handle)[0]
    assert isinstance(handle.result, dict) and handle.result["truncated"]
    assert json.loads(Path(handle.result["full"]).read_text(encoding="utf-8")) == "S" * 12000
    event = next(e for e in repo.events() if e.kind == "handle.completed")
    assert event.payload["result"] == handle.result
    await router.run_turn("chat")
    resumed = next(e for e in router.model.requests[-1].events if e.id == event.id)
    assert resumed.payload["result"] == handle.result
