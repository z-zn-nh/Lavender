# TASK-01: core.db + interface models + Router skeleton (async handles, message ledger)

Design reference: docs/design-v3.md (Chinese). Sections 2.2, 2.3, 4, 5, 13 matter for this task. Do step 1 of section 13 only.

## Stack
- Python 3.12, managed with uv. The project is already initialized as package `lavender` (src layout) with pydantic v2, fastapi, uvicorn, pytest, pytest-asyncio installed in .venv. Use `uv run ...`. Set `UV_CACHE_DIR=.uv-cache` (repo-local) if uv needs a cache; the user cache is not writable from the sandbox. Add .uv-cache and .venv to .gitignore. Add other deps only if required.
- SQLite via stdlib sqlite3, WAL mode. Only the core process writes.
- No real LLM calls in this task (no API key available). The model module is an interface plus a scripted fake used by tests.

## Deliverables
1. `src/lavender/models/` - pydantic models for the three fixed interfaces:
   - core.db rows: Event, Task, Brief (versioned), Run, Approval, SideEffect, Result, Message (ledger row), Handle (async tool handle).
   - Worker JSON-line protocol: ticket.json (goal, verify, permissions, budget, context) and stdout events `progress`, `usage`, `side_effect`, `report` (status: delivered | stuck(question) | failed(reason)). Models only, no Worker runner yet.
   - Client API: HTTP POST /messages, GET /events?after=<last_event_id>, WebSocket /ws pushing events. Request/response models.
2. `src/lavender/db/` - schema creation + migrations (a `schema_version` table), repository functions. Tables: events (append-only, trust = user_typed|core|untrusted), tasks, briefs, runs (lease_until, usage, snapshot_ref, retry_count), approvals, side_effects, results, messages (ledger), handles. Write `docs/schema.md` generated from or kept in sync with the code.
3. `src/lavender/router/` - Router turn loop:
   - Batch-read: all unread user messages are taken together in one turn.
   - Message ledger: one row per user message; states open / waiting_handle / waiting_user / answered; `covered_by` reply id. One reply may cover several messages.
   - Slow tools return an async handle at once; the turn ends; handle is recorded in `handles`; its completion is appended as an event that wakes the Router for a new turn.
   - Code-enforced: a message classified as a correction is forwarded to the running handle it targets (handle receives it, no restart). A permission revoke ("stop", "don't send") is stored and checked before the next tool action, and persists for the conversation.
   - Two handles touching the same resource key (file path or account): lock, the later one queues.
   - Classification itself comes from the model (fake in tests).
   - Action-tier approval gate stub: tools tagged spend/delete/send/write_outside_workspace create an Approval row instead of running. Single-turn rule: after reading a file outside the workspace, any network tool in the same turn is treated as `send`. Resets each turn.
4. `src/lavender/model/` - `ModelClient` protocol (chat with tools, returns tool calls/text + usage) and `FakeModelClient` driven by a script.
5. `src/lavender/server.py` - FastAPI app exposing the client API over the core. Single process, asyncio.
6. Tests (pytest): ledger state transitions, batch read, handle lifecycle (start -> event -> Router wakes), correction forwarding, revoke-before-next-action, resource lock queueing, approval gate incl. read-then-network rule, events replay (rebuild ledger state from events table and compare). `uv run pytest` must pass.

## Out of scope (do not build)
Workers runner, Watchdog, Tasks execution, scheduling, Inbox UI, Tauri, memory/Dreaming, Epoch compression, real DeepSeek calls. No checksums, compat layers, or config systems nobody reads yet.

## Done means
- `uv run pytest` green.
- `README.md`: how to run tests and the server, plus a short list of decisions you made that the design doc left open.
- Commit to git with a clear message. Do not push.
