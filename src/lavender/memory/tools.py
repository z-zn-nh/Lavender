"""Router fast tools for the read-only memory levels."""

from __future__ import annotations

from lavender.router.tools import Tool, ToolContext


async def _search_archive(context: ToolContext, arguments: dict):
    query = arguments.get("query")
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string")
    limit = arguments.get("limit", 10)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 20:
        raise ValueError("limit must be an integer from 1 to 20")
    return context.router.repo.search_archive(query, conversation_id=None, limit=limit)


async def _read_topic(context: ToolContext, arguments: dict):
    name = arguments.get("name")
    try:
        return {"name": name, "content": context.router.memory.topic(name)}
    except KeyError as exc:
        raise ValueError(str(exc.args[0])) from None


def memory_tools() -> list[Tool]:
    return [
        Tool("search_archive", _search_archive,
             "Search the chat archive (user messages and replies). Returns snippets with ids.",
             {"type": "object", "properties": {"query": {"type": "string"},
                                               "limit": {"type": "integer", "minimum": 1, "maximum": 20}},
              "required": ["query"]}),
        Tool("read_topic", _read_topic,
             "Read one long-term memory topic file by name (see INDEX).",
             {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}),
    ]
