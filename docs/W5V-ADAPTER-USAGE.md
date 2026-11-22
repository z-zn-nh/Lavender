# W5v adapter usage and transport admission

The core remains the only ledger writer. Built-in Worker model frames still use
`ModelClient`. An adapter that cannot express its model calls through that API
must either gate its actual transport or report only what it can observe.

## Pi transport v1

`LAVENDER_PI_RPC_TRANSPORT=v1` is for a trusted `LAVENDER_PI_RPC_ARGV` that
implements this contract **at the transport boundary**. It is not a switch that
makes stock Pi RPC enforce the contract. In particular, a message-start event,
SDK payload hook, or one permit for an entire prompt is insufficient. A provider
implementation must cover every wire attempt, including SDK retries, fallback,
automatic continuation, compaction, and background model work. It must not send
at startup or bypass the grant on pipe failure, cancellation, or shutdown.

1. Lavender sends RPC `lavender_transport_init` with `version: 1` before any
   model work. The peer must reply to that command ID with `success: true` and
   `data: {"version": 1, "boundary": "each_transport_attempt"}`. Failure to
   negotiate does not fall back to observation mode.
2. Before each send, the peer emits `lavender_transport_attempt` with a unique
   `attempt_id` for this peer process, the canonical `provider`, and the actual
   `model`. Wait for RPC `lavender_transport_grant` for that exact ID. Do not
   pipeline attempts: settle the previous one first. The grant is the RPM
   admission point; a cancelled queue item never reaches it.
3. Emit `lavender_transport_started` with that ID when the request is actually
   sent. Emit `lavender_transport_settled` with the ID when its transport has
   ended, including on a provider error. The optional `usage` is a single
   `RequestUsage` delta, not a cumulative token count. Canonical input includes
   cached input; missing fields are omitted or null. `cost_usd` is a final
   provider charge only. Emit `lavender_transport_unsent` only if a grant was
   received but the request is known not to have left the process. A grant
   interrupted without evidence of dispatch is marked unobserved, not counted
   as a confirmed request. In-flight admission is released on settlement or
   confirmed process-tree exit, not when a user merely clicks Stop.

`LAVENDER_PI_BILLING=free|metered` needs an explicit canonical provider from
`LAVENDER_PI_PROVIDER` or the effective Pi `--provider` argument. An explicit Pi
subscription profile supplies subscription billing instead; its cooldown and
probe state remain separate. Without a hard
USD limit, an unknown billing mode does not prevent an otherwise admissible Pi
request. With a hard limit, unknown billing and metered requests without a
core-verifiable upper bound fail closed as `budget_blocked`; adapter-provided
prices or cost receipts do not constitute a bound.

## Observation-only adapters

Stock Pi RPC can report assistant response IDs and usage, but does not provide
proof of SDK-level retries or complete request coverage. A registered external
adapter with `supports_usage: true` may emit `LAVENDER_USAGE_V1 ` followed by an
`adapter_observed` JSON object on its trusted **stderr** metadata channel. Its
`attempt_id` must be stable across replays, scoped to a task and provider; usage
and provider/model attribution must come from the runtime, not model/tool text.
The object carries the same optional `usage` fields as above. Default text-mode
CLIs report no trustworthy per-attempt metadata. A run with incomplete coverage
publishes `worker.usage_unobserved` with a null `unobserved_requests` count, not a
synthetic unknown-usage request for the whole run. When a trustworthy observation
has no transport start time its ledger time is the time of first observation.

An explicit Pi provider, or an optional `provider` in an external adapter's
trusted `LAVENDER_EXTERNAL_CLIS` declaration, identifies the only bucket that
applies. The declaration must cover the adapter's effective route, including
fallbacks. An adapter without a known provider is treated as potentially using
any configured bucket.

- With no matching limit, the adapter launches in observation mode.
- For concurrency-only limits, including the default `chatflowsai` concurrency
  of 1, the core queues the Run against the same bucket as core model calls. It
  holds one slot per matching bucket across the whole adapter process lifetime
  (including Pi rotation), releasing on confirmed tree exit. Unknown routes
  reserve multiple possible buckets in a consistent order. This is a coarse
  process-level limit, not a guarantee about concurrent requests inside the
  adapter. It does not generate a model request in the ledger.
- If a possible provider has an RPM limit, the core rejects the observation-only
  route before launch. A Run slot cannot count automatic turns or retries. An
  unrelated RPM limit does not block an explicitly declared route.

`worker.usage_unobserved` labels these paths as `observe_only` or
`run_concurrency`, with `run_concurrency_providers` identifying occupied buckets.
USD hard limits still reject potentially metered routes without a verifiable
bound; explicitly free or subscription Pi routes are not subject to USD
admission. Route preflight and Run-level queuing precede subscription probe
admission, so a blocked or cancelled wait does not spend a probe or reopen its
cooldown. The core does not silently switch routes.

If an observation-only run crosses a task usage threshold, the core stops the
process, keeps the valid draft, and uses the existing usage decision card.
Continue re-enables admission; it does not restart the opaque process or replay
prior work.
