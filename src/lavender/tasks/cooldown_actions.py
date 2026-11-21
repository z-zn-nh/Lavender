"""User-only choices for a subscription cooldown episode."""
import math
import os
import re
import shutil
from pathlib import Path

from lavender.model.openai_compat import OpenAICompatClient
from lavender.models import Approval, Brief, Run, Task
from lavender.worker.external import DEFAULT_CLIS, registry
from .delegate import OUTSOURCE_TOOL, outsourcing_approval, user_approved

SPEND_TOOL = "subscription_api_spend"
CARD = "adapter.cooldown"
CHOSEN = "adapter.cooldown_chosen"


def adapters(workspace):
    if not os.environ.get("LAVENDER_EXTERNAL_CLIS"):
        return []
    try:
        configured = registry()
    except ValueError:
        return []
    available = []
    for name, adapter in configured.items():
        argv = adapter.argv
        if name == "pi" or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", name) or DEFAULT_CLIS.get(name) == list(argv):
            continue
        # Explicit overrides only. Do not resolve a command from the task cwd.
        path = Path(argv[0])
        if not path.is_absolute() and path.name != argv[0]:
            continue
        found = shutil.which(argv[0], path=os.pathsep.join(p for p in os.get_exec_path() if Path(p).is_absolute()))
        if found and not Path(found).resolve().is_relative_to(Path(workspace).resolve() / "tasks"):
            available.append(name)
    return sorted(available)


def api_available(brief):
    budget = brief.budget.max_cost_usd
    if budget is None or not math.isfinite(budget):
        return False
    model = os.environ.get("LAVENDER_WORKER_MODEL")
    if model is not None and (not model.strip() or model.startswith("fake:")):
        return False
    try:
        return OpenAICompatClient.from_env(model=None if model in {None, "inherit"} else model) is not None
    except (ValueError, RuntimeError):
        return False


def _safe_to_continue(repo, task, state):
    runs = repo.list(Run, task_id=task.id)
    if task.status not in {"waiting_user", "completed", "open", "failed"} or not runs:
        return False
    run = runs[-1]
    if run.id != state["run_id"] or run.status not in {"failed", "delivered", "stuck"}:
        return False
    events = repo.events(conversation_id=task.conversation_id)
    if any(e.trust == "core" and e.kind == "pi.owner_unconfirmed" and e.payload.get("task_id") == task.id for e in events):
        return False
    if run.status != "failed":
        return True
    return any(e.trust == "core" and e.kind == "adapter.draft_ready" and e.payload.get("run_id") == run.id
               for e in events)


def choices(repo, task, brief, state, workspace):
    safe = _safe_to_continue(repo, task, state)
    available = adapters(workspace) if safe else []
    return {
        "wait": safe and not state.get("requires_config_fix") and state["reset_at"] is not None and not state["wait"],
        "switch": available,
        "api": safe and api_available(brief),
    }


def publish_cards(scheduler):
    repo = scheduler.repo
    ledger = scheduler.worker_runner.subscriptions
    identities = {tuple(e.payload["identity"]) for e in repo.subscription_events() if e.kind == "subscription.cooldown"}
    for identity in identities:
        state = ledger.state(list(identity))
        if not state:
            continue
        task = repo.get(Task, state["task_id"])
        if task.status == "cancelled" or task.id in scheduler._running:
            continue
        run = repo.get(Run, state["run_id"])
        if run.status in {"pending", "running"}:
            continue
        brief = repo.current_brief(task.id)
        if brief is None:
            continue
        repo.subscription_event_once(task.conversation_id, CARD, state["episode"], {
            "kind": CARD, "episode": state["episode"], "task_id": task.id, "run_id": state["run_id"],
            "reason": state["reason"], "reset_at": state["reset_at"],
            "requires_config_fix": state["requires_config_fix"],
            "choices": choices(repo, task, brief, state, scheduler.workspace),
            "max_cost_usd": brief.budget.max_cost_usd,
        })


def _state(scheduler, task, episode):
    repo = scheduler.repo
    if not episode or task.id in scheduler._running:
        raise ValueError("Cooldown is not ready for a decision")
    brief = repo.current_brief(task.id)
    subscription = scheduler.worker_runner.subscription(brief)
    state = scheduler.worker_runner.subscriptions.state(subscription.identity) if subscription else None
    if not state or state["episode"] != episode or state["task_id"] != task.id:
        raise ValueError("This cooldown decision is stale")
    return brief, state


def _pending_spend(repo, task, episode):
    return next((approval for approval in repo.list(Approval, task_id=task.id, status="pending")
                 if approval.tool_name == SPEND_TOOL and approval.arguments.get("episode") == episode), None)


def _available_choices(scheduler, task, episode):
    brief, state = _state(scheduler, task, episode)
    if _pending_spend(scheduler.repo, task, episode):
        raise ValueError("Decide the pending spend approval first")
    return brief, state, choices(scheduler.repo, task, brief, state, scheduler.workspace)


def choose(scheduler, task, episode, choice, adapter=None, *, trust):
    if trust != "user_typed":
        raise ValueError("Cooldown choices require a direct user action")
    repo = scheduler.repo
    brief, state, available = _available_choices(scheduler, task, episode)
    if choice == "wait" and available["wait"]:
        run = Run(task_id=task.id, brief_id=brief.id)
        if scheduler.worker_runner.subscriptions.request_wait(state["identity"], queue=run):
            return {"run_id": run.id, "reset_at": state["reset_at"]}
    elif choice == "switch" and adapter in available["switch"]:
        approval = outsourcing_approval(repo, task, brief, {adapter}, arguments={"cooldown_episode": episode},
                                        allow_coding_auto=False)
        if approval is not None:
            if approval.status == "pending":
                pending_episode = approval.arguments.get("cooldown_episode")
                kind = ("switch" if pending_episode == episode else
                        "other_switch" if pending_episode else "original_outsource")
                return {"approval_id": approval.id, "approval_kind": kind}
            if not user_approved(repo, approval):
                raise ValueError("External outsourcing was not approved")
        run = repo.queue_cooldown_handoff(task, brief, episode, choice, {"kind": "external", "cli": adapter})
        return {"run_id": run.id}
    elif choice == "api" and available["api"]:
        approval = repo.add(Approval(task_id=task.id, conversation_id=task.conversation_id,
            tool_name=SPEND_TOOL, action_tiers=["spend"], arguments={"task_id": task.id, "episode": episode,
            "brief_id": brief.id, "budget": brief.budget.model_dump(mode="json"),
            "description": f"Continue once with the pay-as-you-go API (Run budget: ${brief.budget.max_cost_usd:g})."}))
        return {"approval_id": approval.id}
    raise ValueError("This cooldown choice is unavailable")


def apply_cooldown_switch(scheduler, approval):
    repo = scheduler.repo
    episode = approval.arguments.get("cooldown_episode")
    names = approval.arguments.get("adapters")
    if (approval.tool_name != OUTSOURCE_TOOL or not approval.task_id or not isinstance(episode, str)
            or not isinstance(names, list) or len(names) != 1 or not isinstance(names[0], str)
            or repo.get(Approval, approval.id) != approval or not user_approved(repo, approval)):
        return False
    task = repo.get(Task, approval.task_id)
    if task.conversation_id != approval.conversation_id:
        return False
    try:
        brief, _, available = _available_choices(scheduler, task, episode)
    except ValueError:
        return False  # The cooldown episode or approval window can have changed.
    adapter = names[0]
    if adapter not in available["switch"]:
        return False
    # The decision applies its own adapter, never a different card's authorization.
    repo.queue_cooldown_handoff(task, brief, episode, "switch", {"kind": "external", "cli": adapter})
    return True


def approve_spend(scheduler, task, approval, *, trust):
    if trust != "user_typed" or approval.status != "pending" or approval.action_tiers != ["spend"] or (
            approval.tool_name != SPEND_TOOL or approval.task_id != task.id
            or approval.conversation_id != task.conversation_id):
        raise ValueError("A pending user-only spend approval is required")
    episode = approval.arguments.get("episode")
    brief, state = _state(scheduler, task, episode)
    if approval.arguments.get("brief_id") != brief.id or not choices(
            scheduler.repo, task, brief, state, scheduler.workspace)["api"]:
        raise ValueError("The approved budget or API configuration is no longer available")
    run = scheduler.repo.queue_cooldown_handoff(task, brief, episode, "api", {"kind": "builtin_api"}, approval=approval)
    return {"run_id": run.id, "approval_id": approval.id, "status": "approved"}


def paid_run_authorized(repo, run, brief):
    task = repo.get(Task, run.task_id)
    events = repo.events(conversation_id=task.conversation_id)
    return api_available(brief) and any(
        e.kind == CHOSEN and e.trust == "user_typed" and e.payload.get("choice") == "api"
        and e.payload.get("run_id") == run.id and e.payload.get("brief_id") == brief.id
        and any(a.kind == "approval.decided" and a.trust == "user_typed" and a.payload.get("status") == "approved"
                and a.payload.get("id") == e.payload.get("approval_id") and a.payload.get("tool_name") == SPEND_TOOL
                and a.payload.get("action_tiers") == ["spend"] for a in events)
        for e in events)


def is_paid(brief: Brief | None):
    worker = brief.context.get("worker") if brief else None
    return isinstance(worker, dict) and worker.get("kind") == "builtin_api"
