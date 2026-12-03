"""TASK-28 B: Router approve-on-behalf and the /attention badge."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

from fastapi.testclient import TestClient

from lavender.model import FakeModelClient
from lavender.models import Approval
from lavender.models.common import utcnow
from lavender.router import Router
from lavender.router.approvals import approval_tools
from lavender.router.security import user_only
from lavender.router.tools import ToolContext, TurnState
from lavender.router.workspace import workspace_tools
from lavender.server import create_app


def _approval(**changes) -> Approval:
    base = {"conversation_id": "chat", "tool_name": "ws_write",
            "arguments": {}, "action_tiers": []}
    return Approval(**{**base, **changes})


# -- user_only (pure) -------------------------------------------------------- #

def test_user_only_tiers():
    assert user_only(_approval(action_tiers=["spend"])) is True
    assert user_only(_approval(action_tiers=["delete"])) is True
    assert user_only(_approval(action_tiers=["send"])) is True
    assert user_only(_approval(action_tiers=["write_outside_workspace"])) is True
    # The spec's "outbound" wording is accepted as a synonym of the send tier.
    legacy = SimpleNamespace(tool_name="ws_write", action_tiers=["outbound"])
    assert user_only(legacy) is True


def test_user_only_write_outside_workspace_tier():
    # TASK-28 F: writes outside the workspace are always clicked by the user
    # in person, even for otherwise Router-approvable local tools.
    for name in ("ws_write", "ws_edit", "run_command"):
        assert user_only(_approval(tool_name=name,
                                   action_tiers=["write_outside_workspace"])) is True, name
    # Mixed with other tiers the user-only tier still wins.
    assert user_only(_approval(tool_name="ws_write",
                               action_tiers=["write_outside_workspace", "spend"])) is True


def test_user_only_outbound_tool_names():
    for name in ("send_email", "post_comment", "publish_post", "reply_thread", "notify_user"):
        assert user_only(_approval(tool_name=name)) is True, name


def test_user_only_whitelist_and_conservative_fallback():
    for name in ("ws_write", "ws_edit", "run_command"):
        assert user_only(_approval(tool_name=name)) is False, name
    # Unknown tool, no tiers: fail closed.
    assert user_only(_approval(tool_name="propose_soul_edit")) is True
    assert user_only(_approval(tool_name="mystery_tool")) is True
    # An outbound name wins even alongside a non-user-only tier.
    assert user_only(_approval(tool_name="send_email",
                               action_tiers=["write_outside_workspace"])) is True


# -- approve_on_behalf ------------------------------------------------------- #

async def _call(router, arguments):
    tool = router.tools["approve_on_behalf"]
    context = ToolContext(router, "chat", tool, arguments, [], TurnState())
    return await tool.execute(context, arguments)


async def test_approve_on_behalf_refuses_user_only(repo, tmp_path):
    router = Router(repo, FakeModelClient([]), [*workspace_tools(), *approval_tools()],
                    tmp_path / "workspace", router_workspace=tmp_path / "router")
    try:
        approval = repo.add(_approval(tool_name="charge_card", action_tiers=["spend"]))
        result = await _call(router, {"approval_id": approval.id, "reason": "省一步"})
        assert result["approved"] is False and result["refused"] is True
        assert result["reason"]
        # Still pending, no decision and no router_approved event.
        assert repo.get(Approval, approval.id).status == "pending"
        kinds = [event.kind for event in repo.events(conversation_id="chat")]
        assert "approvals.router_approved" not in kinds
        assert "approval.decided" not in kinds
    finally:
        await router.close()


async def test_approve_on_behalf_approves_and_records(repo, tmp_path):
    router = Router(repo, FakeModelClient([]), [*workspace_tools(), *approval_tools()],
                    tmp_path / "workspace", router_workspace=tmp_path / "router")
    try:
        approval = repo.add(_approval(
            tool_name="ws_write",
            arguments={"path": "note.txt", "content": "hi", "security": {"categories": ["write"]}},
            action_tiers=[]))
        result = await _call(router, {"approval_id": approval.id, "reason": "本地写文件，可恢复"})
        assert result == {"approved": True, "applied": True, "approval_id": approval.id}
        assert repo.get(Approval, approval.id).status == "approved"
        # The existing flow ran: the approved side effect was carried out.
        assert (router.router_workspace / "note.txt").read_text(encoding="utf-8") == "hi"
        events = [event for event in repo.events(conversation_id="chat")
                  if event.kind == "approvals.router_approved"]
        assert len(events) == 1
        payload = events[0].payload
        assert payload["approval_id"] == approval.id
        assert payload["reason"] == "本地写文件，可恢复"
        assert payload["tool_name"] == "ws_write"
        assert events[0].trust == "core"
    finally:
        await router.close()


async def test_approve_on_behalf_rejects_unknown_and_decided(repo, tmp_path):
    router = Router(repo, FakeModelClient([]), approval_tools(), tmp_path / "workspace",
                    router_workspace=tmp_path / "router")
    try:
        assert (await _call(router, {"approval_id": "nope", "reason": "x"}))["error"] == "approval not found"
        approval = repo.add(_approval())
        repo.decide_approval(approval.id, "denied")
        result = await _call(router, {"approval_id": approval.id, "reason": "x"})
        assert result["approved"] is False and result["error"] == "approval is denied"
    finally:
        await router.close()


# -- GET /attention ---------------------------------------------------------- #

def test_attention_lists_only_overdue_pending(tmp_path, monkeypatch):
    app = create_app(tmp_path / "core.db", FakeModelClient([]), workspace=tmp_path)
    with TestClient(app) as client:
        client.portal.call(app.state.router.close)
        client.portal.call(app.state.scheduler.close)
        client.portal.call(app.state.dreamer.close)
        repo = app.state.repo
        now = utcnow()
        old = client.portal.call(lambda: repo.add(_approval(created_at=now - timedelta(minutes=90))))
        fresh = client.portal.call(lambda: repo.add(_approval(created_at=now - timedelta(minutes=5))))
        decided = client.portal.call(lambda: repo.add(_approval(created_at=now - timedelta(hours=3))))
        client.portal.call(lambda: repo.decide_approval(decided.id, "approved"))

        body = client.get("/attention").json()
        assert body["threshold_minutes"] == 30.0
        assert [item["id"] for item in body["approvals"]] == [old.id]
        item = body["approvals"][0]
        assert item["tool_name"] == "ws_write"
        assert item["waiting_minutes"] >= 89

        monkeypatch.setenv("LAVENDER_ATTENTION_MINUTES", "1")
        body = client.get("/attention").json()
        assert body["threshold_minutes"] == 1.0
        assert {item["id"] for item in body["approvals"]} == {old.id, fresh.id}
        monkeypatch.setenv("LAVENDER_ATTENTION_MINUTES", "not-a-number")
        assert client.get("/attention").json()["threshold_minutes"] == 30.0


def test_router_prompt_and_tool_default_to_relay():
    from lavender.model.openai_compat import SYSTEM
    assert "propose_approval_on_behalf" in SYSTEM and "thread_approve" in SYSTEM
    assert "default to relaying" in SYSTEM
    for action in ("spending", "deletion", "outbound messages", "writes outside the workspace", "push",
                   "replacement of a running program"):
        assert action in SYSTEM
    tool = approval_tools()[0]
    assert "explicitly delegates" in tool.description
    assert "write_outside_workspace" in tool.description
