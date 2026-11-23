"""W5r: visible, accepted, turn-local dossier references."""

from datetime import UTC, datetime, timedelta
import os
import subprocess

import pytest

from lavender import constants
from lavender.model import ChatResponse, ToolCall
from lavender.model.openai_compat import build_messages
from lavender.models import Brief, Handle, Result, Run, Task
from lavender.router import shared_lookup
from lavender.router.tools import ToolContext, TurnState
from lavender.tasks.lifecycle import sync_dossier_stages
from lavender.tasks.snapshots import rmtree_writable, set_writable
from lavender.tasks.tools import worker_task_tools
from lavender.tasks.worker_runner import promote

from conftest import classify


NOW = datetime(2026, 11, 21, 12, tzinfo=UTC)
NAME = "notes/report.txt"
TOOL = "lookup_task_shared"


def accepted(repo, workspace, *, conversation="chat", title="Research Alpha",
             body="verified report", age=0):
    created = NOW - timedelta(days=age, hours=1)
    task = repo.add(Task(conversation_id=conversation, goal=title, status="completed",
                         created_at=created, viewed_at=created if age else None))
    brief = repo.add(Brief(task_id=task.id, goal=task.goal, version=1, created_at=created))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="delivered", created_at=created))
    result = repo.add(Result(task_id=task.id, run_id=run.id, summary=f"Accepted: {title}",
                             artifacts=[NAME], created_at=created))
    task_dir = workspace / "tasks" / task.id
    draft = task_dir / "drafts" / run.id
    (draft / NAME).parent.mkdir(parents=True)
    (draft / NAME).write_text(body, encoding="utf-8")
    assert promote(repo, workspace, task, run, source_dir=draft)
    return task, run, result, task_dir


@pytest.fixture
def router_factory(core, monkeypatch):
    def make(*script):
        router = core(script, worker_task_tools())
        monkeypatch.setattr(router, "_now", lambda: NOW)
        return router
    return make


async def lookup(router, *, turn=None, **args):
    context = ToolContext(router, "chat", router.tools[TOOL], args, [], turn or TurnState())
    return await router.execute_fast(context)


def call(**arguments):
    return ChatResponse(tool_calls=[ToolCall(name=TOOL, arguments=arguments)])


async def test_user_followup_is_turn_local(router_factory, repo):
    marker = "VERIFIED-FILE-BODY-ONLY"
    router = router_factory()
    task, _, result, _ = accepted(repo, router.workspace, body=marker)
    turn = TurnState()
    assert (await lookup(router, turn=turn, task_id=task.id))["summary"] == result.summary
    assert turn.tainted

    def respond(request):
        result, = request.tool_results
        assert result.value["preview"] == marker
        assert "[untrusted]" in result.value["source"]
        assert marker in build_messages(request)[-1]["content"]
        return ChatResponse(text="I found the report.")

    def next_turn(request):
        assert not request.tool_results
        assert marker not in build_messages(request)[-1]["content"]
        return ChatResponse(text="Hello.")

    router = router_factory(classify("question"), call(task_id=task.id, artifact=NAME), respond,
                            classify("question"), next_turn)
    repo.receive_message("chat", "What does the report from Research Alpha say?")
    assert await router.run_turn("chat")
    repo.receive_message("chat", "Hello again.")
    assert await router.run_turn("chat")
    assert not [e for e in repo.events() if e.kind == "tool.completed" and e.payload["tool_name"] == TOOL]
    assert not (router.workspace / ".lavender" / "tool-outputs").exists()


async def test_two_dossiers_and_conversations_are_isolated(router_factory, repo):
    router = router_factory()
    a, _, _, _ = accepted(repo, router.workspace, body="alpha data")
    b, _, _, _ = accepted(repo, router.workspace, title="Research Beta", body="beta data")
    other, _, _, _ = accepted(repo, router.workspace, conversation="private", body="private data")
    matches = (await lookup(router, query="research"))["matches"]
    assert {match["task_id"] for match in matches} == {a.id, b.id}
    assert (await lookup(router, task_id=a.id, artifact=NAME))["preview"] == "alpha data"
    assert (await lookup(router, task_id=b.id, artifact=NAME))["preview"] == "beta data"
    with pytest.raises(ValueError, match="not visible"):
        await lookup(router, task_id=other.id, artifact=NAME)
    for path in (f"../../{b.id}/shared/{NAME}", f"shared/{NAME}", f"D:/Lavender/{NAME}", NAME + ":stream"):
        with pytest.raises(ValueError, match="No such promoted artifact"):
            await lookup(router, task_id=a.id, artifact=path)


async def test_cold_ledger_works_without_any_dossier_directory(router_factory, repo, monkeypatch):
    router = router_factory()
    task, _, result, directory = accepted(repo, router.workspace, title="Research Cold", age=20)
    (directory / "shared" / "stray.txt").write_text("not promoted", encoding="utf-8")
    sync_dossier_stages(repo, NOW, workspace=router.workspace)
    assert (directory / "ledger.json").is_file()
    rmtree_writable(directory)
    monkeypatch.setattr(shared_lookup, "_open_pinned", lambda *_: pytest.fail("cold lookup touched disk"))
    events, runs = repo.events(), repo.list(Run, task_id=task.id)
    assert (await lookup(router, query="Research Cold"))["matches"][0]["task_id"] == task.id
    value = await lookup(router, task_id=task.id)
    assert value["stage"] == "cold" and value["pointer_only"] is True
    assert value["result_id"] == result.id and value["summary"] == result.summary
    assert value["artifacts"] == [NAME]
    pointer = await lookup(router, task_id=task.id, artifact=NAME)
    assert pointer["artifact"] == NAME and "preview" not in pointer
    with pytest.raises(ValueError, match="No such promoted artifact"):
        await lookup(router, task_id=task.id, artifact="stray.txt")
    assert not directory.exists() and not repo.list(Handle)
    assert repo.events() == events and repo.list(Run, task_id=task.id) == runs
    assert repo.get(Task, task.id) == task


async def test_unaccepted_result_and_forged_promotion_do_not_count(router_factory, repo):
    router = router_factory()
    task, _, verified, directory = accepted(repo, router.workspace)
    brief = repo.current_brief(task.id)
    failed = repo.add(Run(task_id=task.id, brief_id=brief.id, status="failed"))
    repo.add(Result(task_id=task.id, run_id=failed.id, summary="NOT ACCEPTED", artifacts=["rogue.txt"]))
    (directory / "shared" / "rogue.txt").write_text("rogue content", encoding="utf-8")
    repo.append_event("chat", "shared.promoted", {
        "task_id": task.id, "run_id": failed.id,
        "files": [{"path": "rogue.txt", "size": 13, "sha256": "fake"}],
    }, "untrusted")
    value = await lookup(router, task_id=task.id)
    assert value["artifacts"] == [NAME] and value["summary"] == verified.summary
    with pytest.raises(ValueError, match="No such promoted artifact"):
        await lookup(router, task_id=task.id, artifact="rogue.txt")


def _directory_link(link, target):
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                       check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize("swap_after_check", [False, True], ids=["static-link", "path-swap"])
async def test_rejects_shared_directory_link_and_path_swap(router_factory, repo, tmp_path, monkeypatch,
                                                             swap_after_check):
    router = router_factory()
    task, _, _, directory = accepted(repo, router.workspace)
    outside = tmp_path / "outside"
    outside.mkdir()
    # Identical bytes: an integrity check alone would accept the outside file.
    (outside / "report.txt").write_text("verified report", encoding="utf-8")
    original = directory / "shared" / "notes"

    def swap():
        original.rename(original.with_name("original-notes"))
        _directory_link(original, outside)

    if swap_after_check:
        open_pinned = shared_lookup._open_pinned

        def open_after_swap(path, stack):
            swap()
            return open_pinned(path, stack)

        monkeypatch.setattr(shared_lookup, "_open_pinned", open_after_swap)
    else:
        swap()
    with pytest.raises(ValueError, match="missing, unsafe, or changed"):
        await lookup(router, task_id=task.id, artifact=NAME)


@pytest.mark.parametrize("replacement", ["tampered", "hard-link"])
async def test_rejects_replaced_shared_file(router_factory, repo, tmp_path, replacement):
    router = router_factory()
    task, _, _, directory = accepted(repo, router.workspace)
    path = directory / "shared" / NAME
    set_writable(path)
    if replacement == "tampered":
        path.write_text("tampered report", encoding="utf-8")  # Same length, wrong digest.
    else:
        outside = tmp_path / "other.txt"
        outside.write_text("verified report", encoding="utf-8")
        path.unlink()
        os.link(outside, path)
    with pytest.raises(ValueError, match="missing, unsafe, or changed"):
        await lookup(router, task_id=task.id, artifact=NAME)


async def test_preview_is_bounded_without_output_spill(router_factory, repo):
    router = router_factory()
    task, _, _, _ = accepted(repo, router.workspace, body="text\n" * 2000)
    value = await lookup(router, task_id=task.id, artifact=NAME)
    assert len(value["preview"]) <= 1000 and value["truncated"]
    turn = TurnState(output_chars=constants.ROUTER_TURN_OUTPUT_LIMIT - 1)
    with pytest.raises(ValueError, match="No room"):
        await lookup(router, turn=turn, task_id=task.id, artifact=NAME)
    assert not (router.workspace / ".lavender" / "tool-outputs").exists()

