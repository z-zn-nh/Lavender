# TASK-21 — Editable SOUL persona + approval-gated edits

Date: 2026-11-11. Base: `7cee8f4`. Scope: `src/`, `tests/`, `docs/`. No new
dependencies. `client/`, `core.db`, the root `memory/` directory and `tasks/`
were not touched; tests use temp memory dirs.

## 1. Goal

Split r's hardcoded `SYSTEM` prompt into two parts: a **persona** (voice,
opinions, how to treat zining) that the user can edit over time, and the
**mechanical rules** (plain text, no internals, retell results, three-tier tool
choice, clock, cancellation, untrusted data) that stay in code. The persona
lives in `SOUL.md` inside the memory directory, defaults to a repo file, and can
only change through an explicit user approval.

## 2. Design choices

### 2.1 New `lavender.persona` package

`src/lavender/persona/` holds the data and the read/write logic:

- `SOUL.default.md` — the shipped default (Chinese, short): you are Lavender
  (zining's own assistant, slowly becoming a person, not a chatbot); speak
  naturally in the user's language, conclusion first, 1–3 sentences, warm
  without gushing, can banter; help for real, no “好问题”/“很高兴为您服务”; have
  opinions and say so when zining is wrong; try it yourself before asking, at
  most one question; you are a guest in someone's life, never preachy; this file
  is your persona and changes need zining's agreement first.
- `SoulStore` — reads `<memory dir>/SOUL.md`:
  - `ensure()` copies the default **only when the file is absent** and never
    overwrites an existing one;
  - `read()` returns `(content, source)` with `source` = `file` or `default`,
    falling back to the default when the file is missing, empty, or unreadable;
  - `text()` applies the **4000-character cap** (`SOUL_LIMIT`, logged as a
    warning when it clips);
  - `write(content)` refuses empty/over-limit content, keeps the previous
    version as `SOUL.md.bak-<timestamp>` and prunes to **at most 5** backups.
- `make_diff(old, new)` — a unified diff clipped to 2000 chars for the card.
- `persona_tools()` — the single `propose_soul_edit` tool (imports
  `lavender.router.tools` lazily, so there is no import cycle).

The Router owns one `SoulStore` (`Router.soul`) built from the memory root and
calls `ensure()` once on construction (server startup); Dreaming never touches
it.

### 2.2 The system prompt

`SYSTEM` in `model/openai_compat.py` now holds only the mechanical rules; the
one-line voice paragraph moved into `SOUL.default.md`. One mechanical line was
added: *“Change your own persona only through propose_soul_edit, and only when
the user asks for it or you have a clear reason.”*

`Router._memory_context()` adds `"soul": self.soul.text()`. In
`build_messages()` the persona is rendered **before** `SYSTEM`:

```
[persona] + "\n\n" + SYSTEM + "\n\n" + PHASES[phase] + …
```

The Worker and Dreaming prompts are untouched (they return before this point).

### 2.3 Approval-gated edits

`propose_soul_edit(new_content, reason)` is a normal fast tool but it never
writes. It validates the proposal, builds the clipped diff, creates a normal
`Approval` row (`tool_name="propose_soul_edit"`, `action_tiers=[]`,
`message_ids` = the requesting message) whose arguments carry `reason`, `diff`
and `new_content`, appends the usual `tool.blocked`/`approval_required` event
and raises `ApprovalRequired`. The existing generic handler in `Router._act`
replies “需要你确认” and leaves the message `waiting_user`.

The existing conversation approval endpoint
(`POST /conversations/{id}/approvals/{aid}/actions`) now calls the new
`Router.apply_approval(decided)` after `Repository.decide_approval`:

- **approved** → `SoulStore.write()` (backup + prune), a `persona.updated`
  event, and a normal chat reply (“改好了，以后我就照这个来。”) covering the
  original message;
- **denied** → nothing is written;
- any other approval is ignored (still a pending stub, as before).

`Router.apply_soul_edit` is kept as a thin alias.

### 2.4 `GET /persona`

A read-only endpoint returning `{content, source, cap}` from `Router.soul.read()`
for a future client settings page. The client was not changed.

### 2.5 Dreaming cannot write SOUL.md

`memory/dreaming.py` gained an explicit write whitelist:
`PROFILE.md`, `INDEX.md`, `.dream_watermark.json` and `topics/*`. `_apply()` —
the single funnel for both normal dreams and profile reverts — raises
`DreamError` for any other path, so `SOUL.md` (and its backups) can never be
written, renamed, or staged by Dreaming.

## 3. Files touched

- `src/lavender/persona/__init__.py`, `src/lavender/persona/SOUL.default.md` (new)
- `src/lavender/model/openai_compat.py` — mechanical-only `SYSTEM`, persona
  prepended in `build_messages`
- `src/lavender/router/core.py` — `Router.soul`, `soul` in memory context,
  `apply_approval` / `apply_soul_edit`
- `src/lavender/router/activity.py` — `propose_soul_edit` summary (`改性格`)
- `src/lavender/server.py` — `GET /persona`, register `persona_tools()`, apply
  approved persona edits
- `src/lavender/memory/dreaming.py` — write whitelist / `writable()`
- `tests/test_task21.py` (new), `tests/test_task14.py` (persona-first prompt)
- `docs/TASK-21.md` (this file)

## 4. Tests

`tests/test_task21.py` (12 cases):

- default is copied only when missing; an existing `SOUL.md` is never overwritten;
- empty or unreadable `SOUL.md` falls back to the default; over-length is
  clipped to 4000 with a warning;
- the system prompt contains the persona before the mechanical rules (both via
  a real Router request and directly from `build_messages`); an over-length
  persona is capped in the prompt;
- `propose_soul_edit` creates a pending approval (reason + clipped diff) and
  does **not** write; approving writes the new content, keeps the old version as
  a backup and posts a chat reply; rejecting never writes; at most 5 backups are
  kept;
- Dreaming's `_apply({"SOUL.md": …})` raises `DreamError` and leaves the file
  untouched; the whitelist accepts `PROFILE.md`/`topics/*` and rejects
  `SOUL.md`/`SOUL.md.bak-*`;
- `GET /persona` returns `{content, source:"file", cap}`; the server approval
  endpoint writes on approve and does not write on reject; and the full server
  flow (message → `propose_soul_edit` → approval → approve) writes the file.

`tests/test_task14.py::test_stable_voice_prompt_and_clock_in_both_protocols` was
updated for the split: it now checks the mechanical rules plus the Chinese
persona points, and asserts the default persona precedes `SYSTEM` in both the
chat and Responses protocols.

### 4.1 How the suite was run

The project venv was used directly; every command stayed under the 90 s budget
with a fresh `--basetemp` (the repo's `.pytest-tmp` is owned by an old sandboxed
run and cannot even be listed).

```
.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --basetemp=.tmp-t21<x> <files>
```

### 4.2 Results

| Files | Result |
|---|---|
| `tests/test_task21.py` | **12 passed** |
| `tests/test_task14.py` + `test_task19.py` + `test_task20.py` | **77 passed** |
| `tests/test_router.py` | **26 passed** |
| `test_openai_compat.py` + `test_task12.py` + `test_task13.py` + `test_dreaming.py` + `test_fix06_dreaming.py` + `test_server.py` | **91 passed** |
| `test_inbox.py` + `test_db.py` + `test_models.py` + `test_responses.py` + `test_g4.py` + `test_fix06_model.py` + `test_memory.py` + `test_cors.py` + `test_task09.py` + `test_task10.py` + `test_task15.py` | **164 passed** |
| `test_multistep.py` + `test_tasks.py` + `test_rv7–11` + `test_fix06_router.py` + `test_review_fixes.py` | **108 passed** |
| `test_worker.py` + `test_llm_worker.py` + `test_external.py` | **36 passed** |
| `test_fix07.py` + `test_rv2.py` | 26 passed, **5 failed**¹ |
| `test_sandbox.py` | 71 passed, **1 failed**² |

¹ Pre-existing environment failures (Node `-e` + `require('./workspaceModel')`
→ `MODULE_NOT_FOUND`), identical to `docs/TASK-20.md` §4.4.

² `test_native_workspace_accepts_mixed_short_and_long_paths` needs 8.3 short
names that this volume has disabled; pre-existing and unrelated.

No blocker remains.

## 5. Commit

`TASK-21: editable SOUL persona + approval-gated edits` (no push).
