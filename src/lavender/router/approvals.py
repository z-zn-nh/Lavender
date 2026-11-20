"""TASK-28 B: the Router may approve local, recoverable approvals on behalf.

``approve_on_behalf`` refuses anything :func:`router.security.user_only` marks
as user-only (spend / delete / outbound); everything else goes through the
existing decide + apply flow and is recorded as ``approvals.router_approved``.
"""

from __future__ import annotations

from lavender.models import Approval

from .security import user_only
from .tools import Tool

APPROVE_ON_BEHALF_PARAMETERS = {
    "type": "object",
    "properties": {
        "approval_id": {"type": "string"},
        "reason": {"type": "string", "description": "Why the Router is confident approving this."},
    },
    "required": ["approval_id", "reason"],
}

USER_ONLY_REFUSAL = (
    "This approval is user-only (spend, delete or outbound): "
    "the user has to decide it themselves."
)


async def _approve_on_behalf(context, arguments):
    router = context.router
    repo = router.repo
    approval_id = arguments.get("approval_id")
    reason = arguments.get("reason")
    if not isinstance(approval_id, str) or not approval_id:
        raise ValueError("approval_id must be a non-empty string")
    reason = reason if isinstance(reason, str) else ""
    try:
        approval = repo.get(Approval, approval_id)
    except KeyError:
        return {"approved": False, "approval_id": approval_id, "error": "approval not found"}
    if approval.status != "pending":
        return {"approved": False, "approval_id": approval_id,
                "error": f"approval is {approval.status}"}
    if user_only(approval):
        return {"approved": False, "approval_id": approval_id,
                "refused": True, "reason": USER_ONLY_REFUSAL}
    decided = repo.decide_approval(approval_id, "approved", trust="core")
    repo.append_event(approval.conversation_id, "approvals.router_approved", {
        "approval_id": approval_id,
        "tool_name": approval.tool_name,
        "task_id": approval.task_id,
        "reason": reason,
    }, "core")
    applied = await router.apply_approval(decided)
    return {"approved": True, "applied": applied, "approval_id": approval_id}


def approval_tools() -> list[Tool]:
    return [
        Tool("approve_on_behalf", _approve_on_behalf,
             "Approve a pending approval on the user's behalf ONLY when the user explicitly delegates "
             "the decision in chat (never automatically or by default; pending approvals default to "
             "relaying to the user in chat). Only local, recoverable actions qualify; spend, delete, "
             "outbound/send, and write_outside_workspace approvals are refused for the user to decide.",
             APPROVE_ON_BEHALF_PARAMETERS),
    ]
