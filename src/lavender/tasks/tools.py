"""Trusted, fast Router tools for script and Worker Tasks. No approval tiers."""

from pathlib import Path

from lavender.models import Brief, Budget, Run, Schedule, Task
from lavender.models.common import utcnow
from lavender.models.script import ScriptBrief
from lavender.router.tools import Tool

from .schedule import next_fire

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
        "heartbeat_s": {"type": "number"},
        "verify_timeout_s": {"type": "number"},
    },
    "required": ["goal"],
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


def script_task_tools() -> list[Tool]:
    return [
        Tool("create_script_task", create_script_task,
             description="Create a script Task inside the workspace and schedule it (or run it once).",
             parameters=CREATE_PARAMETERS),
        Tool("cancel_task", cancel_task,
             description="Cancel a Task, disable its schedule, and kill its running process.",
             parameters=CANCEL_PARAMETERS, resources=_cancel_resources),
    ]


def worker_task_tools() -> list[Tool]:
    return [
        Tool("create_worker_task", create_worker_task,
             description="Create a single-step Worker Task and queue its first Run.",
             parameters=WORKER_PARAMETERS),
        Tool("answer_task", answer_task,
             description="Answer a stuck Worker Task and start a fresh Run.",
             parameters=ANSWER_PARAMETERS),
        Tool("retry_task", retry_task,
             description="Retry a paused Worker Task.",
             parameters=RETRY_PARAMETERS),
    ]


def _cancel_resources(arguments: dict) -> list[str]:
    task_id = arguments.get("task_id")
    return [f"task:{task_id}"] if isinstance(task_id, str) else []


def _script_path(workspace: Path, value: str) -> Path:
    path = Path(value)
    return (path if path.is_absolute() else workspace / path).resolve()


def _scheduler(context):
    scheduler = context.router.scheduler
    if scheduler is None:
        raise ValueError("Scheduler is not attached to this Router")
    return scheduler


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

    task = repo.add(Task(
        conversation_id=context.conversation_id, goal=goal.strip(),
        kind="single_step", one_shot=True,
    ))
    brief = repo.add(Brief(
        task_id=task.id, version=1, goal=task.goal, verify=verify,
        budget=budget, context=context_fields,
    ))
    run = repo.add(Run(task_id=task.id, brief_id=brief.id, status="pending"))
    return {"task_id": task.id, "brief_id": brief.id, "run_id": run.id}


async def answer_task(context, arguments):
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
    briefs = repo.list(Brief, task_id=task.id)
    if not briefs:
        raise ValueError("Task has no Brief")

    question = None
    for event in reversed(repo.events(conversation_id=task.conversation_id)):
        if (event.kind == "card.inserted"
                and event.payload.get("kind") == "task_stuck"
                and event.payload.get("task_id") == task.id):
            question = event.payload.get("question")
            break

    run = repo.add(Run(task_id=task.id, brief_id=briefs[-1].id, status="pending"))
    # The answer is a model-supplied tool argument and the handoff note is Worker
    # output. Nothing in this chain is typed by the user, so both stay untrusted.
    repo.append_event(task.conversation_id, "task.answer", {
        "task_id": task.id, "run_id": run.id, "answer": answer.strip(),
    }, "untrusted")
    if isinstance(question, str) and question:
        repo.append_event(task.conversation_id, "task.handoff", {
            "task_id": task.id, "run_id": run.id, "handoff_note": question,
        }, "untrusted")
    repo.update_task(task.id, status="open")
    return {"task_id": task.id, "run_id": run.id}


async def retry_task(context, arguments):
    repo = context.router.repo
    task_id = arguments.get("task_id")
    if not isinstance(task_id, str) or not task_id:
        raise ValueError("task_id is required")
    try:
        task = repo.get(Task, task_id)
    except KeyError as exc:
        raise ValueError(f"Unknown task {task_id}") from exc
    if task.status != "waiting_user":
        raise ValueError("Task is not paused")
    runs = repo.list(Run, task_id=task.id)
    if not runs or runs[-1].status != "failed":
        raise ValueError("Task is not paused after a failed Run")
    briefs = repo.list(Brief, task_id=task.id)
    if not briefs:
        raise ValueError("Task has no Brief")

    run = repo.add(Run(task_id=task.id, brief_id=briefs[-1].id,
                       status="pending", retry_count=0))
    repo.append_event(task.conversation_id, "task.retried",
                      {"task_id": task.id, "run_id": run.id})
    repo.update_task(task.id, status="open")
    return {"task_id": task.id, "run_id": run.id}


async def cancel_task(context, arguments):
    task_id = arguments.get("task_id")
    if not isinstance(task_id, str) or not task_id:
        raise ValueError("task_id is required")
    scheduler = _scheduler(context)
    try:
        task = await scheduler.cancel_task(task_id)
    except KeyError as exc:
        raise ValueError(f"Unknown task {task_id}") from exc
    return {"task_id": task.id, "status": task.status}
