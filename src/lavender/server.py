"""Single-process HTTP/WebSocket entry point. Run with one uvicorn worker."""

import asyncio
import sqlite3
from contextlib import asynccontextmanager, suppress
import os
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from lavender.db import Repository
from lavender.memory import MemoryStore
from lavender.memory.dreaming import Dreamer, DreamError
from lavender.memory.tools import memory_tools
from lavender.model import ChatRequest, ChatResponse, Classification, ModelClient
from lavender.model.openai_compat import OpenAICompatClient
from lavender.models import (
    Approval, Brief, EventsResponse, Feedback, InboxActionRequest, InboxActionResponse,
    InboxDetail, InboxItem, InboxResponse, PostMessageRequest, PostMessageResponse, Result,
    Run, SideEffect, Task, TasksResponse, TaskView, WebSocketEvent,
)
from lavender.models.api import ProfileRevertRequest, VersionRestoreRequest
from lavender.persona import SOUL_LIMIT, persona_tools
from lavender.router import Router, Tool
from lavender.router.security import (
    list_trash, list_versions, load_policy, restore_trash, restore_version,
)
from lavender.router.tools import ToolContext, TurnState
from lavender.router.workspace import (
    ensure_workspace, list_directory, read_file, relative_path, safe_workspace_path,
    router_workspace as resolve_router_workspace, workspace_tools,
)
from lavender.tasks import Scheduler
from lavender.tasks.tools import (
    _answer_task, _cancel_task, _give_feedback, _retry_task, background_task_tools,
    script_task_tools, worker_task_tools,
)

HANDLED_CARD_EVENTS = {"task.retried", "task.answer", "task.cancelled", "runs.created"}
DEFAULT_CORS_ORIGINS = (
    "http://localhost:1420",
    "http://tauri.localhost",
    "https://tauri.localhost",
    "tauri://localhost",
)


def _cors_origins() -> list[str]:
    value = os.environ.get("LAVENDER_CORS_ORIGINS")
    if value is None:
        return list(DEFAULT_CORS_ORIGINS)
    origins = [origin.strip() for origin in value.split(",") if origin.strip()]
    return origins or list(DEFAULT_CORS_ORIGINS)


class _OfflineModel:
    """Make the API usable without an API key; tool scenarios use FakeModelClient."""

    async def chat(self, request: ChatRequest) -> ChatResponse:
        if request.phase == "classify":
            return ChatResponse(classifications=[Classification(message_id=m.id, kind="question")
                                                 for m in request.messages])
        return ChatResponse(text="Message received. This prototype is offline; no model or external tools are connected.")


def _task_view(repo: Repository, task: Task) -> TaskView:
    brief = repo.current_brief(task.id)
    runs = repo.list(Run, task_id=task.id)[-10:]
    run_ids = {run.id for run in runs}
    results = [result for result in repo.list(Result, task_id=task.id) if result.run_id in run_ids]
    try:
        schedule = repo.get_schedule(task.id)
    except KeyError:
        schedule = None
    return TaskView(task=task, brief=brief, schedule=schedule, runs=runs, results=results)


def _belongs(event, task_id: str, run_ids: set[str]) -> bool:
    payload = event.payload
    if payload.get("task_id") == task_id:
        return True
    if event.kind in {"tasks.created", "task.updated"} and payload.get("id") == task_id:
        return True
    if payload.get("run_id") in run_ids:
        return True
    return False


def _task_events(repo: Repository, task: Task) -> list:
    run_ids = {run.id for run in repo.list(Run, task_id=task.id)}
    return [event for event in repo.events(conversation_id=task.conversation_id)
            if _belongs(event, task.id, run_ids)]


def _pending_approvals(repo: Repository, task: Task) -> list[Approval]:
    return repo.list(Approval, task_id=task.id, conversation_id=task.conversation_id, status="pending")


def _needs_user(repo: Repository, task: Task) -> bool:
    return task.status == "waiting_user" or bool(_pending_approvals(repo, task))


def _unhandled_cards(repo: Repository, task: Task) -> list:
    events = _task_events(repo, task)
    cards = [event for event in events if event.kind == "card.inserted"
             and event.payload.get("kind") != "task_result"]
    return [card for card in cards
            if not any(event.id > card.id and event.kind in HANDLED_CARD_EVENTS
                       for event in events)]


def create_app(db_path: str | Path = "core.db", model: ModelClient | None = None,
               tools: list[Tool] = (), workspace: str | Path = ".",
               scheduler: Scheduler | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        repo = Repository(db_path)
        task_scheduler = scheduler or Scheduler(repo, workspace)
        memory = MemoryStore.from_env(workspace)
        memory.ensure()
        # TASK-22: create the security policy on first core start, never overwrite.
        load_policy(workspace)
        chosen = model if model is not None else (OpenAICompatClient.from_env() or _OfflineModel())
        router_home = resolve_router_workspace(workspace)
        ensure_workspace(router_home)
        router = Router(repo, chosen,
                        [*tools, *script_task_tools(), *worker_task_tools(), *background_task_tools(),
                         *workspace_tools(), *memory_tools(), *persona_tools()], workspace,
                        scheduler=task_scheduler, memory=memory, router_workspace=router_home)
        app.state.repo = repo
        app.state.router = router
        app.state.scheduler = task_scheduler
        app.state.dreamer = Dreamer(repo, chosen, memory)
        task_scheduler.start()
        router.start()
        app.state.dreamer.start()
        try:
            yield
        finally:
            await app.state.dreamer.close()
            await task_scheduler.close()
            await router.close()
            repo.close()

    app = FastAPI(title="Lavender core", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins(),
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )

    @app.post("/messages", response_model=PostMessageResponse, status_code=202)
    async def post_message(request: PostMessageRequest) -> PostMessageResponse:
        message, event = app.state.repo.receive_message(request.conversation_id, request.content)
        return PostMessageResponse(message=message, event_id=event.id)

    @app.post("/conversations/{conversation_id}/approvals/{approval_id}/actions")
    async def conversation_approval(conversation_id: str, approval_id: str,
                                    request: InboxActionRequest) -> dict:
        repo = app.state.repo
        try:
            approval = repo.get(Approval, approval_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="Approval not found") from None
        if approval.conversation_id != conversation_id or approval.task_id is not None:
            raise HTTPException(status_code=409, detail="Approval does not belong to this conversation")
        if request.action not in {"approve", "reject"}:
            raise HTTPException(status_code=422, detail="Expected approve or reject")
        try:
            decided = repo.decide_approval(approval_id,
                "approved" if request.action == "approve" else "denied")
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        await app.state.router.apply_approval(decided)
        return decided.model_dump(mode="json")

    @app.get("/persona")
    async def get_persona() -> dict:
        """Read-only view of the current persona for a future settings page."""
        content, source = app.state.router.soul.read()
        return {"content": content, "source": source, "cap": SOUL_LIMIT}

    @app.post("/memory/dream")
    async def post_dream() -> dict:
        try:
            return await app.state.dreamer.run("manual")
        except DreamError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from None

    @app.post("/memory/profile/revert")
    async def revert_profile(request: ProfileRevertRequest) -> dict:
        try:
            event = await app.state.dreamer.revert_profile(request.event_id)
            return event.model_dump(mode="json")
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except (DreamError, OSError) as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from None

    @app.get("/workspace/list")
    async def get_workspace_list(path: str = ".") -> dict:
        try:
            return list_directory(app.state.router.router_workspace, path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.get("/workspace/files")
    async def get_workspace_file(path: str = "") -> dict:
        try:
            return read_file(app.state.router.router_workspace, path)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    # -- TASK-22: security policy, trash and versions (read + explicit undo) --

    @app.get("/security/policy")
    async def get_security_policy() -> dict:
        """Read-only view of the loaded policy (defaults are written on first run)."""
        return app.state.router.security.policy

    @app.get("/trash")
    async def get_trash() -> dict:
        return {"entries": list_trash(app.state.router.router_workspace)}

    @app.post("/trash/{entry_id}/restore")
    async def post_trash_restore(entry_id: str) -> dict:
        try:
            return restore_trash(app.state.router.router_workspace, entry_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None

    @app.get("/workspace/versions")
    async def get_workspace_versions(path: str) -> dict:
        workspace = app.state.router.router_workspace
        try:
            rel = relative_path(workspace, safe_workspace_path(workspace, path))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"path": rel, "versions": list_versions(workspace, rel)}

    @app.post("/workspace/versions/restore")
    async def post_workspace_version_restore(request: VersionRestoreRequest) -> dict:
        workspace = app.state.router.router_workspace
        try:
            rel = relative_path(workspace, safe_workspace_path(workspace, request.path))
            return restore_version(workspace, rel, request.version)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @app.post("/security/undo/{event_id}")
    async def post_security_undo(event_id: int) -> dict:
        repo = app.state.repo
        workspace = app.state.router.router_workspace
        events = repo.events(after=max(0, event_id - 1), limit=1)
        if not events or events[0].id != event_id:
            raise HTTPException(status_code=404, detail="Event not found")
        event = events[0]
        if event.kind != "security.action":
            raise HTTPException(status_code=409, detail="Not an undoable security action")
        undo = event.payload.get("undo")
        if not isinstance(undo, dict):
            raise HTTPException(status_code=409, detail="Nothing to undo for this action")
        kind = undo.get("kind")
        try:
            if kind == "trash":
                result = restore_trash(workspace, undo.get("id"))
            elif kind == "version":
                result = restore_version(workspace, undo.get("path"), undo.get("version"))
            else:
                raise HTTPException(status_code=409, detail="Nothing to undo for this action")
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        repo.append_event(event.conversation_id, "security.undo",
                          {"event_id": event_id, "kind": kind, "result": result}, "core")
        return {"event_id": event_id, "kind": kind, "result": result}

    @app.get("/events", response_model=EventsResponse)
    async def get_events(after: Annotated[int, Query(ge=0)] = 0,
                         limit: Annotated[int, Query(ge=1, le=1000)] = 1000) -> EventsResponse:
        events = app.state.repo.events(after, limit=limit)
        return EventsResponse(events=events, last_event_id=events[-1].id if events else after)

    @app.get("/activity")
    async def get_activity(after: Annotated[int, Query(ge=0)] = 0,
                           limit: Annotated[int, Query(ge=1, le=1000)] = 500) -> dict:
        """Transient live-activity frames from the in-memory ring buffer (TASK-20)."""
        bus = app.state.router.activity.bus
        activities = bus.snapshot(after, limit)
        return {"activities": activities, "last_seq": bus.last_seq}

    @app.get("/tasks", response_model=TasksResponse)
    async def get_tasks() -> TasksResponse:
        repo = app.state.repo
        return TasksResponse(tasks=[_task_view(repo, task) for task in repo.list(Task)])

    @app.get("/tasks/{task_id}", response_model=TaskView)
    async def get_task(task_id: str) -> TaskView:
        try:
            task = app.state.repo.get(Task, task_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Task not found") from exc
        return _task_view(app.state.repo, task)

    @app.get("/inbox", response_model=InboxResponse)
    async def get_inbox(all: Annotated[bool, Query(alias="all")] = False) -> InboxResponse:
        repo = app.state.repo
        items = []
        for task in repo.list(Task):
            if task.kind == "background":
                # Tier 2: the conclusion is relayed into chat, never the Inbox.
                continue
            events = _task_events(repo, task)
            needs_user = _needs_user(repo, task)
            if not all and not needs_user and not any(event.kind == "result.created" for event in events):
                continue
            items.append(InboxItem(
                task_id=task.id, name=task.goal[:60], kind=task.kind, status=task.status,
                conversation_id=task.conversation_id,
                last_step=events[-1] if events else None,
                needs_user=needs_user,
            ))
        items.sort(key=lambda item: (
            0 if item.needs_user else 1,
            -(item.last_step.created_at.timestamp() if item.last_step else 0),
        ))
        return InboxResponse(tasks=items)

    @app.get("/inbox/{task_id}", response_model=InboxDetail)
    async def get_inbox_detail(task_id: str,
                               before: Annotated[int | None, Query(ge=0)] = None) -> InboxDetail:
        repo = app.state.repo
        try:
            task = repo.get(Task, task_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Task not found") from exc
        events = _task_events(repo, task)
        if before is not None:
            events = [event for event in events if event.id < before]
        events = sorted(events, key=lambda event: event.id, reverse=True)[:50]
        runs = repo.list(Run, task_id=task.id)
        run_ids = {run.id for run in runs}
        try:
            schedule = repo.get_schedule(task.id)
        except KeyError:
            schedule = None
        return InboxDetail(
            task=task,
            briefs=repo.list(Brief, task_id=task.id),
            schedule=schedule,
            events=events,
            runs=runs,
            results=repo.list(Result, task_id=task.id),
            feedback=repo.list(Feedback, task_id=task.id),
            cards=_unhandled_cards(repo, task),
            side_effects=[effect for effect in repo.list(SideEffect)
                          if effect.run_id in run_ids],
            approvals=_pending_approvals(repo, task),
        )

    @app.post("/inbox/{task_id}/actions", response_model=InboxActionResponse)
    async def post_inbox_action(task_id: str,
                                request: InboxActionRequest) -> InboxActionResponse:
        repo = app.state.repo
        router = app.state.router
        try:
            task = repo.get(Task, task_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Task not found") from exc
        try:
            if request.action == "retry":
                tool = router.tools["retry_task"]
                context = ToolContext(router, task.conversation_id, tool, {}, [], TurnState())
                result = await _retry_task(context, {"task_id": task.id}, "user_typed")
            elif request.action == "answer":
                tool = router.tools["answer_task"]
                context = ToolContext(router, task.conversation_id, tool, {}, [], TurnState())
                result = await _answer_task(
                    context, {"task_id": task.id, "answer": request.answer}, "user_typed")
            elif request.action == "cancel":
                tool = router.tools["cancel_task"]
                context = ToolContext(router, task.conversation_id, tool, {}, [], TurnState())
                result = await _cancel_task(context, {"task_id": task.id}, "user_typed")
            elif request.action == "feedback":
                tool = router.tools["give_feedback"]
                arguments = {
                    "task_id": task.id, "text": request.text, "mode": request.mode,
                }
                if request.goal is not None:
                    arguments["goal"] = request.goal
                if request.verify is not None:
                    arguments["verify"] = request.verify
                if request.budget is not None:
                    arguments["budget"] = request.budget.model_dump(mode="json")
                context = ToolContext(router, task.conversation_id, tool, arguments, [], TurnState())
                result = await _give_feedback(context, arguments, "user_typed")
            else:
                approval_id = request.approval_id
                if approval_id is None:
                    raise ValueError("approval_id is required")
                approval = repo.get(Approval, approval_id)
                if approval.task_id != task.id or approval.conversation_id != task.conversation_id:
                    raise ValueError("Approval belongs to another Task")
                approval = repo.decide_approval(
                    approval_id, "approved" if request.action == "approve" else "denied",
                    trust="user_typed",
                )
                result = approval.model_dump(mode="json")
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Task or approval not found") from exc
        except (ValueError, sqlite3.IntegrityError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return InboxActionResponse(task_id=task.id, action=request.action, result=result)

    @app.websocket("/ws")
    async def websocket_events(websocket: WebSocket, after: Annotated[int, Query(ge=0)] = 0,
                               activity_after: Annotated[int, Query(ge=0)] = 0) -> None:
        # CORS does not cover WebSocket handshakes; browsers always send Origin, so check it here.
        origin = websocket.headers.get("origin")
        if origin is not None and origin not in _cors_origins():
            await websocket.close(code=1008)
            return
        await websocket.accept()
        repo = app.state.repo
        activity = app.state.router.activity.bus
        listener = repo.subscribe()
        activity_listener = activity.subscribe()
        receive = asyncio.create_task(websocket.receive())
        changed: asyncio.Task | None = None
        activity_changed: asyncio.Task | None = None
        try:
            # Only a reconnecting client has a cursor; a fresh client wants live only.
            if activity_after > 0:
                for frame in activity.snapshot(activity_after):
                    await websocket.send_json({"type": "activity", "activity": frame})
                    activity_after = frame["seq"]
            else:
                activity_after = activity.last_seq
            while True:
                listener.clear()
                activity_listener.clear()
                events = repo.events(after, limit=1000)
                for event in events:
                    await websocket.send_json(WebSocketEvent(event=event).model_dump(mode="json"))
                    after = event.id
                frames = activity.snapshot(activity_after)
                for frame in frames:
                    await websocket.send_json({"type": "activity", "activity": frame})
                    activity_after = frame["seq"]
                if events or frames:
                    if receive.done():
                        incoming = receive.result()
                        if incoming["type"] == "websocket.disconnect":
                            return
                        receive = asyncio.create_task(websocket.receive())
                    continue
                changed = asyncio.create_task(listener.wait())
                activity_changed = asyncio.create_task(activity_listener.wait())
                done, _ = await asyncio.wait({receive, changed, activity_changed},
                                             return_when=asyncio.FIRST_COMPLETED)
                if receive in done:
                    incoming = receive.result()
                    if incoming["type"] == "websocket.disconnect":
                        return
                    receive = asyncio.create_task(websocket.receive())
                for pending in (changed, activity_changed):
                    pending.cancel()
                    with suppress(asyncio.CancelledError):
                        await pending
                changed = None
                activity_changed = None
        except WebSocketDisconnect:
            pass
        finally:
            repo.unsubscribe(listener)
            activity.unsubscribe(activity_listener)
            for pending in (receive, changed, activity_changed):
                if pending is not None:
                    pending.cancel()
                    with suppress(asyncio.CancelledError, WebSocketDisconnect):
                        await pending

    return app


app = create_app()


def main() -> None:
    import uvicorn

    uvicorn.run(
        "lavender.server:app",
        host=os.environ.get("LAVENDER_HOST", "127.0.0.1"),
        port=int(os.environ.get("LAVENDER_PORT", "8000")),
        workers=1,
    )


if __name__ == "__main__":
    main()
