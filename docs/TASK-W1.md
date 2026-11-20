# Task W1: Pi RPC Worker

Run `python -I -m lavender.worker.pi_rpc <ticket.json>` from the task workspace.
The adapter emits the existing Worker JSONL protocol. `LAVENDER_PI_RPC_ARGV`
is an optional JSON array of executable and arguments; the adapter adds
`--mode rpc`, `--session-dir`, and `--session` on resume. By default it resolves
`pi` on `PATH`, uses the configured Pi model with `--thinking high`, and keeps
built-in tools enabled while disabling extension and MCP discovery.
The workspace's `.lavender/pi-session/` is dedicated to one session. Keep it across
resume runs; use a fresh workspace or clear that state for a fresh retry. Do not
launch concurrent adapters in one workspace.

| Capability | Value | Behavior |
| --- | --- | --- |
| `supports_resume` | `true` | Reopens the same saved session file across processes. |
| `supports_steer` | `queue_only` | Steering is queued between turns, not injected into the current model call. |
| `supports_usage` | `true` | Emits one usage event per assistant turn, without counting the repeated `turn_end` or `agent_end` data. |
| `supports_pre_tool_hook` | `false` | RPC provides no pre-tool interception in this adapter. Job-based process cleanup is not a filesystem sandbox. |

See [the Pi RPC PoC report](../experiments/pi-rpc-poc/REPORT.md) for the observed
protocol. W1 does not select the adapter in the core, provision isolated Pi
authentication, expose manual compaction, or manage the session through core
snapshot/rollback or artifact collection. Tracking `compaction_end` usage is
also deferred to W2.

## Control file

The adapter starts at the current end of `.lavender/pi-control.jsonl` (or at
byte zero if it does not exist), so records from previous runs are ignored.
After the adapter starts, a trusted controller appends UTF-8, newline-terminated
JSON objects without replacing or truncating the file mid-run. The adapter
polls every 0.5 seconds and tracks its byte offset. Partial lines wait for a
newline; malformed and unrecognized records are ignored.

```jsonl
{"cmd":"steer","text":"Use port 8080 instead."}
{"cmd":"stop"}
```

Pi's `queued` response produces a progress event. Stop ignores later commands
and stops sending heartbeat progress. It sends `clear_queue`, then sends
`abort` whether `clear_queue` succeeds or is rejected. If Pi has not settled
within 10 seconds of the stop request, the adapter kills the process tree and
returns the non-retryable `Pi did not settle after abort` report. A rejected
`abort` is also non-retryable. An observed abort emits an abort progress event
followed by all-zero usage and a non-retryable `aborted by core` report.
`agent_settled`, not `agent_end`, commits the outcome. An unexplained exit
before settlement is retryable. On Windows exit `3221226505` is ignored
only after settlement and with `UV_HANDLE_CLOSING` on stderr.

## Usage and pricing

Pi's `input`, `cacheRead`, and `cacheWrite` are disjoint and together form
Lavender's `input_tokens`. `cached_tokens` is `cacheRead` only; Lavender has no
separate cache-write counter. Pi's `output` maps to `output_tokens`.
Set `LAVENDER_PI_PRICES` to a JSON object such as
`{"input": 2, "output": 8, "cacheRead": 0.5}` (USD per million tokens).
Missing rates and an absent table are zero. No rate is applied to `cacheWrite`;
Pi's reported `usage.cost` is not used even if marked as provider-supplied.
