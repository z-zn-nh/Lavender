"""Single-process HTTP/WebSocket entry point. Run with one uvicorn worker."""

import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect

from lavender.db import Repository
from lavender.model import ChatRequest, ChatResponse, Classification, ModelClient
from lavender.models import (
    Brief, EventsResponse, PostMessageRequest, PostMessageResponse, Result, Run, Task,
    TasksResponse, TaskView, WebSocketEvent,
)
from lavender.router import Router, Tool
from lavender.tasks import Scheduler
from lavender.tasks.tools import script_task_tools, worker_task_tools


class _OfflineModel:
    """Make the API usable without an API key; tool scenarios use FakeModelClient."""

    async def chat(self, request: ChatRequest) -> ChatResponse:
        if request.phase == "classify":
            return ChatResponse(classifications=[Classification(message_id=m.id, kind="question")
                                                 for m in request.messages])
        return ChatResponse(text="Message received. This prototype is offline; no model or external tools are connected.")


def _task_view(repo: Repository, task: Task) -> TaskView:
    briefs = repo.list(Brief, task_id=task.id)
    runs = repo.list(Run, task_id=task.id)[-10:]
    run_ids = {run.id for run in runs}
    results = [result for result in repo.list(Result, task_id=task.id) if result.run_id in run_ids]
    try:
        schedule = repo.get_schedule(task.id)
    except KeyError:
        schedule = None
    return TaskView(task=task, brief=briefs[-1] if briefs else None,
                    schedule=schedule, runs=runs, results=results)


def create_app(db_path: str | Path = "core.db", model: ModelClient | None = None,
               tools: list[Tool] = (), workspace: str | Path = ".",
               scheduler: Scheduler | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        repo = Repository(db_path)
        task_scheduler = scheduler or Scheduler(repo, workspace)
        router = Router(repo, model if model is not None else _OfflineModel(),
                        [*tools, *script_task_tools(), *worker_task_tools()], workspace,
                        scheduler=task_scheduler)
        app.state.repo = repo
        app.state.router = router
        app.state.scheduler = task_scheduler
        task_scheduler.start()
        router.start()
        try:
            yield
        finally:
            await task_scheduler.close()
            await router.close()
            repo.close()

    app = FastAPI(title="Lavender core", version="0.1.0", lifespan=lifespan)

    @app.post("/messages", response_model=PostMessageResponse, status_code=202)
    async def post_message(request: PostMessageRequest) -> PostMessageResponse:
        message, event = app.state.repo.receive_message(request.conversation_id, request.content)
        return PostMessageResponse(message=message, event_id=event.id)

    @app.get("/events", response_model=EventsResponse)
    async def get_events(after: Annotated[int, Query(ge=0)] = 0,
                         limit: Annotated[int, Query(ge=1, le=1000)] = 1000) -> EventsResponse:
        events = app.state.repo.events(after, limit=limit)
        return EventsResponse(events=events, last_event_id=events[-1].id if events else after)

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

    @app.websocket("/ws")
    async def websocket_events(websocket: WebSocket, after: Annotated[int, Query(ge=0)] = 0) -> None:
        await websocket.accept()
        repo = app.state.repo
        listener = repo.subscribe()
        receive = asyncio.create_task(websocket.receive())
        changed: asyncio.Task | None = None
        try:
            while True:
                listener.clear()
                events = repo.events(after, limit=1000)
                for event in events:
                    await websocket.send_json(WebSocketEvent(event=event).model_dump(mode="json"))
                    after = event.id
                if events:
                    if receive.done():
                        incoming = receive.result()
                        if incoming["type"] == "websocket.disconnect":
                            return
                        receive = asyncio.create_task(websocket.receive())
                    continue
                changed = asyncio.create_task(listener.wait())
                done, _ = await asyncio.wait({receive, changed}, return_when=asyncio.FIRST_COMPLETED)
                if receive in done:
                    incoming = receive.result()
                    if incoming["type"] == "websocket.disconnect":
                        return
                    receive = asyncio.create_task(websocket.receive())
                changed.cancel()
                with suppress(asyncio.CancelledError):
                    await changed
                changed = None
        except WebSocketDisconnect:
            pass
        finally:
            repo.unsubscribe(listener)
            for pending in (receive, changed):
                if pending is not None:
                    pending.cancel()
                    with suppress(asyncio.CancelledError, WebSocketDisconnect):
                        await pending

    return app


app = create_app()


def main() -> None:
    import uvicorn

    uvicorn.run("lavender.server:app", host="127.0.0.1", port=8000, workers=1)
