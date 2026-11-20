# TASK-21b — Persona approval card in chat + right-edge clipping

Date: 2026-11-12. Scope: `client/`, `docs/`. Backend untouched. Builds on
TASK-21 (`e9cb228`). The chat card survives a refresh because it is derived from
the event replay, not from component state.

## 1. The persona approval card in chat

`client/src/SoulEditCard.tsx` (new) renders a pending `propose_soul_edit`
approval inline:

- Title **修改人设**, the `arguments.reason`, and a monospace `arguments.diff`
  block: `+` lines on pale green, `-` lines on pale red, `@@`/header lines
  lavender. The block is capped at **240 px** and gets an “展开完整改动 /
  收起改动” toggle when the diff is long.
- **同意** is the purple `#4F3C8F` primary; **拒绝** is a ghost button. There is
  no white or near-white button.
- The decision goes through `data.decide`, i.e. the same
  `POST /conversations/{id}/approvals/{aid}/actions` call the Inbox uses, so the
  two surfaces can never disagree.
- Once decided the card collapses to one grey line (“已同意 · …” / “已拒绝 · …”).

`client/src/Chat.tsx` derives the card from the event stream:

- `soulApprovals(events)` collects `approvals.created` events whose
  `tool_name === "propose_soul_edit"`, belong to the default conversation and
  have no `task_id`, and records any `approval.decided` status.
- The approval is attached to the `reply.created` entry whose `message_ids`
  intersect `approval.message_ids`; if the reply has not arrived yet the card is
  rendered after the last message.
- Because both the “created” and “decided” facts live in the replayed event log,
  a refresh or reconnect restores the exact collapsed card.

Generic (non-persona) approvals are unchanged: they stay in the Inbox, not in
chat.

## 2. Right-edge clipping at ~1115×759

The clip came from flex/grid children that were allowed to be at their
intrinsic width, plus a bubble that could only wrap at spaces. Fixes:

- `Chat`'s root is `min-w-0` and the log is `overflow-y-auto overflow-x-hidden`.
- Each entry row is `min-w-0 max-w-full`; the assistant column stays `min-w-0`.
- The user pill is `max-w-[75%] min-w-0 break-words [overflow-wrap:anywhere]`, so
  a long unbroken token wraps inside the bubble instead of widening the column.
- `App`'s chat section keeps `min-h-0 min-w-0`.

`client/tests/task23.test.mjs` pins these invariants.

## 3. Tests

- `client/tests/task23.test.mjs` and `client/tests/panel.test.mjs` (new)
  assert the card/diff/decision copy and the clipping contract.
- `client/tests/chatHeader.test.mjs` still passes unchanged.

See `docs/TASK-23.md` §4 for the command output.

## 4. Not done

- The chat card is only wired for `propose_soul_edit`; generic approvals are
  deliberately Inbox-only per TASK-23 C.
- No card animation beyond the shared `appear` motion.
