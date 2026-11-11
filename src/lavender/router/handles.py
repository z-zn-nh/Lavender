import asyncio

from lavender.models import Handle

from .activity import short_result, summarize
from .tools import PermissionRevoked, ToolContext, TurnState


class HandleManager:
    """One core owns all locks; acquire every resource together or wait FIFO."""

    def __init__(self, router) -> None:
        self.router = router
        self.repo = router.repo
        self._running: dict[str, asyncio.Task] = {}
        self._locks: dict[str, str] = {}
        self._closing = False

    def recover(self) -> None:
        # Callbacks live in this process. Never silently rerun an interrupted action.
        for handle in self.repo.list(Handle):
            if handle.status in {"queued", "running"}:
                self.repo.transition_handle(handle.id, "failed", error="Core restarted; tool execution was interrupted")

    def submit(self, handle: Handle) -> Handle:
        self.repo.start_handle(handle)
        self._drain()
        return self.repo.get(Handle, handle.id)

    def _drain(self) -> None:
        if self._closing:
            return
        reserved = set(self._locks)
        for handle in self.repo.list(Handle, status="queued"):
            keys = set(handle.resource_keys)
            if keys & reserved:
                reserved.update(keys)
                continue
            reserved.update(keys)
            self._locks.update({key: handle.id for key in keys})
            self.repo.transition_handle(handle.id, "running")
            self._running[handle.id] = asyncio.create_task(self._execute(handle), name=f"handle:{handle.id}")

    async def _execute(self, handle: Handle) -> None:
        activity = None
        context = None
        try:
            tool = self.router.tools[handle.tool_name]
            context = ToolContext(self.router, handle.conversation_id, tool, handle.arguments,
                                  handle.message_ids, TurnState(), handle.id)
            activity = self.router.activity.start(
                conversation_id=handle.conversation_id, tool=tool.name,
                summary=summarize(tool.name, handle.arguments),
                message_ids=list(handle.message_ids), arguments=handle.arguments)
            context.activity = activity
            # Recheck when queued work actually starts, not only when submitted.
            await self.router.gate(context)
            result = await tool.execute(context, handle.arguments)
            result = self.router._tool_output(result, context)
            self.repo.transition_handle(handle.id, "completed", result=result)
            self.router.activity.finish(activity, True, short_result(tool.name, result))
        except asyncio.CancelledError:
            self.repo.transition_handle(handle.id, "cancelled", error="Core is shutting down")
            if activity is not None:
                self.router.activity.finish(activity, False, "已取消")
            raise
        except PermissionRevoked as exc:
            self.repo.transition_handle(handle.id, "cancelled", error=str(exc))
            if activity is not None:
                self.router.activity.finish(activity, False)
        except Exception as exc:
            self.repo.transition_handle(handle.id, "failed", error=str(exc))
            if activity is not None:
                self.router.activity.finish(activity, False)
        finally:
            if context is not None:
                context.activity = None
            for key in handle.resource_keys:
                if self._locks.get(key) == handle.id:
                    del self._locks[key]
            self._running.pop(handle.id, None)
            self._drain()

    async def close(self) -> None:
        self._closing = True
        tasks = list(self._running.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # Cancellation before a coroutine's first instruction never enters its finally.
        for handle in self.repo.list(Handle):
            if handle.status in {"queued", "running"}:
                self.repo.transition_handle(handle.id, "cancelled", error="Core is shutting down")
        self._running.clear()
        self._locks.clear()
