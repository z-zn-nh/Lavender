import asyncio
from collections.abc import Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import uuid4
from weakref import WeakKeyDictionary

from lavender.models import Event, Handle, Message

from .activity import Activity, short_result, summarize
from .tools import NON_RETRYABLE_BUDGET_ERRORS, PermissionRevoked, Tool, ToolContext, TurnState
from .watchdog import HandleClock, HandleStop, HandleStopped, HandleWatchdog


_STOP_NOTICES = {
    HandleStop.REVOKED.value: "这一步的权限已撤回，已停止，不会自动重试。",
    HandleStop.REPEATED.value: "这项操作反复执行但没有进展，已停止，不会自动重试。",
    HandleStop.STEP_BUDGET.value: "这项操作已达到执行预算，已停止，不会自动重试。",
    HandleStop.TIME_BUDGET.value: "这项操作已达到时间预算，已停止后续操作，不会自动重试。",
    HandleStop.BUDGET_BLOCKED.value: "这项操作受预算限制，已停止，不会自动重试。",
    HandleStop.HEARTBEAT.value: "这项操作未按约定报告心跳，已停止后续操作，不会自动重试。",
}


@dataclass
class _Execution:
    handle: Handle
    tool: Tool | None = None
    approved_tiers: frozenset[str] = frozenset()
    activity: Activity | None = None
    watchdog: HandleWatchdog | None = None
    status: str = "failed"
    result: object = None
    error: str | None = None
    summary: str | None = None
    finished: bool = False


@dataclass
class _LockWaiter:
    seq: int
    owner_id: str
    keys: frozenset[str]
    future: asyncio.Future[None]


class ResourceLocks:
    """Atomic FIFO multi-key resource lock shared across Handles and core ops."""

    def __init__(self) -> None:
        self._locks: dict[str, str] = {}
        self._waiters: list[_LockWaiter] = []
        self._seq = 0
        self._on_release: Callable[[], None] | None = None

    def next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def is_locked(self, key: str) -> bool:
        return key in self._locks

    def owner(self, key: str) -> str | None:
        return self._locks.get(key)

    def try_acquire(
        self,
        owner_id: str,
        keys: Iterable[str],
        *,
        blocked_keys: Iterable[str] = (),
    ) -> bool:
        key_set = frozenset(keys)
        if not key_set:
            return True
        reserved = set(self._locks)
        reserved.update(blocked_keys)
        for waiter in self._waiters:
            if not waiter.future.done():
                reserved.update(waiter.keys)
        if key_set & reserved:
            return False
        for key in key_set:
            self._locks[key] = owner_id
        return True

    def notify_waiters(self, reserved: set[str] | None = None, *, max_seq: int | None = None) -> set[str]:
        held = set(self._locks) if reserved is None else reserved
        remaining: list[_LockWaiter] = []
        for waiter in self._waiters:
            if waiter.future.done():
                continue
            if max_seq is not None and waiter.seq > max_seq:
                remaining.append(waiter)
                continue
            if waiter.keys & held:
                held.update(waiter.keys)
                remaining.append(waiter)
                continue
            held.update(waiter.keys)
            for key in waiter.keys:
                self._locks[key] = waiter.owner_id
            waiter.future.set_result(None)
        self._waiters = remaining
        return held

    def release(self, owner_id: str, keys: Iterable[str] | None = None) -> None:
        if keys is None:
            for key in [k for k, v in self._locks.items() if v == owner_id]:
                del self._locks[key]
        else:
            for key in keys:
                if self._locks.get(key) == owner_id:
                    del self._locks[key]
        if self._on_release is not None:
            self._on_release()
        else:
            self.notify_waiters()

    def clear(self) -> None:
        self._locks.clear()
        for waiter in self._waiters:
            if not waiter.future.done():
                waiter.future.cancel()
        self._waiters.clear()

    @asynccontextmanager
    async def acquire(
        self,
        keys: Iterable[str],
        *,
        owner_id: str | None = None,
        blocked_keys_fn: Callable[[], Iterable[str]] | None = None,
    ):
        key_set = frozenset(keys)
        if not key_set:
            yield None
            return
        suffix = uuid4().hex
        token = f"{owner_id}:{suffix}" if owner_id else f"lock:{suffix}"
        seq = self.next_seq()
        blocked = blocked_keys_fn() if blocked_keys_fn is not None else ()
        if not self.try_acquire(token, key_set, blocked_keys=blocked):
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[None] = loop.create_future()
            waiter = _LockWaiter(seq=seq, owner_id=token, keys=key_set, future=fut)
            self._waiters.append(waiter)
            try:
                await fut
            except BaseException:
                self._waiters = [item for item in self._waiters if item is not waiter]
                if fut.done() and not fut.cancelled():
                    self.release(token, key_set)
                raise
        try:
            yield token
        finally:
            self.release(token, key_set)


_DEFAULT_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, ResourceLocks] = WeakKeyDictionary()


def default_resource_locks() -> ResourceLocks:
    """Return the per-event-loop ResourceLocks when no HandleManager is supplied."""
    loop = asyncio.get_running_loop()
    locks = _DEFAULT_LOCKS.get(loop)
    if locks is None:
        locks = ResourceLocks()
        _DEFAULT_LOCKS[loop] = locks
    return locks


class HandleManager:
    """One core owns all locks; acquire every resource together or wait FIFO."""

    def __init__(self, router, *, clock: HandleClock | None = None) -> None:
        self.router = router
        self.repo = router.repo
        self._clock = clock
        self._running: dict[str, asyncio.Task] = {}
        self._executions: dict[str, _Execution] = {}
        self._resource_locks = ResourceLocks()
        self._resource_locks._on_release = self._drain
        self._locks = self._resource_locks._locks
        self._handle_seq: dict[str, int] = {}
        self._closing = False

    def _queued_keys(self) -> set[str]:
        keys: set[str] = set()
        for handle in self.repo.list(Handle, status="queued"):
            if handle.id in self._handle_seq:
                keys.update(handle.resource_keys)
        return keys

    @asynccontextmanager
    async def acquire(self, keys: Iterable[str], *, owner_id: str | None = None):
        async with self._resource_locks.acquire(
            keys, owner_id=owner_id, blocked_keys_fn=self._queued_keys,
        ) as token:
            yield token

    def recover(self) -> None:
        # Callbacks live in this process. Never silently rerun an interrupted action.
        for handle in self.repo.list(Handle):
            owned = handle.id in self._running or handle.id in self._handle_seq
            if not owned and handle.status in {"queued", "running"}:
                self.repo.transition_handle(handle.id, "failed", error="Core restarted; tool execution was interrupted")

    def submit(self, handle: Handle, *, tool: Tool | None = None,
               approved_tiers: frozenset[str] = frozenset()) -> Handle:
        if self._closing:
            raise RuntimeError("Handle manager is closing")
        self.repo.start_handle(handle)
        self._executions[handle.id] = _Execution(handle, tool=tool, approved_tiers=approved_tiers)
        self._handle_seq[handle.id] = self._resource_locks.next_seq()
        self._drain()
        return self.repo.get(Handle, handle.id)

    def notify_stopped(self, completions: Iterable[Event]) -> set[int]:
        """Answer the original request before the model can replay a stopped action."""
        stopped = set()
        for event in completions:
            if event.kind not in {"handle.failed", "handle.cancelled"}:
                continue
            notice = _STOP_NOTICES.get(event.payload.get("error"))
            if notice is None:
                continue
            stopped.add(event.id)
            ids = [mid for mid in event.payload["message_ids"]
                   if self.repo.get(Message, mid).state == "open"]
            if ids:
                # reply() changes message state with the notice atomically. If
                # interrupted before consuming the completion, do not reply twice.
                self.repo.reply(event.conversation_id, notice, ids, trust="core")
        return stopped

    def _drain(self) -> None:
        if self._closing:
            return
        # Queued rows left by a previous process have no live execution owner.
        queued = [handle for handle in self.repo.list(Handle, status="queued")
                  if handle.id in self._handle_seq]
        reserved = set(self._locks)
        # Interleave queued Handles and in-process ResourceLocks waiters in strict FIFO order.
        handle_idx = 0
        while handle_idx < len(queued):
            handle = queued[handle_idx]
            h_seq = self._handle_seq[handle.id]
            reserved = self._resource_locks.notify_waiters(reserved, max_seq=h_seq - 1)
            handle_idx += 1
            keys = set(handle.resource_keys)
            if keys & reserved:
                reserved.update(keys)
                continue
            self.repo.transition_handle(handle.id, "running")
            self._handle_seq.pop(handle.id, None)
            reserved.update(keys)
            self._locks.update({key: handle.id for key in keys})
            execution = self._executions[handle.id]
            callback = self._execute(execution)
            try:
                task = asyncio.create_task(callback, name=f"handle:{handle.id}")
            except Exception:
                callback.close()
                self._executions.pop(handle.id)
                for key in keys:
                    del self._locks[key]
                reserved.difference_update(keys)
                self.repo.transition_handle(handle.id, "failed", error="Could not start tool execution")
                continue
            self._running[handle.id] = task
            task.add_done_callback(lambda done, run=execution: self._finish(run, done))
        self._resource_locks.notify_waiters(reserved)

    async def _execute(self, execution: _Execution) -> None:
        handle = execution.handle
        context = None
        watchdog = None
        try:
            tool = execution.tool or self.router.tools[handle.tool_name]
            watchdog = execution.watchdog = HandleWatchdog(
                tool.handle_policy, self._clock or asyncio.get_running_loop(), asyncio.current_task())
            context = ToolContext(self.router, handle.conversation_id, tool, handle.arguments,
                                  handle.message_ids, TurnState(), handle.id, watchdog=watchdog,
                                  approved_tiers=execution.approved_tiers)
            execution.activity = self.router.activity.start(
                conversation_id=handle.conversation_id, tool=tool.name,
                summary=summarize(tool.name, handle.arguments),
                message_ids=list(handle.message_ids), arguments=handle.arguments)
            context.activity = execution.activity
            # Recheck when queued work actually starts, not only when submitted.
            await self.router.gate(context)
            watchdog.check()
            watchdog.start()
            result = await tool.execute(context, handle.arguments)
            watchdog.check()
            result = self.router._tool_output(result, context)
            execution.summary = short_result(tool.name, result)
            execution.result = result
            execution.status = "completed"
        except asyncio.CancelledError:
            execution.status, execution.error = "cancelled", HandleStop.CANCELLED.value
        except PermissionRevoked:
            execution.status, execution.error = "cancelled", HandleStop.REVOKED.value
        except NON_RETRYABLE_BUDGET_ERRORS:
            execution.error = HandleStop.BUDGET_BLOCKED.value
        except HandleStopped as exc:
            execution.error = exc.reason.value
        except Exception as exc:
            execution.error = str(exc)
        finally:
            if watchdog is not None:
                if watchdog.reason is not None:
                    reason = watchdog.reason
                    execution.status = ("cancelled" if reason in {HandleStop.REVOKED, HandleStop.CANCELLED}
                                        else "failed")
                    execution.result = None
                    execution.error = reason.value
                watchdog.close()
            if context is not None:
                context.activity = None

    def _finish(self, execution: _Execution, task: asyncio.Task) -> None:
        # Shutdown may finalize a done task before its queued callback runs.
        if execution.finished:
            return
        execution.finished = True
        handle = execution.handle
        try:
            if task.cancelled():
                execution.status, execution.error = "cancelled", HandleStop.CANCELLED.value
            elif (error := task.exception()) is not None:
                execution.status, execution.error = "failed", str(error)
            self.repo.transition_handle(handle.id, execution.status,
                                        result=execution.result, error=execution.error)
        finally:
            try:
                if execution.activity is not None:
                    ok = execution.status == "completed"
                    short = "已取消" if execution.status == "cancelled" else execution.summary if ok else None
                    self.router.activity.finish(execution.activity, ok, short)
            finally:
                self._running.pop(handle.id, None)
                self._executions.pop(handle.id, None)
                self._resource_locks.release(handle.id, handle.resource_keys)

    async def close(self) -> None:
        tasks = list(self._running.items())
        if not self._closing:
            self._closing = True
            for handle_id, task in tasks:
                if task.done():
                    continue
                watchdog = self._executions[handle_id].watchdog
                if watchdog is not None:
                    watchdog.stop(HandleStop.CANCELLED)
                task.cancel()
        await asyncio.gather(*(task for _, task in tasks), return_exceptions=True)
        for handle_id, task in list(self._running.items()):
            self._finish(self._executions[handle_id], task)
        for handle in self.repo.list(Handle, status="queued"):
            self.repo.transition_handle(handle.id, "cancelled", error=HandleStop.CANCELLED.value)
        self._handle_seq.clear()
        self._executions.clear()
        self._resource_locks.clear()
