"""Trusted, fast Router tools for script and Worker Tasks. No approval tiers."""

from pathlib import Path

from pydantic import ValidationError

from lavender.models import Brief, Budget, Feedback, Handle, Message, Run, Schedule, Task
from lavender.models.common import Trust, utcnow
from lavender.models.multistep import MultiStepBrief
from lavender.models.script import ScriptBrief
from lavender.router.tools import Tool

from lavender.worker.external import registry

from .schedule import next_fire
from .pi_lifecycle import pi_brief, pi_owner_unconfirmed

PI_STOP_RUN_ARG = "_pi_stop_run_id"

CREATE_PARAMETERS = {
    "type": "object",
    "properties": {
        "goal": {"type": "string"},
        "script": {
            "type": "object",
            "properties": {
                "argv": {"type": "array", "items": {"type": "string"}},
                "timeout_s": {"type": "number"},
            },
            "required": ["argv"],
        },
        "schedule": {"type": ["object", "null"]},
        "misfire_policy": {"type": "string", "enum": ["run_once", "skip"]},
        "notify": {"type": "string", "enum": ["on_change", "always", "never"]},
    },
    "required": ["goal", "script"],
}

WORKER_PARAMETERS = {
    "type": "object",
    "properties": {
        "goal": {"type": "string"},
        "verify": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
        "budget": {"type": ["object", "null"]},
        "handoff_note": {"type": "string"},
        "worker_cli": {"type": "string", "description": "Run an external coding CLI (e.g. codex, claude, pi) instead of the built-in Worker."},
        "worker_kind": {"type": "string", "enum": ["pi_rpc"],
                        "description": "Select the Pi RPC Worker instead of the built-in Worker. Do not combine with worker_cli."},
        "heartbeat_s": {"type": "number"},
        "verify_timeout_s": {"type": "number"},
    },
    "required": ["goal"],
}

MULTI_STEP_PARAMETERS = {
    "type": "object",
    "properties": {
        "goal": {"type": "string"},
        "steps": {"type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string"}, "goal": {"type": "string"}, "role": {"type": "string"},
            "depends_on": {"type": "array", "items": {"type": "string"}},
            "write_globs": {"type": "array", "items": {"type": "string"}},
            "verify": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
        }, "required": ["id", "goal", "write_globs"]}},
        "budget": {"type": ["object", "null"]},
    },
    "required": ["goal", "steps"],
}

ANSWER_PARAMETERS = {
    "type": "object",
    "properties": {
        "task_id": {"type": "string"},
        "answer": {"type": "string"},
    },
    "required": ["task_id", "answer"],
}

RETRY_PARAMETERS = {
    "type": "object",
    "properties": {"task_id": {"type": "string"}},
    "required": ["task_id"],
}

CANCEL_PARAMETERS = {
    "type": "object",
    "properties": {"task_id": {"type": "string"}},
    "required": ["task_id"],
}

FEEDBACK_PARAMETERS = {
    "type": "object",
    "properties": {
        "task_id": {"type": "string"},
        "text": {"type": "string"},
        "mode": {"type": "string", "enum": ["next_run", "immediate"]},
        "goal": {"type": "string"},
        "verify": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
        "budget": {"type": ["object", "null"]},
    },
    "required": ["task_id", "text"],
}

BACKGROUND_PARAMETERS = {
    "type": "object",
    "properties": {
        "goal": {"type": "string"},
        "deliver": {"type": "string", "enum": ["chat"]},
    },
    "required": ["goal"],
}


def script_task_tools() -> list[Tool]:
    return [
        Tool("create_script_task", create_script_task,
             description="Create a script Task inside the workspace and schedule it (or run it once). "
                         "Answer current time/date questions directly from context.clock; never delegate them.",
             parameters=CREATE_PARAMETERS),
        Tool("cancel_task", cancel_task,
             description="Cancel only a Task the user explicitly asked to cancel. Never cancel old, paused, "
                         "failed, or duplicate Tasks as cleanup; mention them instead. "
                         "Disables its schedule and kills its running process.",
             parameters=CANCEL_PARAMETERS, resources=_task_resources),
    ]


def worker_task_tools() -> list[Tool]:
    return [
        Tool("create_worker_task", create_worker_task,
             description="Create a single-step Worker Task and queue its first Run. "
                         "Answer current time/date questions directly from context.clock; never put them "
                         "or a date command in the goal or handoff. The built-in Worker has file tools, no shell.",
             parameters=WORKER_PARAMETERS),
        Tool("create_multi_step_task", create_multi_step_task,
             description="Create a multi-step Task from a step table. Independent steps run in parallel; "
                         "each step may only write files matching its write_globs, which must not overlap. "
                         "Answer current time/date questions directly from context.clock; never delegate them.",
             parameters=MULTI_STEP_PARAMETERS),
        Tool("answer_task", answer_task,
             description="Answer a stuck Worker Task and start a fresh Run.",
             parameters=ANSWER_PARAMETERS),
        Tool("retry_task", retry_task,
             description="Retry a paused Worker Task.",
             parameters=RETRY_PARAMETERS),
        Tool("give_feedback", give_feedback,
             description="Record feedback for a Task, optionally revising its goal, verify, or budget.",
             parameters=FEEDBACK_PARAMETERS, resources=_feedback_resources),
    ]


def background_task_tools() -> list[Tool]:
    return [
        Tool("run_background", run_background,
             description="Hand one long-running or web-heavy one-off to a background Worker and keep chatting. "
                         "Use it when the work takes minutes or many web pages and only the conclusion matters. "
                         "The conclusion comes back to chat; nothing lands in the Inbox. Do not use it for "
                         "work that needs steering, a schedule, or several workers (open a Task instead).",
             parameters=BACKGROUND_PARAMETERS),
    ]


def _task_resources(arguments: dict) -> list[str]:
    task_id = arguments.get("task_id")
    return [f"task:{task_id}"] if isinstance(task_id, str) else []


def _feedback_resources(arguments: dict) -> list[str]:
    return _task_resources(arguments) if arguments.get("mode") == "immediate" else []


def can_wait_for_pi_stop(context) -> bool:
    action = context.tool.execute
    return action is cancel_task or (action is give_feedback and context.arguments.get("mode") == "immediate")


def pi_stop_target(context) -> str | None:
    """Pick the actual live attempt, independent of the task's current Brief."""
    task_id = context.arguments.get("task_id")
    scheduler = context.router.scheduler
    if scheduler is None or not isinstance(task_id, str):
        return None
    run_id = scheduler.active_pi_run_id(task_id)
    if run_id is None:
        return None
    task = context.router.repo.get(Task, task_id)
    if task.conversation_id != context.conversation_id or task.status != "running":
        raise ValueError("The targeted Pi Task is not running in this conversation")
    if context.tool.execute is cancel_task:
        _authorize_cancel(context, task_id)
    else:
        _feedback_fields(context, context.arguments)
    return run_id


def _bound_pi_stop(context, task_id: str) -> str | None:
    if getattr(context, "handle_id", None) is None:
        return None
    handle = context.router.repo.get(Handle, context.handle_id)
    if (handle.tool_name != context.tool.name or handle.conversation_id != context.conversation_id
            or handle.arguments.get("task_id") != task_id):
        return None
    return handle.arguments.get(PI_STOP_RUN_ARG)


def _check_pi_stop(context, task: Task, run_id: str) -> None:
    if (task.conversation_id != context.conversation_id or task.status != "running"
            or _scheduler(context).active_pi_run_id(task.id) != run_id):
        raise ValueError("The targeted Pi Run is no longer active")


def _script_path(workspace: Path, value: str) -> Path:
    path = Path(value)
    return (path if path.is_absolute() else workspace / path).resolve()


def _scheduler(context):
    scheduler = context.router.scheduler
    if scheduler is None:
        raise ValueError("Scheduler is not attached to this Router")
    return scheduler


def _current_brief(repo, task_id: str) -> Brief:
    brief = repo.current_brief(task_id)
    if brief is None:
        raise ValueError("Task has no Brief")
    return brief


def _verify_commands(workspace: Path, value) -> list[list[str]]:
    """Only workspace .py files and the literal `pytest` may be executed."""
    if not isinstance(value, list):
        raise ValueError("verify must be a list of argv lists")
    commands: list[list[str]] = []
    for item in value:
        if (not isinstance(item, list) or not item
                or any(not isinstance(part, str) or not part for part in item)):
            raise ValueError("each verify entry must be a non-empty list of strings")
        head = item[0]
        if head == "pytest":
            commands.append([head, *item[1:]])
            continue
        path = _script_path(workspace, head)
        if (not path.is_relative_to(workspace) or path.suffix.lower() != ".py"
                or not path.is_file()):
            raise ValueError(
                "verify argv[0] must be an existing .py file inside the workspace or 'pytest'")
        commands.append([path.relative_to(workspace).as_posix(), *item[1:]])
    return commands


async def create_script_task(context, arguments):
    repo = context.router.repo
    workspace = context.router.workspace
    _scheduler(context)
    goal = arguments.get("goal")
    if not isinstance(goal, str) or not goal.strip():
        raise ValueError("goal is required")
    fields = {name: arguments[name] for name in
              ("script", "schedule", "misfire_policy", "notify") if name in arguments}
    config = ScriptBrief.model_validate(fields)
    script = _script_path(workspace, config.script.argv[0])
    if (not script.is_relative_to(workspace) or script.suffix.lower() != ".py"
            or not script.is_file()):
        raise ValueError("script must be an existing .py file inside the workspace")

    task = repo.add(Task(conversation_id=context.conversation_id, goal=goal.strip(), kind="script",
                         one_shot=config.schedule is None or config.schedule.kind == "once"))
    brief = repo.add(Brief(task_id=task.id, version=1, goal=task.goal,
                           context=config.model_dump(mode="json")))
    run = None
    next_at = None
    if config.schedule is None:
        run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    else:
        next_at = next_fire(config.schedule, utcnow())
        repo.add_schedule(Schedule(task_id=task.id, next_fire_at=next_at,
                                   last_fire_at=None if next_at else utcnow(),
                                   enabled=next_at is not None))
        if next_at is None:
            run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    return {"task_id": task.id, "brief_id": brief.id,
            "run_id": run.id if run is not None else None,
            "next_fire_at": next_at.isoformat() if next_at is not None else None}


async def create_worker_task(context, arguments):
    repo = context.router.repo
    _scheduler(context)
    goal = arguments.get("goal")
    if not isinstance(goal, str) or not goal.strip():
        raise ValueError("goal is required")

    verify = _verify_commands(context.router.workspace, arguments.get("verify", []))

    budget_value = arguments.get("budget")
    budget = Budget.model_validate(budget_value or {})

    context_fields = {"source_message_ids": list(context.message_ids)}
    for name in ("handoff_note", "heartbeat_s", "verify_timeout_s"):
        if name in arguments:
            context_fields[name] = arguments[name]

    cli = arguments.get("worker_cli")
    kind = arguments.get("worker_kind")
    if kind is not None:
        if kind != "pi_rpc" or cli is not None:
            raise ValueError("worker_kind must be pi_rpc and cannot be combined with worker_cli")
        context_fields["worker"] = {"kind": "pi_rpc"}
    elif cli is not None:
        known = registry()
        if not isinstance(cli, str) or cli not in known:
            raise ValueError(f"unknown worker_cli {cli!r}; known: {sorted(known)}")
        context_fields["worker"] = {"kind": "external", "cli": cli}

    task = repo.add(Task(
        conversation_id=context.conversation_id, goal=goal.strip(),
        kind="single_step", one_shot=True,
    ))
    brief = repo.add(Brief(
        task_id=task.id, version=1, goal=task.goal, verify=verify,
        budget=budget, context=context_fields,
    ))
    try:
        repo.pin_mandate(
            task.id,
            source_message_ids=list(context.message_ids or ()),
            goal_summary=task.goal,
            created_by="user_typed",
            source_trust="user_typed",
        )
    except ValueError:
        pass
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    return {"task_id": task.id, "brief_id": brief.id, "run_id": run.id}


async def run_background(context, arguments):
    """One background single-step Worker; only its conclusion returns to chat."""
    repo = context.router.repo
    _scheduler(context)
    goal = arguments.get("goal")
    if not isinstance(goal, str) or not goal.strip():
        raise ValueError("goal is required")
    deliver = arguments.get("deliver", "chat")
    if deliver != "chat":
        raise ValueError("deliver must be 'chat'")
    core = context.router.workspace
    router_workspace = context.router.router_workspace
    try:
        base = router_workspace.relative_to(core)
    except ValueError:
        raise ValueError(
            "Router workspace must be inside the core workspace for background runs") from None
    task = repo.add(Task(conversation_id=context.conversation_id, goal=goal.strip(),
                         kind="background", one_shot=True))
    workdir = (base / "bg" / task.id).as_posix()
    prefix = (Path("bg") / task.id).as_posix()
    brief = repo.add(Brief(
        task_id=task.id, version=1, goal=task.goal,
        context={"background": True, "workdir": workdir, "artifact_prefix": prefix,
                 "source_message_ids": list(context.message_ids)},
    ))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    return {"task_id": task.id, "run_id": run.id, "status": "background"}


async def create_multi_step_task(context, arguments):
    repo = context.router.repo
    _scheduler(context)
    goal = arguments.get("goal")
    if not isinstance(goal, str) or not goal.strip():
        raise ValueError("goal is required")
    steps = arguments.get("steps")
    if not isinstance(steps, list):
        raise ValueError("steps is required")
    for step in steps:
        if isinstance(step, dict) and "verify" in step:
            step["verify"] = _verify_commands(context.router.workspace, step["verify"])
    try:
        table = MultiStepBrief.model_validate({"steps": steps,
                                               "source_message_ids": list(context.message_ids)})
    except ValidationError as exc:
        raise ValueError(f"invalid step table: {exc.errors()[0]['msg']}") from None
    budget = Budget.model_validate(arguments.get("budget") or {})
    task = repo.add(Task(conversation_id=context.conversation_id, goal=goal.strip(),
                         kind="multi_step", one_shot=True))
    brief = repo.add(Brief(task_id=task.id, version=1, goal=task.goal, budget=budget,
                           context=table.model_dump(mode="json")))
    proposed_write_paths = list(dict.fromkeys(
        glob for step in table.steps for glob in step.write_globs
    ))
    try:
        repo.pin_mandate(
            task.id,
            source_message_ids=list(context.message_ids or ()),
            goal_summary=task.goal,
            proposed_write_paths=proposed_write_paths,
            created_by="user_typed",
            source_trust="user_typed",
        )
    except ValueError:
        pass
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    return {"task_id": task.id, "brief_id": brief.id, "run_id": run.id, "steps": table.order()}


async def _answer_task(context, arguments, trust: Trust = "untrusted"):
    repo = context.router.repo
    task_id = arguments.get("task_id")
    answer = arguments.get("answer")
    if not isinstance(task_id, str) or not task_id:
        raise ValueError("task_id is required")
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("answer is required")
    try:
        task = repo.get(Task, task_id)
    except KeyError as exc:
        raise ValueError(f"Unknown task {task_id}") from exc
    if task.status != "waiting_user":
        raise ValueError("Task is not waiting for an answer")
    runs = repo.list(Run, task_id=task.id)
    if not runs or runs[-1].status != "stuck":
        raise ValueError("Task is not stuck")
    brief = _current_brief(repo, task.id)

    question = None
    for event in reversed(repo.events(conversation_id=task.conversation_id)):
        if (event.kind == "card.inserted"
                and event.payload.get("kind") == "task_stuck"
                and event.payload.get("task_id") == task.id):
            question = event.payload.get("question")
            break

    if pi_brief(brief):
        run = repo.wake_stuck_run(task, brief, fact_kind="task.answer", fact={
            "answer": answer.strip(),
        }, trust=trust)
        if run is None:
            raise ValueError("Task is not stuck")
    else:
        run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
        repo.append_event(task.conversation_id, "task.answer", {
            "task_id": task.id, "run_id": run.id, "answer": answer.strip(),
        }, trust)
        repo.update_task(task.id, status="open")
    # The handoff question remains untrusted since it came from Worker output.
    if isinstance(question, str) and question:
        repo.append_event(task.conversation_id, "task.handoff", {
            "task_id": task.id, "run_id": run.id, "handoff_note": question,
        }, "untrusted")
    return {"task_id": task.id, "run_id": run.id}


async def answer_task(context, arguments):
    return await _answer_task(context, arguments, "untrusted")


async def _retry_task(context, arguments, trust: Trust = "core"):
    repo = context.router.repo
    task_id = arguments.get("task_id")
    if not isinstance(task_id, str) or not task_id:
        raise ValueError("task_id is required")
    try:
        task = repo.get(Task, task_id)
    except KeyError as exc:
        raise ValueError(f"Unknown task {task_id}") from exc
    if pi_owner_unconfirmed(repo, task):
        raise ValueError("Cannot retry a Pi Run whose process owner is unconfirmed")
    if task.status != "waiting_user":
        raise ValueError("Task is not paused")
    runs = repo.list(Run, task_id=task.id)
    if not runs or runs[-1].status != "failed":
        raise ValueError("Task is not paused after a failed Run")
    brief = _current_brief(repo, task.id)

    run = repo.add(Run(task_id=task.id, brief_id=brief.id,
                       status="pending", retry_count=0))
    repo.append_event(task.conversation_id, "task.retried",
                      {"task_id": task.id, "run_id": run.id}, trust)
    repo.update_task(task.id, status="open")
    return {"task_id": task.id, "run_id": run.id}


async def retry_task(context, arguments):
    return await _retry_task(context, arguments, "core")


async def _cancel_task(context, arguments, trust: Trust = "core"):
    task_id = arguments.get("task_id")
    if not isinstance(task_id, str) or not task_id:
        raise ValueError("task_id is required")
    scheduler = _scheduler(context)
    try:
        task = await scheduler.cancel_task(task_id, trust=trust)
    except KeyError as exc:
        raise ValueError(f"Unknown task {task_id}") from exc
    return {"task_id": task.id, "status": task.status}


def _authorize_cancel(context, task_id) -> None:
    # Only actionable messages, including those assigned to this very handle,
    # can carry the independent classifier's authorization to cancel a Task.
    repo = context.router.repo
    handle_id = getattr(context, "handle_id", None)
    actionable = {
        message.id for message in repo.list(Message, conversation_id=context.conversation_id)
        if message.id in context.message_ids and message.classification in {"new_work", "question"}
        and (message.state in {"open", "waiting_user"} or
             (handle_id is not None and message.waiting_handle_id == handle_id))
    }
    authorized = any(
        event.kind == "task.cancel_requested"
        and event.payload.get("message_id") in actionable
        and task_id in event.payload.get("task_ids", [])
        for event in repo.events(conversation_id=context.conversation_id)
    )
    if not authorized:
        raise ValueError("The user did not request cancellation of this Task. Leave it unchanged and mention it instead.")


async def cancel_task(context, arguments):
    _scheduler(context)
    task_id = arguments.get("task_id")
    _authorize_cancel(context, task_id)
    if isinstance(task_id, str) and (run_id := _bound_pi_stop(context, task_id)) is not None:
        _check_pi_stop(context, context.router.repo.get(Task, task_id), run_id)
    return await _cancel_task(context, arguments, "core")


def _feedback_fields(context, arguments):
    text = arguments.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text is required")
    fields = {}
    if arguments.get("goal") is not None:
        goal = arguments["goal"]
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("goal must be a non-empty string")
        fields["goal"] = goal.strip()
    if arguments.get("verify") is not None:
        fields["verify"] = _verify_commands(context.router.workspace, arguments["verify"])
    if arguments.get("budget") is not None:
        fields["budget"] = Budget.model_validate(arguments["budget"])
    return fields


async def _give_feedback(context, arguments, trust: Trust = "untrusted"):
    repo = context.router.repo
    task_id = arguments.get("task_id")
    text = arguments.get("text")
    if not isinstance(task_id, str) or not task_id:
        raise ValueError("task_id is required")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("text is required")
    mode = arguments.get("mode", "next_run")
    if mode not in {"next_run", "immediate"}:
        raise ValueError("mode must be next_run or immediate")
    try:
        task = repo.get(Task, task_id)
    except KeyError as exc:
        raise ValueError(f"Unknown task {task_id}") from exc
    if task.status == "cancelled":
        raise ValueError("Task is cancelled")

    brief = _current_brief(repo, task.id)
    fields = _feedback_fields(context, arguments)
    pi_run_id = None
    if mode == "immediate" and task.kind != "script":
        if pi_owner_unconfirmed(repo, task):
            raise ValueError("Cannot replace a Pi Run whose process owner is unconfirmed")
        scheduler = _scheduler(context)
        pi_run_id = _bound_pi_stop(context, task.id) or scheduler.active_pi_run_id(task.id)
        if pi_run_id is not None:
            _check_pi_stop(context, task, pi_run_id)
            await scheduler.cancel_run(task.id, expected_run_id=pi_run_id)
            task = repo.get(Task, task.id)
            runs = repo.list(Run, task_id=task.id)
            if (task.status == "cancelled" or not runs or runs[-1].id != pi_run_id
                    or any(run.status in {"pending", "running"} for run in runs)):
                raise ValueError("The targeted Pi Run was cancelled or replaced while stopping")
            brief = _current_brief(repo, task.id)

    if fields:
        brief = repo.version_brief(
            brief, goal=fields.get("goal"), verify=fields.get("verify"),
            budget=fields.get("budget"), created_by=trust,
            reason="feedback", source_trust=trust,
        )
        if "goal" in fields:
            task = repo.update_task(task.id, goal=fields["goal"])

    if task.kind == "script" and mode == "immediate":
        mode = "next_run"

    feedback = repo.add(Feedback(
        task_id=task.id, text=text.strip(), trust=trust, mode=mode,
        goal=fields.get("goal"), verify=fields.get("verify"), budget=fields.get("budget"),
    ))
    run = None
    if mode == "next_run" and pi_brief(brief):
        run = repo.wake_stuck_run(task, brief)
    if mode == "immediate":
        if pi_run_id is None:
            await scheduler.cancel_run(task.id)
        brief = _current_brief(repo, task.id)
        run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
        repo.update_task(task.id, status="open")
        repo.append_event(task.conversation_id, "feedback.applied", {
            "task_id": task.id, "feedback_id": feedback.id, "run_id": run.id,
        }, trust)
    return {
        "task_id": task.id, "feedback_id": feedback.id, "mode": mode,
        "brief_id": brief.id, "version": brief.version,
        "run_id": run.id if run is not None else None,
    }


async def give_feedback(context, arguments):
    return await _give_feedback(context, arguments, "untrusted")
