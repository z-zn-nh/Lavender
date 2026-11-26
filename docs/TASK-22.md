# TASK-22 — Layered security policy (backend v1)

Date: 2026-11-11. Base: `e9cb228`. Scope: `src/`, `tests/`, `docs/`. No new
dependencies. `client/` was not touched; `core.db`, `memory/` and `tasks/` were
not modified. Tests use temp workspaces, but `tests/test_cors.py` and
`tests/test_server.py` now pass `workspace=tmp_path` so a run never drops a
policy file (or router workspace) into the repo.

## 1. Goal

Turn the pieces that already existed — the confined `ws_*` tools, the Low-IL
`run_command`, `web_fetch`'s `[untrusted]` marker, and the Approval/action-tier
machinery — into a first, layered security policy:

- one readable policy file that says, per action category, whether an action is
  `auto`/`log`/`approve`/`deny`;
- deletion that is always recoverable, never a raw `shutil.rmtree`;
- overwrite history for every workspace file;
- a breaker for bursts of delete+overwrite;
- conservative approval prompts for destructive-looking commands;
- escalation of later mutations after untrusted content entered the turn;
- a durable `security.action` audit event with an undo id.

This is deliberately **not** a security boundary. The real boundaries remain the
Low-integrity sandbox around `run_command` and path confinement in
`router/workspace.py`. Everything here is a policy layer plus heuristics that
make the user confirm risky work.

## 2. Policy file

### 2.1 Location and shape

`<core>/security-policy.json`, where `<core>` is the core workspace (the
directory that holds `core.db`, the parent of `memory/` and of
`router-workspace/`). It is created with defaults on **core startup** only when
absent; an existing file is never overwritten. `Router` itself only *reads* the
policy (`load_policy(..., create=False)`), so constructing a Router never writes
into a workspace.

```json
{
  "version": 1,
  "actions": {
    "read": "auto", "write": "log", "overwrite": "log", "delete": "log",
    "execute": "log", "send": "approve", "spend": "approve", "outside": "deny"
  },
  "protected_paths": [".trash/**", ".versions/**", ".git/**", "*.db",
                      "core.db", "memory/**", "SOUL.md*", "security-policy.json"],
  "bulk_delete_threshold": 5,
  "bulk_delete_bytes": 52428800,
  "trash_retention_days": 7,
  "breaker": {"window_seconds": 60, "max_actions": 30},
  "execute_isolation": "low_il"
}
```

Decisions are `auto` (run, no audit), `log` (run, write a `security.action`
event), `approve` (create an `Approval`, run after the user approves) and `deny`
(refuse immediately, never an approval card).

`protected_paths` globs match the workspace-relative path, the path's basename,
and (for absolute patterns) the absolute path. `.trash/**` also matches
`.trash` itself. `security-policy.json`, `SOUL.md*`, `core.db`, `memory/**` and
`.git/**` are normally outside `router-workspace`, so the confinement in
`safe_workspace_path` already blocks them; the patterns are defence in depth and
cover the case where the workspace is pointed at the core directory.

### 2.2 Loading and failure

`load_policy` never raises. Missing file → defaults (written only when
`create=True`). Unreadable file or invalid JSON → defaults in memory, the file
is left alone, and a warning is logged. `actions` is merged over the defaults
key by key. **Fail closed**: a known category with an unknown value, e.g.
`"delete": "sometimes"`, resolves to `approve`. Unknown categories in the file
are ignored; an unknown category asked for at decision time also resolves to
`approve`.

### 2.3 Read-only API

`GET /security/policy` returns the loaded policy. There is no write endpoint:
the file is the user's, edited outside Lavender. `r` cannot change it from a
tool — it is on the protected list, and `ws_*` cannot leave `router-workspace`.

### 2.4 How the policy maps to the existing tiers

The generic `Tool.action_tiers` mechanism (`spend`/`delete`/`send`/
`write_outside_workspace`) is unchanged: those tiers still create approvals
exactly as before. The new policy layer owns the categories the workspace tools
have (`read`/`write`/`overwrite`/`delete`/`execute`), plus `send` under taint
escalation. In other words, `send`/`spend`/`outside` are recorded in the policy
file (and their defaults match today's behaviour) but v1 still routes them
through the tier code path; only `write`/`overwrite`/`delete`/`execute` are
enforced by `SecurityGuard`.

## 3. Delete, trash and versions

### 3.1 `ws_delete(paths, reason)`

The only delete path. It resolves every path inside `router-workspace`, then
moves each one (file or directory tree) into a fresh entry
`<workspace>/.trash/<ts>-<8hex>/`, preserving the original relative path. A
manifest lives at `<workspace>/.trash/.manifest/<entry>.json` with the original
paths, sizes/type, `created_at`, `conversation_id` and the reason. A partial
failure rolls the already-moved entries back and removes the half entry. The
tool is inline and not written to the `tool.completed` ledger like the other
tier-1 tools; its audit is the `security.action` event (§6).

`run_command` must not be used for deletion. This is stated in the tool
description, in the `SYSTEM` prompt, and detected by the heuristic in §5.

### 3.2 When delete needs approval

`SecurityGuard.inspect` measures the batch before execution. An approval
(`action_tiers=["delete"]`, arguments carry the full list plus a `security`
block with the counts) is required when **any** of:

- more than `bulk_delete_threshold` files (default 5),
- at least one directory,
- more than `bulk_delete_bytes` total bytes (default 50 MB).

Protected hits are different: they are `deny` and never produce an approval.

An approved delete is executed by `Router.apply_approval` → `_apply_security`,
which re-runs `ws_delete` with the stored arguments, writes the audit event and
posts a one-line confirmation.

### 3.3 Version snapshots

`ws_write` snapshots an existing target before overwriting it, and `ws_edit`
snapshots the pre-edit file. The copy is
`<workspace>/.versions/<rel>/<ts>` (`<rel>` is the original relative path, so
the file name becomes the version directory). At most the 10 newest versions
per file are kept. A brand-new file has no version.

- `GET /workspace/versions?path=` → `{path, versions:[{version,size,mtime}]}`.
- `POST /workspace/versions/restore` `{path, version?}` → writes the newest (or
  named) version back; the current content is snapshotted first, so a restore is
  itself undoable.

### 3.4 Trash retention

A startup purge runs when the `SecurityGuard` is built; the Router also runs an
hourly purge in a background task (cancelled on shutdown). An entry older than
`trash_retention_days` (by manifest timestamp, falling back to mtime) is
removed with a `.trash`-confined safe `rmtree` that refuses a symlink or a path
escaping the trash root. `trash_retention_days` of `0` keeps everything.

## 4. Breaker

The guard keeps a monotonic timestamp queue of successful **delete + overwrite**
operations. If the number inside `breaker.window_seconds` exceeds
`breaker.max_actions` (default 60 s / 30 ops, strictly greater), the breaker
latches. While latched, every subsequent `write`/`overwrite`/`delete`/`execute`
resolves to `approve` with reason `breaker` and a chat line explaining the
pause, until an approved security action resets the window and the latch. The
latch is intentionally **not** cleared by the window draining on its own: only a
user approval releases it.

## 5. Command heuristics

Before `run_command` executes, the joined argv is matched (case-insensitive)
against: `rm -rf`/`rm -fr`, `Remove-Item` with `-Recurse`, `del /s`, `rd /s`,
`rmdir /s`, `git reset --hard`, `git clean`, `format`, `diskpart`,
`reg add|delete`, `schtasks`, `Set-ExecutionPolicy`, `shutil.rmtree`,
`os.remove`, `os.unlink`, `.unlink(`, `Stop-Computer`, `Restart-Computer`. A hit
creates an approval (`action_tiers=["delete"]`) whose arguments carry the full
command and the matched labels; the command runs only after approval.

This is a heuristic, not a boundary: a string can be missed (obfuscation) or
false-positive (the literal word `format`). The real boundary is still the
Low-IL sandbox. `.format(` method calls are excluded because they are common
Python.

### AppContainer (reserved)

`policy.execute_isolation` accepts `"low_il"` (default, implemented) or
`"appcontainer"`. The value is stored and returned by the API but **not
implemented** in v1; switching `run_command` to an AppContainer is the planned
follow-up, together with the same interface so the policy does not change shape.

## 6. Taint escalation

`TurnState.tainted` starts false, is set when a tool with `network=True` runs or
when a tool result contains `[untrusted]`, and lasts for the turn. Once tainted,
a later `delete`/`execute`/`overwrite` (or any network tool, category `send`)
resolves to `approve` with reason `taint` and an explanatory chat line, even if
the policy says `auto`/`log`. The flag is per-turn state and is gone at the next
turn.

## 7. Audit and undo

Every executed `write`/`overwrite`/`delete`/`execute` appends one
`security.action` Ledger event (trust `untrusted` because the paths/command are
model-provided, redacted with the existing `lavender.redaction` scrubber):

```json
{"tool": "ws_delete", "category": "delete", "categories": ["delete"],
 "decision": "log", "reason": null, "paths": ["notes/a.txt"],
 "matches": [], "summary": "notes/a.txt",
 "undo": {"kind": "trash", "id": "<entry>"}}
```

`decision` is `auto`/`log`/`approve` (executed) or `deny` (recorded by the gate
before refusing). `undo` is `{"kind":"trash","id":…}` for a delete,
`{"kind":"version","path":…,"version":…}` for an overwrite, and `null` for a
plain write/execute.

`POST /security/undo/{event_id}` looks the event up, then for a delete restores
that trash entry and for an overwrite restores that version; anything else
(including a non-security event) returns `409`, an unknown id `404`. The undo
itself appends a `security.undo` event.

## 8. API summary (backend only; client UI is a later batch)

| Method | Path | Purpose |
|---|---|---|
| GET | `/security/policy` | Read-only loaded policy |
| GET | `/trash` | Trash entries (id, time, reason, conversation, files) |
| POST | `/trash/{id}/restore` | Restore an entry; a colliding target becomes `name.restored-<ts>` |
| GET | `/workspace/versions?path=` | Versions of one file |
| POST | `/workspace/versions/restore` | Restore newest/named version |
| POST | `/security/undo/{event_id}` | Undo a delete/overwrite security event |

## 9. Files touched

- `src/lavender/router/security.py` (new) — policy load/merge, protected globs,
  trash + versions, the safe rmtree, dangerous-command patterns and
  `SecurityGuard` (inspect/approval arguments/audit/breaker).
- `src/lavender/router/workspace.py` — `ws_delete`, version snapshots in
  `ws_write`/`ws_edit`, `ws_delete` tool registration and description.
- `src/lavender/router/tools.py` — `SecurityDenied`, `ApprovalRequired.notice`,
  `TurnState.tainted`, `ToolContext.security`.
- `src/lavender/router/core.py` — `Router.security`, security-aware `gate`,
  localized notices, audit after execution, security `apply_approval`, hourly
  trash purge.
- `src/lavender/router/activity.py` — `ws_delete` summaries.
- `src/lavender/constants.py` — `TRASH_PURGE_INTERVAL_S`.
- `src/lavender/server.py` — the six endpoints, policy creation at startup.
- `src/lavender/models/api.py` — `VersionRestoreRequest`.
- `src/lavender/model/openai_compat.py` — the no-delete-with-run_command rule
  and `ws_delete` in the tool list mentioned by `SYSTEM`.
- `tests/test_task22.py` (new); `tests/test_cors.py`, `tests/test_server.py`
  (explicit `workspace=tmp_path` so a run stays inside the temp dir).
- `docs/TASK-22.md` (this file).

## 10. Tests and results

### 10.1 How the suite was run

Windows venv, fresh temp basetemp, cache disabled:

```
.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider \
  --basetemp=%TEMP%\lav-t22 <files>
```

### 10.2 `tests/test_task22.py` (46 cases)

- **policy**: defaults written once and never overwritten; partial file merged
  over defaults; unknown values and corrupt JSON fall back safely and leave the
  file untouched; `execute_isolation` accepted/reserved; the guard reads the
  core policy (not the router workspace) and a Router never writes it.
- **protected paths**: glob matching (`*.db` by basename, `.trash/**`, trailing
  `/**` matching the dir itself); `ws_write`/`ws_delete` to `core.db`,
  `SOUL.md`, `.git/config`, `.trash/...` are denied without creating an
  approval, and a `deny` audit event is recorded.
- **soft delete**: a deleted file moves to `.trash/<id>` with a manifest and a
  `trash` undo; restore returns it; a target collision restores as
  `.restored-<ts>`; a missing path rolls the batch back; empty list / missing
  reason are rejected.
- **bulk approval**: > threshold files, a directory, or a large total each
  require approval with the full list in `security`; approving performs the
  delete and posts a confirmation.
- **versions**: new write has none; overwrite and edit snapshot the old content;
  at most 10 kept; `restore_version` snapshots the current content first; the
  overwrite audit carries the version undo.
- **breaker**: 3 overwrites trip the latch with `max_actions=2`; the 4th needs
  approval with the breaker notice; approving performs it and resets the
  window; the latch survives the window draining but reset clears it.
- **dangerous commands**: all 18 patterns detected, safe commands (including
  `"{}".format(1)`) not; a match creates a `delete`-tier approval carrying the
  command and matched labels; approving runs it and audits an `execute`.
- **taint**: a real `web_fetch` in a turn escalates a later overwrite (approval
  reason `taint`, file unchanged, notice in chat); a tainted turn escalates
  delete/execute/send; the flag clears at the next turn.
- **trash retention**: only entries older than the retention are purged.
- **API**: `GET /security/policy`; `GET /trash`; undo by event id restores a
  delete; versions list + restore; non-security undo `409`; unknown id `404`;
  version path escape `400`; missing trash entry `404`.

### 10.3 Results

| Files | Result |
|---|---|
| `tests/test_task22.py` | **46 passed** |
| `test_task22` + `test_task19` + `test_task20` + `test_task21` + `test_router` | **122 passed** |
| full suite (`tests/`) | **658 passed, 3 skipped, 5 failed** |

The 5 failures are the known environment issues, identical to
`docs/TASK-20.md` §4.4 / `docs/TASK-21.md` §4.2: Node `-e` +
`require('./workspaceModel')` → `MODULE_NOT_FOUND`
(`test_fix07::test_07b_g1_chat_renders_approval_card` and four
`test_rv2::test_migrated_approval_card_visible_and_actionable` cases). The 3
skipped are the Claude/Codex/Pi e2e tests without their CLIs. Neither is related
to this change. No new failures, and no test leaves `security-policy.json` in the
repo.

## 11. Known limits / follow-ups

- The command patterns are heuristics, never a boundary (documented in the tool
  description and here). The Low-IL sandbox stays the boundary.
- AppContainer execution is reserved (`execute_isolation`) but not implemented.
- The client UI (approval card for `security` approvals, trash/versions browser,
  undo button) is a later batch; only the backend and API exist here.
- Only `write`/`overwrite`/`delete`/`execute` are enforced from the policy;
  `send`/`spend`/`outside` still use the pre-existing tier path (their defaults
  are recorded, and `send` participates in taint escalation).
- The breaker counts delete+overwrite only, and latching is released solely by
  an approval, as specified.
- **Staged message attachment copies (`attachments/`)**: Router and Worker
  runs stage per-task/per-turn copies marked read-only via `set_readonly` (the
  Windows `FILE_ATTRIBUTE_READONLY` DOS bit), which blocks built-in `ws_*` and
  `Worker` file tools from modifying them while keeping the core `attachments/`
  store isolated and rejecting `attachments/` paths from task artifact delivery.
  Because true OS-level Windows NTFS ACL read-only mounts are not yet applied in
  this slice, external Worker commands and `Router run_command` shell
  subprocesses can still write to or delete those staged per-run/turn copies
  (without affecting the core `attachments/` store). Enforcing OS-level Windows
  NTFS ACL read-only permissions on staged attachment mounts is deferred to a
  follow-up slice.

## 12. Commit

Not committed and not pushed, per the task.
