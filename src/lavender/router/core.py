import asyncio
from pathlib import Path

from lavender.db import Repository
from lavender.model import ChatRequest, ChatResponse, ModelClient, ToolResult
from lavender.models import Approval, Handle, Message
from lavender.tasks import Scheduler

from .handles import HandleManager
from .tools import ApprovalRequired, PermissionRevoked, Tool, ToolContext, TurnState, resource_key

INBOX_ONLY_EVENTS = {"worker.progress", "schedule.skipped"}


class Router:
    def __init__(self, repo: Repository, model: ModelClient, tools: list[Tool] = (),
                 workspace: str | Path = ".", scheduler: Scheduler | None = None) -> None:
        self.repo = repo
        self.model = model
        self.tools = {tool.name: tool for tool in tools}
        if len(self.tools) != len(tools):
            raise ValueError("Duplicate tool name")
        self.workspace = Path(workspace).resolve()
        # Task tools refuse to run without an attached Scheduler; never invent an
        # unstarted one here, it would silently diverge from the running processes.
        self.scheduler = scheduler
        self.handles = HandleManager(self)
        self._classification_lock = asyncio.Lock()
        self._model_lock = asyncio.Lock()
        self._turn_lock = asyncio.Lock()
        self._runner: asyncio.Task | None = None

    def _request(self, conversation_id: str, phase: str, messages: list[Message],
                 results: list[ToolResult] = ()) -> ChatRequest:
        return ChatRequest(
            phase=phase, conversation_id=conversation_id, messages=messages,
            handles=self.repo.list(Handle, conversation_id=conversation_id),
            events=[event for event in self.repo.events(conversation_id=conversation_id)
                    if event.kind not in INBOX_ONLY_EVENTS],
            tools=[tool.describe() for tool in self.tools.values()],
            tool_results=list(results), revoked_scopes=sorted(self.repo.revoked_scopes(conversation_id)),
        )

    async def _chat(self, request: ChatRequest) -> ChatResponse:
        async with self._model_lock:
            response = await self.model.chat(request)
        self.repo.append_event(request.conversation_id, "model.usage",
                               response.usage.model_dump(mode="json"), "untrusted")
        return response

    async def classify_unread(self, conversation_id: str) -> None:
        async with self._classification_lock:
            while True:
                unread = self.repo.list(Message, conversation_id=conversation_id, classification=None)
                if not unread:
                    return
                response = await self._chat(self._request(conversation_id, "classify", unread))
                classifications = {item.message_id: item for item in response.classifications}
                if (set(classifications) != {message.id for message in unread}
                        or len(classifications) != len(response.classifications)):
                    raise ValueError("Model must classify every unread message exactly once")
                # Validate the entire batch before applying any decision.
                decisions = []
                for message in unread:
                    item = classifications[message.id]
                    kind = "correction" if item.kind == "ambiguous" else item.kind
                    target = None
                    if kind == "correction":
                        active = [handle for handle in self.repo.list(Handle, conversation_id=conversation_id)
                                  if handle.status in {"queued", "running"}]
                        if item.target_handle_id:
                            target = next((handle.id for handle in active if handle.id == item.target_handle_id), None)
                        elif len(active) == 1:
                            target = active[0].id
                    if item.forward_message_id is not None:
                        original = self.repo.get(Message, item.forward_message_id)
                        if (kind != "correction" or original.conversation_id != conversation_id
                                or original.state != "waiting_user" or original.classification != "correction"
                                or original.target_handle_id is not None):
                            raise ValueError("forward_message_id must name a pending ambiguous correction")
                    decisions.append((message, item, kind, target))
                # Apply revokes before correction acknowledgments or any tool action.
                for message, item, kind, target in decisions:
                    if kind == "revoke":
                        self.repo.classify(message.id, kind, revoke_scope=self._revoke_scope(item.revoke_scope))
                for message, item, kind, target in decisions:
                    if kind != "revoke":
                        self.repo.classify(message.id, kind,
                                           target_handle_id=None if item.forward_message_id else target)
                    if kind == "correction" and item.forward_message_id and target is not None:
                        original = self.repo.get(Message, item.forward_message_id)
                        self.repo.append_event(conversation_id, "handle.correction",
                                               {"handle_id": target, "message_id": original.id,
                                                "content": original.content}, "user_typed")
                        self.repo.reply(conversation_id, f"Forwarded your correction to {target}.",
                                        [message.id, original.id], trust="core")
                    elif kind == "correction":
                        if target is not None:
                            self.repo.reply(conversation_id, f"Forwarded your correction to {target}.", [message.id], trust="core")
                        else:
                            self.repo.reply(conversation_id, "Which running action should receive this correction?",
                                            [message.id], waiting_user=True, trust="core")
                    elif kind == "revoke":
                        scope = self._revoke_scope(item.revoke_scope) if item.revoke_scope else "all tools"
                        self.repo.reply(conversation_id, f"Stopped permission for {scope}.",
                                        [message.id], trust="core")
                # Messages arriving during classification are read before proceeding.

    def _path(self, value: str) -> Path:
        path = Path(value)
        return (path if path.is_absolute() else self.workspace / path).resolve()

    def _outside(self, value: str) -> bool:
        return not self._path(value).is_relative_to(self.workspace)

    def _revoke_scope(self, value: str | None) -> str:
        scope = value or "*"
        return resource_key(scope, self.workspace) if scope.startswith("file:") else scope

    def resource_keys(self, tool: Tool, arguments: dict) -> list[str]:
        keys = list(tool.resources(arguments))
        for arg in (tool.read_path_arg, tool.write_path_arg):
            if arg is not None:
                keys.append("file:" + str(self._path(arguments[arg])))
        return sorted({resource_key(key, self.workspace) for key in keys})

    def _tiers(self, context: ToolContext) -> set[str]:
        tiers = set(context.tool.action_tiers)
        if context.tool.network and context.turn.read_outside_workspace:
            tiers.add("send")
        arg = context.tool.write_path_arg
        if arg and self._outside(context.arguments[arg]):
            tiers.add("write_outside_workspace")
        return tiers

    async def check_revocations(self, context: ToolContext) -> None:
        await self.classify_unread(context.conversation_id)
        scopes = self.repo.revoked_scopes(context.conversation_id)
        actions = {context.tool.name, *self._tiers(context),
                   *self.resource_keys(context.tool, context.arguments)}
        if context.tool.network:
            actions.add("send")
        if "*" in scopes or scopes & actions:
            self.repo.append_event(context.conversation_id, "tool.blocked",
                                   {"tool_name": context.tool.name, "reason": "permission_revoked",
                                    "handle_id": context.handle_id})
            raise PermissionRevoked(f"Permission revoked for {context.tool.name}")

    async def gate(self, context: ToolContext) -> None:
        await self.check_revocations(context)
        tiers = self._tiers(context)
        if tiers:
            approval = self.repo.add(Approval(
                conversation_id=context.conversation_id, tool_name=context.tool.name,
                arguments=context.arguments, action_tiers=sorted(tiers),
                message_ids=context.message_ids, handle_id=context.handle_id,
            ))
            self.repo.append_event(context.conversation_id, "tool.blocked",
                                   {"tool_name": context.tool.name, "reason": "approval_required",
                                    "approval_id": approval.id})
            raise ApprovalRequired(f"Approval {approval.id} required for {', '.join(sorted(tiers))}")

    async def execute_fast(self, context: ToolContext):
        await self.gate(context)
        result = await context.tool.execute(context, context.arguments)
        if context.tool.read_path_arg and self._outside(context.arguments[context.tool.read_path_arg]):
            context.turn.read_outside_workspace = True
        self.repo.append_event(context.conversation_id, "tool.completed",
                               {"tool_name": context.tool.name, "result": result}, "untrusted")
        return result

    def has_work(self, conversation_id: str) -> bool:
        return bool(self.repo.list(Message, conversation_id=conversation_id, state="open")
                    or self.repo.pending_completions(conversation_id))

    async def run_turn(self, conversation_id: str) -> bool:
        """Process one batch; a slow tool ends this turn as soon as it is registered."""
        async with self._turn_lock:
            if not self.has_work(conversation_id):
                return False
            await self.classify_unread(conversation_id)
            completions = self.repo.pending_completions(conversation_id)
            messages = self.repo.list(Message, conversation_id=conversation_id, state="open")
            # A new message can answer a previous question. Waiting alone never spins.
            if messages:
                messages += self.repo.list(Message, conversation_id=conversation_id, state="waiting_user")
            turn = TurnState()
            results = []
            try:
                if messages or completions:
                    await self._act(conversation_id, messages, results, turn)
            finally:
                self.repo.append_event(conversation_id, "turn.finished", {
                    "message_ids": [message.id for message in messages],
                    "completion_event_ids": [event.id for event in completions],
                    "tool_results": len(results),
                })
            return True

    async def _act(self, conversation_id: str, messages: list[Message],
                   results: list[ToolResult], turn: TurnState) -> None:
        available = {message.id for message in messages}
        while True:
            response = await self._chat(self._request(conversation_id, "act", messages, results))
            if not response.tool_calls:
                ids = response.message_ids or list(available)
                if not set(ids) <= available:
                    raise ValueError("Reply references messages outside this turn")
                if response.text:
                    self.repo.reply(conversation_id, response.text, ids, waiting_user=response.waiting_user)
                    available.difference_update(ids)
                # Keep an omitted message visible and avoid a silent retry loop.
                if available:
                    self.repo.reply(conversation_id, "I need more information to finish this request.",
                                    list(available), waiting_user=True, trust="core")
                return
            for call in response.tool_calls:
                ids = call.message_ids or [message.id for message in messages
                                          if message.classification not in {"correction", "ambiguous", "revoke"}]
                if (not set(ids) <= available or not ids
                        or any(self.repo.get(Message, mid).classification in {"correction", "ambiguous", "revoke"}
                               for mid in ids)):
                    raise ValueError("Tool calls must target this turn's actionable messages")
                tool = self.tools.get(call.name)
                if tool is None:
                    results.append(ToolResult(name=call.name, error="Unknown tool"))
                    continue
                context = ToolContext(self, conversation_id, tool, call.arguments, ids, turn)
                try:
                    if tool.slow:
                        await self.gate(context)
                        handle = self.handles.submit(Handle(
                            conversation_id=conversation_id, tool_name=tool.name,
                            arguments=call.arguments, message_ids=ids,
                            resource_keys=self.resource_keys(tool, call.arguments),
                        ))
                        self.repo.reply(conversation_id, response.text or f"Started {tool.name} ({handle.id}).",
                                        ids, preserve_wait=True)
                        return
                    value = await self.execute_fast(context)
                    results.append(ToolResult(name=call.name, value=value))
                except (PermissionRevoked, ApprovalRequired) as exc:
                    self.repo.reply(conversation_id, str(exc), ids, waiting_user=True, trust="core")
                    return
                except Exception as exc:
                    results.append(ToolResult(name=call.name, error=str(exc)))

    async def _serve(self) -> None:
        listener = self.repo.subscribe()
        try:
            while True:
                listener.clear()
                for conversation_id in self.repo.conversations():
                    if self.has_work(conversation_id):
                        try:
                            await self.run_turn(conversation_id)
                        except Exception as exc:
                            ids = [message.id for message in self.repo.list(
                                Message, conversation_id=conversation_id, state="open")]
                            self.repo.append_event(conversation_id, "router.error", {"reason": str(exc)})
                            if ids:
                                self.repo.reply(conversation_id, f"Router could not finish: {exc}", ids,
                                                waiting_user=True, trust="core")
                            pending = self.repo.pending_completions(conversation_id)
                            if pending:
                                self.repo.append_event(conversation_id, "turn.finished", {
                                    "message_ids": ids,
                                    "completion_event_ids": [event.id for event in pending],
                                    "error": str(exc),
                                })
                if not any(self.has_work(cid) for cid in self.repo.conversations()):
                    listener.clear()
                    await listener.wait()
        finally:
            self.repo.unsubscribe(listener)

    def start(self) -> None:
        if self._runner is not None:
            raise RuntimeError("Router already started")
        self.handles.recover()
        self._runner = asyncio.create_task(self._serve(), name="router")

    async def close(self) -> None:
        if self._runner is not None:
            self._runner.cancel()
            await asyncio.gather(self._runner, return_exceptions=True)
            self._runner = None
        await self.handles.close()
