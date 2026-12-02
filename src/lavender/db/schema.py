"""Ordered, transactional SQLite migrations. Never edit an applied migration."""

import json
import os
import re
import sqlite3
from pathlib import Path

# CJK unified and compatibility ideographs, including supplementary planes,
# plus ideographic zero. Punctuation, radicals and kana do not form postings.
_HAN = (
    r"[\u3007\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFA6D\uFA70-\uFAD9"
    r"\U00020000-\U0002A6DF\U0002A700-\U0002B739\U0002B740-\U0002B81D"
    r"\U0002B820-\U0002CEA1\U0002CEB0-\U0002EBE0\U0002EBF0-\U0002EE5D"
    r"\U0002F800-\U0002FA1D\U00030000-\U0003134A\U00031350-\U00033479]"
)
_HAN_PAIR = re.compile(_HAN + "{2}")
_HAN_RUN = re.compile(_HAN + "{2,}")


def is_han_bigram(text: str) -> bool:
    return _HAN_PAIR.fullmatch(text) is not None


def normalize_folder_root(value: str | Path) -> str:
    """Canonical key for a directory explicitly registered by the local operator."""
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("Folder root must be absolute")
    resolved = path.resolve(strict=True)
    if not resolved.is_dir():
        raise ValueError("Folder root must be a directory")
    return os.path.normcase(str(resolved))


def _archive_han_bigrams(text: str | None) -> str:
    terms: set[str] = set()
    if isinstance(text, str):
        # SQLite LIKE stops at NUL; preserve the legacy search's match boundary.
        for match in _HAN_RUN.finditer(text.partition("\0")[0]):
            run = match[0]
            terms.update(run[i:i + 2] for i in range(len(run) - 1))
    return json.dumps(sorted(terms), ensure_ascii=False)


MIGRATIONS = [
    """
CREATE TABLE events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    trust TEXT NOT NULL CHECK (trust IN ('user_typed', 'core', 'untrusted')),
    payload TEXT NOT NULL CHECK (json_valid(payload)),
    created_at TEXT NOT NULL
);
CREATE INDEX events_conversation ON events(conversation_id, id);
CREATE TRIGGER events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
CREATE TRIGGER events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;

CREATE TABLE tasks (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    goal TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('script', 'single_step', 'multi_step')),
    status TEXT NOT NULL CHECK (status IN ('open', 'running', 'waiting_user', 'completed', 'failed', 'cancelled')),
    one_shot INTEGER NOT NULL CHECK (one_shot IN (0, 1))
);
CREATE TABLE briefs (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    version INTEGER NOT NULL CHECK (version >= 1),
    goal TEXT NOT NULL,
    verify TEXT NOT NULL CHECK (json_valid(verify)),
    permissions TEXT NOT NULL CHECK (json_valid(permissions)),
    budget TEXT NOT NULL CHECK (json_valid(budget)),
    context TEXT NOT NULL CHECK (json_valid(context)),
    UNIQUE(task_id, version),
    UNIQUE(id, task_id)
);
CREATE TRIGGER briefs_no_update BEFORE UPDATE ON briefs
BEGIN SELECT RAISE(ABORT, 'brief versions are immutable'); END;
CREATE TRIGGER briefs_no_delete BEFORE DELETE ON briefs
BEGIN SELECT RAISE(ABORT, 'brief versions are immutable'); END;
CREATE TABLE runs (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    brief_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'delivered', 'stuck', 'failed', 'cancelled')),
    lease_until TEXT,
    usage TEXT NOT NULL CHECK (json_valid(usage)),
    snapshot_ref TEXT,
    retry_count INTEGER NOT NULL CHECK (retry_count >= 0),
    FOREIGN KEY(brief_id, task_id) REFERENCES briefs(id, task_id),
    UNIQUE(id, task_id)
);
CREATE TABLE handles (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    arguments TEXT NOT NULL CHECK (json_valid(arguments)),
    message_ids TEXT NOT NULL CHECK (json_valid(message_ids)),
    resource_keys TEXT NOT NULL CHECK (json_valid(resource_keys)),
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'completed', 'failed', 'cancelled')),
    result TEXT NOT NULL CHECK (json_valid(result)),
    error TEXT,
    finished_at TEXT
);
CREATE INDEX handles_active ON handles(status, created_at);
CREATE TABLE approvals (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    arguments TEXT NOT NULL CHECK (json_valid(arguments)),
    action_tiers TEXT NOT NULL CHECK (json_valid(action_tiers)),
    message_ids TEXT NOT NULL CHECK (json_valid(message_ids)),
    handle_id TEXT REFERENCES handles(id),
    status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'denied'))
);
CREATE TABLE side_effects (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    run_id TEXT REFERENCES runs(id),
    handle_id TEXT REFERENCES handles(id),
    action TEXT NOT NULL,
    resource_key TEXT NOT NULL,
    details TEXT NOT NULL CHECK (json_valid(details))
);
CREATE TABLE results (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    run_id TEXT,
    summary TEXT NOT NULL CHECK (length(summary) <= 4000),
    artifacts TEXT NOT NULL CHECK (json_valid(artifacts)),
    FOREIGN KEY(run_id, task_id) REFERENCES runs(id, task_id)
);
CREATE TABLE messages (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    content TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('open', 'waiting_handle', 'waiting_user', 'answered')),
    covered_by INTEGER REFERENCES events(id),
    waiting_handle_id TEXT REFERENCES handles(id),
    classification TEXT CHECK (classification IN ('new_work', 'question', 'correction', 'revoke', 'ambiguous')),
    target_handle_id TEXT REFERENCES handles(id),
    revoke_scope TEXT,
    CHECK ((state = 'waiting_handle') = (waiting_handle_id IS NOT NULL)),
    CHECK (state NOT IN ('answered', 'waiting_user') OR covered_by IS NOT NULL)
);
CREATE INDEX messages_pending ON messages(conversation_id, state, created_at);
""",
    """
CREATE TABLE schedules (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id),
    next_fire_at TEXT,
    last_fire_at TEXT,
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1))
);
""",
    """
ALTER TABLE briefs ADD COLUMN created_by TEXT NOT NULL DEFAULT 'core'
    CHECK (created_by IN ('user_typed', 'core', 'untrusted'));
ALTER TABLE briefs ADD COLUMN reason TEXT;
ALTER TABLE briefs ADD COLUMN parent_version INTEGER;

CREATE TABLE feedback (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    text TEXT NOT NULL,
    trust TEXT NOT NULL CHECK (trust IN ('user_typed', 'core', 'untrusted')),
    mode TEXT NOT NULL CHECK (mode IN ('next_run', 'immediate')),
    consumed_by_run_id TEXT REFERENCES runs(id),
    goal TEXT,
    verify TEXT CHECK (verify IS NULL OR json_valid(verify)),
    budget TEXT CHECK (budget IS NULL OR json_valid(budget))
);
CREATE INDEX feedback_pending ON feedback(task_id, consumed_by_run_id, created_at);
""",
    """
CREATE VIRTUAL TABLE archive_fts USING fts5(
    text,
    conversation_id UNINDEXED,
    source UNINDEXED,
    ref_id UNINDEXED,
    created_at UNINDEXED,
    tokenize = 'trigram'
);
CREATE TRIGGER archive_message AFTER INSERT ON events
WHEN NEW.kind = 'message.received'
BEGIN
    INSERT INTO archive_fts(text, conversation_id, source, ref_id, created_at)
    VALUES (json_extract(NEW.payload, '$.message.content'), NEW.conversation_id, 'message',
            json_extract(NEW.payload, '$.message.id'), NEW.created_at);
END;
CREATE TRIGGER archive_reply AFTER INSERT ON events
WHEN NEW.kind = 'reply.created'
BEGIN
    INSERT INTO archive_fts(text, conversation_id, source, ref_id, created_at)
    VALUES (json_extract(NEW.payload, '$.text'), NEW.conversation_id, 'reply',
            CAST(NEW.id AS TEXT), NEW.created_at);
END;
INSERT INTO archive_fts(text, conversation_id, source, ref_id, created_at)
SELECT json_extract(payload, '$.message.content'), conversation_id, 'message',
       json_extract(payload, '$.message.id'), created_at
FROM events WHERE kind = 'message.received' ORDER BY id;
INSERT INTO archive_fts(text, conversation_id, source, ref_id, created_at)
SELECT json_extract(payload, '$.text'), conversation_id, 'reply', CAST(id AS TEXT), created_at
FROM events WHERE kind = 'reply.created' ORDER BY id;

CREATE TABLE epoch_summaries (
    id TEXT PRIMARY KEY,
    conversation_id TEXT NOT NULL,
    epoch INTEGER NOT NULL CHECK (epoch >= 1),
    first_event_id INTEGER NOT NULL REFERENCES events(id),
    last_event_id INTEGER NOT NULL REFERENCES events(id),
    summary TEXT NOT NULL CHECK (length(summary) <= 4000),
    created_at TEXT NOT NULL,
    digested_at TEXT,
    CHECK (first_event_id <= last_event_id),
    UNIQUE(conversation_id, epoch)
);
CREATE TRIGGER epoch_summaries_no_update BEFORE UPDATE ON epoch_summaries
WHEN NEW.id IS NOT OLD.id OR NEW.conversation_id IS NOT OLD.conversation_id
    OR NEW.epoch IS NOT OLD.epoch OR NEW.first_event_id IS NOT OLD.first_event_id
    OR NEW.last_event_id IS NOT OLD.last_event_id OR NEW.summary IS NOT OLD.summary
    OR NEW.created_at IS NOT OLD.created_at
BEGIN SELECT RAISE(ABORT, 'epoch summaries are immutable except digested_at'); END;
CREATE TRIGGER epoch_summaries_no_delete BEFORE DELETE ON epoch_summaries
BEGIN SELECT RAISE(ABORT, 'epoch summaries are immutable'); END;
""",
    """
ALTER TABLE tasks ADD COLUMN parent_task_id TEXT REFERENCES tasks(id);
ALTER TABLE tasks ADD COLUMN step_id TEXT;
CREATE UNIQUE INDEX tasks_parent_step ON tasks(parent_task_id, step_id)
    WHERE parent_task_id IS NOT NULL;
""",
    """
ALTER TABLE approvals ADD COLUMN task_id TEXT REFERENCES tasks(id);
UPDATE approvals SET task_id = json_extract(arguments, '$.task_id')
    WHERE json_extract(arguments, '$.task_id') IN (SELECT id FROM tasks);
CREATE INDEX approvals_task ON approvals(task_id, status);
""",
    """
UPDATE approvals SET task_id = NULL
WHERE task_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM tasks WHERE tasks.id = approvals.task_id
    AND tasks.conversation_id = approvals.conversation_id
);
CREATE TRIGGER approvals_owner_insert BEFORE INSERT ON approvals
WHEN NEW.task_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM tasks WHERE id = NEW.task_id AND conversation_id = NEW.conversation_id
)
BEGIN SELECT RAISE(ABORT, 'approval conversation mismatch'); END;
CREATE TRIGGER approvals_owner_update BEFORE UPDATE ON approvals
WHEN NEW.task_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM tasks WHERE id = NEW.task_id AND conversation_id = NEW.conversation_id
)
BEGIN SELECT RAISE(ABORT, 'approval conversation mismatch'); END;
""",
    """
INSERT INTO events(conversation_id, kind, trust, payload, created_at)
SELECT a.conversation_id, 'approval.reassigned', e.trust,
       json_set(e.payload, '$.task_id', NULL, '$.status', a.status),
       strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
FROM approvals AS a JOIN events AS e ON e.id = (
    SELECT MAX(id) FROM events
    WHERE kind = 'approvals.created' AND conversation_id = a.conversation_id
          AND json_extract(payload, '$.id') = a.id
)
WHERE a.task_id IS NULL AND json_extract(e.payload, '$.task_id') IS NOT NULL;
""",
    """
-- TASK-19: the Router's tier-2 one-off runs get their own Task kind. SQLite
-- cannot alter a CHECK constraint, and a table rebuild would rewrite the child
-- tables' REFERENCES clauses. Update the stored CHECK text in place instead.
PRAGMA writable_schema = ON;
UPDATE sqlite_master
SET sql = replace(sql,
    'kind IN (''script'', ''single_step'', ''multi_step'')',
    'kind IN (''script'', ''single_step'', ''multi_step'', ''background'')')
WHERE type = 'table' AND name = 'tasks';
PRAGMA writable_schema = RESET;
""",
    """
-- TASK-28 A: archive finished Tasks without deleting them.
ALTER TABLE tasks ADD COLUMN archived_at TEXT;
ALTER TABLE tasks ADD COLUMN viewed_at TEXT;
""",
    """
-- TASK-28 C: automations merge定时任务与订阅 into one named table. Time
-- triggers carry a ScheduleSpec JSON document, event triggers carry
-- {source, include, exclude, from}; the action is a chat reminder line or a
-- router_work Task. Legacy per-Task schedules keep running unchanged.
CREATE TABLE automations (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    trigger_kind TEXT NOT NULL CHECK (trigger_kind IN ('time', 'event')),
    trigger TEXT NOT NULL CHECK (json_valid(trigger)),
    action_kind TEXT NOT NULL CHECK (action_kind IN ('remind', 'router_work')),
    action TEXT NOT NULL CHECK (json_valid(action)),
    output_kind TEXT NOT NULL CHECK (output_kind IN ('line', 'result')),
    next_fire_at TEXT,
    last_fired_at TEXT,
    archived_at TEXT
);
""",
    """
-- TASK-28 D: the event pipeline records every external source event exactly
-- once (dedupe by UNIQUE(source, external_id)) together with its stage
-- (dropped/ignored/routed), the verdict reason, and the owner Task or
-- automation it was handed to. Payload keeps the full untrusted event JSON.
CREATE TABLE source_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    received_at TEXT NOT NULL,
    payload TEXT NOT NULL CHECK (json_valid(payload)),
    stage TEXT NOT NULL CHECK (stage IN ('dropped', 'ignored', 'routed')),
    verdict TEXT NOT NULL,
    owner_task_id TEXT,
    automation_id TEXT,
    UNIQUE(source, external_id)
);
""",
    """
-- TASK-28 E: a Task may opt into a Coordinator (coordinator_enabled), the
-- long-lived owner for events of a registered (source, thread_key) thread.
-- event_owners maps exactly one Task per thread; the pipeline hands matching
-- events to that Task's Coordinator instead of running automations.
ALTER TABLE tasks ADD COLUMN coordinator_enabled INTEGER NOT NULL DEFAULT 0;
CREATE TABLE event_owners (
    task_id TEXT NOT NULL REFERENCES tasks(id),
    source TEXT NOT NULL,
    thread_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (source, thread_key)
);
""",
    """
-- TASK-30: remember manual unarchive so archive_due leaves the Task alone
-- until its next status change.
ALTER TABLE tasks ADD COLUMN unarchived_at TEXT;
""",
    """
-- W4b: immutable initial Mandate per dossier; new versions are new rows,
-- writable only from verified user_typed messages (never updated or deleted).
CREATE TABLE mandates (
    task_id TEXT NOT NULL REFERENCES tasks(id),
    version INTEGER NOT NULL CHECK (version >= 1),
    created_at TEXT NOT NULL,
    source_message_ids TEXT NOT NULL CHECK (json_valid(source_message_ids)),
    original_quote TEXT NOT NULL,
    goal TEXT NOT NULL,
    goal_summary TEXT NOT NULL DEFAULT '',
    read_paths TEXT NOT NULL CHECK (json_valid(read_paths)),
    write_paths TEXT NOT NULL CHECK (json_valid(write_paths)),
    proposed_write_paths TEXT NOT NULL CHECK (json_valid(proposed_write_paths)),
    account_bounds TEXT NOT NULL CHECK (json_valid(account_bounds)),
    security_level TEXT NOT NULL CHECK (length(security_level) > 0),
    field_trust TEXT NOT NULL CHECK (json_valid(field_trust)),
    created_by TEXT NOT NULL CHECK (created_by = 'user_typed'),
    PRIMARY KEY (task_id, version)
);
CREATE TRIGGER mandates_no_update BEFORE UPDATE ON mandates
BEGIN SELECT RAISE(ABORT, 'mandate versions are immutable'); END;
CREATE TRIGGER mandates_no_delete BEFORE DELETE ON mandates
BEGIN SELECT RAISE(ABORT, 'mandate versions are immutable'); END;
""",
    """
-- W5e: one posting per adjacent Han pair and archive row; no copied text.
CREATE TABLE archive_bigrams (
    term TEXT NOT NULL,
    archive_rowid INTEGER NOT NULL,
    PRIMARY KEY (term, archive_rowid)
) WITHOUT ROWID;

DROP TRIGGER archive_message;
DROP TRIGGER archive_reply;
CREATE TRIGGER archive_insert AFTER INSERT ON events
WHEN NEW.kind IN ('message.received', 'reply.created')
BEGIN
    INSERT INTO archive_fts(text, conversation_id, source, ref_id, created_at)
    VALUES (CASE NEW.kind WHEN 'message.received' THEN json_extract(NEW.payload, '$.message.content')
                          ELSE json_extract(NEW.payload, '$.text') END,
            NEW.conversation_id,
            CASE NEW.kind WHEN 'message.received' THEN 'message' ELSE 'reply' END,
            CASE NEW.kind WHEN 'message.received' THEN json_extract(NEW.payload, '$.message.id')
                          ELSE CAST(NEW.id AS TEXT) END,
            NEW.created_at);
    INSERT INTO archive_bigrams(term, archive_rowid)
    SELECT value, last_insert_rowid()
    FROM json_each(archive_han_bigrams(CASE NEW.kind
        WHEN 'message.received' THEN json_extract(NEW.payload, '$.message.content')
        ELSE json_extract(NEW.payload, '$.text') END));
END;

INSERT OR IGNORE INTO archive_bigrams(term, archive_rowid)
SELECT grams.value, archive_fts.rowid
FROM archive_fts CROSS JOIN json_each(archive_han_bigrams(archive_fts.text)) AS grams;
""",
    """
-- W5s: one projection per actual transport attempt or durable USD hold.
CREATE TABLE model_usage_requests (
    request_id TEXT PRIMARY KEY NOT NULL,
    started_at TEXT NOT NULL,
    provider TEXT,
    model TEXT,
    billing TEXT CHECK (billing IN ('metered', 'subscription', 'free')),
    conversation_id TEXT,
    task_id TEXT,
    run_id TEXT,
    session_id TEXT,
    background INTEGER CHECK (background IN (0, 1)),
    input_tokens INTEGER CHECK (input_tokens >= 0),
    cached_tokens INTEGER CHECK (cached_tokens >= 0 AND cached_tokens <= input_tokens),
    output_tokens INTEGER CHECK (output_tokens >= 0),
    cost_nanos INTEGER CHECK (cost_nanos IS NULL OR (cost_nanos >= 0 AND billing IS 'metered')),
    price_version TEXT,
    prices TEXT CHECK (prices IS NULL OR json_valid(prices)),
    reserved_nanos INTEGER CHECK (reserved_nanos IS NULL OR (reserved_nanos >= 0 AND billing IS 'metered')),
    sent INTEGER NOT NULL CHECK (sent IN (0, 1)),
    released INTEGER NOT NULL CHECK (released IN (0, 1)),
    CHECK (released = 0 OR (sent = 0 AND reserved_nanos IS NOT NULL))
);
CREATE INDEX model_usage_started ON model_usage_requests(started_at);

CREATE TABLE model_usage_audit (
    id INTEGER PRIMARY KEY,
    request_id TEXT NOT NULL REFERENCES model_usage_requests(request_id),
    kind TEXT NOT NULL CHECK (kind IN ('reserved', 'receipt', 'released_unsent')),
    source TEXT NOT NULL,
    payload TEXT NOT NULL CHECK (json_valid(payload)),
    created_at TEXT NOT NULL,
    UNIQUE (request_id, kind, source, payload)
);
CREATE TRIGGER model_usage_audit_no_update BEFORE UPDATE ON model_usage_audit
BEGIN SELECT RAISE(ABORT, 'model usage audit is append-only'); END;
CREATE TRIGGER model_usage_audit_no_delete BEFORE DELETE ON model_usage_audit
BEGIN SELECT RAISE(ABORT, 'model usage audit is append-only'); END;
""",
    """
-- W5ad: decision state only; usage still comes from the W5s ledger.
CREATE INDEX model_usage_task_started ON model_usage_requests(task_id, started_at) WHERE sent = 1;
CREATE TABLE task_usage_guard (
    task_id TEXT PRIMARY KEY NOT NULL REFERENCES tasks(id),
    state TEXT NOT NULL CHECK (state IN ('watching', 'paused', 'stopping')),
    episode TEXT,
    continued_at TEXT,
    CHECK ((state = 'watching') = (episode IS NULL))
);
CREATE TABLE model_usage_daily_reminders (
    day TEXT PRIMARY KEY NOT NULL
);
""",
    """
-- W5f: operator-maintained, exact aliases, private to their conversation.
CREATE TABLE memory_aliases (
    conversation_id TEXT NOT NULL CHECK (conversation_id <> ''),
    alias TEXT NOT NULL CHECK (alias <> ''),
    target_kind TEXT NOT NULL CHECK (target_kind IN ('topic', 'query')),
    target TEXT NOT NULL CHECK (target <> ''),
    PRIMARY KEY (conversation_id, alias)
) WITHOUT ROWID;
""",
    """
-- W5l: source_events IDs are the delivery keys. A row here means its
-- source_events projection is not final and is hidden from legacy queries.
CREATE TABLE source_event_pending (
    source_event_id INTEGER PRIMARY KEY REFERENCES source_events(id),
    state TEXT NOT NULL CHECK (state IN ('received', 'owner_started', 'rules', 'judge_started', 'ready')),
    plan TEXT CHECK (plan IS NULL OR json_valid(plan)),
    CHECK ((state = 'ready') = (plan IS NOT NULL))
);
CREATE INDEX source_events_upstream_id ON source_events(external_id);
""",
    """
-- W5l: record each returned verdict before trying the next rule.
CREATE TABLE source_event_judgments (
    source_event_id INTEGER NOT NULL REFERENCES source_event_pending(source_event_id) ON DELETE CASCADE,
    automation_id TEXT NOT NULL,
    approved TEXT CHECK (approved IS NULL OR json_valid(approved)),
    reason TEXT NOT NULL,
    PRIMARY KEY (source_event_id, automation_id)
);
""",
    """
-- W5m: keep receipt IDs and pending state; only new connector receipts
-- carry a feed identity. Old rows cannot be attributed to a feed safely.
ALTER TABLE source_event_judgments RENAME TO source_event_judgments_v21;
ALTER TABLE source_event_pending RENAME TO source_event_pending_v21;
ALTER TABLE source_events RENAME TO source_events_v21;
CREATE TABLE source_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    external_id TEXT NOT NULL,
    received_at TEXT NOT NULL,
    payload TEXT NOT NULL CHECK (json_valid(payload)),
    stage TEXT NOT NULL CHECK (stage IN ('dropped', 'ignored', 'routed')),
    verdict TEXT NOT NULL,
    owner_task_id TEXT,
    automation_id TEXT,
    rss_feed TEXT CHECK (rss_feed IS NULL OR (source = 'rss' AND rss_feed <> ''))
);
INSERT INTO source_events(id, source, external_id, received_at, payload, stage, verdict, owner_task_id, automation_id)
SELECT id, source, external_id, received_at, payload, stage, verdict, owner_task_id, automation_id
FROM source_events_v21;
CREATE UNIQUE INDEX source_events_legacy_key ON source_events(source, external_id) WHERE rss_feed IS NULL;
CREATE UNIQUE INDEX source_events_rss_key ON source_events(rss_feed, external_id) WHERE rss_feed IS NOT NULL;

CREATE TABLE source_event_pending (
    source_event_id INTEGER PRIMARY KEY REFERENCES source_events(id),
    state TEXT NOT NULL CHECK (state IN ('received', 'owner_started', 'rules', 'judge_started', 'ready')),
    plan TEXT CHECK (plan IS NULL OR json_valid(plan)),
    CHECK ((state = 'ready') = (plan IS NOT NULL))
);
INSERT INTO source_event_pending SELECT * FROM source_event_pending_v21;
CREATE TABLE source_event_judgments (
    source_event_id INTEGER NOT NULL REFERENCES source_event_pending(source_event_id) ON DELETE CASCADE,
    automation_id TEXT NOT NULL,
    approved TEXT CHECK (approved IS NULL OR json_valid(approved)),
    reason TEXT NOT NULL,
    PRIMARY KEY (source_event_id, automation_id)
);
INSERT INTO source_event_judgments(rowid, source_event_id, automation_id, approved, reason)
SELECT rowid, source_event_id, automation_id, approved, reason FROM source_event_judgments_v21;
DROP TABLE source_event_judgments_v21;
DROP TABLE source_event_pending_v21;
DROP TABLE source_events_v21;
CREATE INDEX source_events_upstream_id ON source_events(external_id);

CREATE TABLE rss_bindings (
    feed_url TEXT NOT NULL CHECK (feed_url <> ''),
    item_id TEXT NOT NULL, -- Empty only for the explicit feed scope.
    task_id TEXT NOT NULL REFERENCES tasks(id),
    created_at TEXT NOT NULL,
    PRIMARY KEY (feed_url, item_id)
) WITHOUT ROWID;
""",
    """
-- W5p: explicit RSS time automations and bounded per-feed polling state.
ALTER TABLE automations RENAME TO automations_v22;
CREATE TABLE automations (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    trigger_kind TEXT NOT NULL CHECK (trigger_kind IN ('time', 'event')),
    trigger TEXT NOT NULL CHECK (json_valid(trigger)),
    action_kind TEXT NOT NULL CHECK (action_kind IN ('remind', 'router_work', 'rss_watch')),
    action TEXT NOT NULL CHECK (json_valid(action)),
    output_kind TEXT NOT NULL CHECK (output_kind IN ('line', 'result')),
    next_fire_at TEXT,
    last_fired_at TEXT,
    archived_at TEXT,
    CHECK (action_kind <> 'rss_watch' OR (trigger_kind = 'time'
        AND json_type(action, '$.feed_url') IS 'text'))
);
INSERT INTO automations SELECT * FROM automations_v22 ORDER BY rowid;
DROP TABLE automations_v22;
CREATE UNIQUE INDEX automations_rss_feed ON automations(json_extract(action, '$.feed_url'))
    WHERE action_kind = 'rss_watch';

CREATE TABLE rss_poll_state (
    feed_url TEXT PRIMARY KEY,
    baseline TEXT CHECK (baseline IS NULL OR json_type(baseline) = 'array'),
    attempted_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('interrupted', 'failed', 'baseline', 'unchanged', 'processed')),
    validator_url TEXT,
    etag TEXT,
    last_modified TEXT
) WITHOUT ROWID;
""",
    """
-- P2: GitHub-only polling state and explicit notification-thread ownership.
CREATE TABLE github_poll_state (
    participating INTEGER PRIMARY KEY CHECK (participating IN (0, 1)),
    state TEXT NOT NULL CHECK (json_type(state) = 'object')
) WITHOUT ROWID;

CREATE TABLE github_bindings (
    thread_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    created_at TEXT NOT NULL
) WITHOUT ROWID;
""",
    """
-- P3: local directory snapshots and their not-yet-delivered events.
CREATE TABLE local_dir_poll_state (
    watch_key TEXT PRIMARY KEY,
    state TEXT NOT NULL CHECK (json_type(state) = 'object')
) WITHOUT ROWID;
""",
    """
-- P4: browser connector metadata only; never persist credentials or cookies.
CREATE TABLE browser_connectors (
    site TEXT PRIMARY KEY,
    first_login_at TEXT NOT NULL,
    profile TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('logged_in', 'logged_out'))
) WITHOUT ROWID;
""",
    """
-- P5: Gmail cursor and polling schedule, never OAuth credentials.
CREATE TABLE mail_poll_state (
    slot INTEGER PRIMARY KEY CHECK (slot = 1),
    state TEXT NOT NULL CHECK (json_type(state) = 'object')
) WITHOUT ROWID;
""",
    """
-- Real user message attachments metadata; file payloads live on disk under attachments/<id>/<filename>.
CREATE TABLE attachments (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    mime TEXT NOT NULL,
    size INTEGER NOT NULL CHECK (size >= 0),
    sha256 TEXT NOT NULL,
    storage_path TEXT NOT NULL
);

ALTER TABLE messages ADD COLUMN attachments TEXT NOT NULL DEFAULT '[]'
    CHECK (json_valid(attachments));
""",
    """
-- Track last access or client draft lease renewal timestamp for orphan attachment GC.
ALTER TABLE attachments ADD COLUMN last_touched TEXT;
UPDATE attachments SET last_touched = created_at WHERE last_touched IS NULL;
""",
    """
-- V5-1a: registries are metadata only; the legacy Tasks remain authoritative.
CREATE TABLE workers (
    id TEXT PRIMARY KEY NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('async', 'schedule', 'subscribe')),
    executor TEXT NOT NULL CHECK (trim(executor) <> ''),
    status TEXT NOT NULL CHECK (trim(status) <> ''),
    trigger_ref TEXT CHECK (trigger_ref IS NULL OR trim(trigger_ref) <> ''),
    budget TEXT NOT NULL CHECK (json_type(budget) = 'object'),
    output_target TEXT NOT NULL CHECK (trim(output_target) <> ''),
    task_id TEXT NOT NULL UNIQUE REFERENCES tasks(id),
    CHECK ((kind = 'async') = (trigger_ref IS NULL))
);

CREATE TABLE folders (
    id TEXT PRIMARY KEY NOT NULL,
    root_path TEXT NOT NULL UNIQUE CHECK (trim(root_path) <> '' AND instr(root_path, char(0)) = 0)
);

CREATE TABLE threads (
    id TEXT PRIMARY KEY NOT NULL,
    folder_id TEXT NOT NULL REFERENCES folders(id),
    task_id TEXT NOT NULL UNIQUE REFERENCES tasks(id),
    adapter TEXT NOT NULL CHECK (trim(adapter) <> ''),
    session_id TEXT CHECK (session_id IS NULL OR trim(session_id) <> ''),
    role TEXT NOT NULL CHECK (role IN ('writer', 'reviewer')),
    checkpoint TEXT CHECK (checkpoint IS NULL OR json_type(checkpoint) = 'object'),
    generation INTEGER NOT NULL DEFAULT 0 CHECK (typeof(generation) = 'integer' AND generation >= 0)
);
CREATE INDEX threads_folder ON threads(folder_id);

-- Backfill only explicit background and per-Task script schedules, using the
-- latest Brief for budget and notification policy. Keep the original Task ID.
INSERT INTO workers(id, kind, executor, status, trigger_ref, budget, output_target, task_id)
SELECT task.id, 'async', 'builtin', task.status, NULL, brief.budget, 'chat', task.id
FROM tasks AS task
JOIN briefs AS brief ON brief.task_id = task.id AND brief.version = (
    SELECT max(version) FROM briefs WHERE task_id = task.id
)
WHERE task.kind = 'background' AND task.one_shot = 1 AND task.parent_task_id IS NULL
    AND json_type(brief.context, '$.background') IS 'true'
    AND json_type(brief.context, '$.worker') IS NULL
    AND json_type(brief.budget) IS 'object';

INSERT INTO workers(id, kind, executor, status, trigger_ref, budget, output_target, task_id)
SELECT task.id, 'schedule', 'script', task.status, schedule.task_id, brief.budget,
       CASE WHEN json_extract(brief.context, '$.notify') = 'never' THEN 'silent' ELSE 'inbox' END,
       task.id
FROM tasks AS task
JOIN schedules AS schedule ON schedule.task_id = task.id
JOIN briefs AS brief ON brief.task_id = task.id AND brief.version = (
    SELECT max(version) FROM briefs WHERE task_id = task.id
)
WHERE task.kind = 'script' AND task.parent_task_id IS NULL
    AND json_type(brief.context, '$.script') IS 'object'
    AND json_extract(brief.context, '$.schedule.kind') IN ('once', 'interval', 'daily', 'weekly')
    AND json_type(brief.budget) IS 'object';
""",
    """
-- V5-1b: new decision provenance only; never infer it for historical rows.
ALTER TABLE approvals ADD COLUMN decided_by TEXT
    CHECK (decided_by IS NULL OR decided_by IN ('user', 'router_on_behalf'));
ALTER TABLE approvals ADD COLUMN authorizing_message_id TEXT REFERENCES messages(id);
ALTER TABLE approvals ADD COLUMN params_digest TEXT;
ALTER TABLE approvals ADD COLUMN session_generation INTEGER
    CHECK (session_generation IS NULL OR (typeof(session_generation) = 'integer' AND session_generation >= 0));
ALTER TABLE approvals ADD COLUMN expires_at TEXT;
ALTER TABLE approvals ADD COLUMN authorized_status TEXT
    CHECK (authorized_status IS NULL OR authorized_status IN ('approved', 'denied'));
ALTER TABLE approvals ADD COLUMN consumed_at TEXT CHECK (
    ((authorizing_message_id IS NULL AND params_digest IS NULL AND session_generation IS NULL
      AND expires_at IS NULL AND authorized_status IS NULL)
     OR (authorizing_message_id IS NOT NULL AND params_digest IS NOT NULL AND session_generation IS NOT NULL
         AND expires_at IS NOT NULL AND authorized_status IS NOT NULL))
    AND CASE WHEN decided_by = 'router_on_behalf' THEN
        consumed_at IS NOT NULL AND authorized_status IS NOT NULL AND status = authorized_status
    ELSE consumed_at IS NULL END
    AND (decided_by IS NULL OR status <> 'pending')
);
CREATE UNIQUE INDEX approvals_authorization_message ON approvals(authorizing_message_id)
    WHERE authorizing_message_id IS NOT NULL;
""",
    """
-- V5-1c: durable occurrence identity, independent of legacy automation keys.
CREATE TABLE worker_triggers (
    worker_id TEXT NOT NULL REFERENCES workers(id),
    due_at TEXT,
    source_event_id INTEGER REFERENCES source_events(id),
    run_id TEXT NOT NULL UNIQUE REFERENCES runs(id),
    CHECK ((due_at IS NULL) <> (source_event_id IS NULL))
);
CREATE UNIQUE INDEX worker_triggers_schedule ON worker_triggers(worker_id, due_at)
    WHERE due_at IS NOT NULL;
CREATE UNIQUE INDEX worker_triggers_subscription ON worker_triggers(worker_id, source_event_id)
    WHERE source_event_id IS NOT NULL;
""",
    """
-- V5-2b: one panel worker per explicit RSS watch, never per legacy owner.
CREATE UNIQUE INDEX workers_rss_panel_watch ON workers(trigger_ref)
    WHERE kind = 'subscribe' AND executor = 'rss_panel';
CREATE TEMP TABLE rss_panel_seed AS
SELECT id AS watch_id, lower(hex(randomblob(16))) AS task_id,
       lower(hex(randomblob(16))) AS brief_id, created_at, enabled, archived_at
FROM automations WHERE action_kind = 'rss_watch';
INSERT INTO tasks(id, created_at, conversation_id, goal, kind, status, one_shot)
SELECT task_id, created_at, 'rss-panels', 'RSS panel', 'background', 'open', 0 FROM rss_panel_seed;
INSERT INTO briefs(id, created_at, task_id, version, goal, verify, permissions, budget, context)
SELECT brief_id, created_at, task_id, 1, 'RSS panel', '[]', '{}', '{}', '{}' FROM rss_panel_seed;
INSERT INTO workers(id, kind, executor, status, trigger_ref, budget, output_target, task_id)
SELECT task_id, 'subscribe', 'rss_panel',
       CASE WHEN enabled = 1 AND archived_at IS NULL THEN 'open' ELSE 'paused' END,
       watch_id, '{}', 'panel:' || watch_id, task_id FROM rss_panel_seed;
DROP TABLE rss_panel_seed;
""",
    """
-- V5-7a: pin thread directory mode and original Git base for managed worktrees.
ALTER TABLE threads ADD COLUMN directory_mode TEXT NOT NULL DEFAULT 'auto'
    CHECK (directory_mode IN ('auto', 'shared', 'worktree'));
ALTER TABLE threads ADD COLUMN worktree_repo TEXT;
ALTER TABLE threads ADD COLUMN worktree_base TEXT
    CHECK (worktree_base IS NULL OR (length(worktree_base) IN (40, 64) AND worktree_base NOT GLOB '*[^0-9a-f]*'));
""",
    """
-- V5-7b: explicit local-user directory watch registrations, scoped to folders.
CREATE TABLE local_dir_watches (
    id TEXT PRIMARY KEY NOT NULL,
    folder_id TEXT NOT NULL UNIQUE REFERENCES folders(id) ON DELETE CASCADE,
    alias TEXT NOT NULL UNIQUE CHECK (length(alias) BETWEEN 1 AND 64),
    interval_seconds INTEGER NOT NULL CHECK (interval_seconds BETWEEN 10 AND 86400),
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    generation INTEGER NOT NULL DEFAULT 0 CHECK (generation >= 0),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
""",
]

def migrate(connection: sqlite3.Connection) -> None:
    connection.create_function("archive_han_bigrams", 1, _archive_han_bigrams, deterministic=True)
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA busy_timeout = 5000")
    connection.execute(
        "CREATE TABLE IF NOT EXISTS schema_version "
        "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    versions = [row[0] for row in connection.execute("SELECT version FROM schema_version ORDER BY version")]
    if versions != list(range(1, len(versions) + 1)) or len(versions) > len(MIGRATIONS):
        raise ValueError("Unsupported schema version history")
    for version, sql in enumerate(MIGRATIONS, start=1):
        if version <= len(versions):
            continue
        try:
            connection.executescript(
                "BEGIN IMMEDIATE;\n" + sql
                + f"\nINSERT INTO schema_version VALUES ({version}, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));\nCOMMIT;"
            )
        except Exception:
            connection.rollback()
            raise


def schema_markdown() -> str:
    intro = f"""# core.db schema

Generated with `uv run python -m lavender.db.schema`. Edit the migration source,
then regenerate this document. Schema version: {len(MIGRATIONS)}.

Only the single core process writes. SQLite uses WAL, foreign keys, and atomic
row/event transactions. IDs are UUID hex strings except globally increasing event
IDs. Datetimes are UTC ISO 8601 strings; structured columns contain JSON. The
`schema_version(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)` table
records each migration. Applied migrations are immutable.

`events` is append-only, enforced by triggers. `briefs` retains immutable versions
unique per task. Runs retain their lease, usage, snapshot, and retry count. A
schedule rule lives in the latest Brief's `context`; `schedules` keeps only the
mutable firing state (`next_fire_at`, `last_fire_at`, `enabled`) per task.

Each user message has one `messages` row. `covered_by` references a `reply.created`
event, including acknowledgments/questions while waiting. `waiting_handle_id` is
present exactly while waiting for a handle. Terminal handles reopen their waiting
messages for the next Router turn. Replies can cover several messages.

`message.received` and `message.updated` contain complete `message` snapshots;
replaying them in event order reconstructs the ledger. `permission.revoked`
events store conversation-wide restrictions permanently. `handle.correction`
events are the durable correction inbox. `turn.finished` records the completion
events consumed by that turn. Tool output/completions and model text are untrusted;
derived events inherit the lowest source trust (`untrusted < core < user_typed`).

Resource keys in active handles provide the persisted inventory; the single core
serializes acquisition in memory, atomically acquiring all keys or queueing FIFO
behind overlapping requests. Approvals are pending stubs: no approval execution
endpoint exists in this step.

`archive_fts` (migration 4) is a trigram FTS5 index of user messages and Router
replies, filled by triggers on `events`. `epoch_summaries` holds one immutable
summary per rolled Epoch of a conversation; only `digested_at` may change, for
Dreaming.

Migration 5 links multi-step child Tasks to their parent: one child Task per
(`parent_task_id`, `step_id`), created when the step's dependencies are delivered.

Migration 6 gives approvals an owner Task (`task_id`, null for conversation-level
approvals), backfilled from `arguments.task_id` when that Task exists. The Inbox
shows and decides only the approvals a Task owns.

Migration 7 clears approval owners from other conversations. Migration 8 appends
`approval.reassigned` snapshots for affected creation events, so Chat can show
conversation-level approval cards to both fresh and reconnecting clients without
rewriting event history. Decisions use the conversation approval endpoint.

Migration 9 adds the `background` Task kind used by the Router's tier-2 one-off
runs (TASK-19). It rewrites the stored CHECK constraint text in `sqlite_master`
because SQLite cannot alter a CHECK in place and a table rebuild would rewrite
the child tables' foreign keys. Those Tasks keep the single-step Brief/Worker
machinery but relay only their conclusion into chat and never appear in the Inbox.

Migration 10 adds `archived_at`/`viewed_at` to Tasks (TASK-28 A): completed or
cancelled Tasks the user has viewed, or whose last result/event is 24 hours old,
are archived (never deleted) and hidden from `GET /tasks` unless `?archived=1`.

Migration 11 adds `automations` (TASK-28 C): named rules with a `time` trigger
(a ScheduleSpec JSON document, fired by the scheduler tick) or an `event`
trigger (`source`/`include`/`exclude`/`from`, fired by the event pipeline), an
action (`remind` writes a Router chat line, `router_work` opens a real Task),
and an output kind. Legacy per-Task `schedules` keep running unchanged and
surface in `GET /automations` as read-only `legacy` entries.

Migration 12 adds `source_events` (TASK-28 D): the event pipeline stores every
external source event once (`UNIQUE(source, external_id)` dedupe) with its
stage (`dropped`/`ignored`/`routed`), verdict reason, and the owner Task or
automation it was handed to. RSS parses and polls on demand via
`POST /sources/rss/poll`; GitHub/mail sources are connector-backed stubs.

Migration 13 adds `coordinator_enabled` to Tasks and the `event_owners` registry
(TASK-28 E): a coordinator-enabled Task can register as the long-lived owner of
a `(source, thread_key)` thread (one Task per thread), and the event pipeline
hands matching events to its Coordinator, which may ignore them, note them in
the Task's ledger, or version that Task's own Brief — never approvals or Tasks.

Migration 14 adds `unarchived_at` to Tasks (TASK-30): manually unarchived Tasks
skip automatic archiving until their next status change clears `unarchived_at`.

Migration 15 adds `mandates` (W4b): immutable versioned initial authorization
per dossier keyed by `(task_id, version)` with no-update/no-delete triggers;
only `user_typed` versions are permitted, and existing Tasks receive no fake
Mandate on migration.

Migration 16 adds `archive_bigrams` (W5e), a derived, rebuildable index of
adjacent Han character pairs in archived messages and replies. It stores one
posting per pair and FTS row. The event trigger writes both indexes in the same
transaction, using `archive_han_bigrams` registered by `migrate()` on the writer
connection. Only two-Han-character queries use these postings; other queries
keep trigram FTS or escaped LIKE. To rebuild the postings on the core writer
connection, clear `archive_bigrams` and rerun the backfill below in one
transaction. To revert just the search path, use LIKE and leave the derived
table and event history intact.

Migration 17 adds the W5s `model_usage_requests` ledger and append-only
`model_usage_audit`. Receipts from core, Workers and Pi share a globally unique
ID per actual transport attempt; a real retry needs a new ID. The first known
value wins: later receipts can fill NULLs, but contradictory evidence is
rejected rather than double-counted or silently overwritten. Legacy events
without reliable request identity or attribution are not backfilled. IDs for
optional attribution are historical labels, not foreign keys to live Tasks.

Only sent requests contribute to usage totals. Input includes cache hits, so
total tokens add input and output only. Aggregates report observed subtotals and
missing-field counts. Unknown data stays NULL; subscription/free usage has no
API dollar amount. Optional tariffs and their versions are evidence, not a
substitute for a verified amount. USD amounts are stored as integer billionths
of a dollar, and periods use request start (not receipt arrival) with Shanghai
midnight daily and Monday midnight weekly.

USD hard limits are off unless a daily or weekly limit is explicitly passed to
the core ledger. With a limit active, the dispatch caller must declare the
billing mode. For metered transport, reserve immediately before dispatch using
a verified USD upper bound and use the returned start time for receipts.
Validate/price the bound in the trusted caller; a price estimate is not a bound.
Admission checks all enabled periods and writes the hold in one transaction;
a request ID never grants a second reservation. Known final cost replaces the
hold in the budget calculation. A sent request with unknown cost keeps the full
hold; an in-period metered request with neither a cost nor a hold blocks USD
admission. Release without a receipt only when the caller can prove nothing was
sent. Reaching a new period excludes old holds from that period's admission,
but does not erase them. Existing holds and the evidence for their settlement
or release survive restart. The core/Worker/Pi call sites are wired in W5t–v.

Migration 18 adds W5ad decision state, not usage counters. Task windows read sent
W5s requests by task ID and start time across Runs. A continuation excludes starts
at or before that decision from both task windows without deleting ledger history.
Pause episodes and daily reminder claims commit with their events and survive
restart. A persisted stop in progress resumes normal Task cancellation on startup.
Daily reminders use one row per Shanghai calendar day and never block admission.

`LAVENDER_USAGE_GUARD` accepts a JSON object with positive integers: `task_tokens`
(default 20000000), `task_token_window_s` (3600), `task_requests` (300),
`task_request_window_s` (3600), and `daily_tokens` (200000000). `null` disables a
threshold; omitted keys keep their defaults. USD is not used by the guard.

Migration 19 adds `memory_aliases` (W5f). There is no backfill from chat,
model output, INDEX, or Dreaming. Each conversation has one mapping per alias,
matched against the whole input after trimming outer whitespace and applying
Unicode case folding. A mapping points to either a topic name (`read_topic`)
or a literal archive search term (`search_archive`). Targets are resolved once;
an alias cannot chain to another alias. Alias-based archive searches stay in
that conversation. Misses use the original tools unchanged (including the
existing archive search scope). Topic files retain their existing visibility;
a deleted mapped topic produces the usual missing-topic error.

Only the local operator may manage mappings. Stop the core before using the
following commands with the existing database, so there is still one writer:

```powershell
.venv\\Scripts\\python.exe -B -m lavender.memory.tools --db D:\\Lavender\\core.db add chat geo topic geology
.venv\\Scripts\\python.exe -B -m lavender.memory.tools --db D:\\Lavender\\core.db add chat lib query 图书馆
.venv\\Scripts\\python.exe -B -m lavender.memory.tools --db D:\\Lavender\\core.db remove chat geo
```

Duplicates (even across target kinds) are rejected; remove before replacing.
Each successful change commits with a core `memory_alias.added` or
`memory_alias.removed` event. No chat command, model tool, or HTTP endpoint
can mutate the alias registry.

Migration 20 adds `source_event_pending`. Ingest reserves a `source_events` ID
for the canonical source name (trimmed, lowercase) and opaque upstream ID
before routing. The first payload wins. The pending table hides the unfinished
projection from legacy repository queries and gives an explicit poll a point
from which to resume. Old outcomes, including ones with a noncanonical source
name, are terminal and are never rerun.

No transaction spans an owner or judge call. Before a legacy owner or a
potentially paid judge call, the pipeline commits a started marker. If the
call may have sent a model request or written facts and its outcome was not
saved, a later poll closes the receipt as ignored without replay or fallback.
A known pre-send admission rejection instead restores the prior state and
propagates the error; there is no automatic retry. `PassJudge` is pure and
needs no started marker.

Migration 21 adds `source_event_judgments`: each completed model verdict is
saved atomically with the judge state returning to `rules`. An explicit retry
skips automation IDs already judged, even across restart; judgments are removed
when the receipt is finalized. A saved automation plan needs no more model
calls. Consuming its delivery key, writing all local actions and ledger facts,
and publishing the terminal projection share one transaction. A failed
transaction leaves the plan recoverable. Rules edited, disabled or archived
since judgment are not executed; timestamp-only changes do not invalidate a
plan. Recovery is driven by polling the same upstream item, not by startup.

Migration 22 scopes new RSS receipts by the configured/requested feed URL and
upstream item ID without changing public `source` or `external_id`. Historical
IDs, outcomes, and unfinished W5l state are preserved. Unscoped historical RSS
IDs are not inferred from item URLs or replayed by the new connector.

`rss_bindings` stores user-confirmed ownership independently of the retired
Coordinator registry. The key is the canonical requested feed URL plus either
an opaque RSS GUID/Atom ID or an explicit whole-feed scope. Exact item takes
precedence, even if its target is no longer eligible. Configured-feed misses,
missing keys and invalid owners do not fall back to the Coordinator or judge.
A binding change appends `rss.binding_set` in the target conversation. A routed
receipt commits its `external.source_item` event (untrusted text) with W5l's
terminal projection. Binding changes affect future receipts only.

Migration 23 adds the dedicated time-only `rss_watch` automation action (one
per canonical feed) and `rss_poll_state`. Its nullable baseline stores only the
stable IDs from the first successful snapshot, never source receipts or facts.
Manual and scheduled polls share the last-attempt record and HTTP validators;
ordinary W5l/W5m receipts deduplicate later items. The polling status overwrites
one row per feed and never records response bodies or exception messages.

Migration 24 adds GitHub notification polling state per participating filter
and user-confirmed bindings keyed by the upstream notification thread ID.
Receipts use the thread ID and canonical update timestamp as the external ID;
owner delivery uses the same untrusted fact and terminal receipt as RSS.
Polling state stores a baseline, conditional validator and retry deadline,
never credentials or raw HTTP bodies.

Migration 25 adds `local_dir_poll_state`, keyed by a digest of the watch
configuration. It stores only relative file paths, size and nanosecond mtime,
change detection state and outstanding metadata-only events. Snapshots and
outstanding events commit together; retries use the existing unique source
receipt key. The first snapshot establishes a baseline without receipts.

Migration 26 adds `browser_connectors` for browser connector metadata without
persisting credentials or cookies.

Migration 27 adds `mail_poll_state` for the Gmail history cursor and retry
schedule. The cursor is bound to a random local authorization identifier;
OAuth tokens and client secrets never go in SQLite.

Migration 28 adds `attachments` for uploaded file metadata (filename, MIME,
size, sha256, relative storage path) and `messages.attachments` so user messages
and `message.received` snapshots carry durable attachment metadata.

Migration 29 adds `last_touched` to `attachments` (backfilled from `created_at`)
so orphan attachment GC tracks last access and client draft lease renewals rather
than only initial upload creation time.

Migration 30 adds the v5 `workers`, `folders`, and `threads` registries. They do
not dispatch work or grant access. Backfill is limited to explicit, top-level
one-shot background Tasks and script Tasks with both a per-Task `schedules` row
and a recognized schedule in the latest Brief. Backfilled Worker IDs equal their
Task IDs, and schedule references equal `schedules.task_id`. Budget and Task
status are snapshots; the old scheduler still owns firing and enablement. A
script result targets the Inbox unless `notify` is `never`. RSS bindings,
automations and legacy Pi sessions do not imply Worker or folder registration.
No folders or threads are inferred. Folder writers must use
`normalize_folder_root()` before inserting a root; SQLite enforces uniqueness
of the canonical key. Old rows, IDs, API shapes, and event bytes are unchanged.

Migration 31 adds approval decision provenance and single-use authorization.
Historical decisions are left unattributed. A new direct user decision records
`decided_by='user'`; internal legacy decisions do not infer user authorization.
A separate repository operation binds a confirmation message to one pending
thread approval, an exact decision, a canonical parameter digest, a generation,
and an expiry. Consuming it commits the decision and audit event together. A
confirmation cannot be reused, even after expiry or a direct decision. The old
approval projection stays unchanged. The authorization methods are not exposed
through HTTP or Router tools; future callers must establish explicit consent
for the exact proposal before calling the repository.

Migration 32 adds `worker_triggers`. A scheduled Worker is keyed by its ID and
nominal due time (canonical UTC), and a subscription Worker by its ID and the
persisted source receipt ID. The repository records the occurrence, its first
Run, and the Run creation event in one transaction. Replaying the occurrence
returns that Run even after it reaches a terminal state; retries do not change
the occurrence key. Callers must select a matching, authorized trigger before
queuing. Legacy schedules, automation occurrences, and source receipt keys are
unchanged. No keys are guessed for historical Runs.

Migration 33 registers a zero-model subscription Worker per explicit RSS watch.
The watch ID is also the panel ID. The existing RSS connector owns polling,
baselines, source receipt deduplication, and legacy routing. On delivery to an
explicit RSS owner, the core records one completed panel Run and its trigger
key in the same transaction as the source receipt. It does not backfill old
receipts, display unmatched items, or start a second poller. The local-only
`GET /panels/{id}` projects the latest 50 delivered item titles (untrusted).
"""
    migrations = "".join(
        f"\n## Migration {index}\n\n```sql\n{migration.strip()}\n```\n"
        for index, migration in enumerate(MIGRATIONS, start=1)
    )
    return intro + migrations


if __name__ == "__main__":
    Path("docs/schema.md").write_text(schema_markdown(), encoding="utf-8", newline="\n")
