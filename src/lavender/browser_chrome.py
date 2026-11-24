"""Owned Chrome lifecycle and CDP network containment."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from contextlib import suppress
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import secrets
import subprocess
import time
from urllib.parse import urlsplit

from .browser_cdp import CDP
from .external_fetch import _allowed, parse_url, resolve_addresses

log = logging.getLogger(__name__)


def public_peer(value):
    try:
        return _allowed(ipaddress.ip_address(value), ())
    except (TypeError, ValueError):
        return False


def validate_url(raw, allow_private=False):
    parsed = parse_url(raw)
    host = parsed.hostname.rstrip(".").encode("idna").decode("ascii").lower()
    if not host or "\\" in parsed.netloc:
        raise ValueError("Invalid browser host")
    if not allow_private:
        if host == "localhost" or host.endswith(".localhost"):
            raise ValueError("Localhost is blocked")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            if not _allowed(address, ()):
                raise ValueError("Non-public address blocked")
    return raw


async def validate_url_async(raw, allow_private=False):
    validate_url(raw, allow_private)
    if not allow_private:
        parsed = urlsplit(raw)
        host = parsed.hostname.encode("idna").decode("ascii")
        try:
            async with asyncio.timeout(3):
                addresses = await asyncio.to_thread(resolve_addresses, host, parsed.port or
                                                    (443 if parsed.scheme == "https" else 80))
        except (OSError, TimeoutError) as exc:
            raise ValueError("Could not resolve browser host") from exc
        if not addresses or any(not _allowed(address, ()) for address in addresses):
            raise ValueError("Browser host has no addresses or resolves to a non-public address")
    return raw


def chrome_args(exe, profile, port=0):
    return [str(exe), f"--user-data-dir={profile}", f"--remote-debugging-port={port}",
            "--remote-debugging-address=127.0.0.1", "--no-first-run", "--no-default-browser-check",
            "--disable-background-mode", "--disable-session-crashed-bubble", "--disable-quic",
            "--no-proxy-server", "--disable-features=DnsOverHttps,AsyncDns", "--headless=new", "about:blank"]


_AUTO_ATTACH = {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True,
                "filter": [{"type": kind} for kind in ("page", "iframe", "worker", "shared_worker", "service_worker")]}


class ChromeSession:
    def __init__(self, profile, chrome_path=None, *, allow_private=None, idle_seconds=300):
        self.profile = Path(profile)
        self.chrome_path = Path(chrome_path or os.environ.get(
            "LAVENDER_CHROME", r"E:\Google\Google_1\Chrome\Application\chrome.exe"))
        self.allow_private = (os.environ.get("LAVENDER_BROWSER_ALLOW_PRIVATE") == "1"
                              if allow_private is None else allow_private)
        self.idle_seconds = idle_seconds
        self.process = None
        self.cdp = None
        self.generation = None
        self.sessions = {}
        self._ready = {}
        self._session_targets = {}
        self._jobs = set()
        self._fatal = None
        self._peers = OrderedDict()
        self._lock = asyncio.Lock()
        self._last_used = 0.0
        self._closed = False

    def status(self):
        enabled = self.chrome_path.is_file()
        running = (self.process is not None and self.process.poll() is None
                   and self.cdp is not None and self.cdp.connected and self._fatal is None)
        return {"enabled": enabled, "reason": None if enabled else "Chrome executable not found", "running": running}

    async def _discover(self, old_marker):
        # Fixed loopback connection, no environment proxy or HTTP redirects.
        marker = await asyncio.to_thread((self.profile / "DevToolsActivePort").read_text, encoding="ascii")
        if marker == old_marker:
            raise ValueError("Stale Chrome endpoint")
        port_text, path = marker.splitlines()
        port = int(port_text)
        if not 0 < port <= 65535 or not re.fullmatch(r"/devtools/browser/[a-zA-Z0-9-]+", path):
            raise ValueError("Invalid Chrome endpoint")
        async with asyncio.timeout(0.6):
            reader, writer = await asyncio.open_connection("127.0.0.1", port, limit=16384)
            try:
                writer.write(f"GET /json/version HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode("ascii"))
                await writer.drain()
                headers = await reader.readuntil(b"\r\n\r\n")
                if headers.split(b" ", 2)[1] != b"200":
                    raise ValueError("Chrome discovery failed")
                body = bytearray()
                while chunk := await reader.read(4096):
                    body.extend(chunk)
                    if len(body) > 16384:
                        raise ValueError("Chrome discovery response too large")
                endpoint = f"ws://127.0.0.1:{port}{path}"
                if json.loads(body)["webSocketDebuggerUrl"] != endpoint:
                    raise ValueError("Chrome discovery endpoint mismatch")
                return endpoint
            finally:
                writer.close()

    async def ensure(self):
        """Called with the action lock held; reconnect on a subsequent action only."""
        if self._closed:
            raise RuntimeError("Browser is shut down")
        if self.status()["running"]:
            return
        await self._dispose()
        if not self.chrome_path.is_file():
            raise RuntimeError("Chrome executable not found; browser plugin disabled")
        self.profile.mkdir(parents=True, exist_ok=True)
        old_marker = None
        with suppress(OSError, UnicodeError):
            old_marker = (self.profile / "DevToolsActivePort").read_text(encoding="ascii")
        try:
            self.process = subprocess.Popen(chrome_args(self.chrome_path, self.profile),
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            async with asyncio.timeout(10):
                while True:
                    if self.process.poll() is not None:
                        raise RuntimeError("Owned Chrome exited during startup")
                    try:
                        endpoint = await self._discover(old_marker)
                        break
                    except (OSError, ValueError, KeyError, IndexError, EOFError, TimeoutError):
                        await asyncio.sleep(0.1)
                self.cdp = await CDP.open(endpoint, self._dispatch, self._abort)
                await self.request("Target.setDiscoverTargets", {"discover": True})
                await self.request("Target.setAutoAttach", _AUTO_ATTACH)
                await self.request("Browser.setDownloadBehavior", {"behavior": "deny"})
                self.generation = secrets.token_hex(16)
        except BaseException:
            await self._dispose()
            raise

    async def request(self, method, params=None, *, session=None, timeout=10):
        if self._fatal is not None:
            raise ConnectionError("Browser stopped after a containment failure")
        return await self.cdp.request(method, params, session=session, timeout=timeout)

    def _spawn(self, action, *args):
        if self._fatal is not None:
            return None
        if len(self._jobs) >= 128:
            self._abort()
            return None
        task = asyncio.create_task(action(*args))
        self._jobs.add(task)
        task.add_done_callback(self._job_done)
        return task

    def _job_done(self, task):
        self._jobs.discard(task)
        if not task.cancelled() and task.exception() is not None:
            self._abort()

    def _abort(self):
        # A failed interception must not resume page activity without protection.
        if self._fatal is None and self.process is not None:
            self._fatal = asyncio.create_task(self._terminate(self.process))

    def _attach(self, sid, info, waiting):
        target = info["targetId"]
        if sid not in self._ready:
            self.sessions.setdefault(target, sid)
            self._session_targets[sid] = target
            self._ready[sid] = self._spawn(self._configure, sid, info.get("type"), waiting)

    def _detach(self, sid):
        target = self._session_targets.pop(sid, None)
        if self.sessions.get(target) == sid:
            self.sessions.pop(target, None)
        self._ready.pop(sid, None)

    def _dispatch(self, message):
        method, data = message["method"], message.get("params", {})
        sid = message.get("sessionId")
        if method == "Target.attachedToTarget":
            self._attach(data["sessionId"], data["targetInfo"], data.get("waitingForDebugger", False))
        elif method == "Target.detachedFromTarget":
            self._detach(data["sessionId"])
        elif method == "Target.targetDestroyed":
            self.forget(data["targetId"])
        elif method == "Fetch.requestPaused" and sid in self._session_targets:
            self._spawn(self._paused, sid, data)
        elif not self.allow_private and method in ("Network.responseReceived", "Network.requestWillBeSent"):
            response = data.get("response") or data.get("redirectResponse") or {}
            if peer := response.get("remoteIPAddress"):
                blocked = not public_peer(peer)
                self._peers[sid, data["requestId"]] = blocked
                self._peers.move_to_end((sid, data["requestId"]))
                if len(self._peers) > 1024:
                    self._peers.popitem(last=False)
                if blocked:
                    self._spawn(self._stop_target, sid)

    async def _configure(self, sid, kind, waiting):
        try:
            await self.request("Network.enable", session=sid)
            if kind in ("page", "iframe"):
                await self.request("Network.setBypassServiceWorker", {"bypass": True}, session=sid)
                await self.request("Target.setAutoAttach", _AUTO_ATTACH, session=sid)
            await self.request("Fetch.enable", {"patterns": [{"urlPattern": "*", "requestStage": "Request"}]},
                               session=sid)
            if waiting:
                await self.request("Runtime.runIfWaitingForDebugger", session=sid)
        except (RuntimeError, ConnectionError, TimeoutError):
            if sid in self._session_targets:
                raise

    async def _paused(self, sid, data):
        params = {"requestId": data["requestId"]}
        try:
            await validate_url_async(data["request"]["url"], self.allow_private)
            blocked = self._peers.get((sid, data.get("networkId")), False)
        except ValueError:
            blocked = True
        try:
            if blocked:
                await self.request("Fetch.failRequest", {**params, "errorReason": "BlockedByClient"}, session=sid)
            elif "responseStatusCode" in data or "responseErrorReason" in data:
                await self.request("Fetch.continueResponse", params, session=sid)
            else:
                await self.request("Fetch.continueRequest", {**params, "interceptResponse": not self.allow_private},
                                   session=sid)
        except (RuntimeError, ConnectionError, TimeoutError):
            if sid in self._session_targets:
                raise

    async def _stop_target(self, sid):
        if (target := self._session_targets.get(sid)) is not None:
            # Network reports the actual connected peer independently of Fetch. If the
            # report races response release, close the target rather than just logging.
            result = await self.request("Target.closeTarget", {"targetId": target})
            if not result.get("success") and sid in self._session_targets:
                self._abort()  # Worker targets may not support closeTarget.
            self.forget(target)

    def forget(self, target):
        for session, candidate in list(self._session_targets.items()):
            if candidate == target:
                self._detach(session)

    async def session(self, target):
        if target not in self.sessions:
            result = await self.request("Target.attachToTarget", {"targetId": target, "flatten": True})
            self._attach(result["sessionId"], {"targetId": target, "type": "page"}, False)
        sid = self.sessions[target]
        ready = self._ready[sid]
        if ready is None:
            raise ConnectionError("Browser target is not protected")
        await asyncio.shield(ready)
        return sid

    async def _terminate(self, process):
        if process.poll() is None:
            with suppress(ProcessLookupError):
                process.terminate()
            try:
                await asyncio.to_thread(process.wait, 3)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError):
                    process.kill()
                await asyncio.to_thread(process.wait, 3)

    async def _dispose(self):
        process, cdp = self.process, self.cdp
        try:
            if cdp is not None:
                cdp.closing = True  # The graceful Browser.close command also disconnects the socket.
                try:
                    if self._fatal is None and process is not None and process.poll() is None:
                        with suppress(Exception):
                            await cdp.request("Browser.close", timeout=1)
                            await asyncio.to_thread(process.wait, 2)
                finally:
                    await cdp.close()
        finally:
            try:
                if self._fatal is not None:
                    await asyncio.gather(self._fatal, return_exceptions=True)
                if process is not None:
                    await self._terminate(process)
            finally:
                jobs = tuple(self._jobs)
                for task in jobs:
                    task.cancel()
                await asyncio.gather(*jobs, return_exceptions=True)
                self.cdp = self.process = self._fatal = self.generation = None
                self.sessions.clear()
                self._session_targets.clear()
                self._ready.clear()
                self._peers.clear()

    async def reap_idle(self):
        async with self._lock:
            if self.process is not None and time.monotonic() - self._last_used >= self.idle_seconds:
                await self._dispose()

    async def close(self):
        async with self._lock:
            self._closed = True
            await self._dispose()

    async def reap_periodically(self):
        while True:
            await asyncio.sleep(10)
            try:
                await self.reap_idle()
            except Exception:
                log.exception("Could not reap idle Chrome")
