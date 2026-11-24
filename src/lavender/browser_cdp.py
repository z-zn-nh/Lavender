"""Bounded Chrome DevTools transport. One reader owns the socket for its lifetime."""
from __future__ import annotations

import asyncio
from collections import deque
from contextlib import suppress
import json

from websockets.asyncio.client import connect


class CDP:
    def __init__(self, socket, dispatch, lost):
        self.socket = socket
        self.dispatch = dispatch
        self.lost = lost
        self.closing = False
        self.events = deque(maxlen=128)
        self.pending = {}
        self.sequence = 0
        self.reader = asyncio.create_task(self._read(), name="browser-cdp-reader")

    @classmethod
    async def open(cls, endpoint, dispatch, lost):
        socket = await connect(endpoint, proxy=None, open_timeout=3, close_timeout=1,
                               max_size=16 * 1024 * 1024)
        return cls(socket, dispatch, lost)

    @property
    def connected(self):
        return not self.reader.done()

    async def _read(self):
        try:
            async for raw in self.socket:
                message = json.loads(raw)
                if "id" in message:
                    entry = self.pending.get(message["id"])
                    if entry:
                        session, future = entry
                        if session == message.get("sessionId") and not future.done():
                            future.set_result(message)
                elif "method" in message:
                    # Never retain request headers, cookies, or page payloads in diagnostics.
                    self.events.append((message["method"], message.get("sessionId")))
                    self.dispatch(message)
        except Exception:
            # The next action may reconnect; never retry an interrupted effect.
            pass
        finally:
            if not self.closing:
                self.lost()
            for _, future in self.pending.values():
                if not future.done():
                    future.set_exception(ConnectionError("Browser CDP disconnected"))
            with suppress(Exception):
                await self.socket.close()

    async def request(self, method, params=None, *, session=None, timeout=10):
        if not self.connected:
            raise ConnectionError("Browser CDP disconnected")
        self.sequence += 1
        ident = self.sequence
        future = asyncio.get_running_loop().create_future()
        self.pending[ident] = (session, future)
        message = {"id": ident, "method": method, "params": params or {}}
        if session is not None:
            message["sessionId"] = session
        try:
            async with asyncio.timeout(timeout):
                await self.socket.send(json.dumps(message))
                reply = await future
            if "error" in reply:
                raise RuntimeError(f"Browser CDP rejected {method}")
            return reply.get("result", {})
        finally:
            self.pending.pop(ident, None)
            # A disconnect can race with send() failing before we await the future.
            if future.done() and not future.cancelled():
                future.exception()
            else:
                future.cancel()

    async def close(self):
        self.closing = True
        try:
            await self.socket.close()
        finally:
            self.reader.cancel()
            await asyncio.gather(self.reader, return_exceptions=True)
