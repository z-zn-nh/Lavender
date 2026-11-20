# TASK-23 — Client layout rebuilt from the hand sketches (incl. TASK-21b)

Date: 2026-11-12. Base: `8670d5f`. Scope: `client/`, a minimal backend addition
(`POST /tasks`, `GET /workspace/raw`, subscription scheduling), `docs/`. No new
dependencies. TASK-22 security policy and the SOUL logic were not touched; no
trash/undo UI was built.

## 1. What changed, by sketch

### A. Expanded sidebar

- The collapse button is gone. The **chat-top avatar** is the only toggle, and it
  also returns from Inbox to chat (`App.toggleAvatar`).
- Top-to-bottom the sidebar is: an Inbox icon top-right with the unread count;
  the big avatar (which carries the new-mail badge) + a name pill + a “···”
  menu (改名 / 人设 / 连接器); the **订阅** group; and a bottom row with
  **设置** on the left and **连接器** on the right.
- “订阅” replaces “定时”, reusing the same scheduled-task data. Its header has a
  **创建** button that opens `CreateSubscriptionDialog`: a title, optional
  instructions and an optional schedule (不定时 / 每天 / 每周 at HH:MM in the
  local timezone). It calls `POST /tasks` — Lavender is handed an explicit task,
  nothing is inferred from chat.
- The chat-top header is a small avatar + name in a row; the avatar is smaller
  when the sidebar is open.

### B. Collapsed sidebar

- The chat-top avatar grows to 64 px with the name under it, centred; the new
  header badge shows unread mail.
- The top-left corner gets the Inbox icon (with count) and a search placeholder.
- The composer narrows to 560 px and centres; `+` stays left, send right (the
  Auto / 需确认 pills are hidden while collapsed).

### C. Inbox

- Clicking Inbox does **not** expand the sidebar and does **not** open a page or
  a window: `InboxPanel` replaces the sidebar content in the left column with a
  list of cards.
- Every card shows a few summary lines and its actions: **同意 / 拒绝 / 查看**
  for approvals, just **查看** (plus 去连接) for the rest, with an expand chevron
  top-right. “查看” expands the full body, the approval preview, the diff and the
  result attachments inline.
- The big avatar returns to chat. New mail never pops a window; the only pop-up
  remains an approval.

### D. Right panel

- `RightPanel` never reserves space on its own. It is mounted only while a
  Task/worker is running (status list + live output, titled “正在做的”) or while a
  generated document/attachment is open (title = file name, with 放大 and ×).
- Chat result entries render their artifacts as file pills / image blocks;
  clicking one opens it in the panel. Markdown and text are fetched with
  `GET /workspace/files`, images and PDFs are served by the new
  `GET /workspace/raw`.

### E. TASK-21b merge

- The persona approval card is in chat with reason, a pale green/red diff
  (~240 px, expandable) and 同意/拒绝; it collapses to one grey line after the
  decision and is restored from the event replay (`SoulEditCard.tsx`,
  `docs/TASK-21b.md`).
- The right-edge clipping at ~1115×759 is fixed by `min-w-0` +
  `overflow-x-hidden` + `[overflow-wrap:anywhere]`, pinned by tests.

## 2. Backend changes (minimal)

- `models/api.py`: `CreateTaskRequest` (`goal`, optional `instructions`, optional
  `schedule`).
- `server.py`: `POST /tasks` creates a `single_step` Task + Brief; without a
  schedule it queues a Run immediately, with one it writes a `Schedule` and
  stores the rule under `Brief.context["subscription"]`. `GET /workspace/raw`
  serves a workspace file verbatim (guarded by `safe_workspace_path`) for image
  and PDF previews.
- `tasks/scheduler.py`: `_config` now falls back to `_SubscriptionConfig` read
  from `Brief.context["subscription"]`, so a scheduled Worker Task fires exactly
  like a scheduled script Task.
- `tasks/worker_runner.py`: `_deliver` leaves a **recurring** subscription Task
  `open` (so its schedule keeps firing) while every other Worker Task still
  completes as before. This was deliberately keyed on the subscription context
  and not on `one_shot`, to avoid changing multi-step Task behaviour.

## 3. Files

New: `client/src/panel.ts`, `client/src/SoulEditCard.tsx`,
`client/src/RightPanel.tsx`, `client/src/CreateSubscriptionDialog.tsx`,
`client/tests/panel.test.mjs`, `client/tests/task23.test.mjs`,
`tests/test_task23.py`, `docs/TASK-21b.md`, `docs/TASK-23.md`.

Rewritten/edited: `client/src/App.tsx`, `Sidebar.tsx`, `Inbox.tsx`, `Chat.tsx`,
`Attention.tsx`, `api.ts`, `workspaceModel.ts`, `useWorkspace.ts`, `ui.tsx`,
`index.css`; `src/lavender/models/api.py`, `src/lavender/server.py`,
`src/lavender/tasks/scheduler.py`, `src/lavender/tasks/worker_runner.py`.

## 4. Results

Client (`node v24.5.0`, npm 11.20.0):

```
> tsc --noEmit                         # clean
> tsc && vite build                    # ✓ built, 2188 modules
  dist/assets/index-*.css  48.21 kB │ gzip:  9.51 kB
  dist/assets/index-*.js  459.68 kB │ gzip: 143.50 kB
> node --experimental-strip-types --test tests/*.test.mjs
  ℹ tests 37  ℹ pass 37  ℹ fail 0
```

Backend (`pytest`, `--basetemp C:\Users\30130\AppData\Local\Temp\lavender-*`):

```
tests/test_task23.py                                    6 passed
tests/test_tasks.py test_worker.py test_inbox.py
  test_server.py test_task21.py test_task22.py         99 passed
full suite (minus the external-CLI e2e files)          664 passed, 5 failed
```

The 5 failures are pre-existing environment failures in the Node-rendering
tests (`test_fix07.py::test_07b_g1_chat_renders_approval_card` and the four
`test_rv2.py::test_migrated_approval_card_visible_and_actionable` cases): they
transpile `Chat.tsx` under `require` and cannot resolve its `./workspaceModel`
etc. imports (`MODULE_NOT_FOUND`). Verified unchanged by restoring `HEAD`'s
`Chat.tsx` and re-running — identical failures. See `docs/TASK-21.md` §4.4.

## 5. Not done / follow-ups

- Search is only an entry point (top-left icon, tooltip “即将开放”); no search
  backend or UI.
- The 连接器 bottom-right entry opens the existing placeholder panel; no real
  connector page.
- “查看” on an Inbox card expands it inline rather than opening a dedicated
  detail view; task results are also shown inline in chat.
- The recycle bin / undo UI from TASK-22 was intentionally not built.
- Subscription edits (pause / change time / delete) are not exposed; only
  creation. The subscription list is read-only apart from opening the Inbox.

## 6. fix-1 — chat column horizontal overflow

Symptom (tauri dev, window 1341×759, Inbox open on the left): the chat column
slid to the right — the chat-top avatar was not on the chat column's centre
line and the user bubble's right edge sat on (and was clipped by) the window
edge.

### Audit

- `index.css` already used `minmax(0, 1fr)` for the chat track, but the track
  list and the two left panels each carried their **own hard-coded width**
  (`280px` in `.app`, `w-[280px]` in `Sidebar.tsx` and `Inbox.tsx` separately).
  A `1fr` track has an `auto` minimum, so once the sidebar/Inbox width and the
  grid track disagreed the chat column no longer equalled
  `window − left`; a wide message could then inflate the track to its
  min-content width instead of shrinking to the remaining space.
- The message list (`.chat-log`) was a flex child without `min-w-0`, and the
  Markdown blocks carried `break-words` only. `overflow-wrap: break-word` does
  **not** reduce min-content width, so one long unbreakable token (URL, file
  name, base64) could still widen the chat column.
- The screenshot came from a window that had not picked up the final
  `Inbox.tsx` / `App.tsx` edits (stale HMR state); a fresh load of the same dev
  server already laid out correctly. The audit above is the class of bug it
  exposed, which fix-1 now closes for good.

### Fix

- **One token owns the left column.** `index.css` declares `--left-w: 280px`;
  `.app` uses `grid-template-columns: var(--left-w) minmax(0, 1fr)` and
  `Sidebar.tsx` / `Inbox.tsx` use `w-[var(--left-w)]`. The chat column is now
  always exactly `window − left` and the two surfaces can never drift apart.
- **Every chat edge is shrinkable.** `main` gained `overflow-x-clip`;
  `.chat-log` gained `min-w-0`; `index.css` pins `min-width: 0` on `.sidebar`,
  `.conversation` and `.chat-log`.
- **Long tokens can no longer widen the column.** Markdown paragraphs, list
  items and blockquotes now use `[overflow-wrap:anywhere]` (the user pill
  already did).
- **Regression guard.** `client/tests/layout.test.mjs` pins the shared width
  token, the shrinkable tracks, the absence of `w-screen` / `100vw`, and the
  ≥ 16 px right margin of the bubble column.

### Verification

A CDP probe against the dev server + live backend measured
`document.scrollWidth == innerWidth` (no horizontal overflow) and a user-bubble
right margin of ≥ 24 px at 800 / 894 / 1024 / 1115 / 1280 / 1440 / 1920 px, for
every combination of sidebar expanded / collapsed / Inbox open and right panel
closed / open / maximised. `npm run typecheck`, `npm run build` and `npm test`
pass.

## 7. fix-2 — top-bar alignment (carried into fix-3)

The window controls sat at `right-1.5 top-1` (button centre y = 20 px) while the
collapsed top-left Inbox/search icons sat at `left-3 top-3` (centre y = 28 px) —
the 8 px (≈8 physical px at 150 %) drop the user saw. The expanded sidebar's
Inbox row was lower still: `h-11` + `pt-1.5` inside `p-3`, i.e. a centre of
~37 px. fix-3 completes the alignment (§8.1). The drag / open stutter that fix-2
also listed was deliberately **not** touched this round (the task postponed it).

## 8. fix-3 — floating Inbox cards, live status card, top-bar alignment

This section supersedes §1.C and the Inbox half of §1.B: the Inbox is no longer
a sidebar-like panel. §1.A/B/D still describe the rest of the layout.

### 8.1 One shared title bar

`index.css` now declares two tokens:

- `--titlebar-h: 40px` — the height of the top bar;
- `--titlebar-x: 12px` — the symmetric left/right inset.

The window controls, the collapsed top-left Inbox/search/create icons and the
sidebar's Inbox row all render inside a `h-[var(--titlebar-h)] items-center` row,
so their vertical centres are identical (y = 20 px) in every state. The window
controls moved from `right-1.5 top-1` to `right-[var(--titlebar-x)] top-0
h-[var(--titlebar-h)] items-center`; the sidebar dropped its `p-3` top padding
(`px-3 pb-3` now) and its old `h-11`/`pt-1.5` row. The left inset (`12px`) and
the controls' right inset (`12px`) are symmetric.

### 8.2 Inbox → floating cards

- `InboxPanel` (the sidebar-style list) is **deleted**. `Inbox.tsx` now exports
  `InboxCards`: an absolutely-positioned, self-scrolling column
  (`--inbox-card-w: 260px`, `left-3 top-[var(--titlebar-h)] bottom-3`,
  `overflow-y-auto`) that floats straight over the chat's black background — no
  panel behind it, no “Inbox 0 / 全部 / 待处理” header, no separator, and it
  never squeezes the centred chat column. Each card carries its own rounded
  border, a soft shadow and a blur so it stays readable when it overlaps the
  chat on a narrow window.
- Every card shows a few summary lines and an expand chevron; approvals offer
  **同意 / 拒绝 / 查看**, everything else just **查看**. Both the chevron and
  查看 open the full entry in `RightPanel` (`MailDetail`) — nothing grows inline.
  Decisions still go through the same `decide` call, so the card, the panel and
  the chat's persona card stay in sync.
- Opening is a toggle: the Inbox icon (collapsed top-left *or* sidebar
  top-right) flips `inboxOpen`, and the chat-top r avatar closes the cards
  first (then, only on a second click, the sidebar). The sidebar is never
  expanded by opening the Inbox.
- No entries: there is no large empty state. The Inbox icon simply has no badge
  and a small grey “没有新邮件” fades in under it for 1.5 s (`lav-hint`) on each
  open.
- The collapsed top bar now also has the third create icon (reusing
  `CreateSubscriptionDialog`) and a bottom-left settings button, so 设置 is
  always reachable; the expanded sidebar keeps its own bottom row.
- `Sidebar` still owns the subscriptions, the identity block and the bottom
  row; only its data-received `InboxButton` is shared with the collapsed bar.

### 8.3 Right panel vs. chat-live division

- `RightPanel` shows exactly: a running **worker Task** (`kind:"work"`, status
  only — the router activity feed was removed from it), a user-opened
  **document** (`kind:"document"`), an **Inbox entry** (`kind:"mail"`), or the
  reserved **browser** view (`kind:"browser"`).
- r's own fast tools (`web_fetch`, `run_command`, `ws_write`, background jobs,
  …) **never** enter the panel; they are the chat's live status card (§8.4).
- The browser plugin is not wired yet. `App` watches the event stream for
  `browser.*` (`browser.closed` clears it) and mounts a placeholder panel with
  the event entry point already in place, so the plugin only has to emit events.
- A `关闭面板` button now closes the document/mail/browser panel (the work panel
  closes itself when the task ends).

### 8.4 Chat live status card (TASK-20 completion)

`activityView.tsx` gained `LiveActivityCard`, rendered at r's message position
in the chat and replacing the old strip above the composer and the separate
`FinishedActivities` rows:

- **While running**: it names the current step (“正在写入 notes.md…” with the
  breathing dot) and lists every step as `icon + action + status + elapsed`
  (a per-tool icon table: pencil for writes, terminal for commands, globe for
  fetches, …). Multi-step work appends rows in order.
- **Streaming output**: each row expands to the same monospace, auto-scrolled,
  240 px streamed `run_command` output / short result as before.
- **When finished**: the card collapses to one grey line
  (`已完成 N 步 · 抓取 xx → 运行 xx → 编写 xx`) that expands back to the steps
  and their output.
- **File pills**: `activityArtifact` parses the server's `写入 <path>` /
  `修改 <path>` summary into a path, and the row renders it as a pill that opens
  the document preview in `RightPanel`.

### 8.5 Files

New: `client/tests/fix3.test.mjs`. Rewritten: `client/src/Inbox.tsx`,
`client/src/RightPanel.tsx`, `client/src/App.tsx`. Edited:
`client/src/Sidebar.tsx`, `client/src/WindowControls.tsx`,
`client/src/activityView.tsx`, `client/src/activity.ts`, `client/src/Chat.tsx`,
`client/src/ui.tsx`, `client/src/index.css`; `client/tests/layout.test.mjs`,
`client/tests/task23.test.mjs`, `client/tests/activity.test.mjs`.

### 8.6 Verification

No browser / headless probe this round (the task forbade it). Static geometry
is pinned by `client/tests/fix3.test.mjs`.

```
> tsc --noEmit                         # clean
> tsc && vite build                    # ✓ built, 2185 modules
  dist/assets/index-*.css  50.04 kB │ gzip:  9.83 kB
  dist/assets/index-*.js  449.48 kB │ gzip: 142.23 kB
> node --experimental-strip-types --test tests/*.test.mjs
  ℹ tests 48  ℹ pass 48  ℹ fail 0
```

### 8.7 Still open

- Search is still an entry point only; the create icon opens the existing
  subscription dialog.
- The browser panel is a placeholder; no plugin, only the `browser.*` event
  entry.
- Window drag / open stutter (fix-2) is untouched.
