# TASK-02: Script Tasks and Scheduling (Prototype Step 2)

Source: docs/design-v3.md §3.1, §3.4, §5, §6, §13 step 2. Prerequisite: TASK-01 (commits ed4d1d0, d46f5c4, 15b35af).

## Goal

Get the full chain running without spending tokens: the Router opens a script Task → the core runs the script on its schedule → the run is recorded in runs/results → the outcome is reported to the client through events, following the notification rules.

## What to build

1. **Migration 2** (do not modify Migration 1).
   - New table `schedules`. It holds only mutable state: task_id (primary key, references tasks), next_fire_at, last_fire_at, enabled.
   - The schedule rule itself lives in the Brief and goes with the Brief's version.
   - Also fix the hard-coded `schema.py` generator (it hard-codes Migration 1 and version number 1). It must output every migration and the latest version. Regenerate `docs/schema.md`.
2. **Script Brief** (pydantic model, stored in `briefs.context`):
   - `script`:
     - `argv`: a list. argv[0] must be the path of a `.py` file inside the workspace; it is run with `sys.executable`. The rest are arguments. Do not go through a shell.
     - `timeout_s`: default 60.
   - `schedule`: may be empty, which means a one-off. Otherwise one of:
     - `{kind: "once", at}`
     - `{kind: "interval", seconds}`
     - `{kind: "daily", time, timezone}`
     - `{kind: "weekly", days, time, timezone}`
     - Use zoneinfo for time zones. No cron, and no new dependencies.
   - `misfire_policy`: `"run_once"` (default; at startup, missed fires are made up with a single run) or `"skip"`.
   - `notify`: `"on_change"` (default), `"always"` or `"never"`.
3. **Script Runner**:
   - Start the process with asyncio subprocess, with cwd set to the workspace.
   - When it times out, kill the process tree: on Windows `taskkill /T /F /PID`, on other systems a process group.
   - Write stdout and stderr in full to `workspace/.lavender/runs/<run_id>/stdout.txt` and `stderr.txt`.
   - The result card's summary is the tail of stdout, truncated to 3000 characters. artifacts lists those two file paths and the exit code.
   - Run status: pending → running (with a lease) → delivered on exit code 0, failed otherwise.
   - Scripts are not retried automatically. A scheduled Task waits for its next fire. A one-off Task becomes failed after a failure, and completed after a success.
4. **Scheduler**:
   - An asyncio background loop, started and stopped with the server's lifespan.
   - Inject `now()` and the sleep function so the tests can control time.
   - Do not run the same Task concurrently. If the previous run is still going when it is time to fire, skip this fire and record an event.
   - At startup:
     - Mark any run still `running` whose lease has expired as failed, and record an event.
     - Handle missed fires according to `misfire_policy`.
   - Then compute next_fire_at from the current time.
5. **Notifications** (design §6):
   - When `notify=on_change`, compare the hash of this run's stdout with the last delivered result for the same Task.
     - Same: write `result.silent` (Inbox only).
     - Different: write `result.created` with `{"folded": true}`.
   - `always` always writes `result.created`. `never` only writes `result.silent`.
   - A failure writes `run.failed` (with the exit code or timeout, and the tail of stderr).
   - All events that contain script output are marked trust `untrusted`.
6. **Router tools** (registered in-process as trusted, fast tools, no approval):
   - `create_script_task`: arguments are goal plus the Script Brief fields. It creates the task (`kind=script`), Brief v1 and the schedule; a one-off with no schedule is queued to run immediately.
     - The script must already exist inside the workspace, otherwise return an error. The Router writing a script into the workspace does not need approval.
   - `cancel_task`: the task becomes cancelled and the schedule is disabled. If a run is in progress, kill it and mark the run cancelled.
   - Resource key `task:<id>`, using the existing resource-lock mechanism.
7. **Read-only client endpoints**: `GET /tasks` and `GET /tasks/{id}` (task, latest Brief, schedule, the 10 most recent runs and their results). These are for the Inbox later. Only the Router can create or modify Tasks, so do not add write endpoints.

## Tests (no network, no real model)

- Migration: upgrading from version 1 to 2 keeps old data; the generated docs/schema.md contains both migrations.
- next fire computation for each of the four schedule kinds, including across days and time zones.
- A script runs successfully, a script fails, and a timeout kills the process tree (the test script starts a child process that sleeps; the child must be gone after the kill).
- With on_change, two identical outputs give `result.silent` and a changed output gives `result.created`.
- Startup recovery: a run with an expired lease becomes failed; `run_once` makes up exactly one run, and `skip` makes up none.
- `create_script_task` rejects scripts outside the workspace; `cancel_task` stops the schedule and kills a run in progress.
- `GET /tasks` returns the structure above.
- All TASK-01 tests still pass.

## Out of scope

- The LLM Worker, Watchdog and Router reading results (step 3).
- Brief version editing and the Inbox UI (step 4).
- cron, script sandboxing and network restrictions (step 8). README must state that scripts currently have full user permissions.
- Automatic retries and process-tree killing for crash recovery (TASK-02 only marks the run failed).
- Adding dependencies.

## Done when

- `uv run pytest` is all green.
- README adds how to run script Tasks and the decisions still open.
- Commit, do not push.
