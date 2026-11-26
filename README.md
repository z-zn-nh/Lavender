# Lavender core

## Browser plugin

The optional `browser` Router plugin starts a separate background Chrome only
when needed. It uses a private `browser-profile/` and loopback CDP. Set
`LAVENDER_CHROME` to override `E:\Google\Google_1\Chrome\Application\chrome.exe`.
`GET /browser/status` reports whether the executable is available without
starting Chrome. HTTP(S) requests to non-public addresses are blocked by default;
set `LAVENDER_BROWSER_ALLOW_PRIVATE=1` only if you intend to permit LAN access.
CDP checks are not a substitute for an egress firewall, especially for WebSocket
and other traffic outside the Fetch domain.

Page text is untrusted. Screenshots are saved under `router-workspace/`. Page
actions can specify `target_id`, and element actions accept either CSS or an
accessibility role/name. Clicks and form submissions require approval for the
specific page and element. `GET /connectors/browser` lists site login records;
`POST /connectors/browser/logout?site=...` clears that site's cookies. Lavender
stores only connector metadata, not passwords or exported cookies.

TASK-01 implements the first prototype step in [design-v3](docs/design-v3.md):
SQLite state and events, typed interfaces, an asyncio Router with background tool
handles, and a FastAPI client API. TASK-02 adds script Tasks with schedules, a
script runner, notifications, and read-only task endpoints. TASK-03 adds
single-step Worker Runs with an external or built-in Worker command, acceptance,
snapshots, retries, and result/stuck/paused/failed cards. TASK-05 adds the Tauri
desktop client in `client/`. Python 3.12 and uv are required.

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

Without `LAVENDER_MODEL_API_KEY`, the server acknowledges messages in offline mode
and makes no LLM or external tool calls. Tests inject `FakeModelClient` scripts
and registered tools through `create_app(db_path, model, tools, workspace)` or
`Router` directly.

```powershell
Invoke-RestMethod http://127.0.0.1:8000/messages -Method Post -ContentType application/json -Body '{"conversation_id":"default","content":"Hello"}'
Invoke-RestMethod 'http://127.0.0.1:8000/events?after=0'
```

The legacy LLM Coordinator has been retired. Existing `coordinator_enabled` fields,
`event_owners`, and historical Coordinator events remain readable; owner rows are
shown as disabled under `GET /sources/legacy-bindings`. Old source/thread keys are
not inferred as RSS identities. Rebind explicitly from the Connectors settings.
`POST /tasks` with `coordinator: true` returns 409 without creating a Task. RSS
continues through explicit W5m bindings and the independent Flash judge. Rollback
must stop ingest first and preserve newly received facts; do not run an old binary
against a newer schema or restore an old database over new facts without review.

## GitHub notifications (P2)

Supply `LAVENDER_GITHUB_TOKEN` in the core's private launch environment, like a
model API key. Do not put it in a committed config or in the command line. Use a
classic PAT or fine-grained PAT with only read access to notifications; no `repo`
scope is required. Lavender treats the token as an opaque bearer credential and
never logs or persists it. Without a token the source is disabled; remove it from the launch environment
and restart the core to turn polling off. Set `LAVENDER_GITHUB_PARTICIPATING=1`
to limit polling to participating notifications; the default is all unread
notifications, including watched repositories.

`GET /sources/github/status` reports enablement, last outcome, HTTP status and
next eligible poll without disclosing the token. The first successful poll for
that filter only records a baseline; new thread versions thereafter go through
existing event rules, optional screening and the external inbox. Use `github`
as the event rule's source. A local user can bind an exact notification thread
ID (`thread_key` from the inbox) to an existing Lead dossier with
`POST /sources/github/bindings` and JSON `{"thread_id":"123","task_id":"…"}`;
`GET /sources/github/bindings` lists bindings. Known owners receive an untrusted
fact without screening. Keep one GitHub account per database; rotating a token
for the same account keeps the baseline and bindings.

Only `GET /notifications` is called: Lavender never marks threads read or
fetches comments or subject details. Links to issues and PRs go straight to
GitHub; a release or check suite without a mappable web URL links to the
repository's Releases or Actions page. Scans are capped at 20 pages of 50 items;
if GitHub advertises more pages, the scan fails visibly rather than advancing a
partial baseline or validator.

## Local directory watch (P3)

Set `LAVENDER_LOCAL_DIR_WATCH` in the core's launch environment to a JSON map
of aliases to absolute local directories. Unset it (or set it to `{}`) to
silently disable watching. Example in PowerShell:

```powershell
$env:LAVENDER_LOCAL_DIR_WATCH = '{"notes":"D:/Inbox/Notes","exports":"D:/Reports/Exports"}'
$env:LAVENDER_LOCAL_DIR_INTERVAL_S = '30'
$env:LAVENDER_LOCAL_DIR_IGNORE = '["*.bak","drafts/*"]'
```

The default interval is 30 seconds (minimum 10). Extra globs match names or,
when they contain `/`, paths relative to the watch root. `.git`, `node_modules`,
`__pycache__` and common temporary/lock files are ignored by default. Drive and
home roots, system directories, the database's parent, and Lavender data
directories are not watchable. Symlinks and Windows junctions are not followed.
A watch scans up to 2,000 entries in each directory, 10,000 per scan and eight
subdirectory levels; truncation is logged once per watch per process.

Use `local_dir` as the event rule's source. The first scan establishes a
SQLite baseline without sending events, and restarts keep that baseline.
Events contain only the alias, relative path, change type, byte size and
nanosecond modification time. New and modified files must be unchanged in two
successive snapshots. Renames are best effort; entries hidden by scan limits
are not treated as deleted. File contents are never read.

## Model API (TASK-11 / TASK-12)

The stdlib-only `OpenAICompatClient` supports two streaming protocols. Set
`LAVENDER_MODEL_API=chat` (default) for `POST {base}/chat/completions`, or
`LAVENDER_MODEL_API=responses` for `POST {base}/responses`. Both use the same
`LAVENDER_MODEL_API_KEY`, `LAVENDER_MODEL_BASE_URL` (default
`https://api.deepseek.com/v1`), and `LAVENDER_MODEL` (default
`deepseek-v4.1-flash`). Keep credentials in the launch environment. When a key is
present, invalid API mode, URL, key format, or empty model name fails configuration
before any request; diagnostics name the field without echoing its value.
`LAVENDER_MODEL_USER_AGENT` sets the HTTP `User-Agent` for both modes (default
`Lavender/0.1` when unset or blank).

Router classification, actions, summaries, and Dreaming share the selected client
and the same `ChatResponse` contract: text, tool calls, classifications, and usage
(input, output, and cached tokens). Responses translates system prompts to
`instructions`, messages to `input`, and function tools to the Responses schema.
Native assistant/tool histories map to `function_call`/`function_call_output`
items with matching call IDs. Router `ToolResult` context is rendered as untrusted
text. The built-in Worker sends its accumulated tool calls and results as native
assistant/tool history, with results marked untrusted, in both modes. Its CLI
shares this client and configuration by default; see its model selection below.

Both modes stream and retry transport failures and incomplete streams up to three
times with backoff. HTTP errors include their status and a short redacted provider
message. HTTP 402/408/409/425/429, all 5xx responses, and rate/load-limit errors
use `RetryableModelError`; authentication errors are not retried. Responses output
is accepted only after `response.completed`, so failed or truncated streams never
return partial tool calls. See [TASK-11](docs/TASK-11.md) for protocol details and
local HTTP tests.

On this workstation, `D:\window-mcp\workspace\start-lavender-any.ps1` reads
`providers.any.apiKey` from `C:\Users\30130\.pi\agent\models.json` at launch and
starts the server with `https://anyrouter.top/v1`, `gpt-6-astra`, and `responses`.
It keeps the key in process memory/environment and writes no credential file.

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
artifacts are exactly those two workspace-relative paths plus the exit code as a
string. The sha256 of stdout is written to the `output_digest` field of the
`result.created` / `result.silent` event payload (it is not stored in `artifacts`).
The scheduler runs queued one-off runs and due schedules, one run per Task at a
time. It skips a fire while the previous run is still going and records
`schedule.skipped`.

`notify=always` always writes `result.created`; `never` only writes
`result.silent`. `on_change` compares the new output digest with the digest of the
previous result event for the same Task: equal writes `result.silent`, changed
writes `result.created`. Failures write `run.failed` with the exit code or timeout
and the stderr tail. Events carrying script output are `untrusted`.

Read-only `GET /tasks` and `GET /tasks/{id}` return `{task, brief, schedule,
runs, results}`; only the 10 most recent runs are included. There are no write
endpoints: only the Router creates or changes Tasks.

**Scripts currently run with full user permissions.** There is no sandbox and no
network restriction in this step.

## Worker Tasks (step 3)

The trusted, fast Router tools are `create_worker_task`, `answer_task`,
`retry_task`, and the shared `cancel_task`. `create_worker_task` accepts `goal`, an
optional `verify`, and an optional `budget`. The Worker command is not a
model-visible parameter: `WorkerRunner(worker_argv=...)` is the test injection
point and the default is the built-in `[sys.executable, "-m", "lavender.worker"]`.

`verify` is a list of argv lists. Every command is executed with
`create_subprocess_exec` (never through a shell) with cwd = the Task blackboard.
Each `argv[0]` must be one of:

- an existing `.py` file inside the workspace, run with `sys.executable`;
- the literal `pytest`, rewritten to `[sys.executable, "-m", "pytest", ...]`.

Any other form is rejected by `create_worker_task`.

Each single-step Task runs in `workspace/tasks/<task_id>/`, which is its
blackboard. Before every Run the directory is copied to
`workspace/.lavender/snapshots/<run_id>/`; the ticket is written to
`workspace/.lavender/runs/<run_id>/ticket.json`. A failed or killed Run is rolled
back and its dirty tree is kept in `tasks/<task_id>/.failed_runs/<run_id>/`.
A stuck Run is not rolled back.

Internal `.lavender-cli-tmp` and `.failed_runs` paths are excluded from snapshots,
step merges and deliverable artifact lists. CLI temporary state at every depth
is removed only after its process tree drains, including after timeout or
cancellation. Windows cleanup deletes through verified handles without following
junctions. Rollback cleans that state before moving whole entries to the failed-run
archive; cleanup errors or file/directory conflicts mark rollback incomplete and
stop automatic retries.
See [TASK-09](docs/TASK-09.md) for the Codex state setup and
[TASK-10](docs/TASK-10.md) for Claude/pi state setup and opt-in smoke tests.

The ticket context includes the previous Run count and last result, handoff note,
user answer, and on retry an epitaph with dead ends and side effects already
recorded. Worker stdout is JSON lines: `progress`, `usage`, `side_effect`, and one
final `report` (`delivered`, `stuck`, or `failed`). Invalid JSON, output after the
report, closing stdout while the process stays alive, or exit without a report
fails the Run. Usage is accumulated into the Run; exceeding `max_tokens` or
`max_seconds`, or missing a heartbeat for 60 seconds by default, kills the process
tree. Every stdout line renews the Run lease.

Delivered reports run the Brief `verify` commands in order with cwd = the
blackboard. A verify failure is a failed Run. Protocol and verify failures retry at
most twice with a fresh Run; then the Task waits for the user and writes
`card.inserted` with kind `task_paused` and retry/cancel buttons. Failures that are
not retryable at all (model configuration/authentication errors, heartbeat loss,
wall clock, token budget, launch failure, lease expiry after a restart) go straight
to `waiting_user` with `card.inserted`
kind `task_failed`, `retryable: false`, and the same retry/cancel buttons, so
`retry_task` still works. Stuck writes `card.inserted` with kind `task_stuck` and
the question.

Delivered writes a `Result` and `result.created`. The result card's
`waiting_user` uses the simple definition: it is true when no new user message has
appeared in the conversation since the Task was created. `answer_task` only accepts
a stuck Task and carries the question as the handoff note; `retry_task` accepts a
Task that is `waiting_user` after a failed Run. `cancel_task` also kills a running
Worker. Router cancellation requires an explicit user request for that Task:
classification records `cancel_task_ids` as an untrusted `task.cancel_requested`
event tied to the user message. The tool checks that the request targets this Task
and belongs to an actionable message in the current call and conversation.
An old, paused, failed, or similar Task is mentioned rather than cancelled as
cleanup. The Inbox's explicit cancel action continues to work directly.

`task.answer` carries only the model-supplied answer, and `task.handoff` only the
Worker-supplied question; both events are `untrusted`. No part of that chain is
`user_typed`. The Scheduler fallback `run.failed` is `untrusted` too.

Shutdown cancels the active Run and leaves `task.status` and the schedule
untouched; only an explicit `cancel_task` moves a Task to `cancelled`.

Worker output events are `untrusted`. The built-in Worker and its Watchdog enforce
tool paths and loop limits. External CLI processes have the Windows write sandbox
described in [TASK-08](docs/TASK-08.md).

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
- Router classify/action requests include the current local ISO date/time, UTC
  offset, and IANA timezone using the core's existing `constants.DREAM_TIMEZONE`
  setting (default `Asia/Shanghai`). The clock is rendered last, after events,
  messages and tool results, keeping the stable prompt prefix unchanged.
  Router answers current time/date directly from `context.clock`, including in
  mixed requests; it never delegates the clock question or adds `date` to a Task.
- Lavender is the user's main chat partner: natural spoken Chinese when the user
  speaks Chinese, following the user's language, conclusion first, warm and able
  to banter, usually in 1–3 short sentences. Replies use plain text because Chat
  renders plain text. The stable prompt keeps internal IDs, codes, tool names and
  paths out of chat unless requested, retells finished results, and uses memory
  without announcing memory operations. Creation replies naturally describe the
  intended work rather than issuing a creation receipt.
- Current states for Tasks created this turn are included in context. If a Task
  moves to `completed`, `failed`, `cancelled`, or `waiting_user` while a reply is
  generated, the core preserves its answers and appends deterministic Chinese,
  such as “刚看了下，这个任务已经做完了。”, without IDs or another model call.
  Multiple tasks use creation order (“第1个任务”). Ordinary startup transitions
  such as `pending` to `running` leave the reply unchanged.
- Before saving a Router reply (including questions and slow-tool acknowledgments),
  a deterministic safety net strips clear bold, heading, list and short inline-code
  wrappers. It preserves indentation and fenced code contents. Explicit requests
  for code, commands or literal text pass through conservatively; the prompt still
  asks for plain text. Tool results and memory contents are untouched. See
  [TASK-14](docs/TASK-14.md) for the exact boundary and offline regressions.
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
- `task:<id>` is registered for `cancel_task`, but these Task tools are fast tools,
  so they never pass through `HandleManager`: the key only participates in revoke
  matching and does not lock anything. Per-Task exclusivity comes from the
  scheduler's per-Task run slot.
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
- Shutting down the scheduler cancels running Runs only. Task rows and schedules
  are left alone, so a restart keeps firing a scheduled Task.
- Result cards are capped at 4,000 characters. UUID hex strings identify rows;
  events use monotonic integer IDs. All timestamps are UTC. Migrations and ledger
  mutations are transactional; events and Brief versions are immutable.
- The schedule rule is part of the immutable Brief; `schedules` holds only mutable
  firing state. A `once` schedule already in the past at creation runs immediately,
  like a one-off without a schedule.
- `on_change` compares the `output_digest` in the previous `result.created` /
  `result.silent` event payload; there is no separate hash column and `artifacts`
  stays the two paths plus the exit code. `Scheduler.tick` fails any running Run
  whose lease expired, at every tick, not only at startup.
- Worker retries run inside the same scheduler slot, so a Task never has two
  active Runs. Heartbeat, wall-clock, token, and launch failures are treated as
  non-retryable but still land in `waiting_user` with a `task_failed` card. Verify
  and Worker protocol failures retry twice. Snapshot and ticket paths are
  workspace-relative in the Run row and events.

Task rows, Briefs, Runs, approvals, side effects, and results are storage contracts
used by the Inbox, Brief editing, and multi-step Tasks.

## External CLI sandbox (TASK-08)

On Windows, the external adapter launches CLI processes with a Low integrity token
with privileges removed, inside a kill-on-close Job Object without breakaway.
Only the task tree and its temporary directory are labeled Low; DACLs and ancestor
directories are untouched. Low IL blocks writes to ordinary Medium/High objects,
but other writable Low objects remain writable. Reads and network are unrestricted.
`LAVENDER_EXTERNAL_SANDBOX=0` explicitly disables this sandbox; the default is on
for Windows. Setup errors fail the Run without an unsandboxed fallback.
The trusted adapter starts with `python -I`. The runner sets `LAVENDER_TASKS_ROOT`
to its configured `<workspace>/tasks`; sandbox entry points reject targets outside
that root and shared roots such as the repository or user profile.

The core, built-in LLM Worker, script tasks, and verification commands retain their
existing permissions. POSIX keeps its process-group management. See [TASK-08](docs/TASK-08.md)
for supported Windows sessions, filesystem limits, CLI state directories, and the
native lifecycle and isolation tests validated in a normal non-admin Windows session.

## Built-in LLM Worker (TASK-03b)

`create_worker_task` and the default `WorkerRunner` use
`python -m lavender.worker <ticket.json>`. The loop exposes
`read_file`, `write_file`, `list_dir`, and `finish`, all confined to the Task working directory,
and truncates tool output to 3000 characters per call and 10000 per turn (`lavender.constants`).
The Worker-side Watchdog stops on: the same tool with the same arguments 3 times, the same error
3 times, A-B-A-B oscillation, an unchanged state fingerprint for 8 turns (stuck), a second path
overreach, or `max_seconds`. The Runner still enforces heartbeat, wall-clock, and token budgets.

The Worker has its own system prompt and only those four tools. It retains ordered
call arguments and results throughout the Run, including errors and read-back
content; each turn's results are clipped before entering history. A successful
write is a receipt, and requested read-back uses `read_file`. After a matching
read-back completes the requested work, the Worker is instructed to call `finish`
immediately and report the content. A concrete mismatch can still be corrected.
See [TASK-13](docs/TASK-13.md) for the live-run diagnosis and offline regressions.

`LAVENDER_WORKER_MODEL` selects the built-in Worker's model:

- Unset or `inherit`: use the Router's `LAVENDER_MODEL_BASE_URL`,
  `LAVENDER_MODEL_API_KEY`, `LAVENDER_MODEL`, `LAVENDER_MODEL_API`, and
  `LAVENDER_MODEL_USER_AGENT`, including the same defaults and support for both
  `chat` and `responses`.
- An explicit model name: override only the model; keep the same base URL, key,
  API mode, and User-Agent. For example, `cline-pass/deepseek-v4.1-flash`.
- `fake:<path.json>`: load a scripted `FakeModelClient` for offline tests.

The core passes only those five known model variables to the real built-in Worker
through its subprocess environment. It removes all `LAVENDER_MODEL_*` variables
and `LAVENDER_MODEL` for external CLI adapters, custom Worker commands, and fake
Workers. Configuration is never added to tickets, logs, events, or run files.
External CLIs continue to use their own provider/auth configuration.

A missing key or invalid configuration reports `failed` with `retryable: false`:
one Run, a `task_failed` card, and `waiting_user`, with manual retry/cancel still
available. HTTP authentication errors also stop without automatic Run retries.
Older failed reports that omit `retryable` retain their existing retry behavior.
The Router server still starts in offline mode when its key is absent.
See [TASK-12](docs/TASK-12.md) for local HTTP and race regressions.

`Budget` has no turn limit field yet. All thresholds are pending experiment.

## Desktop client (TASK-05)

The core serves the Tauri client over HTTP/WebSocket. It still listens on
`127.0.0.1` only and has no authentication; `LAVENDER_HOST` and `LAVENDER_PORT`
override the address. `LAVENDER_CORS_ORIGINS` (comma-separated) overrides the
allowed browser origins (`http://localhost:1420`, `http://tauri.localhost`,
`https://tauri.localhost`, `tauri://localhost`).

```powershell
uv run lavender
# or: uv run python -m lavender.server
```

In `client/`:

```powershell
pnpm install
pnpm tauri dev
```

`pnpm tauri dev` also starts the core if its loopback health check fails. On
Windows, it runs the repository-root `start-lavender-guard.ps1` in the foreground
inside the client's managed process tree. Run `uv sync` first to prepare the
virtual environment; the launcher uses its `Scripts\python.exe` directly and
passes through the core's exit code. The installed client does not bundle the
checkout, Python environment, or launcher. It finds a checkout in this order:

1. The `LAVENDER_REPO_ROOT` environment variable.
2. `repo_root` in the Tauri app config directory's `lavender.json` (on Windows,
   `%APPDATA%\com.zining.lavender\lavender.json`). For example:
   `{"repo_root":"D:/path/to/Lavender"}`. A missing file is fine.
3. The executable's directory and its ancestors, looking for both the launcher
   and `src/lavender`.
4. The original build checkout, if it still contains the launcher.

Every candidate must contain `start-lavender-guard.ps1`. An invalid explicit
configuration or a missing launcher stops automatic retries with an actionable
message. After correcting the configuration, use the tray's **重启核心** (for a
changed environment variable, restart the client so it inherits the change).

The script uses its own directory as the repository root when run directly.
Optional overrides are absolute Windows paths: `LAVENDER_REPO_ROOT` for the
working directory, `LAVENDER_VENV` for the virtual environment (default
`<repo>\.venv`), and `LAVENDER_LOG_DIR` for logs (default `<repo>\logs`). The
launcher creates the log directory and appends stdout and stderr to
`core-yyyyMMdd.log`, using the local date at launch. The tray's **打开日志目录**
opens the same directory and reports resolution or open errors. If the launcher
fails, the client can include its exit status and PowerShell stderr in the failure
message. Extended Windows paths (`\\?\` and `\\?\UNC\`) are converted to normal
paths; paths at or above 260 characters are rejected with a diagnostic rather
than passed to Windows PowerShell 5.1. Model credentials and `LAVENDER_USAGE_GUARD` are
inherited from the launch environment; the script does not supply test quotas
or credentials. See [usage guard configuration](docs/schema.md).

`pnpm build` runs `tsc` and Vite. The client reads the core address from
`VITE_LAVENDER_URL` (default `http://127.0.0.1:8000`); the packaged CSP in
`client/src-tauri/tauri.conf.json` fixes `connect-src` to `http://127.0.0.1:8000`
and `ws://127.0.0.1:8000` and restricts `img-src` to `'self' data: blob: http://127.0.0.1:8000`
(update `tauri.conf.json` if packaging against a different `VITE_LAVENDER_URL` port;
card images still block loopback and external URLs).
The window has a Chat pane for the `default` conversation and an Inbox backed by `GET /inbox`,
`GET /inbox/{id}`, and `POST /inbox/{id}/actions`. Events stream over
`WS /ws?after=<last_event_id>` after a `GET /events` catch-up; the cursor is kept
in `localStorage`.

`GET /inbox` returns only `tasks`: pending approvals, tasks waiting for the user,
and tasks with published result cards (including completed one-off tasks).
Running tasks without these items and silent results stay out of the default list.
The client has no memory list, undo button, memory page or “Show all” toggle.
`GET /inbox?all=1` remains available to API callers for task history, with the same
memory-free response shape; conversation-level approvals retain their Chat cards.

Nightly distillation and the memory store continue independently. The existing
`POST /memory/profile/revert` is retained as an API only. Find the latest eligible
`memory.profile_changed` event through `GET /events` and submit `{"event_id": <id>}`.
The ID is required (422 if missing); stale, edited or already reverted targets
return 409 without changing an earlier version. Only `PROFILE.md` is committed
by undo. [TASK-14](docs/TASK-14.md) supersedes TASK-10's memory UI.

## Gmail mail source (P5)

The optional Gmail connector uses the official Gmail REST API and only requests
`gmail.readonly`. P5 was tested with fake Google HTTP responses; a real Google
Cloud project or account is not needed for development or tests.

1. In [Google Cloud Console](https://console.cloud.google.com/), select your own
   project, enable **Gmail API**, and configure the OAuth consent screen in
   **Google Auth Platform**. Add your Gmail account as a test user if the app is
   in **Testing**. For an External app in Testing, [Google documents that
   refresh tokens expire after 7 days](https://developers.google.com/identity/protocols/oauth2#expiration)
   when the requested scopes include Gmail (the exception is limited to basic
   identity scopes). For personal use, consider changing the app to **In
   production / Published** instead; the first authorization will show an
   unverified-app warning. Add the `gmail.readonly` scope.
2. In **Clients**, create an OAuth client with application type **Desktop app**.
   Use its client ID and secret only in the environment that starts Lavender.
   A fixed redirect URI is not needed: Lavender binds a random port on `127.0.0.1`.

   ```powershell
   $env:LAVENDER_GMAIL_CLIENT_ID = '<desktop client ID>'
   $env:LAVENDER_GMAIL_CLIENT_SECRET = '<desktop client secret>'
   uv run lavender
   ```

3. Start Lavender on the same machine. In the desktop client, open the tray
   menu and choose **连接 Gmail** to open the Google consent page in your
   default browser; complete authorization within five minutes. Choose
   **断开 Gmail** from the same menu to remove the core's local credentials.
   Alternatively, send `POST /sources/mail/authorize` yourself (for example,
   `Invoke-RestMethod -Method Post http://127.0.0.1:8000/sources/mail/authorize`)
   and open the returned `authorization_url`. Do not share the URL.
   `GET /sources/mail/status` shows authorization and poll status.
   `POST /sources/mail/revoke` cancels pending consent and deletes local
   credentials; it does not revoke access in your Google account or delete
   previously received events. Manage the Google-side grant separately in your
   Google Account settings.

The core removes both configuration variables from its own environment on
startup. The refresh token is stored in `.lavender/gmail/refresh-token.json` in
Lavender's data workspace, not SQLite. The dedicated directory and file use a
current-user-only Windows ACL (NTFS or an equivalent ACL-capable volume is
required), or modes `0700` and `0600` on POSIX. The file is not separately
encrypted; do not share or back it up to an untrusted location. The access token
is memory-only. Without configuration and authorization there is no polling.

The connector polls at most once per 60 seconds, with exponential backoff for
rate limits and server failures and support for `Retry-After`. The first poll
and recovery from an expired Gmail history cursor only establish a baseline.
Restarts resume the saved cursor; Gmail message IDs deduplicate receipts. Mail
arrives as untrusted `email` events with the sender, subject, a cleaned snippet
(up to 400 characters), and a Gmail thread link. No full body, attachments, or
mail write operations are used.
