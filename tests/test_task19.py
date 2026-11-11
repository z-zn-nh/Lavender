"""TASK-19: Router workspace, on-the-spot tools and the background tier."""

from __future__ import annotations

import asyncio
from contextlib import ExitStack
import ipaddress
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
import sys
import textwrap
import time

from fastapi.testclient import TestClient
import pytest

from lavender.model import ChatResponse, FakeModelClient, ToolCall
from lavender.models import Brief, Message, Result, Run, Task
from lavender.router import Router
from lavender.router import workspace as ws
from lavender.router.tools import ToolContext, TurnState
from lavender.router.workspace import (
    check_public_url, command_prefixes, fetch, list_directory, read_file,
    router_workspace, safe_workspace_path, search_provider, workspace_tools,
)
from lavender.server import create_app
from lavender.tasks import Scheduler, WorkerRunner
from lavender.tasks.tools import background_task_tools, script_task_tools, worker_task_tools

from conftest import classify, until


@pytest.fixture(autouse=True)
def _command_sandbox_off(monkeypatch):
    # Portable command tests run without the native sandbox; one native test opts back in.
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "0")
    monkeypatch.delenv("LAVENDER_WEB_SEARCH_PROVIDER", raising=False)
    monkeypatch.delenv("LAVENDER_ROUTER_COMMANDS", raising=False)
    monkeypatch.delenv("LAVENDER_ROUTER_WORKSPACE", raising=False)


class _Headers:
    def __init__(self, content_type="text/html", charset="utf-8"):
        self.content_type = content_type
        self.charset = charset

    def get_content_type(self):
        return self.content_type

    def get_content_charset(self):
        return self.charset


class _Response:
    def __init__(self, body: bytes, *, content_type="text/html", charset="utf-8", url="https://example.test/"):
        self.body = body
        self.headers = _Headers(content_type, charset)
        self.url = url

    def read(self, size=-1):
        return self.body if size is None or size < 0 else self.body[:size]

    def geturl(self):
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def context(workspace: Path):
    return SimpleNamespace(router=SimpleNamespace(router_workspace=Path(workspace)))


def tools(env=None):
    return {tool.name: tool for tool in workspace_tools(env)}


def test_router_workspace_default_and_config(tmp_path):
    assert router_workspace(tmp_path) == (tmp_path / "router-workspace").resolve()
    custom = tmp_path / "custom-home"
    assert router_workspace(tmp_path, {"LAVENDER_ROUTER_WORKSPACE": str(custom)}) == custom.resolve()


def test_router_owns_a_workspace_inside_the_core(tmp_path, repo):
    router = Router(repo, FakeModelClient([]), [], tmp_path)
    assert router.router_workspace == (tmp_path / "router-workspace").resolve()
    explicit = tmp_path / "elsewhere"
    other = Router(repo, FakeModelClient([]), [], tmp_path, router_workspace=explicit)
    assert other.router_workspace == explicit.resolve()


def test_path_escape_is_rejected(tmp_path):
    workspace = tmp_path / "home"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")

    with pytest.raises(ValueError, match=r"'\.\.'"):
        safe_workspace_path(workspace, "../outside/secret.txt")
    with pytest.raises(ValueError, match="escapes"):
        safe_workspace_path(workspace, str(outside / "secret.txt"))
    # Absolute paths inside the workspace are still allowed.
    inside = workspace / "note.txt"
    assert safe_workspace_path(workspace, str(inside)) == inside.resolve()


def test_symlink_escape_is_rejected(tmp_path):
    workspace = tmp_path / "home"
    workspace.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    link = workspace / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this filesystem")
    with pytest.raises(ValueError, match="symbolic link|reparse"):
        safe_workspace_path(workspace, "link/secret.txt")


def test_ws_write_read_edit_roundtrip(tmp_path):
    workspace = tmp_path / "home"
    home = context(workspace)
    mapped = tools()

    written = asyncio.run(mapped["ws_write"].execute(
        home, {"path": "notes/draft.md", "content": "alpha\nbeta\ngamma\n"}))
    assert written == {"path": "notes/draft.md", "bytes": 17}
    listed = list_directory(workspace, "notes")
    assert [entry["name"] for entry in listed["entries"]] == ["draft.md"]
    assert read_file(workspace, "notes/draft.md")["content"] == "alpha\nbeta\ngamma"
    assert read_file(workspace, "notes/draft.md", offset=1, limit=1)["content"] == "beta"

    edited = asyncio.run(mapped["ws_edit"].execute(
        home, {"path": "notes/draft.md", "old": "beta", "new": "delta"}))
    assert edited["replaced"] == 1
    assert read_file(workspace, "notes/draft.md")["content"] == "alpha\ndelta\ngamma"

    with pytest.raises(ValueError, match="exactly once"):
        asyncio.run(mapped["ws_edit"].execute(
            home, {"path": "notes/draft.md", "old": "a", "new": "z"}))


async def test_tier1_tools_stay_out_of_the_ledger(repo, tmp_path):
    router = Router(repo, FakeModelClient([]), workspace_tools(), tmp_path,
                    router_workspace=tmp_path / "router-workspace")
    tool = router.tools["ws_write"]
    context = ToolContext(router, "chat", tool,
                          {"path": "a.txt", "content": "hi"}, [], TurnState())
    assert await router.execute_fast(context) == {"path": "a.txt", "bytes": 2}
    assert (router.router_workspace / "a.txt").read_text(encoding="utf-8") == "hi"
    assert not [event for event in repo.events() if event.kind == "tool.completed"]


def test_ws_read_missing_and_list_cap(tmp_path):
    workspace = tmp_path / "home"
    workspace.mkdir()
    with pytest.raises(ValueError, match="not a file"):
        read_file(workspace, "nope.txt")
    for index in range(205):
        (workspace / f"f{index:03d}.txt").write_text("x", encoding="utf-8")
    listed = list_directory(workspace)
    assert listed["truncated"] is True
    assert len(listed["entries"]) == 200


async def test_run_command_success_and_whitelist(tmp_path):
    workspace = tmp_path / "home"
    mapped = tools()
    home = context(workspace)
    result = await mapped["run_command"].execute(
        home, {"argv": ["python", "-c", "print('hello from command')"]})
    assert result["exit_code"] == 0
    assert "hello from command" in result["stdout"]
    assert result["timeout"] is False

    with pytest.raises(ValueError, match="program not allowed"):
        await mapped["run_command"].execute(home, {"argv": ["cmd", "/c", "echo", "hi"]})
    assert "python" in command_prefixes()


async def test_run_command_timeout_kills_the_tree(tmp_path):
    workspace = tmp_path / "home"
    workspace.mkdir()
    mapped = tools()
    heartbeat = workspace / "heartbeat"
    child = ("import pathlib, time\n"
             "while True:\n"
             f"    pathlib.Path({str(heartbeat)!r}).open('a').write('x')\n"
             "    time.sleep(0.02)\n")
    parent = ("import pathlib, subprocess, sys, time\n"
              f"subprocess.Popen([sys.executable, '-I', '-c', {child!r}])\n"
              f"while not pathlib.Path({str(heartbeat)!r}).exists():\n"
              "    time.sleep(0.02)\n"
              "time.sleep(30)\n")
    started = time.monotonic()
    result = await mapped["run_command"].execute(
        context(workspace), {"argv": ["python", "-c", parent], "timeout_s": 1})
    assert result["timeout"] is True
    assert time.monotonic() - started < 10
    size = heartbeat.stat().st_size
    assert size > 0
    await asyncio.sleep(0.5)
    assert heartbeat.stat().st_size == size


async def test_run_command_output_is_clipped(tmp_path):
    workspace = tmp_path / "home"
    result = await tools()["run_command"].execute(
        context(workspace), {"argv": ["python", "-c", "print('x' * 60000)"]})
    assert result["truncated"] is True
    assert len(result["stdout"]) < 60000


def _native_sandbox_ready():
    """Skip guard for tests that exercise the real restricted-token sandbox."""
    if os.name != "nt":
        pytest.skip("native Windows sandbox")
    from lavender.tasks.sandbox import WindowsAPI, c, w
    api = WindowsAPI()
    with ExitStack() as stack:
        token = w.HANDLE()
        api.check(api.security.OpenProcessToken(api.kernel.GetCurrentProcess(), 8, c.byref(token)),
                  "inspect test host")
        stack.callback(api.kernel.CloseHandle, token)
        if w.DWORD.from_buffer(api.token_info(token, 11)).value:
            pytest.skip("test host already has restricting SIDs")


def _owner_can_write_owner(path: Path) -> bool:
    from lavender.tasks.sandbox import FILE_READ_ATTRIBUTES, WRITE_OWNER, WindowsAPI, w
    api = WindowsAPI()
    handle = api.kernel.CreateFileW(str(path), WRITE_OWNER | FILE_READ_ATTRIBUTES,
                                    1, None, 3, 0x02200000, None)
    if handle == w.HANDLE(-1).value:
        return False
    api.kernel.CloseHandle(handle)
    return True


def _strip_owner_full_control(workspace: Path) -> None:
    """Reproduce a real parent ACL: Authenticated Users get Modify, no WRITE_OWNER."""
    icacls = shutil.which("icacls")
    assert icacls, "icacls is required for this Windows test"
    result = subprocess.run([icacls, str(workspace), "/inheritance:r",
                             "/grant", "*S-1-5-11:(M)"], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(os.name != "nt", reason="native Windows sandbox")
async def test_workspace_preparation_enables_the_sandbox(tmp_path, monkeypatch):
    """TASK-19b: a Modify-only workspace ACL must not stop run_command."""
    _native_sandbox_ready()
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "1")
    workspace = tmp_path / "home"
    workspace.mkdir()
    _strip_owner_full_control(workspace)
    assert not _owner_can_write_owner(workspace)

    ws.ensure_workspace(workspace)
    assert _owner_can_write_owner(workspace)
    result = await tools()["run_command"].execute(
        context(workspace), {"argv": ["python", "-c", "print('sandboxed')"]})
    assert result["exit_code"] == 0
    assert "sandboxed" in result["stdout"]


@pytest.mark.skipif(os.name != "nt", reason="native Windows sandbox")
async def test_run_command_reports_sandbox_setup_failure(tmp_path, monkeypatch):
    """TASK-19b: the model gets the concrete exception type and message."""
    _native_sandbox_ready()
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "1")
    workspace = tmp_path / "home"
    workspace.mkdir()
    _strip_owner_full_control(workspace)
    # Simulate a workspace that startup never prepared: no OWNER RIGHTS repair.
    monkeypatch.setattr(ws, "ensure_workspace",
                        lambda path: Path(path).mkdir(parents=True, exist_ok=True) or Path(path))
    with pytest.raises(RuntimeError) as failure:
        await tools()["run_command"].execute(
            context(workspace), {"argv": ["python", "-c", "print('never runs')"]})
    message = str(failure.value)
    assert "External CLI sandbox setup failed" in message
    assert "OSError" in message
    assert "WinError 5" in message


@pytest.mark.skipif(os.name != "nt", reason="native Windows sandbox")
async def test_run_command_sandbox_denies_outside_writes(tmp_path, monkeypatch):
    _native_sandbox_ready()
    monkeypatch.setenv("LAVENDER_EXTERNAL_SANDBOX", "1")
    workspace = tmp_path / "home"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("untouched", encoding="utf-8")
    source = (f"from pathlib import Path; Path({str(outside)!r}).write_text('escaped')")
    result = await tools()["run_command"].execute(
        context(workspace), {"argv": ["python", "-c", source]})
    assert result["exit_code"] != 0
    assert outside.read_text(encoding="utf-8") == "untouched"


def test_web_fetch_rejects_private_and_bad_schemes(monkeypatch):
    with pytest.raises(ValueError, match="private or local"):
        check_public_url("http://127.0.0.1/")
    with pytest.raises(ValueError, match="private or local"):
        check_public_url("http://10.1.2.3/admin")
    with pytest.raises(ValueError, match="http"):
        check_public_url("ftp://example.test/file")
    with pytest.raises(ValueError, match="host"):
        check_public_url("http:///no-host")


def test_web_fetch_allows_configured_fake_ip_ranges(monkeypatch):
    """TASK-19b: a fake-ip TUN proxy must not make every public site private."""
    assert ws.fake_ip_ranges() == [ipaddress.ip_network("198.18.0.0/15")]
    assert check_public_url("http://198.18.0.45/").hostname == "198.18.0.45"
    for private in ["127.0.0.1", "10.1.2.3", "172.16.5.5", "192.168.1.5", "169.254.1.1"]:
        with pytest.raises(ValueError, match="private or local"):
            check_public_url(f"http://{private}/")
    with pytest.raises(ValueError, match="private or local"):
        check_public_url("http://[::1]/")
    # A public name that the local fake-ip DNS answers with an allowlisted range.
    real_resolve = ws.resolve_addresses
    monkeypatch.setattr(ws, "resolve_addresses",
                        lambda host, port: [ipaddress.ip_address("198.18.0.45")])
    assert check_public_url("https://example.test/page").hostname == "example.test"
    monkeypatch.setattr(ws, "resolve_addresses", real_resolve)

    monkeypatch.setenv("LAVENDER_WEB_FETCH_FAKE_IP_RANGES", '["203.0.113.0/24"]')
    assert check_public_url("http://203.0.113.5/").hostname == "203.0.113.5"
    with pytest.raises(ValueError, match="private or local"):
        check_public_url("http://198.18.0.45/")
    with pytest.raises(ValueError, match="JSON list"):
        ws.fake_ip_ranges({"LAVENDER_WEB_FETCH_FAKE_IP_RANGES": "not json"})


def test_web_fetch_redirect_rechecks_every_hop():
    import urllib.request
    handler = ws._CheckedRedirect()
    with pytest.raises(ValueError, match="private or local"):
        handler.redirect_request(None, None, 302, "Found", {}, "http://127.0.0.1/secret")
    request = urllib.request.Request("http://example.test/start")
    redirected = handler.redirect_request(request, None, 302, "Found", {}, "https://198.18.0.45/ok")
    assert redirected.full_url == "https://198.18.0.45/ok"


def test_web_fetch_wraps_truncates_and_strips_html(monkeypatch):
    monkeypatch.setattr(ws, "resolve_addresses", lambda host, port: [_public_address()])
    body = b"<html><head><style>p{color:red}</style></head><body><h1>Hello</h1>"
    body += b"<script>alert(1)</script><p>world</p></body></html>"
    monkeypatch.setattr(ws, "_urlopen", lambda request, timeout: _Response(body, url="https://example.test/"))
    result = fetch("https://example.test/page")
    assert result["text"].startswith("[untrusted]\n")
    assert "Hello" in result["text"] and "world" in result["text"]
    assert "script" not in result["text"] and "color:red" not in result["text"]
    assert result["truncated"] is False

    big = b"<p>" + b"a" * (2_100_000) + b"</p>"
    monkeypatch.setattr(ws, "_urlopen", lambda request, timeout: _Response(big))
    capped = fetch("https://example.test/big")
    assert capped["truncated"] is True
    assert len(capped["text"]) <= len("[untrusted]\n") + 2_000_000 + len("\n…[truncated at the 2 MB cap]")


def _public_address():
    return ipaddress.ip_address("93.184.216.34")


def test_web_search_is_opt_in_and_fake_provider_works():
    assert "web_search" not in tools()
    assert search_provider({}) is None
    assert search_provider({"LAVENDER_WEB_SEARCH_PROVIDER": "none"}) is None
    with pytest.raises(ValueError, match="unknown web search provider"):
        search_provider({"LAVENDER_WEB_SEARCH_PROVIDER": "bogus"})

    mapped = tools({"LAVENDER_WEB_SEARCH_PROVIDER": "fake"})
    assert "web_search" in mapped
    result = asyncio.run(mapped["web_search"].execute(
        context(Path(".")), {"query": "lavender", "limit": 2}))
    assert result["provider"] == "fake"
    assert len(result["results"]) == 2
    assert "lavender" in result["results"][0]["title"]


DELIVERED_WORKER = """
import json, sys, pathlib
ticket = json.load(open(sys.argv[1], encoding="utf-8"))
pathlib.Path("made.txt").write_text(ticket["goal"], encoding="utf-8")
print(json.dumps({"type": "report", "status": "delivered", "summary": "note ready",
                  "artifacts": ["made.txt"]}), flush=True)
"""

FAILED_WORKER = """
import json
print(json.dumps({"type": "report", "status": "failed", "reason": "boom"}), flush=True)
"""


def write_worker(tmp_path: Path, name: str, source: str) -> Path:
    path = tmp_path / name
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    return path


def background_router(repo, tmp_path, worker_source, script):
    worker = write_worker(tmp_path, "worker.py", worker_source)
    runner = WorkerRunner(repo, tmp_path, worker_argv=[sys.executable, str(worker)])
    scheduler = Scheduler(repo, tmp_path, worker_runner=runner)
    router = Router(repo, FakeModelClient(script),
                    [*script_task_tools(), *worker_task_tools(), *background_task_tools(),
                     *workspace_tools()],
                    tmp_path, scheduler=scheduler, router_workspace=tmp_path / "router-workspace")
    return router, scheduler


def respond(request):
    if any(event.kind == "background.completed" for event in request.events):
        return ChatResponse(text="后台做完了：note ready。")
    if any(event.kind == "background.failed" for event in request.events):
        return ChatResponse(text="后台没做成，我先记下了。")
    return ChatResponse(text="好，我去后台处理，好了告诉你。")


async def test_run_background_delivers_to_chat_without_inbox(repo, tmp_path):
    router, scheduler = background_router(
        repo, tmp_path, DELIVERED_WORKER,
        [classify(), _call_background("写一张便签"), respond, respond])
    try:
        scheduler.start()
        router.start()
        message, _ = repo.receive_message("chat", "帮我写张便签")
        await until(repo, lambda: any(event.kind == "background.completed"
                                      for event in repo.events()))
        await until(repo, lambda: any(event.kind == "reply.created"
                                      and "note ready" in event.payload["text"]
                                      for event in repo.events()))
        task, = [item for item in repo.list(Task) if item.kind == "background"]
        assert task.status == "completed"
        assert [run.status for run in repo.list(Run, task_id=task.id)] == ["delivered"]
        result, = [item for item in repo.list(Result, task_id=task.id)]
        assert result.summary == "note ready"
        assert result.artifacts == [f"bg/{task.id}/made.txt"]
        made = router.router_workspace / "bg" / task.id / "made.txt"
        assert made.read_text(encoding="utf-8") == task.goal
        assert not any(event.kind == "card.inserted" for event in repo.events())
        assert not any(event.kind == "result.created" for event in repo.events())
        assert not repo.pending_completions("chat")
        assert repo.get(Message, message.id).state == "answered"
    finally:
        await router.close()
        await scheduler.close()


async def test_run_background_failure_relays_one_line_without_retry(repo, tmp_path):
    router, scheduler = background_router(
        repo, tmp_path, FAILED_WORKER,
        [classify(), _call_background("会失败的事"), respond, respond])
    try:
        scheduler.start()
        router.start()
        repo.receive_message("chat", "跑个后台任务")
        await until(repo, lambda: any(event.kind == "background.failed"
                                      for event in repo.events()))
        await until(repo, lambda: any(event.kind == "reply.created"
                                      and "没做成" in event.payload["text"]
                                      for event in repo.events()))
        task, = [item for item in repo.list(Task) if item.kind == "background"]
        assert task.status == "failed"
        assert len(repo.list(Run, task_id=task.id)) == 1  # no silent retry
        assert not any(event.kind == "card.inserted" for event in repo.events())
        assert not any(event.kind == "result.created" for event in repo.events())
        failed, = [event for event in repo.events() if event.kind == "background.failed"]
        assert "boom" in failed.payload["reason"]
    finally:
        await router.close()
        await scheduler.close()


def _call_background(goal: str):
    def step(request):
        assert request.phase == "act"
        return ChatResponse(tool_calls=[ToolCall(name="run_background", arguments={"goal": goal})])
    return step


def test_workspace_endpoints_and_inbox_exclusion(tmp_path):
    app = create_app(tmp_path / "core.db", FakeModelClient([]), workspace=tmp_path)
    with TestClient(app) as client:
        client.portal.call(app.state.router.close)
        client.portal.call(app.state.scheduler.close)
        client.portal.call(app.state.dreamer.close)

        def seed():
            home = app.state.router.router_workspace
            home.mkdir(parents=True, exist_ok=True)
            (home / "notes.txt").write_text("router note", encoding="utf-8")
            task = app.state.repo.add(Task(conversation_id="chat", goal="bg", kind="background",
                                           one_shot=True, status="completed"))
            brief = app.state.repo.add(Brief(task_id=task.id, version=1, goal="bg"))
            run = app.state.repo.add(Run(task_id=task.id, brief_id=brief.id, status="delivered"))
            result = app.state.repo.add(Result(task_id=task.id, run_id=run.id, summary="done"))
            app.state.repo.append_event("chat", "background.completed", {
                "task_id": task.id, "run_id": run.id, "summary": "done", "artifacts": []})
            return task

        task = client.portal.call(seed)
        listing = client.get("/workspace/list", params={"path": "."}).json()
        assert "notes.txt" in [entry["name"] for entry in listing["entries"]]
        body = client.get("/workspace/files", params={"path": "notes.txt"}).json()
        assert body["content"] == "router note"
        assert client.get("/workspace/files", params={"path": "../core.db"}).status_code == 400
        assert client.get("/workspace/files", params={"path": "missing.txt"}).status_code == 400

        inbox = client.get("/inbox?all=1").json()["tasks"]
        assert task.id not in {item["task_id"] for item in inbox}
