"""Report suspected mojibake in task goals and result summaries from an offline SQLite copy."""

from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3


HAN = re.compile(r"[\u3400-\u9fff]")
PRIVATE_USE = re.compile(r"[\ue000-\uf8ff]")
LATIN_MOJIBAKE = re.compile(r"[\u00c0-\u00ff][\u0080-\u00bf\u0152-\u017e\u2000-\u2122]{2}")


def suspect(text: str) -> str | None:
    if "\ufffd" in text:
        return "replacement-character"
    for chunk in text.split():
        for codec, signature in (("cp1252", LATIN_MOJIBAKE), ("latin-1", LATIN_MOJIBAKE),
                                 ("gbk", PRIVATE_USE), ("gb18030", PRIVATE_USE)):
            if not signature.search(chunk):
                continue
            try:
                decoded = chunk.encode(codec).decode("utf-8")
            except UnicodeError:
                continue
            if decoded != chunk and HAN.search(decoded):
                return f"possible-utf8-as-{codec}"
    return None


def scan(path: Path):
    snapshot = path.resolve(strict=True)
    live = Path(__file__).resolve().parents[1] / "core.db"
    if (snapshot == live or not snapshot.is_file() or snapshot.stat().st_nlink != 1
            or any(Path(str(snapshot) + suffix).exists() for suffix in ("-wal", "-shm", "-journal"))):
        raise ValueError("Use a standalone, consistent offline snapshot, not the live database or a linked copy")
    with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only = ON")
        db.execute("PRAGMA trusted_schema = OFF")
        for table, field, query in (
            ("tasks", "goal", "SELECT id, id, goal FROM tasks ORDER BY id"),
            ("results", "summary", "SELECT id, task_id, summary FROM results ORDER BY id"),
        ):
            for record_id, task_id, text in db.execute(query):
                reason = suspect(text)
                if reason is not None:
                    yield {"table": table, "field": field, "id": record_id,
                           "task_id": task_id, "reason": reason}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path, help="consistent standalone SQLite backup, not a live file copy")
    args = parser.parse_args()
    try:
        for finding in scan(args.snapshot):
            print(json.dumps(finding))
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"Cannot scan snapshot: {exc}\n")


if __name__ == "__main__":
    main()
