"""Trusted, fast Router tools for script Tasks. No approval tiers."""

from pathlib import Path

from lavender.models import Brief, Run, Schedule, Task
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
             description="Cancel a Task, disable its schedule, and kill its running script.",
             parameters=CANCEL_PARAMETERS, resources=_cancel_resources),
    ]


def _cancel_resources(arguments: dict) -> list[str]:
    task_id = arguments.get("task_id")
    return [f"task:{task_id}"] if isinstance(task_id, str) else []


def _script_path(workspace: Path, value: str) -> Path:
    path = Path(value)
    return (path if path.is_absolute() else workspace / path).resolve()


async def create_script_task(context, arguments):
    repo = context.router.repo
    workspace = context.router.workspace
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


async def cancel_task(context, arguments):
    task_id = arguments.get("task_id")
    if not isinstance(task_id, str) or not task_id:
        raise ValueError("task_id is required")
    try:
        task = await context.router.scheduler.cancel_task(task_id)
    except KeyError as exc:
        raise ValueError(f"Unknown task {task_id}") from exc
    return {"task_id": task.id, "status": task.status}
