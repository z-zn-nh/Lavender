"""Filesystem-only availability checks for user-facing thread runtimes."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import threading
import time

from lavender.tasks.thread_backends import CLAUDE, CODEX
from lavender.worker import codex_app_server

PI = "pi_rpc"
RUNTIME_LABELS = {PI: "Pi", CODEX: "Codex", CLAUDE: "Claude"}
_PACKAGE_NAMES = {
    PI: "@mariozechner/pi-coding-agent",
    CODEX: "@openai/codex",
    CLAUDE: "@anthropic-ai/claude-code",
}
_CACHE_TTL_S = 30.0
_PROBE_TIMEOUT_S = 1.5
_CACHE: dict[tuple[str, str, str | None], tuple[float, dict]] = {}
_CACHE_LOCK = threading.Lock()


def _configured_executable(adapter: str) -> str | None:
    variable = "LAVENDER_PI_RPC_ARGV" if adapter == PI else None
    if variable is None or not os.environ.get(variable):
        return None
    try:
        argv = json.loads(os.environ[variable])
    except (TypeError, ValueError):
        return ""
    return argv[0] if isinstance(argv, list) and argv and isinstance(argv[0], str) else ""


def _resolve(executable: str) -> str | None:
    if not executable:
        return None
    found = shutil.which(executable)
    if found:
        return found
    return os.path.abspath(executable) if os.path.isfile(executable) else None


def _version(adapter: str, executable: str) -> str | None:
    """Read the installed npm package manifest; never execute a CLI or contact a service."""
    path = Path(executable)
    package_name = _PACKAGE_NAMES[adapter]
    candidates: list[Path] = []
    for parent in (path.parent, *list(path.parents)[:6]):
        candidates.extend((parent / "package.json", parent / "node_modules" / package_name / "package.json"))
    for manifest in dict.fromkeys(candidates):
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            continue
        if data.get("name") == package_name and isinstance(data.get("version"), str):
            return data["version"][:120]
    return None


def _probe(adapter: str) -> dict:
    configured = _configured_executable(adapter)
    executable_name = configured if configured is not None else {PI: "pi", CODEX: "codex", CLAUDE: "claude"}[adapter]
    if adapter == CODEX:
        try:
            executable = codex_app_server.executable()
        except (OSError, ValueError):
            executable = None
    else:
        executable = _resolve(executable_name)
    if not executable:
        reason = ("运行时 CLI 配置无效。" if configured is not None else
                  f"未找到 {RUNTIME_LABELS[adapter]} CLI，请安装并加入 PATH。")
        return {"adapter": adapter, "label": RUNTIME_LABELS[adapter], "available": False,
                "version": None, "reason": reason}
    version = _version(adapter, executable)
    return {"adapter": adapter, "label": RUNTIME_LABELS[adapter], "available": True,
            "version": version, "reason": None if version else "CLI 已找到；未能从本地安装元数据读取版本。"}


def probe_runtime(adapter: str) -> dict:
    if adapter not in RUNTIME_LABELS:
        raise ValueError("Unsupported thread runtime")
    key = (adapter, os.environ.get("PATH", ""), _configured_executable(adapter))
    now = time.monotonic()
    with _CACHE_LOCK:
        cached = _CACHE.get(key)
        if cached and now - cached[0] < _CACHE_TTL_S:
            return dict(cached[1])
    result = _probe(adapter)
    with _CACHE_LOCK:
        _CACHE[key] = (time.monotonic(), result)
        expired = [entry for entry, value in _CACHE.items() if time.monotonic() - value[0] >= _CACHE_TTL_S]
        for entry in expired:
            _CACHE.pop(entry, None)
    return dict(result)


def _probe_bounded(adapters: list[str]) -> list[dict]:
    results: dict[str, dict] = {}
    result_lock = threading.Lock()

    def run(adapter: str) -> None:
        try:
            result = probe_runtime(adapter)
        except Exception:
            result = {"adapter": adapter, "label": RUNTIME_LABELS[adapter], "available": False,
                      "version": None, "reason": "本地运行时探测失败。"}
        with result_lock:
            results[adapter] = result

    threads = [threading.Thread(target=run, args=(adapter,), daemon=True) for adapter in adapters]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + _PROBE_TIMEOUT_S
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    return [results.get(adapter, {
        "adapter": adapter, "label": RUNTIME_LABELS[adapter], "available": False,
        "version": None, "reason": "本地运行时探测超时。",
    }) for adapter in adapters]


def probe_runtimes() -> list[dict]:
    return _probe_bounded(list(RUNTIME_LABELS))


def clear_probe_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def runtime_available(adapter: str) -> bool:
    if adapter not in RUNTIME_LABELS:
        return False
    return _probe_bounded([adapter])[0]["available"]
