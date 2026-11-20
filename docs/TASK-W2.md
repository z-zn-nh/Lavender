# Task W2: Pi RPC in Lavender core

## Enable it

For a stored Worker Brief, set `context.worker` to `{"kind":"pi_rpc"}`.
The Router's `create_worker_task` tool accepts `worker_kind: "pi_rpc"`.
Omitting both selectors still uses the built-in Worker; `worker_cli: "pi"`
still selects the existing external CLI adapter. The selectors are mutually
exclusive. `Brief.context` is a JSON dictionary, not a typed Worker union;
selection validation is in `tasks/tools.py`.

Core launches its installed adapter as `python -I -m lavender.worker.pi_rpc
<Ticket>` and generates the ticket itself. Configure `LAVENDER_PI_RPC_ARGV`
(JSON argv) and `LAVENDER_PI_PRICES` (JSON USD-per-million rate table) in the
Lavender process environment, not in a task. Set `LAVENDER_PI_PROVIDER` and
`LAVENDER_PI_MODEL` there to add `--provider` and `--model`. Set both together
to pin the provider and model (Pi requires `--model` with `--provider`). For
each flag, an explicit value in `LAVENDER_PI_RPC_ARGV` wins so the lower-level
launch override stays authoritative. With neither selector supplied by either
source, core records a startup progress warning and Pi uses its global defaults.
No task argv or env is copied; Pi RPC does not get the Router's `LAVENDER_MODEL*`
settings or Python's
`PYTHONPATH`/`PYTHONHOME`. If no argv is configured, Pi is looked up by name
on absolute PATH entries outside the task directory. Prefer an absolute
operator-controlled executable or `node.exe` plus the absolute Pi CLI script.
See [W1](TASK-W1.md) for session and pricing behavior.

## Windows sandbox

Pi's RPC process uses the same `spawn_process` sandbox as external CLIs. The
adapter validates the task directory strictly below core's `<workspace>/tasks`,
then calls `prepare_workspace`. The Job bootstrap calls `run_windows_sandbox`,
which creates the Low-integrity token and labels the workspace and scratch
temp directory. Standalone adapter invocations on Windows must supply an
absolute `LAVENDER_TASKS_ROOT` with the same containment rule.

The launcher supports interactive pipes: `sandbox.py:330-344` assigns all three
standard handles and whitelists them for inheritance. `sandbox.py:357-369`
starts the restricted child suspended, sends `LAVENDER_SANDBOX_READY`, then
resumes it. The adapter consumes that line before sending the RPC prompt;
failed setup does not fall back. `processes.py:141-161` joins the owning Job
before launch and preserves the full Win32 exit code. That path does not need
the W1 exit shim. Both paths retain the W1 requirement for settlement and an
`UV_HANDLE_CLOSING` stderr marker before treating the known Node exit as benign.

Low integrity is on by default. Opting out on Windows requires both
`LAVENDER_EXTERNAL_SANDBOX=0` and `LAVENDER_PI_RPC_ALLOW_UNSANDBOXED=1` in the
Lavender process environment. That logs a warning, emits it as Worker progress,
and keeps Job ownership but drops Low-integrity isolation. Non-Windows runs use
process-group cleanup, not a filesystem sandbox.

Pi 1.5.2 takes write locks even while loading its configuration. A helper runs
inside the Low-integrity Job and copies only `settings.json`, `models.json`,
`auth.json`, and `models-store.json` (when present) to a fresh
`<workspace>/.lavender-cli-tmp/pi-agent`. Set `LAVENDER_PI_SEED_HOME` to a trusted
absolute directory to override the source; otherwise use the process's
`PI_CODING_AGENT_DIR`, then `%USERPROFILE%\.pi\agent`. The task cannot set the
source. Only the launched Pi process and its descendants get the task-local
`PI_CODING_AGENT_DIR`. No sessions, history, or other files are copied.

The adapter removes the directory after the Job drains; core also cleans it
up after forced stops. The existing reserved-state rules exclude it from
snapshots, rollback archives, and artifact references. Reports omit references
to the private agent directory and seed failures never print source paths or
file contents. This is not a secret-scrubbing boundary for arbitrary model
output.

## Runtime behavior

The Inbox Stop/Cancel entry is `server.py:619`, through `tasks/tools.py:411`
and `Scheduler.cancel_task`. Restart-on-feedback calls `Scheduler.cancel_run`.

- User cancel of an active Pi adapter appends `{"cmd":"stop"}` to the task's
  `.lavender/pi-control.jsonl`. Core is the single writer and uses one binary
  append write per record. The adapter samples the initial end of the file
  before spawn, so stale records are ignored. Core holds new commands until the
  sandbox's `READY` handshake confirms the label pass closed its handles (or
  until spawn returns without a sandbox). A queued stop drops any startup steer
  commands. The file must not be relinked or replaced mid-Run. Control append
  failure does not bypass the deadline or write to the replacement file.
- Core continues reading during the 15-second grace (`ABORT_TIMEOUT_S + 5`),
  then uses the existing tree kill if needed. An aborted Run uses the existing
  `failed` state and is not retried. A Task explicitly cancelled by the user
  remains `cancelled`; a Pi `cancel_run` returns the Task to `open` without
  changing its schedule. The failed-run rollback archives the control log.
  The scheduler caps its shielded wait at `PI_STOP_GRACE_S + 2*KILL_TIMEOUT_S + 5`
  (30 seconds), then logs, cancels the runner, and awaits cancellation cleanup.
  Once stdout closes, the shorter existing EOF grace still applies.
  Shutdown and stops with no live adapter retain ordinary cancellation behavior.
- `Scheduler.steer_run(task_id, text)` is internal. It queues text for an active
  Pi RPC Run and returns `False` when unavailable, stopping, or an immediate
  append fails. It is not a mid-call interrupt. No HTTP/UI action was added;
  `immediate` Inbox feedback still stops and restarts the Run rather than
  silently changing semantics.
- `lavender.tasks.worker_capabilities("pi_rpc")` returns Pi's immutable
  capabilities (`supports_steer: "queue_only"`, `supports_pre_tool_hook: false`,
  plus resume and usage). Other kinds have no declared capabilities here.
- Core sums the existing `UsageEvent`s into `Run.usage`, including separately
  priced compaction summaries. Aborted assistant turns still report zero.
- HTTP 401, 402, 403, and `insufficient_quota` are non-retryable; the Task goes
  to `waiting_user`. A 429 or other rate-limit error without an auth or
  quota-exhaustion signal still follows the normal retry policy.

Installed Pi 1.5.2 `docs/json.md:138-157` says: "`compaction_end` contains the
result when compaction succeeds" and "If compaction was aborted, `result` is
absent and `aborted` is true." It shows `result.usage`. Pi's
`docs/rpc-commands.md:404` says: "`usage` reports the LLM call or calls that
 generated the summary and may be omitted by custom compaction handlers."
W2 counts only `compaction_end.result.usage` when present, not the `compact`
response or context-size estimates.

## Code map

| Item | File and lines |
| --- | --- |
| Selection | `src/lavender/tasks/tools.py:34-50,258-268`; `src/lavender/tasks/worker_runner.py:46-49,252-274,778-804`; `src/lavender/worker/pi_rpc.py:102-143` |
| Windows sandbox and agent state | `src/lavender/worker/pi_state.py:13-54`; `src/lavender/worker/pi_rpc.py:145-158,200-208,459-490,511-572` |
| Stop and steer | `src/lavender/tasks/scheduler.py:176-235,277-279`; `src/lavender/tasks/worker_runner.py:62-138,176-189,292-299,325-399,595-617` |
| Usage | `src/lavender/worker/pi_rpc.py:412-424`; `src/lavender/tasks/worker_runner.py:400-424` |
| Capabilities | `src/lavender/worker/pi_rpc.py:38-43`; `src/lavender/tasks/worker_runner.py:52-54`; `src/lavender/tasks/__init__.py:1-6` |
| Fake Pi tests | `tests/test_pi_rpc_runner.py`; `tests/test_pi_rpc_worker.py` |

## Limits

W2 does not add a network sandbox, manual compaction, interactive approval
hooks, or special snapshot/rollback handling for Pi sessions. Low integrity
restricts writing up; it does not isolate reads or networking. A workspace is
for one Pi session and one live adapter at a time. Use trusted local Pi
configuration and do not point argv at task-editable code.

**Known credential exposure:** The model-visible workspace temporarily contains
`auth.json`, as with the Codex adapter. Reserved-path filtering and cleanup do
not prevent a tool or model from reading or copying it during the Run.

**W3 limit:** When a Router tool waits for a Pi stop, `Router.run_turn` holds
`_turn_lock` during the wait (up to about 25 seconds with the normal grace and
tree cleanup). The scheduler backstop is 30 seconds before it requests runner
cancellation, followed by cancellation cleanup. The Router was not changed.

## Fix-round line ranges

| Item | Changed lines |
| --- | --- |
| 1. Low IL agent directory | `src/lavender/worker/pi_state.py:13-54`; `src/lavender/worker/pi_rpc.py:200-208,459-493,537-546,563-570`; `docs/TASK-W2.md:46-60,122-124` |
| 2. Control readiness | `src/lavender/worker/pi_rpc.py:511-523,596-603` |
| 3. Bound the scheduler wait | `src/lavender/tasks/scheduler.py:180-197,219-235,277-279` |
| 4. Regressions | `tests/test_pi_rpc_runner.py:233-327,352-396`; `tests/test_pi_rpc_worker.py:139-184,257-268` |
| 5. EOF grace | `src/lavender/tasks/worker_runner.py:114-137,361-375`; `tests/test_pi_rpc_runner.py:329-340` |
| 6. Failed steer and queued stop | `src/lavender/tasks/worker_runner.py:100-121,183-189`; `tests/test_pi_rpc_runner.py:245-263,343-349` |
| 7. Quoted PATH | `src/lavender/worker/pi_rpc.py:102-117`; `tests/test_pi_rpc_runner.py:218-230` |
| 8. Opt-out progress | `src/lavender/worker/pi_rpc.py:145-153,517-522`; `tests/test_pi_rpc_runner.py:399-410` |
| 9. Router lock | `docs/TASK-W2.md:126-129`; Router source unchanged |

## Fix-Round Verification

Commands as executed from WSL using native Windows Python. The first run
failed on a missing `StuckReport` import, which was corrected before the rerun.
No real Pi or provider calls. The broad run includes the original offline
suites plus `test_task10.py` for credential-staging regressions.

1. Initial focused run: **47 passed, 40 failed**.

   ```bash
   /mnt/d/Lavender/.venv/Scripts/python.exe -B -m pytest \
     -o 'cache_dir=D:\Lavender\.pt-w2-r2-cache-1' --basetemp 'D:\Lavender\.pt-w2-r2-1' -q \
     D:/Lavender/tests/test_pi_rpc_worker.py D:/Lavender/tests/test_pi_rpc_runner.py
   ```

2. Focused rerun: **87 passed**.

   ```bash
   /mnt/d/Lavender/.venv/Scripts/python.exe -B -m pytest \
     -o 'cache_dir=D:\Lavender\.pt-w2-r2-cache-2' --basetemp 'D:\Lavender\.pt-w2-r2-2' --tb=short -q \
     D:/Lavender/tests/test_pi_rpc_worker.py D:/Lavender/tests/test_pi_rpc_runner.py
   ```

3. Full offline W2 regression run: **391 passed, 26 deselected**, including both
   process-tree timing tests. The same 26 exclusions from the first W2 round
   apply: 20 socket-fixture cases, one Git commit fixture, and five baseline
   failures (one 8.3 filename assertion and four approval-card module imports).

   ```bash
   /mnt/d/Lavender/.venv/Scripts/python.exe -B -m pytest \
     -o 'cache_dir=D:\Lavender\.pt-w2-r2-cache-3' --basetemp 'D:\Lavender\.pt-w2-r2-3' --tb=short -q \
     D:/Lavender/tests/test_pi_rpc_worker.py D:/Lavender/tests/test_pi_rpc_runner.py \
     D:/Lavender/tests/test_worker.py D:/Lavender/tests/test_external.py D:/Lavender/tests/test_sandbox.py \
     D:/Lavender/tests/test_tasks.py D:/Lavender/tests/test_inbox.py D:/Lavender/tests/test_llm_worker.py \
     D:/Lavender/tests/test_multistep.py D:/Lavender/tests/test_rv10.py D:/Lavender/tests/test_rv11.py \
     D:/Lavender/tests/test_rv2.py D:/Lavender/tests/test_rv7.py D:/Lavender/tests/test_rv8.py \
     D:/Lavender/tests/test_rv9.py D:/Lavender/tests/test_task10.py D:/Lavender/tests/test_task12.py \
     D:/Lavender/tests/test_task15.py D:/Lavender/tests/test_task19.py D:/Lavender/tests/test_task23.py \
     -k 'not (native_windows_workspace_writes_and_network or test_real_worker_subprocess_inherits_and_overrides or test_configuration_failure_has_one_run_and_no_http or test_worker_auth_failure_does_not_retry_or_leak or test_real_memory_git_revert_commits_only_profile or test_native_workspace_accepts_mixed_short_and_long_paths or test_migrated_approval_card_visible_and_actionable)'
   ```

## Live smoke

Run on native Windows with the Lavender venv, real Pi 1.5.2, a configured
provider, and built-in tools enabled. The harness forces the Windows sandbox
on and uses a fresh `D:\Lavender\.smoke-pi\<UTC timestamp>\tasks` root per
invocation. Use the W2 environment settings above to select the real Pi CLI
and seed directory if needed. Pin the provider and model as below rather than
relying on Pi's global settings. Do not put credentials in the command line.
**Run one case at a time, and wait until no other client is using the provider
slot** (chatflowsai permits only one concurrent call).

```powershell
$env:LAVENDER_PI_PROVIDER = 'chatflowsai'
$env:LAVENDER_PI_MODEL = 'gpt-6.2-sol'
& 'D:\Lavender\.venv\Scripts\python.exe' -B 'D:\Lavender\scripts\smoke_pi_rpc.py' --case deliver
& 'D:\Lavender\.venv\Scripts\python.exe' -B 'D:\Lavender\scripts\smoke_pi_rpc.py' --case resume
& 'D:\Lavender\.venv\Scripts\python.exe' -B 'D:\Lavender\scripts\smoke_pi_rpc.py' --case stop
& 'D:\Lavender\.venv\Scripts\python.exe' -B 'D:\Lavender\scripts\smoke_pi_rpc.py' --case steer
```

`resume` does its own delivery first, then starts a second Run in that same
workspace. `stop` cancels at three complete lines and records Job membership
and exit codes; prior completed turns can have nonzero usage even though the
aborted turn must have zero. `steer` is report-only: lack of queueing or later
application is not an assertion failure. Each case prints one JSON summary and
keeps the full core event stream (with Lavender's usual redaction) in
`events.jsonl`. Treat the evidence directory as private and remove it after
inspection; it also includes the local database, transcripts, and Run logs.

## Verification (Initial W2)

Exact Windows-Python commands as run from WSL (`\` is a shell continuation).
No real agents, model calls, or network sockets were used. The five named
baseline failures did not involve the two timing-sensitive process-tree tests;
both of those passed in the regression runs.

1. Initial Pi and core integration run: **75 passed**.

   ```bash
   /mnt/d/Lavender/.venv/Scripts/python.exe -B -m pytest \
     -o 'cache_dir=D:\Lavender\.pt-w2-cache-1' '--basetemp=D:\Lavender\.pt-w2-1' -q \
     D:/Lavender/tests/test_pi_rpc_worker.py D:/Lavender/tests/test_pi_rpc_runner.py
   ```

2. Offline worker regressions before baseline exclusions: **284 passed, 5 failed, 21 deselected**.

   ```bash
   /mnt/d/Lavender/.venv/Scripts/python.exe -B -m pytest \
     -o 'cache_dir=D:\Lavender\.pt-w2-cache-2' '--basetemp=D:\Lavender\.pt-w2-2' -q \
     D:/Lavender/tests/test_worker.py D:/Lavender/tests/test_external.py D:/Lavender/tests/test_sandbox.py \
     D:/Lavender/tests/test_tasks.py D:/Lavender/tests/test_inbox.py D:/Lavender/tests/test_llm_worker.py \
     D:/Lavender/tests/test_multistep.py D:/Lavender/tests/test_rv10.py D:/Lavender/tests/test_rv11.py \
     D:/Lavender/tests/test_rv2.py D:/Lavender/tests/test_rv7.py D:/Lavender/tests/test_rv8.py \
     D:/Lavender/tests/test_rv9.py D:/Lavender/tests/test_task12.py D:/Lavender/tests/test_task15.py \
     D:/Lavender/tests/test_task19.py D:/Lavender/tests/test_task23.py \
     -k 'not (native_windows_workspace_writes_and_network or test_real_worker_subprocess_inherits_and_overrides or test_configuration_failure_has_one_run_and_no_http or test_worker_auth_failure_does_not_retry_or_leak or test_real_memory_git_revert_commits_only_profile)'
   ```

3. Baseline `ef73911`: **5 failed**, reproducing the same failures. The `D:`
   volume did not provide 8.3 names; four unrelated approval-card cases could
   not load `./workspaceModel` in Node. No Git checkout was changed.

   ```bash
   mkdir -p /mnt/d/Lavender/.pt-w2-baseline
   git -C /mnt/d/Lavender archive ef73911 src | tar -xf - -C /mnt/d/Lavender/.pt-w2-baseline
   /mnt/d/Lavender/.venv/Scripts/python.exe -B \
     -c 'import sys; sys.path.insert(0, r"D:\Lavender\.pt-w2-baseline\src"); import lavender, pytest; print(lavender.__file__); assert ".pt-w2-baseline" in lavender.__file__; raise SystemExit(pytest.main(sys.argv[1:]))' \
     -o 'cache_dir=D:\Lavender\.pt-w2-cache-3' '--basetemp=D:\Lavender\.pt-w2-3' --tb=no -q \
     D:/Lavender/tests/test_sandbox.py::test_native_workspace_accepts_mixed_short_and_long_paths \
     D:/Lavender/tests/test_rv2.py::test_migrated_approval_card_visible_and_actionable
   ```

4. Final Pi and offline regression run: **361 passed, 26 deselected**. The
   exclusions are 20 socket-fixture cases, one fixture making a Git commit,
   and five reproduced baseline failures. Real-CLI E2E suites were not selected.

   ```bash
   /mnt/d/Lavender/.venv/Scripts/python.exe -B -m pytest \
     -o 'cache_dir=D:\Lavender\.pt-w2-cache-4' '--basetemp=D:\Lavender\.pt-w2-4' -q \
     D:/Lavender/tests/test_pi_rpc_worker.py D:/Lavender/tests/test_pi_rpc_runner.py \
     D:/Lavender/tests/test_worker.py D:/Lavender/tests/test_external.py D:/Lavender/tests/test_sandbox.py \
     D:/Lavender/tests/test_tasks.py D:/Lavender/tests/test_inbox.py D:/Lavender/tests/test_llm_worker.py \
     D:/Lavender/tests/test_multistep.py D:/Lavender/tests/test_rv10.py D:/Lavender/tests/test_rv11.py \
     D:/Lavender/tests/test_rv2.py D:/Lavender/tests/test_rv7.py D:/Lavender/tests/test_rv8.py \
     D:/Lavender/tests/test_rv9.py D:/Lavender/tests/test_task12.py D:/Lavender/tests/test_task15.py \
     D:/Lavender/tests/test_task19.py D:/Lavender/tests/test_task23.py \
     -k 'not (native_windows_workspace_writes_and_network or test_real_worker_subprocess_inherits_and_overrides or test_configuration_failure_has_one_run_and_no_http or test_worker_auth_failure_does_not_retry_or_leak or test_real_memory_git_revert_commits_only_profile or test_native_workspace_accepts_mixed_short_and_long_paths or test_migrated_approval_card_visible_and_actionable)'
   ```
