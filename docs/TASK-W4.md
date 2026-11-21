# W4 plan: v4 dossier layer, desk lifecycle and delegation

**Base:** `51d064e`, branch `worker-pi-rpc`. This document is a plan only.
**Target:** `design-v4.md` sections 4–7 and the five items confirmed in section 9
(2026-11-20, all option A). Route A (Python core + Pi RPC Lead) is done in W1–W3;
W4 builds the 0-token dossier layer on top of it.

## What exists and what is missing

Paths are relative to `src/lavender/` unless otherwise indicated.

| v4 area | Already wired | Gap for W4 |
| --- | --- | --- |
| Mandate (immutable initial authorization) | Brief versions are immutable by trigger (`db/schema.py:44`, `:46`); versioning records `user_typed`, `parent_version`, `brief.versioned` (`db/repository.py:113`, `:125`, `:231`, `:255`); `Permissions.read_paths/write_paths` (`models/common.py:36`). | No Mandate entity (grep `mandate` = 0 hits): no pinned original wording, security level or account bounds; nothing stops a `core`/`untrusted` path from versioning the goal; no micro-tune / turn / overturn distinction. |
| Incremental inbox | `feedback` table with `next_run`/`immediate` and `consumed_by_run_id` (`db/schema.py:135`, `models/rows.py:73`); Pi unread facts + atomic checkpoint (`tasks/pi_lifecycle.py:12`). | Pi-only. No per-dossier cursor shared by all worker kinds, no "unread fact wakes the hibernating Lead" rule for every fact kind, no Router path that drops the user's raw quote into the inbox. |
| Structured status grid | Task status 6 values (`models/rows.py:42`), Run status (`db/schema.py:53`), `StuckReport.question` only (`models/worker.py:59`). | The 7-cell grid `working/waiting/ready/need_answer/need_approval/blocked/failed` is absent (grep `need_answer`/`need_approval` = 0); state is spread over Task, Run, approvals and cooldown events. |
| `shared/` + per-worker draft grid | Prompt text only: `tasks/pi_lifecycle.py:129`, `:132`, `tasks/worker_runner.py:497`; snapshots/rollback (`tasks/snapshots.py:36`); multistep child dirs copied and merged by `write_globs` (`tasks/multistep.py:1`, `:169`, `:174`). | Nothing creates `shared/`, no core promotion after acceptance, no read-only guarantee; no `git worktree` (grep = 0) and no repo-level merge lock. |
| Hibernating persistent Lead | W3: resume checkpoint, fresh retry, compaction/rotation, cooldown (`tasks/pi_lifecycle.py:1`, `worker/pi_rotation.py`, `worker/pi_rpc.py:41`). | Wake is tied to specific events; no generic "inbox has unread facts → resume" scheduler rule (covered in W4c). |
| One layer of sub-Workers, concurrency 3–5 | Router-authored step table (`tasks/tools.py:359`, `:372`), `parent_task_id` (`db/schema.py:202`), one-shot children (`tasks/multistep.py:168`). | No Lead-callable `delegate`; no nesting guard; `_spawn` only checks per-task busy (`tasks/scheduler.py:306`–`:319`): no machine-wide slot cap. |
| Hot / warm / cold | Auto-archive completed/cancelled Tasks when viewed or quiet 24 h (`tasks/archive.py:12`, `:31`–`:46`). | No hot/warm/cold field, no 7-day warm protection, no cold teardown, no `warm_unmerged` guard (grep `warm` = 0). |
| Router four tiers / skip classify | Tier text in system prompt (`model/openai_compat.py:93`); tools for tier 0/1/2/3 (`tasks/tools.py:288`, `:329`, `:359`). | `run_turn` always calls `classify_unread` (`router/core.py:536`, `:201`–`:207`); no empty-desk fast lane, no compact hot fact cards. |
| External agent adapters | Codex/Claude registry (`worker/external.py:43`, `:45`, `:75`); cooldown switch list (`tasks/cooldown_actions.py:17`). | Capabilities exist only for Pi (`tasks/worker_runner.py:59`–`:61`); no 4-flag declaration per adapter, no degradation matrix, no outsourcing confirmation policy, no guarantee the Lead env lacks other CLI credentials. |
| Ambiguous-reference ask-back | `ambiguous` classification (`db/schema.py:113`) folded into correction (`router/core.py:216`), `forward_message_id` (`model/client.py:17`). | The model decides alone; no deterministic "≥2 hot dossiers match → ask one short question" gate. |
| Outline first for big jobs | — (grep `outline` = 0). | Whole feature missing. |
| Retire LLM Coordinator | Still wired (`server.py:21`, `:184`, `coordinator.py`). | Not part of W4 slices; keep it opt-in and untouched (see Order). |

## Rules for every slice

- Fake workers, fake Pi scripts, fake Router model clients and injected clocks only;
  no real model, no network, no live CLI.
- Append-only DB events; new columns only through a new numbered migration in
  `db/schema.py`; never edit existing migrations.
- Run focused tests per slice with a fresh basetemp:
  `& 'D:\Lavender\.venv\Scripts\python.exe' -B -m pytest --basetemp 'D:\Lavender\.pt-w4X-1' -o 'cache_dir=D:\Lavender\.pt-w4X-cache-1' <tests>`.
- Any browser/client UI check uses Chrome at
  `E:\Google\Google_1\Chrome\Application\chrome.exe`, never msedge.
- Thresholds marked 【待实验】 in v4 go into `constants.py` as named constants.

## W4a: Structured dossier status grid (10 min)

**Goal:** One deterministic, 0-token status cell per Task, computed only from
structured records, never from free text.

**Change:** Add `src/lavender/tasks/dossier.py` with
`DossierState = Literal["working","waiting","ready","need_answer","need_approval","blocked","failed"]`
and `dossier_state(repo, task) -> DossierCell(state, question|None, approval_id|None, reason|None)`.
Mapping: running Run → `working`; pending task-bound approval → `need_approval`;
`waiting_user` with a stuck question → `need_answer`; subscription cooldown /
`pi_owner_unconfirmed` / `warm_unmerged`-style holds → `blocked`; queued/scheduled
or paused session with no unread fact → `waiting`; delivered and not yet viewed
→ `ready`; failed Task/Run beyond retries → `failed`. Extend `StuckReport` with
optional `need: Literal["answer","approval","blocked"] = "answer"` (backward
compatible). Expose the cell on the existing task API view.

**Files:** `tasks/dossier.py` (new), `models/worker.py`, `models/api.py`,
`server.py` (view only), `tests/test_dossier_state.py` (new).

**Acceptance:** `test_dossier_state.py::test_each_state_from_records` builds each
of the 7 states from repository rows only and asserts the cell;
`::test_free_text_never_changes_state` (a summary saying "need approval" stays
`ready`); `::test_stuck_report_need_defaults_to_answer` (old reports still parse);
`::test_cell_is_pure` (two calls, no new events). Existing `test_inbox.py`,
`test_tasks.py` stay green.

**Non-goals:** no client UI change, no new Task status column, no Router use yet.

## W4b: Mandate pinned at creation (11 min; after W4a)

**Goal:** Immutable initial authorization per dossier.

**Change:** New `mandates` table with composite primary key `(task_id, version)`;
no-update/no-delete triggers make each version immutable. Rows store `created_at`,
`created_by` (`user_typed`), verified `source_message_ids`, `original_quote`, `goal`,
`goal_summary`, `read_paths`, `write_paths`, `proposed_write_paths` (not write
authorization), `account_bounds`, `security_level`, and per-field `field_trust`.
Create v1 in `create_worker_task`/`create_multi_step_task` from the user's messages in the
turn. `repository.version_mandate()` accepts only `user_typed`; `core`/`untrusted`
or worker-origin input raises and logs `mandate.rejected`. Worker tickets carry
the current Mandate read-only in `context.mandate`.

**Files:** `db/schema.py`, `db/repository.py`, `models/rows.py`,
`tasks/tools.py`, `tasks/worker_runner.py` (ticket context),
`tests/test_mandate.py` (new).

**Acceptance:** `::test_mandate_v1_created_with_task`, `::test_update_and_delete_abort`,
`::test_untrusted_and_core_cannot_version`, `::test_ticket_has_readonly_mandate`,
`::test_migration_on_old_db` (existing Tasks get no fake Mandate).

**Non-goals:** no three-level change logic (W4c), no UI.

## W4c: Unified inbox + three-level direction change + wake (12 min; after W4b)

**Goal:** User changes land as facts; a hibernating Lead wakes on unread facts.

**Change:** `repository.inbox(task_id, after_cursor)` merges feedback, answers,
applied approvals, subscription updates and Router quotes into one ordered list
with a per-dossier cursor (Pi keeps its W3 checkpoint as that cursor).
`give_feedback` gains `level: "tune"|"turn"|"overturn"`: tune → raw quote into
inbox, no Mandate change, no stop; turn → `version_mandate` (user_typed) + inbox
fact, Lead turns at the next safe checkpoint, `shared/` kept; overturn → close
and archive the dossier, open a new one with a fresh Mandate. Scheduler tick:
paused Lead dossier with unread inbox facts and no running Run → queue one
resume Run (idempotent).

**Files:** `db/repository.py`, `tasks/tools.py`, `tasks/scheduler.py`,
`tasks/pi_lifecycle.py`, `tests/test_dossier_inbox.py` (new).

**Acceptance:** `::test_tune_keeps_mandate_and_session`, `::test_turn_versions_mandate_user_typed`,
`::test_overturn_archives_and_opens_new`, `::test_unread_fact_wakes_once`
(two ticks → one Run), `::test_cursor_isolated_per_dossier`. `test_pi_rpc_runner.py` green.

**Non-goals:** no automatic level detection beyond the Router tool argument.

## W4d: Hot / warm / cold desk classification (10 min; after W4a)

**Goal:** Deterministic lifecycle stage per dossier.

**Change:** `tasks/lifecycle.py`: `stage(task, now)` → `hot` (active, unread
result, or within `HOT_HOURS=24` after last activity and not viewed),
`warm` (protected `WARM_DAYS=7`), `cold`. Reuse `archive._last_activity`.
Persist transitions as `dossier.stage` events from the scheduler tick; a warm
dossier receiving a new fact returns to hot. `repo.hot_dossiers(conversation_id)`
for the Router.

**Files:** `tasks/lifecycle.py` (new), `tasks/archive.py`, `tasks/scheduler.py`,
`constants.py`, `tests/test_lifecycle.py` (new).

**Acceptance:** `::test_hot_to_warm_after_view_or_24h`, `::test_warm_back_to_hot_on_fact`,
`::test_warm_to_cold_after_7_days`, `::test_waiting_user_and_failed_stay_hot`,
`::test_transition_events_idempotent`. `test_task28_a.py` green.

**Non-goals:** no teardown of files (W4i).

## W4e: Router empty-desk fast lane + hot fact cards (11 min; after W4d)

**Goal:** Skip classify when the desk is empty; keep the dynamic tail small.

**Change:** In `run_turn`, call `classify_unread` only if any of: hot dossier,
active handle (`queued`/`running`), pending approval. Otherwise mark the batch
`question` deterministically and go straight to `act` (one model call).
When the desk is non-empty, append compact fact cards (title, `dossier_state`,
one-line latest result, no internal IDs) at the end of the context only.

**Files:** `router/core.py`, `model/openai_compat.py` (context tail),
`tests/test_router_fast_lane.py` (new).

**Acceptance:** fake model counts calls: `::test_empty_desk_single_call`,
`::test_hot_dossier_forces_classify`, `::test_running_handle_forces_classify`,
`::test_pending_approval_forces_classify`, `::test_fact_cards_at_tail_without_ids`,
`::test_revoke_gate_still_first`. `test_router.py` green.

**Non-goals:** no lazy plugin loading, no prompt rewrite beyond the tail.

## W4f: Ambiguous-reference ask-back (10 min; after W4e)

**Goal:** Ask one short question only when ≥2 hot dossiers could match.

**Change:** Deterministic gate after classify: a `correction`/`ambiguous`
without a unique target and with ≥2 hot candidates → one short clarify reply
listing candidate titles, message `waiting_user`; exactly one hot candidate →
route to it without asking; zero → treat as new work/question. The answer
re-uses `forward_message_id`.

**Files:** `router/core.py`, `tests/test_router_clarify.py` (new).

**Acceptance:** `::test_two_hot_matches_ask_once`, `::test_single_hot_routes_silently`,
`::test_answer_forwards_original_correction`, `::test_warm_dossiers_not_candidates`.

**Non-goals:** no `@task` quick reference.

## W4g: Draft grid + `shared/` promotion (12 min; after W4a)

**Goal:** Workers write only their own draft cell; core promotes accepted files.

**Change:** Per Run draft dir `drafts/<run_id>/`; core `promote(task, run,
artifacts)` copies accepted artifacts (verify passed / delivered without hard
failure) into `shared/` with hashes in a `shared.promoted` event, refusing links,
reparse points and internal paths; `shared/` files set read-only and mounted as
read-only reference in tickets. Writes from `shared/` to the user's workspace keep
going through the existing security gate.

**Files:** `tasks/worker_runner.py`, `tasks/snapshots.py` (reuse link checks),
`tasks/multistep.py`, `tests/test_shared_promotion.py` (new).

**Acceptance:** `::test_failed_run_never_promotes`, `::test_promotion_hash_event`,
`::test_symlink_or_reparse_refused`, `::test_worker_cannot_write_shared`
(fake worker write → rejected/rolled back), `::test_promote_idempotent`.

**Non-goals:** no git worktree (W4h).

## W4h: Coding dossiers on git worktree + repo merge lock (12 min; after W4g)

**Goal:** One worktree and branch per coding dossier; serialized merges.

**Change:** `tasks/worktree.py`: `prepare(repo_path, task)` creates
`lavender/<task_id>` worktree; merge goes through a `repo:<path>` resource lock,
runs read-only `verify` first, and on conflict sets `blocked` with a question
instead of force. Tests use a temp git repo under basetemp.

**Files:** `tasks/worktree.py` (new), `tasks/worker_runner.py`,
`tests/test_worktree.py` (new).

**Acceptance:** `::test_two_dossiers_two_worktrees`, `::test_merge_serialized_by_lock`,
`::test_conflict_blocks_not_forces`, `::test_verify_before_merge`.

**Non-goals:** no push, no rebase automation.

## W4i: Cold teardown guard + `warm_unmerged` (10 min; after W4d, W4h)

**Goal:** Never delete unmerged or undelivered work.

**Change:** On warm→cold, check worktree for uncommitted/unmerged commits and
daily drafts for delivered artifacts not in the formal dir; if any, hold as
`warm_unmerged` (W4a `blocked`) and emit one Router reminder; else move drafts,
trash and temp worktree to the recoverable trash and keep a thin ledger
(result pointer + summary).

**Files:** `tasks/lifecycle.py`, `tasks/worktree.py`, `tests/test_cold_teardown.py` (new).

**Acceptance:** `::test_unmerged_commit_holds`, `::test_dirty_worktree_holds`,
`::test_clean_goes_cold_with_thin_ledger`, `::test_reminder_once`,
`::test_nothing_hard_deleted`.

**Non-goals:** no Dreaming integration.

## W4j: Machine-wide worker slots (10 min)

**Goal:** Global cap on active Workers (default `MAX_ACTIVE_WORKERS=4`, range 3–5).

**Change:** `_spawn` counts running Runs across all Tasks (including sub-Workers
and external adapters) and leaves the Run `pending` when full; FIFO by
`created_at`; cancelled/cooldown Runs never hold a slot.

**Files:** `tasks/scheduler.py`, `constants.py`, `tests/test_worker_slots.py` (new).

**Acceptance:** `::test_fifth_run_waits`, `::test_slot_released_on_finish`,
`::test_fifo_order`, `::test_cap_validated_3_to_5`.

**Non-goals:** no priority scheduling.

## W4k: Lead `delegate` tool, one layer only (12 min; after W4g, W4j)

**Goal:** The Lead splits work through core into disposable sub-Workers.

**Change:** Core-owned `delegate` request (control-file command for Pi) creating
one-shot child Tasks with their own draft cells; reject when the caller is itself
a child (`parent_task_id` set) or when the split count exceeds
`MAX_DELEGATE_FANOUT`; results return via W4g promotion and inbox facts.

**Files:** `tasks/delegate.py` (new), `tasks/worker_runner.py`, `worker/pi_rpc.py`
(control command parse), `tests/test_delegate.py` (new).

**Acceptance:** `::test_lead_delegates_children`, `::test_child_cannot_delegate`,
`::test_fanout_cap`, `::test_child_results_arrive_as_inbox_facts`,
`::test_children_respect_global_slots`.

**Non-goals:** no external agents (W4l).

## W4l: Pluggable external agent adapter contract (12 min; after W4k)

**Goal:** Every adapter declares 4 capabilities; core degrades deterministically.

**Change:** Registry entries carry `supports_resume/steer/usage/pre_tool_hook`;
degradation per v4 §7.2 (no resume → fresh session from `shared/` + handoff +
inbox; no steer → queue tune, kill on stop/overturn; no usage → time/turn caps
and subscription ledger; no pre-tool hook → sandbox + worktree + post-verify).
Outsourcing policy: pure coding dossier auto; mixed task asks once (approval
card) per dossier; user naming the agent in the turn counts as approval. The
Lead env never receives other adapters' credentials.

**Files:** `worker/external.py`, `tasks/worker_runner.py`, `tasks/delegate.py`,
`tests/test_adapter_contract.py` (new).

**Acceptance:** `::test_every_adapter_declares_four_flags`, one test per
degradation row, `::test_mixed_task_asks_once`, `::test_named_agent_skips_ask`,
`::test_coding_dossier_auto`, `::test_lead_env_has_no_cli_credentials`.

**Non-goals:** no new vendor CLI, no live CLI calls.

## W4m: Outline first for big jobs (10 min; after W4k)

**Goal:** Delegating or long daily jobs show a 3–5 line outline before work.

**Change:** When the Lead's first Run would delegate or its budget exceeds
`OUTLINE_SECONDS`, it must stop with `need: "approval"` and a 3–5 line outline;
the Router relays it as a card; approval resumes, edits become a tune fact.
Single-Lead small jobs skip the outline.

**Files:** `tasks/worker_runner.py`, `tasks/delegate.py`, `router/core.py`,
`tests/test_outline_first.py` (new).

**Acceptance:** `::test_delegating_job_outlines_first`, `::test_small_job_no_outline`,
`::test_outline_line_count_3_to_5`, `::test_approve_resumes_same_session`.

**Non-goals:** no skill accumulation (v4 §9 item 5).

## Order and verification

W4a → W4b → W4c; W4d after W4a; W4e → W4f after W4d; W4g after W4a; W4h after W4g;
W4i after W4d + W4h; W4j independent; W4k after W4g + W4j; W4l → W4m after W4k.
The v3 LLM Coordinator stays opt-in and untouched; retiring it is a later slice.
Combined gate after each slice:

```powershell
& 'D:\Lavender\.venv\Scripts\python.exe' -B -m pytest `
  --basetemp 'D:\Lavender\.pt-w4-gate' -o 'cache_dir=D:\Lavender\.pt-w4-gate-cache' `
  'D:\Lavender\tests\test_router.py' 'D:\Lavender\tests\test_inbox.py' `
  'D:\Lavender\tests\test_tasks.py' 'D:\Lavender\tests\test_pi_rpc_runner.py' `
  'D:\Lavender\tests\test_multistep.py'
```

Plan round: no tests executed and no implementation changes made.
