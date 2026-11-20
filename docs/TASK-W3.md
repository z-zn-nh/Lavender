# W3 plan: Pi Worker lifecycle and subscription ledger

**Base:** `e07de21`, branch `worker-pi-rpc`. This document is a plan only.
**Target:** `design-v4.md:218` (resume, retry, rotation), `design-v4.md:273`
(two cost ledgers), and the Router stop limit in `TASK-W2.md:135`.

## What exists and what is missing

| Area | Already wired | Gap for W3 |
| --- | --- | --- |
| Resume | Pi advertises `supports_resume` and `queue_only` steer (`src/lavender/worker/pi_rpc.py:38`); `_argv` passes `--session` for the sole saved task session (`pi_rpc.py:153`); the fake cross-process test reuses the same file (`tests/test_pi_rpc_worker.py:666`). A stuck Run keeps the draft, answer queues a Run, live steer exists, and schedule ticks queue work (`tasks/worker_runner.py:574`, `tasks/tools.py:338`, `tasks/scheduler.py:176`, `tasks/scheduler.py:109`). | Presence of a file is not a lifecycle decision. `_context` replays the latest answer/handoff, and feedback is consumed at spawn rather than at a safe session checkpoint (`worker_runner.py:728`, `worker_runner.py:273`). Immediate feedback currently stops and starts fresh (`tools.py:483`); approval handling applies Router actions but does not wake a paused Pi session (`router/core.py:368`). Scheduled wakeup does not attach a task-scoped unread update. |
| Retry and safety | Runner has a per-attempt snapshot, failure rollback into `.failed_runs/<run_id>/`, existing dead ends plus `side_effects` in the epitaph, and a ceiling of two automatic retries (`worker_runner.py:209`, `worker_runner.py:233`, `worker_runner.py:595`, `worker_runner.py:681`, `worker_runner.py:703`, `worker_runner.py:743`, `src/lavender/constants.py:16`). Job/tree kill and heartbeat, time, token and cost guards already exist (`worker_runner.py:325`, `worker_runner.py:405`, `tasks/runner.py:179`). | Snapshot restore can bring back a pre-run `.lavender/pi-session`, so the next retry is not guaranteed fresh (`tasks/snapshots.py:16`, `tasks/snapshots.py:39`, `src/lavender/artifacts.py:5`). Pi has no pre-tool hook; the built-in Worker's overreach Watchdog is separate (`worker/watchdog.py:125`, `worker/loop.py:201`). Pi needs explicit handling of *confirmed* kills and their causes; Low IL alone does not give core a complete violation feed. Pi does not emit structured side effects for arbitrary tool actions. |
| Rotation | The adapter accounts for `compaction_end.result.usage` (`pi_rpc.py:444`). Installed Pi RPC docs support `compact`, `get_session_stats.contextUsage`, and an estimated post-compaction size (`docs/rpc-commands.md:367`, `:531` in the installed Pi package); the PoC observed successful compaction (`experiments/pi-rpc-poc/REPORT.md:41`). | No task-session age/size policy, proactive RPC compaction, or fallback handoff and rotation in core. Cumulative `Run.usage` is not the live context size. |
| Subscription ledger | W2-fix classifies 401/402/403 and `insufficient_quota` as terminal, keeps ordinary 429 retryable, and core persists token/cost usage (`pi_rpc.py:78`, `pi_rpc.py:214`, `worker_runner.py:400`; `tests/test_pi_rpc_runner.py:96`). | No cooldown shared by tasks using the same subscription, per-Run call count/duration, or user choices. Pi also has an independent retry policy (`set_auto_retry`, installed `docs/rpc-commands.md:421`); changing only the outer retry count would not prevent provider backoff calls. |
| Router lock | W2's cooperative stop and bounded tree-kill fallback already run through `Scheduler` (`tasks/scheduler.py:180`, `:199`, `:219`). Router already queues slow tools via `HandleManager`, with completion/restart handling (`router/core.py:589`, `router/handles.py:19`, `:44`). | Fast `cancel_task` and immediate `give_feedback` await the scheduler inside `Router.run_turn` (`tasks/tools.py:117`, `:143`, `:411`, `:483`; `router/core.py:524`, `:601`). Normal stop and cleanup can hold `_turn_lock` for about 25 s. The direct Inbox HTTP action is not itself inside this lock (`server.py:600`). |

Code paths abbreviated in this table are relative to `src/lavender/` unless
otherwise indicated. The planning slices below use current interfaces: append-only
DB events, existing Run statuses, the existing Windows sandbox, and fake Pi
fixtures. No changes to the default worker, OS sandbox implementation, or global
billing service are required. Time boxes are implementation targets with focused
acceptance tests, not a claim that an expanded scope will fit.

## W3a: Move Pi stop waits out of Router turns (10 min)

**Change:** Use the existing slow-handle path only for Router calls that can wait
on an active Pi Run: `cancel_task` and `give_feedback(mode="immediate")`. Resolve
that decision from the scheduler's live attempt, not the caller's claimed kind
or a newer Brief. Register the handle under `_turn_lock`, return normally from
`_act`, and let the handle await the existing scheduler cancellation/cleanup
outside the lock. Share a `task:<id>` resource key for these operations; recheck
permission, task state and the targeted Run before execution. A stale handle must
not stop a replacement Run. Leave direct Inbox actions and nonblocking tools
with their existing response semantics. Keep the grace and hard-kill fallback;
do not shorten them to improve Router responsiveness.

**Files:** `src/lavender/router/core.py`, `src/lavender/tasks/tools.py`,
`src/lavender/tasks/scheduler.py` (read-only current-attempt lookup; reuse
`router/handles.py`), `tests/test_router.py`, `tests/test_inbox.py`.

**Acceptance:** With a fake stop blocked on an `asyncio.Event`, prove the first
Router turn returns and a second Router turn responds *before* releasing the
stop. After release, verify one handle completion and either one cancelled Task
or one queued replacement. Duplicate/racing cancel and immediate feedback must
not stop a newer Run or enqueue two replacements. Test both clean stop and the
existing timeout path; preserve direct Inbox/non-Pi behavior and queued-handle
revocation.

**Risks:** Approval must not move after execution; do not spawn a detached task
or manually release `_turn_lock`. Bound the target to the original `run_id`.
Use existing handle recovery: interruption is reported, not blindly repeated.

## W3b: Explicit resume and fresh retry (11 min)

**Change:** Put a small Pi-only lifecycle policy in core. Checkpoint a validated
session reference, the last clean Run, the last delivered task-fact IDs (or a
task-scoped event cursor with an explicit whitelist), and the last active time
in the existing event ledger. For normal pauses, keep the workspace and session,
and start the next Run in `resume` mode. Include only unread task-scoped facts:
applied approval ID/outcome, answer, feedback or steer, and subscription update
IDs/payloads. Do not resend the old goal, result summary, or previous answers;
send a revised goal only when the Brief changed. Take a bounded high-water mark
at dispatch and advance it atomically with a clean settled checkpoint, not on
spawn. Facts arriving mid-run remain unread. After an interrupted run, the next
attempt may redeliver facts that never reached a clean checkpoint; mark that
explicitly and never infer permission to repeat side effects.

An approved/applied **task-bound** core approval wakes a matching paused Run once;
an answer uses the existing `task.answer` event; schedule fire carries a concrete
update event; inactive steer becomes a resume fact while active steer keeps
`queue_only`. Treat a live steer as delivered only when observed in Pi session
input at the safe checkpoint, not when acknowledged as queued. Text-only normal
feedback resumes without dirty rollback; explicit cancel or a change that
invalidates the draft is not a normal pause. Missing session or an adapter without
resume support starts a new conversation with read-only `shared/` references,
a handoff and unread facts while preserving the draft.

For crashes, liveness/Watchdog kills and confirmed policy kills, drain the tree,
archive the dirty draft and failed session, restore trusted files, and forbid
opening **any** restored old Pi session on retry. Exclude Pi session state from
snapshots for the Pi path (not all `.lavender`); handle old snapshots with a
`fresh` launch policy even if the file exists. Preserve the rollback archive and
redacted epitaph with known dead ends and recorded side effects; never claim
unobserved effects were absent. A trusted `out_of_bounds` cause never auto-retries;
no retry if rollback is incomplete or a hard token/cost budget tripped. Use the
existing default of two retries for eligible abnormal failures. Cold/expired
Runs go through the same classification if their owner is known gone; otherwise
fail closed, without launching a concurrent adapter.

**Files:** `src/lavender/tasks/worker_runner.py`, `tasks/snapshots.py`,
`tasks/scheduler.py`, `tasks/tools.py`, `src/lavender/db/repository.py` (fact
selection and atomic checkpoint), `router/core.py` and `server.py` (task-bound
approval wake), `worker/pi_rpc.py` (session mode/delta prompt),
`tests/test_pi_rpc_runner.py`, `tests/test_inbox.py`.

**Acceptance:** Fake Pi pauses and restarts across processes for each of approval,
answer, steer and subscription update; assert same session and draft, only new
IDs in prompts, no cross-task facts, no duplicate approval wake or steer replay.
Inject a crash from a resumed session, a liveness kill and a trusted
`out_of_bounds` signal; verify archived files/session, no `--session` on retry,
structured epitaph, original + two attempts at most, and zero retries on a
violation or incomplete rollback. Verify explicit cancel is not a resume.

**Risks:** No universal Pi approval interception or violation detector in this
slice. Only existing authenticated core/sandbox policy signals can classify
confirmed violations; a string in Pi output is not proof. Graceful pause must
not depend on killing Pi during an unknown side effect. Distinguish acknowledged
steer from its delivery. Keep secrets and failed transcripts out of handoffs.

## W3c: Compact first, then rotate (10 min; after W3b)

**Change:** Add Lavender-owned, validated settings `session_soft_tokens`,
`session_long_history_tokens`, and `session_idle_s`, disabled when unset. All
thresholds are **experiment placeholders**, not quotas or production defaults.
Before a resumed prompt, get Pi context size from `get_session_stats` (or the
last persisted valid estimate). Compact once if above the soft limit, or if both
idle time and long-history thresholds are met. Missing size is unknown, not zero;
context size is not cumulative billed tokens. Keep one bounded RPC exchange and
order compaction before prompting with unread facts. Count compaction usage once
from its event, not also its response. Use `estimatedTokensAfter` only as an
estimate when the live statistic is null; never assume any provider-cache hit.

On timeout, rejection or insufficient size reduction, finish draining the old
process, archive the old session separately from failed Runs, write a bounded
structured handoff (goal, known progress/result links, blockers, unresolved
facts and recorded side effects), and start a new Pi session in the same draft
from the handoff, read-only `shared/` references and unread facts. Do not spend
another provider call just to write a handoff. Persist the rotation decision and
safe session pointer before the next prompt; do not rotate repeatedly in one
wake. Provider auth/quota errors from `compact` go to W3d rather than immediately
prompting a fresh session on the blocked provider.

**Files:** `src/lavender/worker/pi_rpc.py`, `tasks/worker_runner.py`,
`src/lavender/constants.py` or the Pi policy module from W3b,
`tests/test_pi_rpc_worker.py`, `tests/test_pi_rpc_runner.py`.

**Acceptance:** Fake clock and RPC assert disabled/below-threshold paths send no
`compact`, both trigger conditions send `compact` before `prompt`, success keeps
the session and counts usage once, and rejection/timeout/ineffective compaction
rotate once with the same draft and unread facts. Include missing stats and a
quota failure during compaction; neither may cause a blind extra model call.

**Risks:** Some stats are absent or stale immediately after compaction. An idle
clock must survive restarts. Bound compaction by the remaining Run budget and
never start a second Pi owner before the old Job drains. No live threshold or
cache-hit claims are part of acceptance.

### Experimental settings

Set these in Lavender's environment, not in a Brief. The thresholds are
**experiment placeholders** and unset by default. `LAVENDER_PI_SESSION_SOFT_TOKENS`
triggers above the specified context size. `LAVENDER_PI_SESSION_LONG_HISTORY_TOKENS`
and `LAVENDER_PI_SESSION_IDLE_S` must both be set to enable the idle trigger.
`LAVENDER_PI_COMPACT_TIMEOUT_S` bounds each maintenance RPC (default 30 seconds,
also capped by the Run's remaining wall-clock budget). None of these settings
assumes a cache hit or changes billing rates.

Rotation keeps the draft and Run ID. The old session and `pi-handoff.json` live
in core's `.lavender/runs/<run_id>/`, not in `.failed_runs/`. The
`pi.session_rotated` event clears the active session pointer before the fresh
process starts; clean completion checkpoints the new session. Provider auth,
quota, and rate-limit errors from `compact` do not trigger rotation or a retry.
W3d owns cooldown and provider follow-up.

## W3d: Subscription cooldown, ledger, and user choices (11 min)

**Change:** Keep the token/price ledger unchanged. Add a small event-backed
subscription projection keyed by trusted `(adapter, provider, subscription
profile)`; do not key by secret, model-supplied name, or model ID alone. Record
one idempotent per-Run row/event with that identity, attempts observed and run
duration (monotonic start to tree drain; persist a UTC start for restart recovery
and mark estimates). Count launches and observable model attempts separately:
assistant call boundaries and compaction attempts including errors, without
counting repeated `turn_end`/`agent_end` or `get_session_stats`. Do not claim exact
provider HTTP counts for low-level requests hidden by RPC. Keep estimated or
unknown counts distinct from zero and out of the pay-as-you-go cost ledger.

For subscriber runs, disable Pi's auto-retry via `set_auto_retry(false)` and
require acknowledgment before sending provider work. Classify structured
terminal outcomes for 401/402/403, `insufficient_quota`, and 429, and gate
scheduled, manual and new Runs before spawn. As a conservative initial policy,
open cooldown on the first visible subscription 429 (no extra call to prove
repetition); further 429 signals reinforce the same cooldown/card, not another
backoff retry. Keep W2 behavior for non-subscription adapters. Persist
`reset_at` when known from trusted config or a validated provider hint, otherwise
use an explicitly configured cooldown or remain blocked pending user/operator
action. Reset expiry permits one scheduler probe only when the user chose wait;
401/403 without a known reset also require a credential/configuration fix. A
same-profile failure pauses other tasks without blocking unaffected profiles.

Emit one trusted `adapter.cooldown` decision/card for Router chat, mirrored in
Inbox. Use existing card/actions plumbing, no new page. Offer **wait for reset**
(park and wake once), **switch adapter** (choose an available operator-configured
adapter), and **continue on pay-as-you-go API** (use the configured built-in API
Worker only after user-only spend approval, under the existing budget). Disable
unavailable choices. No automatic spend or credential forwarding; switching
adapters uses W3b handoff and unread facts without sharing Pi sessions. Preserve
the clean draft for provider pauses; if failure dirtied a draft, use normal
rollback before a safe continuation. Model output cannot authorize these actions.

**Files:** `src/lavender/worker/pi_rpc.py`, `src/lavender/models/worker.py`
(minimal typed terminal detail/metrics), `tasks/worker_runner.py`,
`tasks/scheduler.py`, `db/repository.py`, `models/api.py`, `server.py`,
`client/src/api.ts`, `client/src/Chat.tsx` and `client/src/taskDetailModel.ts`
(existing card/action path), `tests/test_pi_rpc_worker.py`,
`tests/test_pi_rpc_runner.py`, `tests/test_inbox.py`.

**Acceptance:** Fake Pi and injected clock prove no prompt without retry-disable
ack, no hidden/outer retry on quota or repeated 429, cooldown survives restart
and applies across tasks using one profile, and unrelated adapters still run.
Replayed events, refresh, and duplicate clicks must not duplicate charges,
metrics, cards or Runs. Assert attempt counts and durations on success and
failure, exactly three correctly gated card choices, no launch before reset,
a fresh handoff on switch, and no billed API call without user approval.

**Risks:** Profile identity and reset hints can be ambiguous; use explicit
operator configuration and fail closed for uncertain routing/spend. Avoid
exposing provider response bodies, argv or credentials in cards. This slice
records observed subscription usage, not an upstream invoice or reset SLA.

### Backend configuration (W3d-1)

This ledger is opt-in. Set `LAVENDER_PI_SUBSCRIPTION_PROFILE` to a stable,
non-secret operator profile name and pin the provider and model with the W2
flags/environment. The effective provider and profile identify the bucket;
changing the profile selects a different bucket. Without a profile, Pi RPC
continues to use its W2 usage and retry behavior.

Set `LAVENDER_PI_SUBSCRIPTION_RESET_AT` to an ISO-8601 time with a timezone,
or `LAVENDER_PI_SUBSCRIPTION_COOLDOWN_S` to a fallback interval. A future
configured reset takes precedence over a validated provider reset hint and the
interval. Without a reset, 401/403 require a configuration fix; other failures
stay blocked unless an interval applies. `SubscriptionLedger.request_wait()`
is a trusted backend hook; only a scheduler Run can claim that episode's one
probe after reset. The hook does not itself create a Run or expose an action.

`subscription.usage` records confirmed adapter launches, observable or inferred
model attempts, and elapsed time through tree drain. On recovery elapsed time
can be estimated from the UTC start; missing attempts are unknown, not zero.
Counts describe Pi RPC observations, not provider invoices. No subscriber
tokens/cost are posted to the API usage ledger. Cards and actions are W3d-2.

## Order and verification

W3a can land first; W3b supplies the continuation contract for W3c and W3d.
Land W3c before W3d if both touch the RPC exchange. Keep each slice to the
existing integration points above; defer exact upstream HTTP accounting,
new OS enforcement and threshold tuning to measured follow-up. Use synthetic
Pi scripts, fake Router clients, and injected clocks; do not run live smoke or
network fixtures. For each slice run focused tests first; the combined gate is:

```powershell
& 'D:\Lavender\.venv\Scripts\python.exe' -B -m pytest `
  --basetemp 'D:\Lavender\.pt-sol-w3' -o 'cache_dir=D:\Lavender\.pt-sol-w3-cache' `
  'D:\Lavender\tests\test_pi_rpc_worker.py' 'D:\Lavender\tests\test_pi_rpc_runner.py' `
  'D:\Lavender\tests\test_worker.py' 'D:\Lavender\tests\test_router.py' `
  'D:\Lavender\tests\test_inbox.py'
```

Use the existing offline client test setup for the card in W3d. Plan round:
no tests executed and no implementation changes made.
