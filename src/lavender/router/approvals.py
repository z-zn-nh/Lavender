"""TASK-28 B: the Router may approve local, recoverable approvals on behalf.

``approve_on_behalf`` refuses registered thread approvals and anything
:func:`router.security.user_only` marks as user-only. Legacy eligible approvals
use the existing decide + apply flow, recorded as ``approvals.router_approved``.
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

USER_ONLY_REFUSAL = "This approval is user-only: the user has to decide it themselves."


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
    if approval.task_id is not None and repo.thread_for_task(approval.task_id) is not None:
        return {"approved": False, "approval_id": approval_id, "refused": True,
                "reason": "Registered thread approvals require a direct local user decision."}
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
             "relaying to the user in chat). Only local, recoverable, non-thread actions qualify; "
             "spend, delete, outbound/send, write_outside_workspace, push, and replacement of running "
             "programs are refused for the user to decide.",
             APPROVE_ON_BEHALF_PARAMETERS),
    ]
