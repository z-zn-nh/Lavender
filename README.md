# Lavender core

TASK-01 implements the first prototype step in [design-v3](docs/design-v3.md):
SQLite state and events, typed interfaces, an asyncio Router with background tool
handles, and a FastAPI client API. TASK-02 adds script Tasks with schedules, a
script runner, notifications, and read-only task endpoints. TASK-03a adds
single-step Worker Runs with an external Worker command, acceptance, snapshots,
retries, and result/stuck/paused cards. Python 3.12 and uv are required.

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
writer, tool resource locks, and the scheduler. The database is `core.db` in the
current directory.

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
  `stuck` report requires a question; `failed` requires a reason. The Worker Runner
  enforces stream ordering and the final-report rule.

The database schema and event projection contract are in [docs/schema.md](docs/schema.md).
Regenerate it after changing migrations with `uv run python -m lavender.db.schema`.

## Script Tasks

The server registers two trusted, fast Router tools with no approval gate:
`create_script_task` and `cancel_task`. A Script Brief lives in the latest
`briefs.context` and contains:

- `script.argv`: argv[0] must be an existing `.py` file inside the workspace; it is
  run with `sys.executable` and the remaining entries as arguments. No shell.
  `timeout_s` defaults to 60.
- `schedule`: omitted for a one-off, or one of `{kind: "once", at}`,
  `{kind: "interval", seconds}`, `{kind: "daily", time, timezone}`,
  `{kind: "weekly", days, time, timezone}`. Weekdays are 0 (Monday) to 6 (Sunday);
  times are `HH:MM`; time zones use `zoneinfo`.
- `misfire_policy`: `run_once` (default, one make-up run at startup) or `skip`.
- `notify`: `on_change` (default), `always`, or `never`.

Scripts run with cwd = the workspace. Full stdout and stderr are written to
`workspace/.lavender/runs/<run_id>/stdout.txt` and `stderr.txt`; the result's
artifacts are those workspace-relative paths plus the exit code. The scheduler
runs queued one-off runs and due schedules, one run per Task at a time. It skips a
fire while the previous run is still going and records `schedule.skipped`.
`on_change` compares the new 3000-character stdout summary with the last result:
equal writes `result.silent`, changed writes `result.created`. Failures write
`run.failed` with the exit code or timeout and the stderr tail. Events carrying
script output are `untrusted`.

Read-only `GET /tasks` and `GET /tasks/{id}` return `{task, brief, schedule,
runs, results}`; only the 10 most recent runs are included. There are no write
endpoints: only the Router creates or changes Tasks.

**Scripts currently run with full user permissions.** There is no sandbox and no
network restriction in this step.

## Worker Tasks (step 3a)

The trusted, fast Router tools are `create_worker_task`, `answer_task`,
`retry_task`, and the shared `cancel_task`. `create_worker_task` accepts `goal`,
optional `verify` commands, an optional `budget`, and an optional `worker_argv`.
This step always runs an external command; the default
`[sys.executable, "-m", "lavender.worker"]` is reserved for the built-in Worker in
step 3b.

Each single-step Task runs in `workspace/tasks/<task_id>/`, which is its
blackboard. Before every Run the directory is copied to
`workspace/.lavender/snapshots/<run_id>/`; the ticket is written to
`workspace/.lavender/runs/<run_id>/ticket.json`. A failed or killed Run is rolled
back and its dirty tree is kept in `tasks/<task_id>/.failed_runs/<run_id>/`.
A stuck Run is not rolled back.

The ticket context includes the previous Run count and last result, handoff note,
user answer, and on retry an epitaph with dead ends and side effects already
recorded. Worker stdout is JSON lines: `progress`, `usage`, `side_effect`, and one
final `report` (`delivered`, `stuck`, or `failed`). Invalid JSON, output after the
report, or exit without a report fails the Run. Usage is accumulated into the Run;
exceeding `max_tokens` or `max_seconds`, or missing a heartbeat for 60 seconds by
default, kills the process tree.

Delivered reports run the Brief `verify` commands in order with cwd = the
blackboard. A verify failure is a failed Run. Failures retry at most twice with a
fresh Run; then the Task waits for the user and writes `card.inserted` with kind
`task_paused` and retry/cancel buttons. Stuck writes `card.inserted` with kind
`task_stuck` and the question. Delivered writes a `Result` and `result.created`;
the payload records whether the source conversation message is still open.
`answer_task` only accepts a stuck Task and carries the question as the handoff
note; `retry_task` only accepts a paused Task. `cancel_task` also kills a running
Worker.

Worker output events are `untrusted`. There is no built-in LLM Worker, infinite
loop detector, overreach brake, tool-output truncation, real model client, or
sandbox in this step.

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
- The schedule rule is part of the immutable Brief; `schedules` holds only mutable
  firing state. A `once` schedule already in the past at creation runs immediately,
  like a one-off without a schedule.
- `on_change` compares the stored 3000-character summary rather than the full
  stdout (there is no separate hash column). The scheduler's per-Task run slot
  enforces `task:<id>` concurrency; `cancel_task` registers `task:<id>` as its
  resource key.
- Worker retries run inside the same scheduler slot, so a Task never has two
  active Runs. Heartbeat, wall-clock, token, and launch failures are treated as
  non-retryable; verify and Worker protocol failures retry twice. Snapshot and
  ticket paths are workspace-relative in the Run row and events.

Task rows, Briefs, Runs, approvals, side effects, and results are storage contracts
for later steps. The built-in LLM Worker, infinite-loop detection, overreach
braking, tool-output truncation, real model integration, Brief editing, the Inbox
UI, and sandboxing belong to later steps.


## Built-in LLM Worker (TASK-03b)

`create_worker_task` defaults to `python -m lavender.worker <ticket.json>`. The loop exposes
`read_file`, `write_file`, `list_dir`, and `finish`, all confined to the Task working directory,
and truncates tool output to 3000 characters per call and 10000 per turn (`lavender.constants`).
The Worker-side Watchdog stops on: the same tool with the same arguments 3 times, the same error
3 times, A-B-A-B oscillation, an unchanged state fingerprint for 8 turns (stuck), a second path
overreach, or `max_seconds`. The Runner still enforces heartbeat, wall-clock, and token budgets.

`LAVENDER_WORKER_MODEL=fake:<path.json>` loads a scripted `FakeModelClient` for tests. No real
model client is connected yet; any other value makes the Worker report failed. `Budget` has no
turn limit field yet. All thresholds are pending experiment.
