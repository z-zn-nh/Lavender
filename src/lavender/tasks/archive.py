"""TASK-28 A: archive finished Tasks without deleting any record."""

from __future__ import annotations

from datetime import datetime, timedelta

from lavender.db import Repository
from lavender.models import Result, Task

# A finished Task whose last result/event is at least this old is archived even
# when the user never opened it.
ARCHIVE_AFTER = timedelta(hours=24)
# Failed and waiting_user Tasks are never archived automatically.
ARCHIVABLE_STATUSES = {"completed", "cancelled"}


def _last_activity(repo: Repository, task: Task) -> datetime:
    """Newest of: the Task's creation, its results, and its ledger events."""
    stamps = [task.created_at]
    stamps.extend(result.created_at for result in repo.list(Result, task_id=task.id))
    row = repo.connection.execute(
        "SELECT MAX(created_at) FROM events WHERE conversation_id = ? AND ("
        "json_extract(payload, '$.task_id') = ? OR json_extract(payload, '$.id') = ?)",
        (task.conversation_id, task.id, task.id),
    ).fetchone()
    if row is not None and row[0]:
        stamps.append(datetime.fromisoformat(row[0]))
    return max(stamps)


def archive_due(repo: Repository, now: datetime) -> list[str]:
    """Archive completed/cancelled Tasks that are viewed or quiet for 24 hours.

    Deterministic in ``now``; writes only ``archived_at`` through the repository
    and returns the ids archived by this call. Already-archived Tasks are kept.
    """
    archived: list[str] = []
    for task in repo.list(Task):
        if (task.status not in ARCHIVABLE_STATUSES
                or task.archived_at is not None
                or task.unarchived_at is not None):
            continue
        if task.viewed_at is None and now - _last_activity(repo, task) < ARCHIVE_AFTER:
            continue
        repo.update_task(task.id, archived_at=now)
        archived.append(task.id)
    return archived
