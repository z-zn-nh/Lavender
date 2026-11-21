"""W4k: Core-owned one-layer Lead task delegation with W4g promotion and inbox facts."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
import re
from uuid import uuid4

from lavender import constants
from lavender.artifacts import public_artifacts
from lavender.constants import OUTLINE_TOOL
from lavender.db import Repository
from lavender.models import Approval, Brief, Event, Result, Run, Task
from lavender.models.common import Budget, Permissions
from lavender.models.worker import DelegateChildSpec
from lavender.redaction import redact
from lavender.worker.external import registry
from .worktree import coding_config

DELEGATE_STEP_PREFIX = "delegate:"
OUTSOURCE_TOOL = "external_outsource"


def outline_approval(repo: Repository, task: Task) -> Approval | None:
    return next((row for row in repo.list(Approval, task_id=task.id)
                 if row.tool_name == OUTLINE_TOOL and row.conversation_id == task.conversation_id), None)


def resume_outline(repo: Repository, task: Task, approval: Approval, *, events=None) -> bool:
    if (outline_approval(repo, task) != approval or not user_approved(repo, approval, events=events)
            or task.status != "waiting_user" or task.archived_at is not None):
        return False
    runs = repo.list(Run, task_id=task.id)
    brief = repo.current_brief(task.id)
    if not runs or runs[-1].id != approval.arguments.get("run_id") or brief is None:
        return False
    return repo.wake_stuck_run(task, brief, fact_kind="pi.approval_applied", fact={
        "approval_id": approval.id, "outcome": "outline_approved",
    }) is not None


_NON_AUTHORIZING = re.compile(
    r"别|莫|不|禁止|避免|拒绝|无需|假如|如果|是否|或者|[?？\"“”‘’「」『』`]|"
    r"\b(?:no|not|never|without|avoid|stop|unless|except|instead of|rather than|if|whether|"
    r"or|maybe|perhaps|might|could|should|consider)\b|"
    r"\b\w+n['’]t\b",
    re.IGNORECASE,
)


def _names_adapter(quote: str, name: str) -> bool:
    # A negative/conditional qualifier can be on a different line than the name.
    if _NON_AUTHORIZING.search(quote):
        return False
    adapter = rf"(?<![A-Za-z0-9_-]){re.escape(name)}(?![A-Za-z0-9_-])"
    positive = re.compile(
        rf"^\s*{adapter}\s*[.。!！]?\s*$|"
        rf"^\s*(?:please\s+)?(?:use|pick|choose|ask|delegate to|hand (?:it|this) (?:off )?to)\s+{adapter}|"
        rf"^\s*please\s+[^.!?\n]*\busing\s+{adapter}|"
        rf"^\s*(?:请|麻烦|可以)?\s*(?:使用|用|让|交给|委托给|叫|找)\s*{adapter}",
        re.IGNORECASE,
    )
    return any(positive.search(line) for line in quote.splitlines())


def outsourcing_approval(repo: Repository, task: Task, brief: Brief | None, names: set[str], *,
                         arguments: dict, allow_coding_auto: bool = True) -> Approval | None:
    """Reuse pending cards, but reuse decisions only within their authorized scope."""
    target_adapters = sorted(names)
    episode = arguments.get("cooldown_episode")
    run_id = arguments.get("run_id")
    if brief is not None and run_id and (handoff := brief.context.get("cooldown_handoff")) and any(
        e.kind == "adapter.cooldown_chosen" and e.trust == "user_typed"
        and e.payload.get("choice") == "switch" and e.payload.get("episode") == handoff
        and e.payload.get("task_id") == task.id and e.payload.get("run_id") == run_id
        and e.payload.get("brief_id") == brief.id
        for e in repo.events(conversation_id=task.conversation_id)
    ):
        return None  # The exact handoff Run and immutable Brief were already authorized.

    if allow_coding_auto and brief is not None and coding_config(brief) and not brief.context.get("mixed_task"):
        return None
    cards = [row for row in repo.list(Approval, task_id=task.id, conversation_id=task.conversation_id)
             if row.tool_name == OUTSOURCE_TOOL]
    pending = next((row for row in cards if row.status == "pending"), None)
    original = [row for row in cards if "cooldown_episode" not in row.arguments]
    if episode is not None:
        if pending is not None:
            return pending  # Do not replace the parameters of an existing request.
        for row in reversed(cards):
            if row.arguments.get("cooldown_episode") == episode and row.arguments.get("adapters") == target_adapters:
                return row
        # A fresh user click may use the old card's adapter scope, not switch by approval alone.
        for row in reversed(original):
            approved_names = row.arguments.get("adapters")
            if isinstance(approved_names, list) and names.issubset(approved_names) and user_approved(repo, row):
                return row
    else:
        # A switch confirmation cannot authorize another delegation or direct Run.
        key = "run_id" if run_id else "request_id"
        for row in original:
            if (arguments.get(key) and row.arguments.get(key) == arguments[key]
                    and row.arguments.get("adapters") == target_adapters
                    and (run_id or (row.arguments.get("children") == arguments.get("children")
                                    and row.arguments.get("parent_run_id") == arguments.get("parent_run_id")))):
                return row

    ids = brief.context.get("source_message_ids", []) if brief is not None else []
    if isinstance(ids, list) and all(isinstance(mid, str) for mid in ids):
        try:
            ids, quote = repo.verify_user_messages(task.conversation_id, ids)
        except ValueError:
            ids, quote = [], ""
    else:
        ids, quote = [], ""
    if names and all(_names_adapter(quote, name) for name in names):
        return None
    return pending or repo.add(Approval(
        conversation_id=task.conversation_id, task_id=task.id, tool_name=OUTSOURCE_TOOL,
        action_tiers=["spend"], message_ids=ids,
        arguments={**arguments, "adapters": target_adapters},
    ))


def user_approved(repo: Repository, approval: Approval, *, events=None) -> bool:
    if approval.status != "approved":
        return False
    source = repo.events(conversation_id=approval.conversation_id) if events is None else events
    return any(e.kind == "approval.decided" and e.trust == "user_typed"
               and e.conversation_id == approval.conversation_id
               and e.payload.get("id") == approval.id and e.payload.get("status") == "approved"
               for e in source)


def apply_outsourcing_approval(repo: Repository, approval: Approval, *, workspace: Path) -> bool:
    if (approval.tool_name != OUTSOURCE_TOOL or not approval.task_id
            or repo.get(Approval, approval.id) != approval or not user_approved(repo, approval)):
        return False
    args = approval.arguments
    if "children" not in args:
        return True  # The pending direct Worker is admitted by the scheduler.
    try:
        result = delegate_tasks(repo, approval.task_id, args["children"], workspace=workspace,
                                request_id=args["request_id"], parent_run_id=args.get("parent_run_id"))
    except DelegationError:
        return False
    return bool(result.get("children"))


class DelegationError(ValueError):
    """Raised when a delegation request violates W4k policy or schema."""


def is_delegated_child(repo: Repository, task: Task, brief: Brief | None = None) -> bool:
    """Return True if ``task`` is a one-shot delegated child created via W4k."""
    if task.parent_task_id is None:
        return False
    if isinstance(task.step_id, str) and task.step_id.startswith(DELEGATE_STEP_PREFIX):
        return True
    resolved_brief = brief if brief is not None else repo.current_brief(task.id)
    return bool(resolved_brief is not None and isinstance(resolved_brief.context.get("delegate"), dict))


def _reported_runs(events: Sequence[Event], parent_task_id: str) -> set[tuple[str, str]]:
    return {
        (event.payload.get("child_task_id"), event.payload.get("child_run_id"))
        for event in events
        if event.trust == "core" and event.kind == "delegate.result"
        and event.payload.get("task_id") == parent_task_id
    }


def active_delegated_children(
    repo: Repository,
    parent_task_id: str,
    *,
    all_tasks: Sequence[Task] | None = None,
    runs_by_task: dict[str, list[Run]] | None = None,
    conv_events: Sequence[Event] | None = None,
) -> list[Task]:
    """Return child tasks with work or a terminal result still outstanding."""
    children = (
        [t for t in all_tasks if t.parent_task_id == parent_task_id]
        if all_tasks is not None
        else repo.list(Task, parent_task_id=parent_task_id)
    )
    reported = None
    active = []
    for child in children:
        if child.status == "cancelled" or not is_delegated_child(repo, child):
            continue
        runs = runs_by_task.get(child.id, []) if runs_by_task is not None else repo.list(Run, task_id=child.id)
        if not runs or any(run.status in {"pending", "running"} for run in runs):
            active.append(child)
            continue
        if reported is None:
            events = conv_events if conv_events is not None else repo.events(conversation_id=child.conversation_id)
            reported = _reported_runs(events, parent_task_id)
        if (child.id, runs[-1].id) not in reported:
            active.append(child)
    return active


def _child_verify(requested: list[list[str]], parent_brief: Brief | None) -> list[list[str]]:
    # Verification runs on the host. Match full argv, not merely the executable.
    allowed = (
        {tuple(command) for command in parent_brief.verify}
        if parent_brief is not None and parent_brief.created_by != "untrusted"
        else set()
    )
    commands = [tuple(command) for command in requested]
    if any(command not in allowed for command in commands) or len(set(commands)) != len(commands):
        raise DelegationError("delegate verify must be a subset of the parent Brief's trusted argv")
    return requested


def _child_budget(parent: Budget, child: Budget | None) -> Budget:
    return Budget(**{
        field: min(bounds, default=None)
        for field in Budget.model_fields
        if (bounds := [bound for bound in (getattr(parent, field), getattr(child, field, None))
                       if bound is not None])
    })


def delegate_tasks(
    repo: Repository,
    parent_task_id: str,
    children: Sequence[DelegateChildSpec | dict],
    *,
    workspace: str | Path | None = None,
    request_id: str | None = None,
    parent_run_id: str | None = None,
    max_fanout: int | None = None,
    worker_request: bool = False,
) -> dict:
    """Create one-shot children. Worker-origin requests need outline approval first."""
    cap = (
        constants.validate_max_delegate_fanout(max_fanout)
        if max_fanout is not None else constants.max_delegate_fanout()
    )
    parent = repo.get(Task, parent_task_id)
    explicit_req = request_id.strip() if isinstance(request_id, str) and request_id.strip() else None
    req_id = explicit_req or uuid4().hex
    raw_list = list(children)

    def reject(reason: str) -> DelegationError:
        repo.append_event(parent.conversation_id, "delegate.rejected", {
            "task_id": parent.id,
            "parent_task_id": parent.parent_task_id,
            "requested_count": len(raw_list),
            "max_fanout": cap,
            "reason": redact(reason),
            "request_id": req_id,
            **({"parent_run_id": parent_run_id} if parent_run_id else {}),
        }, "core")
        return DelegationError(reason)

    if explicit_req is not None:
        for event in repo.events(conversation_id=parent.conversation_id):
            if (event.trust == "core" and event.kind == "delegate.created"
                    and event.payload.get("task_id") == parent.id
                    and event.payload.get("request_id") == explicit_req):
                return {
                    "request_id": explicit_req,
                    "parent_task_id": parent.id,
                    "children": list(event.payload.get("children", [])),
                    "deduplicated": True,
                }

    if parent.parent_task_id is not None:
        raise reject("delegated child tasks cannot delegate further (one layer only)")
    if parent.kind in {"background", "script"}:
        raise reject(f"task kind {parent.kind!r} cannot delegate child tasks")
    if parent.status == "cancelled":
        raise reject("cancelled task cannot delegate child tasks")
    if not raw_list:
        raise reject("delegate request requires at least one child task")
    active = len(active_delegated_children(repo, parent.id))
    if active + len(raw_list) > cap:
        raise reject(f"delegate fanout {active} active + {len(raw_list)} requested exceeds MAX_DELEGATE_FANOUT ({cap})")

    if parent_run_id is not None:
        parent_run = repo.get(Run, parent_run_id)
        if parent_run.task_id != parent.id:
            raise reject("delegate Run does not belong to the parent Task")
        parent_brief = repo.get(Brief, parent_run.brief_id)
    else:
        parent_brief = repo.current_brief(parent.id)
    base_permissions = parent_brief.permissions if parent_brief is not None else Permissions()
    base_budget = parent_brief.budget if parent_brief is not None else Budget()
    try:
        specs = [item if isinstance(item, DelegateChildSpec) else DelegateChildSpec.model_validate(item)
                 for item in raw_list]
        verifies = [_child_verify(spec.verify, parent_brief) for spec in specs]
    except DelegationError as exc:
        raise reject(str(exc)) from exc
    except ValueError as exc:
        raise reject(f"invalid delegate child specification: {exc}") from exc

    if worker_request:
        approval = outline_approval(repo, parent)
        if approval is None or not user_approved(repo, approval):
            return {"request_id": req_id, "parent_task_id": parent.id, "children": [],
                    "status": "outline_required"}

    external_names = {spec.worker_cli for spec in specs if spec.worker_cli is not None}
    if external_names:
        try:
            unknown = external_names - registry().keys()
        except ValueError as exc:
            raise reject(str(exc)) from exc
        if unknown:
            raise reject(f"Unknown external adapters: {sorted(unknown)}")
        approval = outsourcing_approval(repo, parent, parent_brief, external_names, arguments={
            "children": [spec.model_dump(mode="json") for spec in specs],
            "request_id": req_id, "parent_run_id": parent_run_id,
        })
        if approval is not None and not user_approved(repo, approval):
            return {"task_id": parent.id, "request_id": req_id, "children": [],
                    "approval_id": approval.id, "status": approval.status}

    created_summary: list[dict] = []
    with repo.connection:
        for idx, (spec, verify) in enumerate(zip(specs, verifies, strict=True)):
            child_key = (spec.key or "").strip() or f"child-{idx + 1}"
            step_id = f"{DELEGATE_STEP_PREFIX}{req_id}:{idx}"
            child_task = Task(
                conversation_id=parent.conversation_id, goal=spec.goal, kind="single_step",
                one_shot=True, parent_task_id=parent.id, step_id=step_id,
            )
            child_context = {"delegate": {
                "parent_task_id": parent.id, "parent_run_id": parent_run_id,
                "request_id": req_id, "index": idx, "key": child_key,
            }}
            if spec.worker_cli is not None:
                child_context["worker"] = {"kind": "external", "cli": spec.worker_cli}
                coding = coding_config(parent_brief)
                if coding:
                    child_context["coding"] = {k: v for k, v in coding.items()
                                               if k in {"repo_path", "base_branch", "target_branch"}}
            if spec.handoff_note and spec.handoff_note.strip():
                child_context["handoff_note"] = redact(spec.handoff_note.strip())[:1500]
            child_brief = Brief(
                task_id=child_task.id, version=1, goal=spec.goal, verify=verify,
                permissions=base_permissions, budget=_child_budget(base_budget, spec.budget),
                context=child_context,
            )
            child_run = Run(task_id=child_task.id, brief_id=child_brief.id, status="pending")
            for record, table in ((child_task, "tasks"), (child_brief, "briefs"), (child_run, "runs")):
                repo._insert(record)
                repo._event(parent.conversation_id, f"{table}.created", record.model_dump(mode="json"))
            created_summary.append({
                "task_id": child_task.id, "brief_id": child_brief.id, "run_id": child_run.id,
                "step_id": step_id, "key": child_key, "goal": spec.goal,
            })
        repo._event(parent.conversation_id, "delegate.created", {
            "task_id": parent.id, "parent_task_id": parent.id, "request_id": req_id,
            **({"parent_run_id": parent_run_id} if parent_run_id else {}),
            "children": created_summary,
        }, "core")
    repo._notify()
    return {"request_id": req_id, "parent_task_id": parent.id, "children": created_summary}


def promote_child_to_parent(
    repo: Repository, workspace: str | Path, parent: Task, child_task: Task,
    child_run: Run, artifacts: Sequence[str],
) -> tuple[list[dict], dict[str, str]]:
    """Re-export delivered child shared artifacts via the W4g promotion primitive."""
    from .worker_runner import _emit_shared_promoted, _promote_artifacts

    staged = _promote_artifacts(
        repo, workspace, child_task, child_run, list(artifacts), destination_parent=parent,
    )
    if staged is None:
        raise ValueError("artifact promotion blocked by run or task safety state")
    staged.commit()
    _emit_shared_promoted(repo, parent, child_run, staged.promoted, staged.hashes, staged.events,
                          child_task_id=child_task.id)
    return staged.promoted, staged.hashes


def on_child_finished(
    repo: Repository,
    workspace: str | Path,
    child_task: Task,
    child_run: Run,
    *,
    status: str,
    summary: str | None = None,
    reason: str | None = None,
    question: str | None = None,
    artifacts: Sequence[str] | None = None,
) -> Event | None:
    """Publish the terminal fact, never advertising artifacts before they are on disk."""
    if not is_delegated_child(repo, child_task):
        return None
    assert child_task.parent_task_id is not None
    parent = repo.get(Task, child_task.parent_task_id)
    events = repo.events(conversation_id=parent.conversation_id)
    if (child_task.id, child_run.id) in _reported_runs(events, parent.id):
        return None

    promoted: list[dict] = []
    hashes: dict[str, str] = {}
    clean_artifacts = public_artifacts(list(artifacts or []))
    if status == "delivered" and clean_artifacts:
        if repo.list(Run, task_id=parent.id, status="running"):
            # The stored child Run and Result are the durable queue. In particular, a
            # parent process with an active shared/ baseline must not see a core write.
            return None
        try:
            promoted, hashes = promote_child_to_parent(repo, workspace, parent, child_task, child_run, clean_artifacts)
        except (OSError, ValueError) as exc:
            status = "failed"
            summary = None
            reason = f"delegated artifact promotion failed: {exc}"

    brief = repo.get(Brief, child_run.brief_id)
    meta = brief.context.get("delegate")
    payload: dict = {
        "task_id": parent.id, "parent_task_id": parent.id,
        "child_task_id": child_task.id, "child_run_id": child_run.id,
        "step_id": child_task.step_id, "status": status,
        "artifacts": [entry["path"] for entry in promoted], "hashes": hashes,
    }
    if isinstance(meta, dict):
        for field in ("request_id", "key"):
            if isinstance(meta.get(field), str):
                payload[field] = meta[field]
    for field, value, limit in (("summary", summary, constants.RESULT_SUMMARY_LIMIT),
                                ("reason", reason, 1500), ("question", question, 1500)):
        if isinstance(value, str) and value:
            payload[field] = redact(value)[:limit]
    return repo.append_event(parent.conversation_id, "delegate.result", payload, "core")


def recover_delegate_results(repo: Repository, workspace: str | Path, parent_task_id: str) -> None:
    """Replay unreported terminal children, including after a Core restart."""
    children = [child for child in repo.list(Task, parent_task_id=parent_task_id)
                if is_delegated_child(repo, child)]
    if not children or repo.list(Run, task_id=parent_task_id, status="running"):
        return
    events = repo.events(conversation_id=children[0].conversation_id)
    reported = _reported_runs(events, parent_task_id)
    for child in children:
        runs = repo.list(Run, task_id=child.id)
        if not runs or any(run.status in {"pending", "running"} for run in runs):
            continue
        run = runs[-1]
        if (child.id, run.id) in reported:
            continue
        if run.status == "delivered":
            result = next((item for item in reversed(repo.list(Result, task_id=child.id))
                           if item.run_id == run.id), None)
            if result is None:
                on_child_finished(repo, workspace, child, run, status="failed", reason="Child delivery has no recorded Result")
            else:
                on_child_finished(repo, workspace, child, run, status="delivered",
                                  summary=result.summary, artifacts=result.artifacts)
        else:
            details = next((e.payload for e in reversed(events)
                            if e.kind in {"run.failed", "run.cancelled", "card.inserted"}
                            and e.payload.get("run_id") == run.id
                            and (e.payload.get("reason") or e.payload.get("question"))), {})
            on_child_finished(repo, workspace, child, run, status=run.status,
                              reason=details.get("reason"), question=details.get("question"))
