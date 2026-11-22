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
    repo = context.router.repo
    target = repo.resolve_memory_alias(context.conversation_id, query, "query")
    if target is not None:
        return repo.search_archive(target, conversation_id=context.conversation_id, limit=limit)
    return repo.search_archive(query, conversation_id=None, limit=limit)


async def _read_topic(context: ToolContext, arguments: dict):
    name = arguments.get("name")
    if isinstance(name, str):
        target = context.router.repo.resolve_memory_alias(context.conversation_id, name, "topic")
        if target is not None:
            name = target
    try:
        return {"name": name, "content": context.router.memory.topic(name)}
    except KeyError as exc:
        raise ValueError(str(exc.args[0])) from None


def memory_tools() -> list[Tool]:
    return [
        Tool("search_archive", _search_archive,
             "Search the chat archive by literal text or exact conversation alias. Returns snippets with ids.",
             {"type": "object", "properties": {"query": {"type": "string"},
                                               "limit": {"type": "integer", "minimum": 1, "maximum": 20}},
              "required": ["query"]}),
        Tool("read_topic", _read_topic,
             "Read one long-term memory topic file by name (see INDEX) or exact conversation alias.",
             {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}),
    ]


def main(argv: list[str] | None = None) -> None:
    """Offline admin command; never registered as a tool or request handler."""
    import argparse
    from contextlib import closing
    from pathlib import Path

    from lavender.db import Repository

    parser = argparse.ArgumentParser(description="Manage memory aliases locally with the Lavender core stopped.")
    parser.add_argument("--db", type=Path, required=True, help="Absolute path to an existing core database")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add")
    remove = commands.add_parser("remove")
    for command in (add, remove):
        command.add_argument("conversation_id")
        command.add_argument("alias")
    add.add_argument("target_kind", choices=("topic", "query"))
    add.add_argument("target")
    args = parser.parse_args(argv)
    if not args.db.is_absolute() or not args.db.is_file():
        parser.error("--db must be the absolute path to an existing core database")
    try:
        with closing(Repository(args.db)) as repo:
            if args.command == "add":
                repo.add_memory_alias(args.conversation_id, args.alias, args.target_kind, args.target)
            else:
                repo.remove_memory_alias(args.conversation_id, args.alias)
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
