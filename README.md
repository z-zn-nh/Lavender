# Lavender core

TASK-01 implements the first prototype step in [design-v3](docs/design-v3.md):
SQLite state and events, typed interfaces, an asyncio Router with background tool
handles, and a FastAPI client API. Python 3.12 and uv are required.

## Run tests and the server

From the repository root in PowerShell:

```powershell
$env:UV_CACHE_DIR = "$PWD/.uv-cache"
uv sync
uv run pytest
uv run lavender
```

The server listens at `http://127.0.0.1:8000`; interactive HTTP documentation is at
`/docs`. Alternatively run `uv run uvicorn lavender.server:app --host 127.0.0.1
--port 8000 --workers 1` on one line. Use one process: the core owns the SQLite
writer and tool resource locks. The database is `core.db` in the current directory.

The default server acknowledges messages in offline mode. It makes no LLM or
external tool calls. Tests inject `FakeModelClient` scripts and registered tools
through `create_app(db_path, model, tools, workspace)` or `Router` directly.

```powershell
Invoke-RestMethod http://127.0.0.1:8000/messages -Method Post -ContentType application/json -Body '{"conversation_id":"default","content":"Hello"}'
Invoke-RestMethod 'http://127.0.0.1:8000/events?after=0'
```

## Client and Worker contracts

- `POST /messages` accepts `{conversation_id, content}` (`conversation_id` defaults
  to `default`). It returns HTTP 202 with `{message, event_id}` after durable storage.
- `GET /events?after=123&limit=1000` returns `{events, last_event_id}` in ascending
  global event-ID order, strictly after the cursor. Keep fetching until empty.
- `WS /ws?after=123` replays events after the cursor and then pushes new events as
  `{type: "event", event: {...}}`. Use the same cursor when reconnecting. Events
  from all conversations share the stream; each contains `conversation_id`.
- `models/worker.py` defines `Ticket` and the discriminated `WorkerEvent` union.
  Use `worker_event_adapter.validate_json(line)` for each stdout JSON line. A
  `stuck` report requires a question; `failed` requires a reason. A future runner
  will enforce stream ordering and the final-report rule.

The database schema and event projection contract are in [docs/schema.md](docs/schema.md).
Regenerate it after changing migrations with `uv run python -m lavender.db.schema`.

## Implementation decisions

- Classification is a separate model phase, batched over all unread messages.
  The action phase sees the full ordered event history and current ledger. An
  ambiguous correction targets the only active handle when there is one;
  otherwise the Router asks which handle to change. Corrections never start a
  replacement tool. The model chooses how to reconcile other conflicting requests.
- Replies are `reply.created` events; `covered_by` stores their integer event ID.
  A start acknowledgment preserves `waiting_handle`; completion reopens the
  message for a final reply. A clarification uses `waiting_user`; the next user
  message brings the waiting question back into the action context.
- Slow tools are trusted in-process async callbacks. They receive a `ToolContext`
  and read corrections through its durable inbox (`corrections()` or
  `next_correction()`). They must use `checkpoint()` immediately before repeated
  actions, and `perform()` for registered sub-actions, so revokes and approvals
  are checked at execution time. Fast callbacks must finish promptly and yield
  instead of blocking the event loop.
- Resource keys come from trusted tool registrations, never from model-selected
  metadata. `file:` keys resolve against the workspace (case-insensitive on
  Windows); `account:` keys are exact strings. Handles acquire all keys together;
  later overlapping handles queue FIFO while unrelated resources can run.
- Revokes persist as events for the conversation, including after a restart.
  Scope is `*`, a tool name, an action tier, or a canonical resource key. `send`
  also blocks network tools. There is no permission restoration flow in this step.
- Approval rows remain pending; no approve/execute endpoint is implemented.
  Trusted tool tags and resolved write paths determine action tiers. A successful
  read outside the workspace makes subsequent network actions in that Router
  turn require `send` approval; the flag resets for the next turn.
- On shutdown, active handles are cancelled and queued work is cancelled without
  execution. On restart, leftover active handles are marked failed and their
  messages reopened. Arbitrary callbacks cannot resume safely; there is no
  automatic rerun of interrupted work.
- Result cards are capped at 4,000 characters. UUID hex strings identify rows;
  events use monotonic integer IDs. All timestamps are UTC. Migrations and ledger
  mutations are transactional; events and Brief versions are immutable.

Task rows, Briefs, Runs, approvals, side effects, and results are storage contracts
only. Worker execution, Watchdog, scheduling, UI, memory, compression, and real
model integration belong to later steps.
