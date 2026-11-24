"""Isolated, lazy Chrome CDP backend for the existing Router plugin loader."""
from __future__ import annotations

import base64
from contextlib import suppress
from hashlib import sha256
import json
from pathlib import Path
import secrets
import time
from urllib.parse import urlsplit

from .browser_chrome import ChromeSession, validate_url, validate_url_async
from .router.plugins import RouterPlugin
from .router.tools import Tool

TEXT_LIMIT = 20000
_ACTIONS = ("navigate", "read", "screenshot", "click", "type", "submit", "tabs", "new_tab",
            "close_tab", "status", "record_login", "logout")
_PAGE_ACTIONS = {"navigate", "read", "screenshot", "click", "type", "submit", "close_tab", "logout"}
_ELEMENT_ACTIONS = {"click", "type", "submit"}


def _site(raw):
    if not isinstance(raw, str) or not raw or any(ord(c) <= 32 or ord(c) == 127 for c in raw):
        raise ValueError("Invalid connector site")
    parsed = urlsplit(raw if "://" in raw else "https://" + raw)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("Expected an HTTP(S) site")
    host = parsed.hostname.rstrip(".").encode("idna").decode("ascii").lower()
    authority = f"[{host}]" if ":" in host else host
    if parsed.port is not None and parsed.port != (443 if parsed.scheme == "https" else 80):
        authority += f":{parsed.port}"
    site = f"{parsed.scheme}://{authority}"
    validate_url(site, allow_private=True)
    return site, host


def _display_url(raw):
    if not raw:
        return ""
    try:
        site, _ = _site(raw)
        return (site + urlsplit(raw).path)[:500]
    except ValueError:
        return "(not an HTTP(S) URL)"


def _value(reply):
    if "exceptionDetails" in reply or reply.get("result", {}).get("subtype") == "error":
        raise RuntimeError("Browser page evaluation failed")
    return reply["result"].get("value")


_ELEMENT = r'''function(op, text, expected) {
    const e = this;
    if (!e.isConnected || !e.getClientRects().length || getComputedStyle(e).visibility !== 'visible')
        return {ok: false};
    const form = e instanceof HTMLFormElement ? e : e.form || e.closest('form');
    const action = form ? (e.hasAttribute('formaction') ? e.formAction : form.action) : '';
    const label = (e.innerText || e.getAttribute('aria-label') ||
        (e instanceof HTMLInputElement && ['button', 'submit', 'reset'].includes(e.type) ? e.value : '') || '').trim();
    const details = {text: label.slice(0, 512), action: (action || '').slice(0, 8192),
                     url: location.href.slice(0, 8192), href: (e.href || '').slice(0, 8192),
                     method: form ? (e.getAttribute('formmethod') || form.method) : ''};
    if (op === 'preview') return {ok: true, ...details};
    if (expected && Object.keys(details).some(k => details[k] !== expected[k])) return {ok: false};
    if (op === 'click') {
        if (e.disabled || typeof e.click !== 'function') return {ok: false};
        e.click();
    } else if (op === 'submit') {
        if (!form) return {ok: false};
        const submitter = e.form === form && (e.type === 'submit' || e.type === 'image');
        if (submitter && e.disabled) return {ok: false};
        if (submitter) HTMLFormElement.prototype.requestSubmit.call(form, e);
        else HTMLFormElement.prototype.requestSubmit.call(form);
    } else {
        if (e.disabled || e.readOnly) return {ok: false};
        const proto = e instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype :
            e instanceof HTMLInputElement && !['file','password','button','submit','reset','hidden','image',
                'radio','checkbox'].includes(e.type) ? HTMLInputElement.prototype : null;
        if (proto) Object.getOwnPropertyDescriptor(proto, 'value').set.call(e, text);
        else if (e.isContentEditable) e.textContent = text;
        else return {ok: false};
        e.dispatchEvent(new Event('input', {bubbles: true, composed: true}));
    }
    return {ok: true};
}'''


class Browser(ChromeSession):
    def __init__(self, workspace, chrome_path=None, *, router_workspace=None, repository=None, **options):
        data = Path(workspace).resolve()
        super().__init__(data / "browser-profile", chrome_path, **options)
        self.workspace = Path(router_workspace or data / "router-workspace").resolve()
        self.repository = repository

    async def command(self, method, params=None, *, session_id=None, timeout=10):
        async with self._lock:
            await self.ensure()
            try:
                return await self.request(method, params, session=session_id, timeout=timeout)
            finally:
                self._last_used = time.monotonic()

    async def _pages(self):
        targets = await self.request("Target.getTargets")
        return [info for info in targets["targetInfos"] if info.get("type") == "page"]

    async def _target(self, target):
        pages = await self._pages()
        if target is not None:
            if not any(page["targetId"] == target for page in pages):
                raise ValueError("Unknown browser tab")
            return target
        if pages:
            return pages[0]["targetId"]
        return (await self.request("Target.createTarget", {"url": "about:blank"}))["targetId"]

    async def _evaluate(self, sid, expression):
        return _value(await self.request("Runtime.evaluate", {"expression": expression,
                                                              "returnByValue": True}, session=sid))

    async def _locate(self, sid, args, group):
        frame = (await self.request("Page.getFrameTree", session=sid))["frameTree"]["frame"]
        root = (await self.request("DOM.getDocument", {"depth": 0}, session=sid))["root"]["nodeId"]
        if selector := args.get("selector"):
            params = {"nodeId": root, "selector": selector}
            nodes = (await self.request("DOM.querySelectorAll", params, session=sid))["nodeIds"]
            if len(nodes) != 1:
                raise ValueError("CSS locator must match exactly one element")
            node = (await self.request("DOM.describeNode", {"nodeId": nodes[0]}, session=sid))["node"]
            backend = node["backendNodeId"]
        else:
            params = {"nodeId": root}
            if args.get("name"):
                params["accessibleName"] = args["name"]
            if args.get("role"):
                params["role"] = args["role"]
            nodes = (await self.request("Accessibility.queryAXTree", params, session=sid))["nodes"]
            ids = {node["backendDOMNodeId"] for node in nodes
                   if not node.get("ignored") and node.get("backendDOMNodeId")}
            if len(ids) != 1:
                raise ValueError("Accessibility locator must match exactly one element")
            backend = ids.pop()
        world = await self.request("Page.createIsolatedWorld", {"frameId": frame["id"],
                                                                  "worldName": "lavender-browser"}, session=sid)
        resolved = await self.request("DOM.resolveNode", {"backendNodeId": backend, "objectGroup": group,
                                                           "executionContextId": world["executionContextId"]}, session=sid)
        return backend, frame["loaderId"], resolved["object"]["objectId"]

    async def _element_call(self, sid, obj, *values):
        return _value(await self.request("Runtime.callFunctionOn", {"objectId": obj,
                            "functionDeclaration": _ELEMENT, "returnByValue": True,
                            "arguments": [{"value": value} for value in values]}, session=sid))

    async def _element(self, target, args, preview=None, *, inspect=False):
        sid = await self.session(target)
        group = "lavender-" + secrets.token_hex(8)
        try:
            backend, loader, obj = await self._locate(sid, args, group)
            action = args["action"]
            if action in {"click", "submit"}:
                details = await self._element_call(sid, obj, "preview", None, None)
                if not details.get("ok"):
                    raise ValueError("Browser element is not visible")
                stamp = [self.generation, target, loader, backend, action, details]
                binding = sha256(json.dumps(stamp, sort_keys=True).encode()).hexdigest()
                if inspect:
                    return {"target_id": target, "binding": binding, "element_text": details["text"],
                            "page_url": _display_url(details["url"]), "form_action": _display_url(details["action"]),
                            "link_url": _display_url(details["href"]), "trust": "untrusted"}
                if preview is None or binding != preview.get("binding"):
                    raise ValueError("Browser target changed since approval")
            else:
                details = None
            result = await self._element_call(sid, obj, action, args.get("text"), details)
            if not result.get("ok"):
                raise ValueError("Browser element is not actionable or changed since approval")
            return {"ok": True, "target_id": target}
        finally:
            # Object groups are scoped to a renderer, which a click may have replaced.
            with suppress(RuntimeError, ConnectionError, TimeoutError):
                await self.request("Runtime.releaseObjectGroup", {"objectGroup": group}, session=sid, timeout=1)

    async def _preview(self, ctx):
        args = ctx.arguments
        self._validate(args)
        async with self._lock:
            await self.ensure()
            try:
                target = await self._target(args.get("target_id"))
                return await self._element(target, args, inspect=True)
            finally:
                self._last_used = time.monotonic()

    def connectors(self):
        if self.repository is None:
            return []
        return [dict(row) for row in self.repository.connection.execute(
            "SELECT site, first_login_at, profile, status FROM browser_connectors ORDER BY site")]

    def record_login(self, site):
        if self.repository is None:
            raise RuntimeError("Browser connector storage is unavailable")
        with self.repository.connection as conn:
            conn.execute("""INSERT INTO browser_connectors(site, first_login_at, profile, status)
                VALUES (?, strftime('%Y-%m-%dT%H:%M:%fZ','now'), ?, 'logged_in')
                ON CONFLICT(site) DO UPDATE SET status='logged_in'""", (site, self.profile.name))
        return {"site": site, "status": "logged_in"}

    async def logout(self, raw_site):
        site, host = _site(raw_site)
        async with self._lock:
            await self.ensure()
            try:
                return await self._logout(await self.session(await self._target(None)), site, host)
            finally:
                self._last_used = time.monotonic()

    async def _logout(self, sid, site, host):
        # URL lookup covers visible cookies; the profile-wide view also covers deeper paths.
        scoped = await self.request("Network.getCookies", {"urls": [site + "/"]}, session=sid)
        stored = await self.request("Storage.getCookies")
        seen = set()
        for cookie in (*scoped.get("cookies", []), *stored.get("cookies", [])):
            name, domain, path = (cookie[key] for key in ("name", "domain", "path"))
            suffix = domain.lstrip(".").lower()
            if host != suffix and not (domain.startswith(".") and host.endswith("." + suffix)):
                continue
            partition = cookie.get("partitionKey")
            key = (name, domain, path, json.dumps(partition, sort_keys=True))
            if key not in seen:
                params = {"name": name, "domain": domain, "path": path}
                if partition:
                    params["partitionKey"] = partition
                await self.request("Network.deleteCookies", params, session=sid)
                seen.add(key)
        await self.request("Storage.clearDataForOrigin", {"origin": site, "storageTypes": "cookies"}, session=sid)
        if self.repository is not None:
            with self.repository.connection as conn:
                conn.execute("UPDATE browser_connectors SET status='logged_out' WHERE site=?", (site,))
        return {"site": site, "status": "logged_out"}

    @staticmethod
    def _validate(args):
        action = args.get("action")
        fields = {
            "navigate": {"url"}, "new_tab": {"url"}, "read": set(), "screenshot": set(),
            "click": {"selector", "role", "name"}, "submit": {"selector", "role", "name"},
            "type": {"selector", "role", "name", "text"}, "close_tab": set(),
            "logout": {"site"}, "record_login": {"site"}, "tabs": set(), "status": set(),
        }
        if not isinstance(action, str) or action not in fields:
            raise ValueError("Unknown browser action")
        allowed = fields[action] | {"action"} | ({"target_id"} if action in _PAGE_ACTIONS else set())
        if set(args) - allowed or any(not isinstance(v, str) for v in args.values()):
            raise ValueError("Invalid browser action arguments")
        if action in _ELEMENT_ACTIONS:
            css = bool(args.get("selector"))
            ax = bool(args.get("name") or args.get("role"))
            if css == ax or (action == "type" and "text" not in args):
                raise ValueError("Provide CSS or accessibility locator, and text for type")
        for key, actions in (("url", {"navigate"}), ("site", {"record_login", "logout"}),
                             ("target_id", {"close_tab"})):
            if action in actions and not args.get(key):
                raise ValueError(f"Browser {action} requires {key}")

    async def _run(self, ctx, args):
        self._validate(args)
        action = args["action"]
        if action == "status":
            return self.status()
        site, host = _site(args["site"]) if action in {"record_login", "logout"} else (None, None)
        if action == "record_login":
            return self.record_login(site)
        preview = ctx.approved_preview
        if action in {"click", "submit"} and not isinstance(preview, dict):
            raise ValueError("Browser click and submit require a verified approval")
        url = args.get("url")
        if url is not None:
            await validate_url_async(url, self.allow_private)
        async with self._lock:
            if action in {"click", "submit"} and not self.status()["running"]:
                raise ValueError("Browser session ended since approval")
            await self.ensure()
            try:
                return await self._page_action(action, args, preview, url, site, host)
            finally:
                self._last_used = time.monotonic()

    async def _page_action(self, action, args, preview, url, site, host):
        if action == "tabs":
            pages = await self._pages()
            return {"tabs": [{"target_id": p["targetId"], "url": _display_url(p.get("url")),
                              "title": p.get("title", "")[:512]} for p in pages], "trust": "[untrusted]"}
        if action == "new_tab":
            target = (await self.request("Target.createTarget", {"url": "about:blank"}))["targetId"]
            if url is None:
                return {"target_id": target}
        else:
            target = await self._target(preview["target_id"] if action in {"click", "submit"} else args.get("target_id"))
        if action == "close_tab":
            result = await self.request("Target.closeTarget", {"targetId": target})
            if not result.get("success"):
                raise RuntimeError("Could not close browser tab")
            self.forget(target)
            return {"closed": True, "target_id": target}
        if action in _ELEMENT_ACTIONS:
            return await self._element(target, args, preview)
        sid = await self.session(target)
        if action in {"navigate", "new_tab"}:
            result = await self.request("Page.navigate", {"url": url}, session=sid)
            if result.get("errorText") or result.get("isDownload"):
                raise RuntimeError("Browser navigation failed or was blocked")
            return {"target_id": target, "url": url}
        if action == "read":
            text = await self._evaluate(sid, f"(document.body?.innerText || '').slice(0, {TEXT_LIMIT})")
            return {"text": "[untrusted]\n" + str(text or "")[:TEXT_LIMIT] + "\n[/untrusted]", "target_id": target}
        if action == "screenshot":
            result = await self.request("Page.captureScreenshot", {"format": "png"}, session=sid)
            png = base64.b64decode(result["data"], validate=True)
            if not png.startswith(b"\x89PNG\r\n\x1a\n"):
                raise RuntimeError("Chrome did not return a PNG")
            self.workspace.mkdir(parents=True, exist_ok=True)
            dest = self.workspace / f"browser-{secrets.token_hex(12)}.png"
            with dest.open("xb") as stream:
                stream.write(png)
            return {"path": str(dest), "target_id": target, "trust": "[untrusted]"}
        return await self._logout(sid, site, host)

    def plugin(self):
        properties = {key: {"type": "string"} for key in ("url", "target_id", "selector", "role", "name", "text", "site")}
        properties["action"] = {"type": "string", "enum": list(_ACTIONS)}
        schema = {"type": "object", "properties": properties, "required": ["action"], "additionalProperties": False}
        tool = Tool("browser", self._run,
                    "Use isolated Chrome: navigate, read, screenshot, click, type, submit, tabs, new_tab, close_tab, "
                    "status, record_login, logout. Page actions accept target_id. Locate by CSS selector or "
                    "accessibility role/name. Never pass credentials. Click and submit require approval.", schema,
                    ledger=False, network_actions=frozenset({"navigate", "click", "submit", "type", "new_tab"}),
                    approval_preview=self._preview)
        return RouterPlugin("browser", "Isolated Chrome browser over loopback CDP", (tool,))
