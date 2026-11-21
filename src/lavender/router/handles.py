import asyncio
from collections.abc import Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import uuid4
from weakref import WeakKeyDictionary

from lavender.models import Handle

from .activity import short_result, summarize
from .tools import PermissionRevoked, ToolContext, TurnState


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

    def __init__(self, router) -> None:
        self.router = router
        self.repo = router.repo
        self._running: dict[str, asyncio.Task] = {}
        self._resource_locks = ResourceLocks()
        self._resource_locks._on_release = self._drain
        self._locks = self._resource_locks._locks
        self._handle_seq: dict[str, int] = {}
        self._closing = False

    def _queued_keys(self) -> set[str]:
        keys: set[str] = set()
        for handle in self.repo.list(Handle, status="queued"):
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
            if handle.status in {"queued", "running"}:
                self.repo.transition_handle(handle.id, "failed", error="Core restarted; tool execution was interrupted")

    def submit(self, handle: Handle) -> Handle:
        self._handle_seq.setdefault(handle.id, self._resource_locks.next_seq())
        self.repo.start_handle(handle)
        self._drain()
        return self.repo.get(Handle, handle.id)

    def _drain(self) -> None:
        if self._closing:
            return
        queued = self.repo.list(Handle, status="queued")
        for handle in queued:
            self._handle_seq.setdefault(handle.id, self._resource_locks.next_seq())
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
            reserved.update(keys)
            self._locks.update({key: handle.id for key in keys})
            self._handle_seq.pop(handle.id, None)
            self.repo.transition_handle(handle.id, "running")
            self._running[handle.id] = asyncio.create_task(self._execute(handle), name=f"handle:{handle.id}")
        self._resource_locks.notify_waiters(reserved)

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
            self._running.pop(handle.id, None)
            self._resource_locks.release(handle.id, handle.resource_keys)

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
        self._handle_seq.clear()
        self._resource_locks.clear()
