"""Static, trusted Router plugin registrations. Selection never imports or installs code."""

from collections.abc import Iterable
from dataclasses import dataclass
import re

from .tools import Tool

LOAD_PLUGIN = "load_plugin"
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,64}")


@dataclass(frozen=True)
class RouterPlugin:
    plugin_id: str
    summary: str
    tools: tuple[Tool, ...]


class PluginRegistry:
    def __init__(self, plugins: Iterable[RouterPlugin], *, reserved_names: set[str]) -> None:
        self._plugins: dict[str, tuple[Tool, ...]] = {}
        self._owners: dict[str, str] = {}
        index = {}
        for plugin in plugins:
            name = plugin.plugin_id
            summary = " ".join(plugin.summary.split())
            if not _IDENTIFIER.fullmatch(name) or name in self._plugins:
                raise ValueError(f"Invalid or duplicate Router plugin ID: {name!r}")
            if not summary or len(summary) > 120 or not plugin.tools:
                raise ValueError(f"Router plugin {name!r} needs a short summary and at least one tool")
            self._plugins[name] = tuple(sorted(plugin.tools, key=lambda tool: tool.name))
            index[name] = f"{name}: {summary}"
            for tool in plugin.tools:
                if (not _IDENTIFIER.fullmatch(tool.name) or tool.name in reserved_names
                        or tool.name in self._owners):
                    raise ValueError(f"Invalid or duplicate Router plugin tool: {tool.name!r}")
                self._owners[tool.name] = name
        self.index = tuple(index[name] for name in sorted(index))

    def select(self, plugin_id: object) -> tuple[Tool, ...]:
        tools = self._plugins.get(plugin_id) if isinstance(plugin_id, str) else None
        if tools is None:
            raise ValueError("Unknown Router plugin")
        return tools

    def active_tools(self, loaded: set[str]) -> Iterable[Tool]:
        for name in sorted(loaded):
            yield from self._plugins[name]

    def owner(self, tool_name: str) -> str | None:
        return self._owners.get(tool_name)

    def registered_tool(self, tool_name: str) -> Tool | None:
        """Lookup for a verified continuation, not an action-phase allowlist."""
        owner = self.owner(tool_name)
        if owner is not None:
            return next(tool for tool in self._plugins[owner] if tool.name == tool_name)
        return None


def load_plugin_tool(registry: PluginRegistry) -> Tool:
    async def select(context, arguments):
        if set(arguments) != {"plugin_id"}:
            raise ValueError("Expected only plugin_id")
        plugin_id = arguments["plugin_id"]
        tools = registry.select(plugin_id)
        context.turn.loaded_plugins.add(plugin_id)
        return {"loaded": plugin_id, "tools": [tool.name for tool in tools]}

    return Tool(LOAD_PLUGIN, select,
                "Load one listed plugin's tool definitions for the rest of this turn. "
                "Call its tools only after they appear in the next request. Loading grants no permissions.",
                {"type": "object", "properties": {"plugin_id": {"type": "string"}},
                 "required": ["plugin_id"], "additionalProperties": False}, ledger=False)
