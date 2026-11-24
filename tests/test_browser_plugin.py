import asyncio
import base64
from http import HTTPStatus
import ipaddress
import json
from pathlib import Path

import pytest
from websockets.asyncio.server import serve

from lavender.browser_plugin import Browser, TEXT_LIMIT, validate_url, validate_url_async
from lavender.db import Repository, schema
from lavender.model import FakeModelClient
from lavender.models import Approval
from lavender.router import ApprovalRequired, Router, ToolContext
from lavender.router.tools import SecurityDenied, TurnState


def test_chrome_launch_arguments_are_loopback_random_port_and_private_profile(tmp_path):
    from lavender.browser_chrome import chrome_args
    args = chrome_args("C:/Chrome/chrome.exe", tmp_path / "browser-profile", 43127)
    assert args[0] == "C:/Chrome/chrome.exe"
    assert f"--user-data-dir={tmp_path / 'browser-profile'}" in args
    assert "--remote-debugging-port=43127" in args
    assert "--remote-debugging-address=127.0.0.1" in args
    assert not any("remote-allow-origins" in arg for arg in args)


@pytest.mark.parametrize("url", [
    "file:///x", "chrome://settings", "devtools://x", "http://127.0.0.1", "http://10.0.0.1",
    "http://172.16.0.1", "http://192.168.0.1", "http://169.254.1.1", "http://[::1]", "http://[fc00::1]",
    "http://100.64.0.1", "http://224.0.0.1", "http://a.localhost.", "http://[::ffff:127.0.0.1]",
    "https://alice:secret@example.com", "https://example.com\n/",
])
def test_url_allowlist(url):
    with pytest.raises(ValueError):
        validate_url(url)


async def test_dns_mixed_and_empty_answers(monkeypatch):
    assert validate_url("https://example.com")
    for answers in ([], [ipaddress.ip_address("8.8.8.8"), ipaddress.ip_address("10.2.3.4")]):
        monkeypatch.setattr("lavender.browser_chrome.resolve_addresses", lambda *_: answers)
        with pytest.raises(ValueError):
            await validate_url_async("https://mixed.example")
    assert await validate_url_async("http://127.0.0.1", True) == "http://127.0.0.1"



def test_missing_chrome_disabled(tmp_path):
    from lavender.browser_plugin import Browser
    browser = Browser(tmp_path, chrome_path=str(tmp_path / "missing"))
    assert browser.status()["enabled"] is False
    assert browser.plugin().plugin_id == "browser"


def test_connector_migration_schema(tmp_path, monkeypatch):
    import sqlite3
    from lavender.db import schema
    conn=sqlite3.connect(tmp_path/"db.sqlite")
    with monkeypatch.context() as scoped:
        scoped.setattr(schema,"MIGRATIONS",schema.MIGRATIONS[:25]); schema.migrate(conn)
        assert conn.execute("SELECT max(version) FROM schema_version").fetchone()[0]==25
    schema.migrate(conn)
    assert conn.execute("SELECT max(version) FROM schema_version").fetchone()[0] == len(schema.MIGRATIONS)
    assert "browser_connectors" in schema.MIGRATIONS[25]
    columns={row[1] for row in conn.execute("PRAGMA table_info(browser_connectors)")}
    assert columns == {"site", "first_login_at", "profile", "status"}
    conn.close()


PNG = b"\x89PNG\r\n\x1a\nmock screenshot"


class FakeProcess:
    code = None
    terminated = False

    def poll(self):
        return self.code

    def terminate(self):
        self.terminated = True
        self.code = 0

    def wait(self, timeout):
        import subprocess
        if self.code is None:
            raise subprocess.TimeoutExpired("fake-chrome", timeout)
        return self.code


class FakeChrome:
    def __init__(self, executable):
        self.executable = executable
        self.pages = {"first": "about:blank", "second": "https://public.example/page"}
        self.preview = {"ok": True, "text": "Remove item", "action": "https://public.example/remove?token=x",
                        "url": "https://public.example/page", "method": "post", "href": ""}
        self.cookies = [
            {"name": "session", "domain": ".example.com", "path": "/", "value": "never-return-this"},
            {"name": "deep", "domain": "www.example.com", "path": "/account", "value": "secret"},
            {"name": "sibling", "domain": "other.example.com", "path": "/", "value": "untouched"},
            {"name": "parent_host_only", "domain": "example.com", "path": "/", "value": "untouched"},
        ]
        self.ws = None
        self.port = None
        self.processes = []
        self.commands = []
        self.effects = []
        self.handshakes = []
        self.launches = []
        self.nav_error = False
        self.eval_error = False
        self.bad_discovery = False
        self.notify = asyncio.Event()

    def spawn(self, argv, **kwargs):
        self.launches.append(argv)
        profile = Path(next(arg.split("=", 1)[1] for arg in argv if arg.startswith("--user-data-dir=")))
        process = FakeProcess()
        self.processes.append(process)
        if self.bad_discovery:
            process.code = 1
        else:
            self.endpoint_path = f"/devtools/browser/fake-{len(self.processes)}"
            (profile / "DevToolsActivePort").write_text(f"{self.port}\n{self.endpoint_path}\n", encoding="ascii")
        return process

    def discovery(self, connection, request):
        if request.path == "/json/version":
            return connection.respond(HTTPStatus.OK, json.dumps({
                "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}{self.endpoint_path}"}))
        if request.path != self.endpoint_path or "Origin" in request.headers:
            return connection.respond(HTTPStatus.FORBIDDEN, "invalid handshake")
        self.handshakes.append(request.path)
        return None

    async def event(self, method, params, session=None):
        message = {"method": method, "params": params}
        if session is not None:
            message["sessionId"] = session
        await self.ws.send(json.dumps(message))

    async def attach(self, target, kind="page"):
        await self.event("Target.attachedToTarget", {"sessionId": f"s-{target}", "waitingForDebugger": True,
                         "targetInfo": {"targetId": target, "type": kind}})

    async def handler(self, ws):
        self.ws = ws
        async for raw in ws:
            msg = json.loads(raw)
            self.commands.append(msg)
            self.notify.set()
            method, params, sid = msg["method"], msg["params"], msg.get("sessionId")
            if method == "Fixture.hang":
                continue
            if method == "Target.setAutoAttach" and sid is None:
                for target in self.pages:
                    await self.attach(target)
            if method == "Target.createTarget":
                self.pages["new"] = "about:blank"
                await self.attach("new")
            if method == "Target.closeTarget":
                self.pages.pop(params["targetId"], None)
                await self.event("Target.targetDestroyed", {"targetId": params["targetId"]})
            result = self.reply(method, params, sid)
            reply = {"id": msg["id"], "result": result}
            if sid is not None:
                reply["sessionId"] = sid
            if method == "Network.deleteCookies" and not {"name", "domain", "path"} <= params.keys():
                reply = {"id": msg["id"], "sessionId": sid,
                         "error": {"code": -32602, "message": "missing required parameters"}}
            await ws.send(json.dumps(reply))
            if method == "Browser.close":
                self.processes[-1].code = 0
                await ws.close()
                break

    def reply(self, method, params, sid):
        if method == "Target.getTargets":
            return {"targetInfos": [{"targetId": key, "type": "page", "url": url, "title": key}
                                    for key, url in self.pages.items()]
                    + [{"targetId": "worker", "type": "service_worker", "title": "internal"}]}
        if method == "Target.createTarget":
            return {"targetId": "new"}
        if method == "Target.closeTarget":
            return {"success": True}
        if method == "Target.attachToTarget":
            assert params["flatten"] is True
            return {"sessionId": f"s-{params['targetId']}"}
        if method == "Page.navigate":
            if self.nav_error:
                return {"errorText": "net::ERR_BLOCKED_BY_CLIENT"}
            self.pages[sid.removeprefix("s-")] = params["url"]
            return {"frameId": "frame", "loaderId": "loader"}
        if method == "Runtime.evaluate":
            if self.eval_error:
                return {"result": {"subtype": "error"}, "exceptionDetails": {"text": "Exception"}}
            return {"result": {"value": "x" * (TEXT_LIMIT + 7)}}
        if method == "Page.captureScreenshot":
            return {"data": base64.b64encode(PNG).decode("ascii")}
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "frame", "loaderId": "loader"}}}
        if method == "DOM.getDocument":
            return {"root": {"nodeId": 1}}
        if method == "DOM.querySelectorAll":
            return {"nodeIds": [2]}
        if method == "DOM.describeNode":
            return {"node": {"backendNodeId": 12}}
        if method == "Accessibility.queryAXTree":
            return {"nodes": [{"backendDOMNodeId": 12, "ignored": False, "role": {"value": "button"}}]}
        if method == "Page.createIsolatedWorld":
            return {"executionContextId": 42}
        if method == "DOM.resolveNode":
            return {"object": {"objectId": "element"}}
        if method == "Runtime.callFunctionOn":
            action, text, expected = [a["value"] for a in params["arguments"]]
            if action == "preview":
                return {"result": {"value": self.preview}}
            self.effects.append((action, text, expected, sid))
            return {"result": {"value": {"ok": expected is None or expected == self.preview}}}
        if method == "Network.getCookies":
            return {"cookies": [self.cookies[0], self.cookies[2]]}
        if method == "Storage.getCookies":
            return {"cookies": self.cookies}
        return {}

    async def wait_for(self, predicate):
        async with asyncio.timeout(3):
            while True:
                self.notify.clear()
                if result := next((m for m in self.commands if predicate(m)), None):
                    return result
                await self.notify.wait()


@pytest.fixture
async def chrome(tmp_path, monkeypatch):
    exe = tmp_path / "fake-chrome.exe"
    exe.touch()
    fake = FakeChrome(exe)
    monkeypatch.setenv("LAVENDER_CHROME", str(exe))
    monkeypatch.setenv("NO_PROXY", "invalid.example")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "WS_PROXY", "WSS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    real_spawn = __import__("subprocess").Popen

    def spawn(argv, *args, **kwargs):
        if isinstance(argv, list) and str(exe) == str(argv[0]):
            return fake.spawn(argv, **kwargs)
        return real_spawn(argv, *args, **kwargs)

    monkeypatch.setattr("lavender.browser_chrome.subprocess.Popen", spawn)
    monkeypatch.setattr("lavender.browser_chrome.resolve_addresses", lambda host, _port: [
        ipaddress.ip_address("10.0.0.4" if host == "private.example" else "8.8.8.8")])
    async with serve(fake.handler, "127.0.0.1", 0, process_request=fake.discovery) as server:
        fake.port = server.sockets[0].getsockname()[1]
        yield fake


@pytest.fixture
async def desk(tmp_path, chrome):
    repo = Repository(":memory:")
    browser = Browser(tmp_path, repository=repo, allow_private=False)
    router = Router(repo, FakeModelClient([]), workspace=tmp_path, plugins=[browser.plugin()])
    tool = router._plugins.registered_tool("browser")
    turn = TurnState()

    async def run(action, **args):
        ctx = ToolContext(router, "chat", tool, {"action": action, **args}, [], turn)
        return await router._execute_plugin_fast(ctx)

    try:
        yield browser, router, repo, turn, run
    finally:
        await router.close()
        try:
            await browser.close()
        finally:
            repo.close()


async def test_discovery_launch_read_screenshot_and_tabs(desk, chrome):
    browser, _, _, turn, run = desk
    assert not chrome.processes
    with pytest.raises(ValueError):
        await run("navigate", url="https://private.example/")
    assert not chrome.processes
    new = await run("new_tab", url="https://public.example/new")
    assert new["target_id"] == "new"
    assert chrome.handshakes == ["/devtools/browser/fake-1"]
    args = chrome.launches[0]
    assert "--remote-debugging-port=0" in args and "--remote-debugging-address=127.0.0.1" in args
    assert f"--user-data-dir={browser.profile}" in args
    assert not any("remote-allow-origins" in arg for arg in args)
    assert not turn.tainted
    assert (await run("navigate", url="https://public.example/page", target_id="second"))["target_id"] == "second"
    assert not turn.tainted
    clipped = await run("read", target_id="second")
    assert clipped["truncated"] and turn.tainted  # Router's cumulative budget still applies.
    full = json.loads(Path(clipped["full"]).read_text(encoding="utf-8"))
    assert full["text"] == "[untrusted]\n" + "x" * TEXT_LIMIT + "\n[/untrusted]"
    turn.output_chars, turn.output_exhausted = 0, False  # New output budget, keep taint for the next calls.
    results = await run("read", target_id="second")  # A tainted read is still a read.
    assert results["truncated"]
    turn.output_chars, turn.output_exhausted = 0, False
    destinations = [Path((await run("screenshot", target_id="second"))["path"]) for _ in range(2)]
    assert len(set(destinations)) == 2
    assert all(p.parent == browser.workspace and p.read_bytes() == PNG for p in destinations)
    assert {t["target_id"] for t in (await run("tabs"))["tabs"]} == {"first", "second", "new"}
    assert await run("close_tab", target_id="new") == {"closed": True, "target_id": "new"}
    assert "new" not in browser.sessions
    with pytest.raises(ValueError, match="Unknown browser tab"):
        await run("read", target_id="worker")


async def test_dispatch_after_navigation_redirect_subresources_popup_and_remote_peer(desk, chrome):
    browser, _, _, _, run = desk
    await run("navigate", url="https://public.example", target_id="second")
    public = {"requestId": "allowed", "networkId": "network", "resourceType": "Document",
              "request": {"url": "https://public.example/"}}
    await chrome.event("Fetch.requestPaused", public, "s-second")
    continuation = await chrome.wait_for(lambda m: m["method"] == "Fetch.continueRequest"
                                               and m["params"]["requestId"] == "allowed")
    assert continuation["params"]["interceptResponse"] is True
    await chrome.event("Fetch.requestPaused", {**public, "responseStatusCode": 302}, "s-second")
    await chrome.wait_for(lambda m: m["method"] == "Fetch.continueResponse")
    for ident, kind, url in (("redirect", "Document", "http://127.0.0.1/a"),
                              ("asset", "Image", "https://private.example/a"),
                              ("xhr", "XHR", "http://100.64.0.1/a")):
        await chrome.event("Fetch.requestPaused", {"requestId": ident, "resourceType": kind,
                           "request": {"url": url}}, "s-second")
        result = await chrome.wait_for(lambda m: m["method"] == "Fetch.failRequest"
                                                and m["params"]["requestId"] == ident)
        assert result["params"]["errorReason"] == "BlockedByClient" and result["sessionId"] == "s-second"
    chrome.pages["popup"] = "about:blank"
    await chrome.attach("popup")
    resumed = await chrome.wait_for(lambda m: m["method"] == "Runtime.runIfWaitingForDebugger"
                                             and m.get("sessionId") == "s-popup")
    init = [m for m in chrome.commands[:chrome.commands.index(resumed)] if m.get("sessionId") == "s-popup"]
    assert any(m["method"] == "Fetch.enable" and "resourceType" not in m["params"]["patterns"][0] for m in init)
    await chrome.event("Network.responseReceived", {"requestId": "rebound",
                       "response": {"remoteIPAddress": "::ffff:10.0.0.4"}}, "s-popup")
    await chrome.wait_for(lambda m: m["method"] == "Target.closeTarget" and m["params"]["targetId"] == "popup")
    for _ in range(150):
        await chrome.event("Fixture.event", {}, "s-second")
    with pytest.raises(TimeoutError):
        await browser.command("Fixture.hang", timeout=0.03)
    assert len(browser.cdp.events) == browser.cdp.events.maxlen
    assert (await run("tabs"))["tabs"]


async def test_approval_preview_deny_binding_and_type_taint(desk, chrome):
    _, router, repo, turn, run = desk
    args = {"target_id": "second", "role": "button", "name": "Remove item"}
    router.security.policy["actions"]["send"] = "deny"
    with pytest.raises(SecurityDenied):
        await run("click", **args)
    assert not chrome.processes and not repo.list(Approval)

    router.security.policy["actions"]["send"] = "auto"
    with pytest.raises(ApprovalRequired):
        await run("click", **args)
    card, = repo.list(Approval)
    assert card.action_tiers == ["send"]
    preview = card.arguments["security"]["browser"]
    assert preview["element_text"] == "Remove item" and preview["trust"] == "untrusted"
    assert preview["page_url"] == "https://public.example/page"
    assert preview["form_action"] == "https://public.example/remove"
    assert not chrome.effects
    query, = [m for m in chrome.commands if m["method"] == "Accessibility.queryAXTree"]
    assert query["params"] == {"role": "button", "accessibleName": "Remove item", "nodeId": 1}
    approved = repo.decide_approval(card.id, "approved", trust="user_typed")
    assert await router.apply_approval(approved)
    assert not await router.apply_approval(approved)
    assert [e[0] for e in chrome.effects] == ["click"]

    with pytest.raises(ApprovalRequired):
        await run("submit", target_id="second", selector="#form")
    card, = repo.list(Approval, status="pending")
    chrome.preview["action"] = "https://public.example/changed"
    assert not await router.apply_approval(repo.decide_approval(card.id, "approved", trust="user_typed"))
    assert [e[0] for e in chrome.effects] == ["click"]

    await run("read")
    assert turn.tainted
    with pytest.raises(ApprovalRequired):
        await run("type", target_id="second", selector="#message", text="hello")
    card, = repo.list(Approval, status="pending")
    assert set(card.action_tiers) <= {"send", "delete"}
    assert await router.apply_approval(repo.decide_approval(card.id, "approved", trust="user_typed"))
    assert chrome.effects[-1][:2] == ("type", "hello")


async def test_scoped_connector_cookie_delete_and_persistence(desk, chrome):
    browser, _, repo, _, run = desk
    site = "https://www.example.com:444"
    assert await run("record_login", site="https://alice:secret@WWW.Example.Com:444/login") == {
        "site": site, "status": "logged_in"}
    row, = browser.connectors()
    assert row["profile"] == "browser-profile" and not chrome.processes
    await run("record_login", site=site)
    assert browser.connectors() == [row]
    assert await run("logout", site=site, target_id="second") == {"site": site, "status": "logged_out"}
    deletes = [m for m in chrome.commands if m["method"] == "Network.deleteCookies"]
    assert [m["params"] for m in deletes] == [{"name": "session", "domain": ".example.com", "path": "/"},
                                       {"name": "deep", "domain": "www.example.com", "path": "/account"}]
    assert all(m["sessionId"] == "s-second" for m in deletes)
    clear, = [m for m in chrome.commands if m["method"] == "Storage.clearDataForOrigin"]
    assert clear["params"] == {"origin": site, "storageTypes": "cookies"}
    assert browser.connectors() == [{**row, "status": "logged_out"}]
    assert "never-return-this" not in str(repo.events()) and "alice:secret" not in str(repo.events())


async def test_disconnect_restarts_only_owned_instance_and_idle_disposes(desk, chrome):
    browser, _, _, _, run = desk
    unrelated = FakeProcess()
    await run("tabs")
    await chrome.ws.close()
    await browser.cdp.reader
    await run("tabs")
    first, second = chrome.processes
    assert first.terminated and second.poll() is None and unrelated.poll() is None
    browser.idle_seconds = 0
    await browser.reap_idle()
    assert second.poll() == 0 and unrelated.poll() is None and not browser.sessions
    assert (await run("status"))["running"] is False


async def test_cdp_errors_and_failed_startup_cleanup(desk, chrome, monkeypatch):
    browser, _, _, _, run = desk
    chrome.nav_error = True
    with pytest.raises(RuntimeError, match="navigation failed"):
        await run("navigate", url="https://public.example/")
    chrome.eval_error = True
    with pytest.raises(RuntimeError, match="evaluation failed"):
        await run("read")
    await chrome.ws.close()
    await browser.cdp.reader

    async def reject(*args, **kwargs):
        raise OSError("handshake refused")

    with monkeypatch.context() as scoped:
        scoped.setattr("lavender.browser_cdp.connect", reject)
        with pytest.raises(OSError, match="handshake refused"):
            await run("tabs")
        assert chrome.processes[-1].terminated and browser.process is browser.cdp is None
    assert (await run("tabs"))["tabs"]


async def test_server_lifespan_lazy_registration_and_order(tmp_path, chrome, monkeypatch):
    from httpx import ASGITransport, AsyncClient
    from lavender.server import create_app

    order = []
    router_close = Router.close
    browser_close = Browser.close

    async def finish_router(self):
        assert not self.service_available
        await router_close(self)
        order.append("router")

    async def finish_browser(self):
        assert order == ["router"]
        await browser_close(self)
        order.append("browser")

    monkeypatch.setattr(Router, "close", finish_router)
    monkeypatch.setattr(Browser, "close", finish_browser)
    app = create_app(tmp_path / "lifespan.sqlite", workspace=tmp_path)
    async with app.router.lifespan_context(app):
        browser, router = app.state.browser, app.state.router
        assert router._plugins.registered_tool("browser") is not None
        assert browser.workspace == router.router_workspace and not chrome.processes
        async with AsyncClient(transport=ASGITransport(app=app, client=("127.0.0.1", 12345)),
                               base_url="http://127.0.0.1") as client:
            status = await client.get("/browser/status")
            assert status.json() == {"enabled": True, "running": False, "reason": None}
            assert (await client.get("/connectors/browser")).json() == []
            tool = router._plugins.registered_tool("browser")
            arguments = {"action": "click", "target_id": "second", "selector": "#remove"}
            with pytest.raises(ApprovalRequired):
                await router._execute_plugin_fast(ToolContext(router, "desk", tool, arguments, [], TurnState()))
            card, = app.state.repo.list(Approval, status="pending")
            route = f"/conversations/desk/approvals/{card.id}/actions"
            rejected = await client.post(route, json={"action": "approve"}, headers={"Origin": "https://other.example"})
            assert rejected.status_code == 403 and not chrome.effects
            accepted = await client.post(route, json={"action": "approve"})
            assert accepted.status_code == 200 and chrome.effects[0][0] == "click"
        assert browser.status()["running"]
    assert order == ["router", "browser"] and chrome.processes[0].poll() == 0


