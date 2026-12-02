"""Router tools for legacy approvals and Core-authorized thread decisions."""

from __future__ import annotations

from lavender.models import Approval

from .security import user_only
from .tools import Tool

DECISION_PARAMETER = {"type": "string", "enum": ["approved", "denied"]}
APPROVE_ON_BEHALF_PARAMETERS = {
    "type": "object",
    "properties": {
        "approval_id": {"type": "string"},
        "decision": DECISION_PARAMETER,
        "reason": {"type": "string", "description": "Reason for legacy approvals."},
    },
    "required": ["approval_id"],
    "additionalProperties": False,
}
PROPOSE_APPROVAL_PARAMETERS = {
    "type": "object",
    "properties": {
        "approval_id": {"type": "string"},
        "decision": DECISION_PARAMETER,
        "summary": {"type": "string", "description": "One line: which thread, which approval, and which decision."},
    },
    "required": ["approval_id", "decision", "summary"],
    "additionalProperties": False,
}

USER_ONLY_REFUSAL = "This approval is user-only: the user has to decide it themselves."


def _approval_id(arguments: dict) -> str:
    value = arguments.get("approval_id")
    if not isinstance(value, str) or not value:
        raise ValueError("approval_id must be a non-empty string")
    return value


def _refusal(approval_id: str, reason: str) -> dict:
    return {"approved": False, "approval_id": approval_id, "refused": True, "reason": reason}


async def _propose_approval_on_behalf(context, arguments):
    approval_id = _approval_id(arguments)
    try:
        proposal = context.router.repo.propose_approval_authorization(
            context.conversation_id, approval_id, arguments.get("decision"), arguments.get("summary"),
            message_ids=context.message_ids,
        )
    except KeyError:
        return _refusal(approval_id, "Approval not found")
    except ValueError as exc:
        return _refusal(approval_id, str(exc))
    return {"proposed": True, **proposal}


async def _approve_on_behalf(context, arguments):
    router = context.router
    repo = router.repo
    approval_id = _approval_id(arguments)
    reason = arguments.get("reason")
    reason = reason if isinstance(reason, str) else ""
    try:
        approval = repo.get(Approval, approval_id)
    except KeyError:
        return {"approved": False, "approval_id": approval_id, "error": "approval not found"}
    decision = arguments.get("decision")
    if approval.task_id is not None and repo.thread_for_task(approval.task_id) is not None:
        if (approval.conversation_id != getattr(context, "conversation_id", None)
                or decision not in ("approved", "denied")):
            return _refusal(approval_id, "Thread decisions require this conversation and an explicit decision")
        if user_only(approval):
            return _refusal(approval_id, USER_ONLY_REFUSAL)
        if router.scheduler is None:
            return _refusal(approval_id, "Thread scheduler is unavailable")
        try:
            service = getattr(router, "thread_service", None)
            if service is not None:
                thread = repo.thread_for_task(approval.task_id)
                decided = service.decide(thread["id"], approval_id, decision, speaker="R",
                                         conversation_id=context.conversation_id)
            else:
                decided = router.scheduler.decide_thread_approval_on_behalf(approval, decision)
        except ValueError as exc:
            return _refusal(approval_id, str(exc))
        return {"submitted": True, "approved": decided.status == "approved", "decision": decided.status,
                "approval_id": approval_id}
    if getattr(context, "conversation_id", approval.conversation_id) != approval.conversation_id:
        return _refusal(approval_id, "Approval does not belong to this conversation")
    if approval.status != "pending":
        return {"approved": False, "approval_id": approval_id,
                "error": f"approval is {approval.status}"}
    if decision not in (None, "approved"):
        return _refusal(approval_id, "Legacy approvals only support approval on behalf")
    if user_only(approval, workspace=getattr(router, "router_workspace", None),
                 policy=getattr(getattr(router, "security", None), "policy", None)):
        return _refusal(approval_id, USER_ONLY_REFUSAL)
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
             "For a registered thread, submit the exact approved/denied decision only after Core records "
             "approval.authorization_bound for the proposal. Never execute the original operation. "
             "For legacy non-thread approvals, only approve when the user explicitly delegates the "
             "decision in chat. Default to relaying. Spend, delete, outbound/send, write_outside_workspace, "
             "push, and replacement of running programs must be decided by the user in person.",
             APPROVE_ON_BEHALF_PARAMETERS),
        Tool("propose_approval_on_behalf", _propose_approval_on_behalf,
             "After discussing a pending thread approval with the user, propose an exact decision. "
             "Core posts the proposal in chat. Wait for the user to reply exactly 好 and for Core "
             "to record approval.authorization_bound before submitting. Never propose for user-only approvals.",
             PROPOSE_APPROVAL_PARAMETERS),
    ]
