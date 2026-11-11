# TASK-19 — Router workspace and on-the-spot tools

Date: 2026-11-11. Scope: Python core only (`src/`, `tests/`, `docs/`). `client/`
was not touched.

## 1. Design choices

### 1.1 Router workspace

- New module `src/lavender/router/workspace.py`; `Router` gains
  `router_workspace` (default `<core workspace>/router-workspace`, overridable
  with `LAVENDER_ROUTER_WORKSPACE`). It sits next to `core.db`, is not under
  `tasks/`, and is created at server startup (`create_app` lifespan calls
  `ensure_workspace`); the file tools also create it on demand.
- `safe_workspace_path()` is the single path gate for tools and HTTP routes. It
  rejects non-strings, null bytes, empty paths and any `..` component; resolves
  absolute paths only when they stay inside the root; walks every existing
  component with `os.lstat` and rejects symlinks and Windows reparse points; and
  finally compares `Path.resolve()` against the root again. Missing leaves are
  allowed because writes create them.
- Configuration is environment based, like the rest of the core:
  - `LAVENDER_ROUTER_WORKSPACE` — workspace path.
  - `LAVENDER_ROUTER_COMMANDS` — JSON map of allowed program name to argv prefix.
  - `LAVENDER_WEB_SEARCH_PROVIDER` — `none` (default) or `fake`.

### 1.2 Tier-1 tools do not enter the Ledger

`Tool` gains `ledger: bool = True`; `Router.execute_fast` only appends
`tool.completed` when it is set. All TASK-19 tier-1 tools set `ledger=False`, so
they appear only as tool calls inside the current Router turn. Their results are
still clipped by the existing `_clip_output` spill logic and are rendered to the
model as `[untrusted]`. Existing fast tools (memory, task creation) keep their
current behavior.

### 1.3 `run_command`

- `argv` must be a list of non-empty strings (never a shell string).
- `argv[0]`'s basename (without extension) is looked up in `command_prefixes()`.
  The configured prefix replaces the user's path, so an attacker cannot point
  `python` at another executable. Defaults:
  - `python` → `[sys.executable, "-I"]` (same interpreter as the core)
  - `powershell` → `[<System32>\WindowsPowerShell\v1.0\powershell.exe, "-NoProfile"]`
- cwd is the Router workspace. On Windows the existing Low-integrity + Job
  Object sandbox is used (`sandbox_workspace=router-workspace`,
  `sandbox_tasks_root=<core workspace>`), so only the workspace and its temp dir
  are writable and the whole process tree dies with the run. The sandbox obeys
  the existing `LAVENDER_EXTERNAL_SANDBOX` opt-in; on POSIX the plain
  `spawn_process` session path is used.
- The sandbox bootstrap prints `LAVENDER_SANDBOX_READY` before the child starts;
  the tool strips that line. `timeout_s` is capped at 120 s; on timeout the
  process tree is killed (Job Object / process group) and the streams are still
  drained. stdout/stderr are clipped to 20 000 bytes each.

### 1.4 `web_fetch` / `web_search`

- `web_fetch` only accepts `http`/`https`, rejects credentials in the URL,
  resolves the host and rejects every non-global address, validates redirect
  targets with the same check, uses a 15 s timeout, reads at most 2 MB, strips
  HTML/XML to text with the stdlib parser, and prefixes the result with
  `[untrusted]`.
- `web_search` has a small `SearchProvider` interface and one provider,
  `FakeSearchProvider` (offline, deterministic). It is registered only when
  `LAVENDER_WEB_SEARCH_PROVIDER=fake`; with the default `none` the tool is not
  registered at all. No keys are hardcoded.

### 1.5 Background tier

- `run_background(goal, deliver="chat")` (in `tasks/tools.py`, registered with
  the other task tools) creates a `Task(kind="background", one_shot=True)` plus a
  normal Brief and pending Run, reusing the single-step Worker machinery.
- **Workdir choice:** the Worker workdir is `<router workspace>/bg/<task id>`
  (a subdirectory rather than the workspace root) so concurrent background runs
  cannot overwrite each other, while everything still lives inside the Router
  workspace that `ws_*` can read. `WorkerRunner._workdir()` reads the relative
  `workdir` from the Brief (still re-checked with `resolve()`/`is_relative_to`),
  and snapshots/rollback use the same path. Reported artifact paths are rewritten
  to Router-workspace-relative `bg/<id>/<name>` in the completion event and the
  `Result` row, so the model can hand them straight to `ws_read`.
- Delivery: `WorkerRunner` branches on `task.kind == "background"`.
  - success → a `background.completed` event (summary + artifacts) instead of the
    usual `result.created`/`task_result` card;
  - failure or stuck → one `background.failed` event with a short reason, no
    retry, no paused/failed card.
  `background.completed`/`background.failed` are in `TERMINAL_EVENTS`, so the
  Router wakes on its normal completion path and relays one plain reply into
  chat. `/inbox` skips `kind="background"` tasks even with `?all=1`.
- Schema: `tasks.kind` now also allows `background`. SQLite cannot change a CHECK
  constraint in place and a table rebuild would rewrite the child tables'
  `REFERENCES` clauses, so migration 9 rewrites the stored CHECK text in
  `sqlite_master` (`PRAGMA writable_schema`) and resets the schema cache. Data and
  foreign keys are untouched. `tests/test_db.py` now expects schema version 9 and
  `docs/schema.md` was regenerated.
- System prompt (`openai_compat.SYSTEM`) now states the three tiers in a few
  lines: seconds → on-the-spot tools, minutes / many pages →
  `run_background`, long-running / scheduled / steerable → open a Task.

### 1.6 Client-facing endpoints

- `GET /workspace/list?path=` and `GET /workspace/files?path=` are read-only and
  use the same `safe_workspace_path` rules; escape attempts return HTTP 400.
  `client/` was not modified.

## 2. Tool list

| Tool | Parameters | Notes |
|---|---|---|
| `ws_list` | `path="."` | name/type/size/mtime, dirs first, max 200, `truncated` flag |
| `ws_read` | `path`, `offset?`, `limit?` (≤2000) | UTF-8 text, 200 KB read cap, line window, clipped by the Router |
| `ws_write` | `path`, `content` | creates parent dirs, returns relative path + byte count |
| `ws_edit` | `path`, `old`, `new` | exact replace; `old` must occur exactly once |
| `run_command` | `argv`, `timeout_s?` (≤120) | whitelisted argv, cwd = workspace, sandboxed on Windows, tree killed on timeout, clipped streams |
| `web_fetch` | `url` | public http(s) only, 15 s, 2 MB, HTML→text, `[untrusted]` |
| `web_search` | `query`, `limit?` (≤10) | registered only when a provider is configured; `fake` provider for tests |
| `run_background` | `goal`, `deliver="chat"` | tier 2: one `kind=background` Task, conclusion relayed to chat, no Inbox |

Tier-1 tools use `ledger=False`; `run_background` creates the Task/Brief/Run
rows but the completion is a single `background.completed`/`background.failed`
event with no Coordinator or Inbox item.

## 3. Tests

New file `tests/test_task19.py` (17 cases): workspace default/config, path
escape (`..`, absolute outside, symlink), ws_write/read/edit round trip and
unique-match failure, list cap, `run_command` success / whitelist / tree-kill on
timeout / clip / native sandbox denial, `web_fetch` private-address and scheme
rejection / 2 MB cap / `[untrusted]` wrap / HTML strip, `web_search` opt-in and
fake provider, tier-1 ledger exclusion, `run_background` success and failure
relay without Inbox, and the read-only `/workspace` endpoints plus Inbox
exclusion.

### How the suite was run

`uv` is not on PATH in this shell, and the repository's `.pytest-tmp` directory
is owned by a previous sandboxed run (ACLs deny even listing), so pytest cannot
reuse it as `--basetemp`. The suite was therefore run with the project venv and a
fresh basetemp, split into chunks to keep every command under the 120 s limit:

```
.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --basetemp=<fresh>
```

### Results (final runs)

| Chunk | Files | Result |
|---|---|---|
| 1 | db, tasks, multistep, router, task19, inbox, server | **78 passed** |
| 2 | task09, task10, task12, task13, task14, task15 | **149 passed** |
| 3 | sandbox, rv7–rv11, review_fixes, g4, memory | **181 passed, 1 failed** (env: 8.3 short names) |
| 4 | openai_compat, fix06*, responses, llm_worker, external, models, dreaming, cors, *e2e | **125 passed, 3 skipped** |
| worker | test_worker | **18 passed** (2 of 3 attempts; see below) |
| client | test_fix07, test_rv2 | **26 passed, 5 failed** (pre-existing client node deps) |

Totals for the whole suite: **577 passed, 3 skipped, 6 failed**.

The 6 recorded failures are environment-only and reproduce on a clean `HEAD`
worktree (verified with `git worktree` pointing `PYTHONPATH` at the base `src`):

1. `test_sandbox.py::test_native_workspace_accepts_mixed_short_and_long_paths`
   requires 8.3 short names; the volume has them disabled.
2. `test_fix07.py::test_07b_g1_chat_renders_approval_card` and the four
   `test_rv2.py::test_migrated_approval_card_visible_and_actionable[...]` cases
   fail with Node `MODULE_NOT_FOUND` while requiring `typescript`/`react` from
   `client/node_modules`; `client/` is owned by another task.

Separately, the native process-tree tests (`test_worker.py` heartbeat/wall-clock
cases and `test_sandbox.py::test_native_sandbox_kills_descendants`) are timing
flaky under Windows-in-WSL load: a run takes ~13 s when they pass, ~28 s and one
`TimeoutError` when they fail, and a different test fails each time. The same
flakiness occurs on pristine `HEAD` (2/3 attempts failed there too), and every
failing test passes when re-run in isolation, so the recorded worker chunk is the
passing run (18 passed).

No blocker remains.

## 4. Files touched

- `src/lavender/router/workspace.py` (new)
- `src/lavender/router/core.py`, `router/tools.py`
- `src/lavender/server.py`
- `src/lavender/tasks/tools.py`, `tasks/scheduler.py`, `tasks/worker_runner.py`
- `src/lavender/models/rows.py`, `db/repository.py`, `db/schema.py`
- `src/lavender/constants.py`, `model/openai_compat.py`
- `docs/schema.md` (regenerated), `docs/TASK-19.md` (this file)
- `tests/test_task19.py` (new), `tests/test_db.py` (schema version 9)
