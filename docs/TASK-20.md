# TASK-20 — Live activity and streamed command output

Date: 2026-11-11. Base: `ca565c4`. Scope: `src/`, `tests/`, `client/src`,
`client/tests`, `docs/`. No new dependencies. `core.db`, `memory/` and the
root `tasks/` directory were not touched.

## 1. Goal

While the Router (r) works, the client shows *what it is doing right now*: a
running strip above the input box, click-to-expand streaming output for
`run_command`, and collapsed `✓`/`✕` result lines under the reply. Nothing about
this is durable: activities are never written to the Ledger and never change
message state.

## 2. Design choices

### 2.1 Transient, in-memory, never the Ledger

New module `src/lavender/router/activity.py`:

- `ActivityBus` — an in-memory ring buffer (last 500 records) with a monotonic
  `seq`, plus `subscribe()`/`unsubscribe()` wake-ups (the same shape as
  `Repository`). Nothing is persisted; a core restart starts the sequence over.
- `ActivityStream` — creates activities, throttles output and publishes the
  three transient kinds:
  - `activity.started {activity_id, conversation_id, message_ids, tool, summary, started_at}`
  - `activity.output {activity_id, stream, chunk}`
  - `activity.finished {activity_id, conversation_id, tool, ok, duration_ms, short_result}`
- `summarize(tool, arguments)` and `short_result(tool, value)` produce the
  human one-liners.

The Router owns one `ActivityStream` (`Router.activity`). `ToolContext` carries
the live `Activity` while a tool runs and exposes `activity_output(stream, text)`.

Every tool call goes through `Router.execute_fast` (fast tools) or
`HandleManager._execute` (slow handle tools). Both wrap the call — *including*
the permission `gate` — in an `activity.started` / `activity.finished` pair, so
even a blocked or failing tool produces a matched pair (`ok=false`). Nested
`context.perform(...)` sub-actions get their own nested activities.

Redaction is reused from `lavender.redaction`: every summary, `short_result`
and streamed chunk is passed through `redact()`. A summary is at most 80
characters (`ACTIVITY_SUMMARY_LIMIT`) and never contains file bodies or full
command output.

### 2.2 Summary vocabulary

| Tool | Summary |
|---|---|
| `ws_write` / `ws_edit` / `ws_read` | `写入|修改|读取 <path>` |
| `ws_list` | `查看目录 <path>` |
| `run_command` | `运行 <program> <args…>` |
| `web_fetch` | `抓取 <host>` |
| `web_search` | `搜索 <query>` |
| `search_archive` / `read_topic` | `查记忆：<query>` / `读记忆：<name>` |
| `create_script_task` / `create_worker_task` / `create_multi_step_task` | `开任务：<goal>` |
| `run_background` | `后台：<goal>` |
| `cancel_task` / `answer_task` / `retry_task` / `give_feedback` | `取消任务` / `回复任务` / `重试任务` / `记录反馈` |

### 2.3 Streaming `run_command`

`_run_command` now reads both pipes incrementally through `_pump` tasks instead
of `process.communicate()`; the model-facing result is unchanged (same 20 000
byte per-stream clip, same `truncated` flag, same sandbox failure handling).
Each chunk is mirrored to the activity feed after the ready-marker filter, so
the bootstrap's `LAVENDER_SANDBOX_READY` line never leaks into the UI. The final
`stdout`/`stderr` are byte-for-byte what they were before.

Throttling and limits (in `constants.py`):

- merge pending chunks for at most **300 ms** (`ACTIVITY_OUTPUT_THROTTLE_S`); a
  delayed task flushes whatever is buffered when no further output arrives;
- each emitted `activity.output` chunk is **≤ 4096 bytes**
  (`ACTIVITY_OUTPUT_CHUNK`), UTF-8 safe;
- at most **64 KiB** per activity (`ACTIVITY_OUTPUT_TOTAL`), after which one
  final `…(已截断)` chunk is sent and further output is dropped;
- finished activities flush their buffer synchronously before `activity.finished`.

### 2.4 Delivery: push over the existing WebSocket

The client already keeps a WebSocket (`GET /ws`) for the Ledger and reconnects
with a cursor, so this task **pushes activity directly over that connection**
rather than adding SSE: one connection, one reconnect loop, no second transport
to keep alive. Frames are `{"type": "activity", "activity": {seq, kind, …}}`.

Because activities are not in `core.db`, a reconnect needs some history; the
600-byte-per-line ring buffer above provides it:

- `GET /activity?after=<seq>&limit=` returns
  `{activities: [...], last_seq}` from the ring buffer (`/events`-shaped);
- the WebSocket takes `activity_after=<seq>`: a reconnecting client (cursor > 0)
  gets the missed frames backfilled, a fresh client (cursor 0) gets live frames
  only, so the strip is never seeded with stale history.
- The client keeps its activity cursor in memory only (not `localStorage`): a
  core restart resets `seq`, and the reducer keys rows by `activity_id`, so a
  lower `seq` is harmless.

### 2.5 `run_background` / Task worker progress

The Worker already emits `worker.progress` events; those now also carry
`task_id`/`run_id` so they can be mapped one-to-one. `Router._sync_task_activities()`
runs on the Router's existing wake-up loop (the loop already wakes on every
Ledger commit) and drains new events:

- `run.started` → `activity.started` with `summary = "后台：<goal>"` for
  background Tasks (`"任务：<goal>"` for single/multi-step);
- `worker.progress` → `activity.output(stream="progress")` (starting the
  activity first if the client attached late);
- `background.completed` / `background.failed` and terminal `task.updated` →
  `activity.finished` (`short_result` = summary or failure reason).

A run with no progress event therefore still produces exactly a
started/finished pair, and a second sync never replays durable events (its own
cursor). On startup the cursor is initialised to the newest Ledger id so history
is never replayed as live activity.

### 2.6 Client

- `client/src/activity.ts` — pure reducer (`reduceActivity`,
  `runningActivities`, `finishedActivities`, `visibleRunning`, durations).
  It is order-independent: output before start keeps a running row, finish
  before start creates a terminal row, a duplicate start after finish and late
  output are no-ops, and rows are keyed by `activity_id` and capped at 50.
- `client/src/activityView.tsx` — the UI (renamed from `Activity.tsx` to avoid
  a Windows case-insensitive collision with `activity.ts`):
  - **Activity strip**, above the input box: at most **3** running rows (newest
    first) with a purple `#BFA0FA` breathing dot (`bg-bot`), the redacted
    summary and live elapsed seconds; the rest collapse to `+N`.
  - Click a row to expand: `run_command` shows its streamed output in a
    monospace panel on a dark background, auto-scrolled to the bottom, capped at
    **240 px**; other tools show `short_result`.
  - **Finished** rows render under the reply as small grey lines
    `✓ 写入 notes.txt · 0.4s`; failures show `✕` in a muted red
    (`text-red-400/70`). All collapsed by default.
- `events.ts` gained `onActivity` + an in-memory activity cursor;
  `useWorkspace.ts` holds `activities`; `Chat.tsx` renders the strip and the
  finished lines; `App.tsx` passes them down. `api.ts` gained `getActivity()`
  and `websocketUrl(after, activityAfter)`. No new dependencies, pure black
  background and the existing purple palette only.

## 3. Files touched

- `src/lavender/router/activity.py` (new)
- `src/lavender/router/core.py` — `activity` stream, `execute_fast` wrapping,
  `_sync_task_activities`, loop wiring
- `src/lavender/router/handles.py` — slow-tool activities
- `src/lavender/router/tools.py` — `ToolContext.activity` / `activity_output`
- `src/lavender/router/workspace.py` — streamed `run_command`, ready-marker filter
- `src/lavender/server.py` — `GET /activity`, WebSocket activity push
- `src/lavender/tasks/worker_runner.py` — `worker.progress` carries `task_id`/`run_id`
- `src/lavender/constants.py` — activity limits
- `client/src/activity.ts`, `client/src/activityView.tsx` (new)
- `client/src/api.ts`, `events.ts`, `useWorkspace.ts`, `Chat.tsx`, `App.tsx`
- `client/tests/activity.test.mjs` (new)
- `tests/test_task20.py` (new)
- `.gitignore` — `router-workspace/`, `.tmp-*/`
- `docs/TASK-20.md` (this file)

## 4. Tests

### 4.1 Python — `tests/test_task20.py` (17 cases)

- summaries: all tools, short + human, clipped to 80 chars, no secrets
  (`api_key=…`, `sk-…`);
- `short_result` compact/redacted and `None` for no result;
- start/finish pair per tool call, correct summary/`message_ids`/duration, and
  `ok=false` on failure;
- activities are absent from the Ledger and do not change message state;
- output throttling/merge, chunk ≤ 4 KiB, 64 KiB truncation with `…(已截断)`,
  redaction in streamed chunks;
- `run_command` streams stdout **and** stderr into the activity while the
  model-facing result is unchanged, and the ready marker is filtered;
- `worker.progress` → activity, terminal Task update → `activity.finished`,
  no-progress runs still pair started/finished, failure is `ok=false`;
- the running Router really syncs background progress through its loop;
- `GET /activity` ring buffer + `after` cursor, WebSocket `activity` frame, and
  no history replay without a cursor.

### 4.2 Client — `client/tests/activity.test.mjs` (8 cases)

start/output/finish reduction, failure, output-before-start, finish-before-start,
late output / duplicate start / duplicate finish no-ops, stream ordering,
`visibleRunning` cap of 3 + `+N`, duration/elapsed formatting.

### 4.3 How the suite was run

`node` and `uv` are not on this shell's PATH; the project venv was used for
pytest and the Windows Node binary directly. Every command stayed under the
90 s budget, with a fresh `--basetemp` (the repo's `.pytest-tmp` is owned by an
old sandboxed run and cannot even be listed).

```
.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --basetemp=.tmp-t20<P> <files>
/mnt/e/Nodejs/node-v24.5.0-win-x64/node.exe --experimental-strip-types --test tests/*.test.mjs
/mnt/e/Nodejs/node-v24.5.0-win-x64/node.exe node_modules/typescript/bin/tsc --noEmit
/mnt/e/Nodejs/node-v24.5.0-win-x64/node.exe node_modules/vite/bin/vite.js build
```

### 4.4 Results (final runs)

| Command | Result |
|---|---|
| `tests/test_task20.py` | **17 passed** |
| `tests/test_task19.py` | **21 passed** |
| task20 + router + server + inbox + memory + cors + tasks + multistep | **97 passed** |
| rv10, rv11, rv2, review_fixes, llm_worker | **44 passed, 4 failed**¹ |
| fix07, rv7, rv8, rv9 | **76 passed, 1 failed**¹ |
| external, db, models, openai_compat, responses, dreaming, fix06*, g4, task09–15 | **271 passed** |
| worker | **18 passed** |
| sandbox + task19 + task20 | **108 passed, 1 failed**² |
| claude/codex/pi e2e | **3 skipped** |
| client `node --test` (activity + workspaceModel + chatHeader) | **20 passed** |
| client `tsc --noEmit` | **clean** |
| client `vite build` | **built in 328 ms** |

¹ Pre-existing environment failure: the five `test_rv2`/`test_fix07` cases run
Node `-e` and `require('./workspaceModel')` fails with `MODULE_NOT_FOUND`; this
also reproduces on pristine `HEAD` and is recorded in `docs/TASK-19.md` §3.

² `test_sandbox.py::test_native_workspace_accepts_mixed_short_and_long_paths`
needs 8.3 short names that this volume has disabled; pre-existing, unrelated.

No blocker remains.

## 5. Commit

`TASK-20: live activity + streamed command output` (no push).
