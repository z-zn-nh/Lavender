"""Router workspace: confined file tools, sandboxed commands and web tools.

TASK-19 tier 1 tools normally run inline inside a Router turn; slow web
requests can hand their existing transport to a Handle. Paths are confined to
``router-workspace`` by :func:`safe_workspace_path`; ``run_command`` reuses the
existing Low-integrity + Job Object sandbox; ``web_fetch`` only reaches public
hosts and returns ``[untrusted]`` text.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import ipaddress
import json
import os
from pathlib import Path
import shutil
import stat
import sys
from html.parser import HTMLParser

from lavender import constants, external_fetch
from lavender.router.security import snapshot_version, trash_delete
from lavender.router.tools import Tool, ToolContext
from lavender.tasks.processes import (
    SANDBOX_EXIT_CODE, SANDBOX_SETUP_FAILED, spawn_process,
)
from lavender.tasks.runner import ScriptRunner
from lavender.worker.external import sandbox_enabled

# The bootstrap prints this before the sandboxed child runs; it is not command output.
SANDBOX_READY = "LAVENDER_SANDBOX_READY"

# A fake-ip TUN proxy answers DNS from this RFC 2544 benchmark range. Python
# treats it as private, so web_fetch allowlists it by default.
DEFAULT_FAKE_IP_RANGES = ("198.18.0.0/15",)

REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def router_workspace(core_workspace: str | Path, env=None) -> Path:
    """Configured Router workspace; defaults to ``<core>/router-workspace``."""
    values = os.environ if env is None else env
    value = values.get("LAVENDER_ROUTER_WORKSPACE")
    base = Path(value).expanduser() if value else Path(core_workspace) / constants.ROUTER_WORKSPACE_NAME
    return base.resolve()


def ensure_workspace(workspace: Path) -> Path:
    workspace = Path(workspace)
    workspace.mkdir(parents=True, exist_ok=True)
    if sandbox_enabled():
        # The Low-integrity sandbox labels this directory; setting an integrity
        # label needs WRITE_OWNER, which an inherited Modify-only ACE lacks.
        from lavender.tasks.sandbox import prepare_workspace
        prepare_workspace(workspace)
    return workspace


def _norm(value: str, casefold: bool) -> str:
    text = os.path.normpath(os.path.abspath(value))
    return text.casefold() if casefold else text


def _within(path: str, root: str) -> bool:
    casefold = os.name == "nt"
    path, root = _norm(path, casefold), _norm(root, casefold)
    return path == root or path.startswith(root + os.sep)


def _reject_reparse(root: Path, target: Path) -> None:
    """Reject symlinks and Windows reparse points on every existing component."""
    relative = os.path.relpath(target, root)
    if relative == os.curdir:
        return
    current = Path(root)
    for part in Path(relative).parts:
        current = current / part
        try:
            info = os.lstat(current)
        except OSError:
            continue  # A missing leaf is created later by the caller.
        if stat.S_ISLNK(info.st_mode):
            raise ValueError("path must not traverse a symbolic link")
        if getattr(info, "st_file_attributes", 0) & REPARSE_POINT:
            raise ValueError("path must not traverse a reparse point")


def safe_workspace_path(workspace: str | Path, value) -> Path:
    """Resolve one relative workspace path, rejecting every escape route."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("path must be a non-empty string")
    if "\x00" in value:
        raise ValueError("path must not contain a null byte")
    workspace = Path(workspace)
    raw = Path(value)
    if any(part == ".." for part in raw.parts):
        raise ValueError("path must not contain '..'")
    candidate = raw if raw.is_absolute() else workspace / raw
    root = os.path.abspath(workspace)
    target = os.path.abspath(candidate)
    if not _within(target, root):
        raise ValueError("path escapes the router workspace")
    _reject_reparse(Path(root), Path(target))
    resolved = Path(target).resolve()
    if not _within(str(resolved), str(Path(root).resolve())):
        raise ValueError("path escapes the router workspace")
    return resolved


def relative_path(workspace: str | Path, path: str | Path) -> str:
    return Path(path).relative_to(Path(workspace).resolve()).as_posix()


def _text(value, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _integer(value, name: str, default: int, minimum: int, maximum: int) -> int:
    if value is None:
        return default
    if not isinstance(value, int) or isinstance(value, bool) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer from {minimum} to {maximum}")
    return value


def list_directory(workspace: str | Path, value: str = ".") -> dict:
    workspace = Path(workspace)
    if not workspace.is_dir():
        return {"path": value, "entries": [], "truncated": False}
    target = safe_workspace_path(workspace, value)
    if not target.is_dir():
        raise ValueError("path is not a directory")
    entries = []
    truncated = False
    with os.scandir(target) as items:
        for item in items:
            if len(entries) >= constants.ROUTER_WS_LIST_LIMIT:
                truncated = True
                break
            try:
                info = item.stat(follow_symlinks=False)
            except OSError:
                continue
            is_link = item.is_symlink()
            entries.append({
                "name": item.name,
                "type": "link" if is_link else ("dir" if item.is_dir(follow_symlinks=False) else "file"),
                "size": int(info.st_size),
                "mtime": int(info.st_mtime),
            })
    entries.sort(key=lambda entry: (entry["type"] != "dir", entry["name"].casefold()))
    return {"path": relative_path(workspace, target) or ".",
            "entries": entries, "truncated": truncated}


def read_file(workspace: str | Path, value: str, offset=None, limit=None) -> dict:
    workspace = Path(workspace)
    target = safe_workspace_path(workspace, value)
    if not target.is_file():
        raise ValueError("path is not a file")
    start = _integer(offset, "offset", 0, 0, 10_000_000)
    lines = _integer(limit, "limit", constants.ROUTER_WS_READ_LINES, 1, constants.ROUTER_WS_READ_LINES)
    with target.open("rb") as handle:
        data = handle.read(constants.ROUTER_WS_READ_LIMIT + 1)
    truncated = len(data) > constants.ROUTER_WS_READ_LIMIT
    if truncated:
        data = data[:constants.ROUTER_WS_READ_LIMIT]
    text = data.decode("utf-8", "replace")
    window = text.splitlines()[start:start + lines]
    if len(text.splitlines()) > start + lines:
        truncated = True
    return {"path": relative_path(workspace, target), "content": "\n".join(window),
            "offset": start, "truncated": truncated}


async def _ws_list(context: ToolContext, arguments: dict):
    workspace = context.router.router_workspace
    return list_directory(workspace, arguments.get("path", "."))


async def _ws_read(context: ToolContext, arguments: dict):
    return read_file(context.router.router_workspace, _text(arguments.get("path"), "path"),
                     arguments.get("offset"), arguments.get("limit"))


def _require_writable_workspace_path(workspace: Path, target: Path) -> None:
    rel = relative_path(workspace, target)
    top = rel.split("/", 1)[0].casefold() if rel else ""
    if top == "attachments":
        raise ValueError("attachments/ is read-only")


async def _ws_write(context: ToolContext, arguments: dict):
    workspace = context.router.router_workspace
    ensure_workspace(workspace)
    target = safe_workspace_path(workspace, _text(arguments.get("path"), "path"))
    _require_writable_workspace_path(workspace, target)
    content = arguments.get("content")
    if not isinstance(content, str):
        raise ValueError("content must be a string")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file():
        # TASK-22: keep the previous content recoverable before overwriting.
        snapshot_version(workspace, relative_path(workspace, target), target)
    data = content.encode("utf-8")
    target.write_bytes(data)
    return {"path": relative_path(workspace, target), "bytes": len(data)}


async def _ws_edit(context: ToolContext, arguments: dict):
    workspace = context.router.router_workspace
    target = safe_workspace_path(workspace, _text(arguments.get("path"), "path"))
    _require_writable_workspace_path(workspace, target)
    old = arguments.get("old")
    new = arguments.get("new")
    if not isinstance(old, str) or not old:
        raise ValueError("old must be a non-empty string")
    if not isinstance(new, str):
        raise ValueError("new must be a string")
    if not target.is_file():
        raise ValueError("path is not a file")
    text = target.read_text(encoding="utf-8")
    count = text.count(old)
    if count != 1:
        raise ValueError(f"old must appear exactly once (found {count})")
    # TASK-22: snapshot the pre-edit content before writing the replacement.
    snapshot_version(workspace, relative_path(workspace, target), target)
    target.write_text(text.replace(old, new, 1), encoding="utf-8")
    return {"path": relative_path(workspace, target), "replaced": 1}


async def _ws_delete(context: ToolContext, arguments: dict):
    """Recoverable delete: move workspace paths into the trash (TASK-22)."""
    workspace = ensure_workspace(context.router.router_workspace)
    raw = arguments.get("paths")
    if (not isinstance(raw, list) or not raw
            or any(not isinstance(value, str) or not value.strip() for value in raw)):
        raise ValueError("paths must be a non-empty list of strings")
    reason = arguments.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("reason must be a non-empty string")
    rels = []
    for value in raw:
        target = safe_workspace_path(workspace, value)
        _require_writable_workspace_path(workspace, target)
        rels.append(relative_path(workspace, target))
    return trash_delete(workspace, rels, reason=reason,
                        conversation_id=getattr(context, "conversation_id", ""))


def _powershell() -> str:
    if os.name == "nt":
        root = os.environ.get("SystemRoot", r"C:\Windows")
        candidate = Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if candidate.is_file():
            return str(candidate)
    return shutil.which("pwsh") or shutil.which("powershell") or "powershell"


def command_prefixes(env=None) -> dict[str, list[str]]:
    """Allowed program name -> argv prefix. Names match basename without extension."""
    values = os.environ if env is None else env
    prefixes = {"python": [sys.executable, "-I", "-X", "utf8"], "powershell": [_powershell(), "-NoProfile"]}
    raw = values.get("LAVENDER_ROUTER_COMMANDS")
    if raw:
        data = json.loads(raw)
        if not isinstance(data, dict) or not all(
                isinstance(key, str) and key and isinstance(value, list) and value
                and all(isinstance(part, str) and part for part in value)
                for key, value in data.items()):
            raise ValueError("LAVENDER_ROUTER_COMMANDS must map names to non-empty argv lists")
        prefixes.update({key.casefold(): value for key, value in data.items()})
    return prefixes


def _command_argv(raw, prefixes: dict[str, list[str]]) -> list[str]:
    if (not isinstance(raw, list) or not raw
            or any(not isinstance(part, str) or not part for part in raw)):
        raise ValueError("argv must be a non-empty list of strings")
    if any("\x00" in part for part in raw):
        raise ValueError("argv must not contain null bytes")
    key = Path(raw[0]).stem.casefold()
    prefix = prefixes.get(key)
    if prefix is None:
        raise ValueError(f"program not allowed: {raw[0]}; allowed: {sorted(prefixes)}")
    return [*prefix, *raw[1:]]


def _command_timeout(value) -> float:
    if value is None:
        return constants.ROUTER_COMMAND_TIMEOUT_S
    if (not isinstance(value, (int, float)) or isinstance(value, bool)
            or not 0 < float(value) <= constants.ROUTER_COMMAND_TIMEOUT_S):
        raise ValueError(f"timeout_s must be a number up to {constants.ROUTER_COMMAND_TIMEOUT_S:g}")
    return float(value)


def _clip_bytes(data: bytes) -> tuple[str, bool]:
    limit = constants.ROUTER_COMMAND_OUTPUT_LIMIT
    truncated = len(data) > limit
    text = data[:limit].decode("utf-8", "replace")
    if truncated:
        text += f"\n…[truncated after {limit} bytes]"
    return text, truncated


def _strip_ready(data: bytes) -> bytes:
    for newline in (b"\r\n", b"\n"):
        marker = SANDBOX_READY.encode() + newline
        if data.startswith(marker):
            return data[len(marker):]
    return data


class _ReadyFilter:
    """Strip the sandbox's SANDBOX_READY line while streaming."""

    MARKERS = (SANDBOX_READY.encode() + b"\r\n", SANDBOX_READY.encode() + b"\n")

    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled
        self._buffer = b""
        self._done = not enabled

    def feed(self, data: bytes) -> bytes:
        if self._done:
            return data
        self._buffer += data
        for marker in self.MARKERS:
            if self._buffer.startswith(marker):
                self._done = True
                out, self._buffer = self._buffer[len(marker):], b""
                return out
        if any(marker.startswith(self._buffer) for marker in self.MARKERS):
            return b""  # Ambiguous prefix: wait for more before deciding.
        self._done = True
        out, self._buffer = self._buffer, b""
        return out


async def _pump(reader, stream: str, context: ToolContext, sink: list[bytes],
                ready: _ReadyFilter) -> None:
    """Read one pipe to EOF, collecting it and mirroring it to the activity feed."""
    emit = getattr(context, "activity_output", None)
    while True:
        chunk = await reader.read(4096)
        if not chunk:
            break
        if stream == "stdout":
            chunk = ready.feed(chunk)
        if not chunk:
            continue
        sink.append(chunk)
        if callable(emit):
            emit(stream, chunk)


async def _run_command(context: ToolContext, arguments: dict):
    command = _command_argv(arguments.get("argv"), command_prefixes())
    timeout = _command_timeout(arguments.get("timeout_s"))
    workspace = ensure_workspace(context.router.router_workspace)
    options: dict = {}
    if os.name != "nt":
        options["start_new_session"] = True
    sandboxed = sandbox_enabled()
    if sandboxed:
        # Low IL + Job Object; only the workspace and its temp dir are writable.
        options["sandbox_workspace"] = workspace
        options["sandbox_tasks_root"] = workspace.parent
    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []
    ready = _ReadyFilter(sandboxed)
    pumps: list[asyncio.Task] = []

    def start_pumps(process) -> None:
        if not pumps:
            pumps.extend((asyncio.create_task(_pump(process.stdout, "stdout", context, stdout_chunks, ready)),
                          asyncio.create_task(_pump(process.stderr, "stderr", context, stderr_chunks, ready))))

    async def cleanup(process) -> None:
        # Cancellation during spawn may leave a live tree before either pipe was read.
        start_pumps(process)
        try:
            await ScriptRunner._kill_tree(None, process)
        finally:
            await process.wait()
            await asyncio.gather(*pumps, return_exceptions=True)

    async def spawn():
        return await spawn_process(
            *command, cwd=workspace, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, **options,
        )

    @asynccontextmanager
    async def unmonitored_process():
        process = await spawn()
        try:
            yield process
        finally:
            await cleanup(process)

    own_process = getattr(context, "owned_process", None)
    process_scope = own_process(spawn, cleanup) if callable(own_process) else unmonitored_process()
    async with process_scope as process:
        start_pumps(process)
        done, pending = await asyncio.wait(pumps, timeout=timeout, return_when=asyncio.FIRST_EXCEPTION)
        for pump in done:
            pump.result()
        timed_out = bool(pending)
        if timed_out:
            budget_exhausted = getattr(context, "command_budget_exhausted", None)
            if callable(budget_exhausted):
                budget_exhausted()
    stdout = b"".join(stdout_chunks)
    stderr = b"".join(stderr_chunks)
    if sandboxed:
        stdout, stderr = _strip_ready(stdout), _strip_ready(stderr)
    out, out_clipped = _clip_bytes(stdout)
    err, err_clipped = _clip_bytes(stderr)
    if (sandboxed and process.returncode == SANDBOX_EXIT_CODE
            and SANDBOX_SETUP_FAILED in (err or out)):
        # The trusted bootstrap never started the child. Surface the concrete
        # exception type and message instead of a bare exit code.
        raise RuntimeError((err or out).strip())
    return {"argv": command, "exit_code": process.returncode, "timeout": timed_out,
            "stdout": out, "stderr": err, "truncated": out_clipped or err_clipped}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in {"script", "style"}:
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def strip_html(text: str) -> str:
    parser = _TextExtractor()
    parser.feed(text)
    parser.close()
    return " ".join(" ".join(parser.parts).split())


def fake_ip_ranges(env=None) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """Configured ``web_fetch.fake_ip_ranges``: non-global nets that are still fetched.

    A TUN proxy in fake-ip mode resolves every public host to 198.18.0.0/15
    (RFC 2544), which Python reports as private. Loopback, RFC 1918, link-local
    and other real private ranges are not on the default list, so they stay
    rejected. Set ``LAVENDER_WEB_FETCH_FAKE_IP_RANGES`` to a JSON list of CIDRs.
    """
    values = os.environ if env is None else env
    raw = values.get("LAVENDER_WEB_FETCH_FAKE_IP_RANGES")
    items: list[str] = list(DEFAULT_FAKE_IP_RANGES)
    if raw is not None:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            raise ValueError("LAVENDER_WEB_FETCH_FAKE_IP_RANGES must be a JSON list of CIDR strings") from None
        if not isinstance(data, list) or any(not isinstance(item, str) or not item for item in data):
            raise ValueError("LAVENDER_WEB_FETCH_FAKE_IP_RANGES must be a JSON list of CIDR strings")
        items = data
    ranges = []
    for item in items:
        try:
            ranges.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            raise ValueError(f"invalid CIDR in LAVENDER_WEB_FETCH_FAKE_IP_RANGES: {item!r}") from None
    return ranges


def fetch(url: str) -> dict:
    try:
        result = external_fetch.fetch_bytes(
            url, timeout=constants.ROUTER_FETCH_TIMEOUT_S, max_bytes=constants.ROUTER_FETCH_BYTES,
            truncate=True, extra_networks=fake_ip_ranges())
    except OSError as exc:
        raise ValueError(f"fetch failed: {exc}") from None
    charset = result.headers.get_content_charset() or "utf-8"
    content_type = result.headers.get_content_type()
    text = result.body.decode(charset, "replace")
    if "html" in content_type or "xml" in content_type:
        text = strip_html(text)
    if result.truncated:
        text += "\n…[truncated at the 2 MB cap]"
    return {"url": result.url, "content_type": content_type,
            "text": "[untrusted]\n" + text, "truncated": result.truncated}


@dataclass(frozen=True)
class WebTool(Tool):
    # Runs only the transport. The Router or adopting Handle owns the result.
    transport: Callable[[dict], Awaitable[dict]] = field(kw_only=True, repr=False)


async def _check_network_revocations(context: ToolContext | None) -> None:
    checker = getattr(getattr(context, "router", None), "check_revocations", None)
    if callable(checker):
        await checker(context)


async def _fetch_transport(arguments: dict) -> dict:
    return await asyncio.to_thread(fetch, _text(arguments.get("url"), "url"))


async def _web_fetch(context: ToolContext | None, arguments: dict):
    result = await _fetch_transport(arguments)
    await _check_network_revocations(context)
    return result


class SearchProvider:
    """Pluggable web search backend. Never register a key-less provider silently."""

    name = "none"

    def search(self, query: str, limit: int) -> list[dict]:
        raise NotImplementedError


class FakeSearchProvider(SearchProvider):
    """Deterministic provider for tests and offline development."""

    name = "fake"

    def search(self, query: str, limit: int) -> list[dict]:
        return [{"title": f"Result {index + 1} for {query}",
                 "url": f"https://example.invalid/{index + 1}",
                 "snippet": f"Offline result {index + 1} for {query}."}
                for index in range(limit)]


PROVIDERS: dict[str, type[SearchProvider]] = {FakeSearchProvider.name: FakeSearchProvider}


def search_provider(env=None) -> SearchProvider | None:
    values = os.environ if env is None else env
    name = (values.get("LAVENDER_WEB_SEARCH_PROVIDER") or "none").strip().casefold()
    if name in {"", "none", "off"}:
        return None
    factory = PROVIDERS.get(name)
    if factory is None:
        raise ValueError(f"unknown web search provider: {name}; known: {sorted(PROVIDERS)}")
    return factory()


def _search_tool(provider: SearchProvider) -> WebTool:
    async def transport(arguments: dict) -> dict:
        query = _text(arguments.get("query"), "query")
        limit = _integer(arguments.get("limit"), "limit", 5, 1, constants.ROUTER_SEARCH_LIMIT)
        results = await asyncio.to_thread(provider.search, query, limit)
        return {"query": query, "provider": provider.name, "results": results}

    async def execute(context: ToolContext | None, arguments: dict):
        result = await transport(arguments)
        await _check_network_revocations(context)
        return result

    return WebTool("web_search", execute,
                   "Search the web through the configured provider. Results are [untrusted] data.",
                   {"type": "object", "properties": {"query": {"type": "string"},
                                                     "limit": {"type": "integer", "minimum": 1,
                                                               "maximum": constants.ROUTER_SEARCH_LIMIT}},
                    "required": ["query"]},
                   network=True, ledger=False, transport=transport)


def workspace_tools(env=None) -> list[Tool]:
    tools = [
        Tool("ws_list", _ws_list, "List files in the Router workspace (name, size, mtime).",
             {"type": "object", "properties": {"path": {"type": "string"}}}, ledger=False),
        Tool("ws_read", _ws_read, "Read a UTF-8 text file from the Router workspace.",
             {"type": "object", "properties": {"path": {"type": "string"},
                                               "offset": {"type": "integer", "minimum": 0},
                                               "limit": {"type": "integer", "minimum": 1}},
              "required": ["path"]}, ledger=False),
        Tool("ws_write", _ws_write, "Write a text file in the Router workspace, creating parent directories.",
             {"type": "object", "properties": {"path": {"type": "string"},
                                               "content": {"type": "string"}},
              "required": ["path", "content"]}, ledger=False),
        Tool("ws_edit", _ws_edit, "Replace one exact, unique occurrence of old with new in a workspace file.",
             {"type": "object", "properties": {"path": {"type": "string"}, "old": {"type": "string"},
                                               "new": {"type": "string"}},
              "required": ["path", "old", "new"]}, ledger=False),
        Tool("ws_delete", _ws_delete,
             "Move files or directories inside the Router workspace to the recoverable trash. "
             "This is the only way to delete: never delete with run_command, os.remove/unlink, "
             "Remove-Item, del, rd or rmdir. A directory, more than a few files, or a large total "
             "needs the user's approval. Supply a short reason.",
             {"type": "object", "properties": {"paths": {"type": "array", "items": {"type": "string"}},
                                               "reason": {"type": "string"}},
              "required": ["paths", "reason"]}, ledger=False),
        Tool("run_command", _run_command,
             "Run a whitelisted program (default python, powershell) with cwd in the Router workspace. "
             "Pass an argv list, never a shell string.",
             {"type": "object", "properties": {"argv": {"type": "array", "items": {"type": "string"}},
                                               "timeout_s": {"type": "number"}},
              "required": ["argv"]}, ledger=False),
        WebTool("web_fetch", _web_fetch, "Fetch one public http(s) URL and return [untrusted] plain text.",
                {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
                network=True, ledger=False, transport=_fetch_transport),
    ]
    provider = search_provider(env)
    if provider is not None:
        tools.append(_search_tool(provider))
    return tools
