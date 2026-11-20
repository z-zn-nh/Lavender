# TASK-24 — Window drag / restore / launch stutter (client only)

Date: 2026-11-12. Base: `8670d5f` + the uncommitted TASK-23 client. Scope:
`client/`, `client/src-tauri/{tauri.conf.json,capabilities/default.json}`,
`docs/`. No new dependencies, no backend change. No browser, headless Edge, CDP,
Playwright or screenshot was started; every check below is a source read plus
`typecheck` / `build` / `test` / `cargo check`.

The user reported that dragging the Lavender window, restoring it from the
minimized state and opening it are all visibly janky while the machine is idle.
That rules out CPU load and points at per-frame compositing and IPC: WebView2
re-runs full-surface `backdrop-filter`s, keeps animating anything with an
infinite animation, and the client was firing an `isMaximized` round-trip on
every `onResized` event. Each item below is a source finding, the change, and
the reason.

## 1. Full-width `backdrop-filter`

**Found**

- `client/src/App.tsx:152–166` — the chat-top veil was an outer black gradient
  plus an inner full-column `backdropFilter: "blur(12px)"` masked with the same
  ramp (`--chat-content-top` = 144px tall, spanning the whole chat column).
- `client/src/components/ui/dialog.tsx:50` — the modal overlay was
  `fixed inset-0 ... backdrop-blur-[2px]`, i.e. a whole-window filter for as
  long as any dialog is open.
- `client/src/Inbox.tsx:105` — each floating Inbox card was `backdrop-blur-md`.

**Changed**

- `client/src/App.tsx:165–166`: the veil is now only
  `<div ... style={{ background: chatVeil }} />`; the inner blur layer and its
  `maskImage` are deleted. The header test still finds the exact
  `style={{ background: chatVeil }}` and `z-40` contract.
- `client/src/components/ui/dialog.tsx:50–53`: dropped `backdrop-blur-[2px]` and
  raised the scrim from `bg-black/60` to `bg-black/70` so it reads the same on
  the black shell.
- `client/src/Inbox.tsx:105`: dropped `backdrop-blur-md`; the card background is
  now opaque `bg-[#0b0b0c]` (the read state is still `opacity-80`), so nothing
  shows through and the layout/labels are unchanged.

**Why** A `backdrop-filter` makes WebView2 re-sample and re-blur the surface
below it on every composited frame. Dragging or resizing the window forces those
frames, so a blurred column was re-filtered continuously. An opaque gradient
over the same band hides the bubbles just as well and is painted once.

## 2. Glow / `filter` / infinite animations

**Found**

- `client/src/index.css:376` — `.avatar-glow` carried
  `box-shadow: 0 0 0 1px …, 0 0 24px rgb(191 160 250 / 25%)`, a wide blurred
  shadow on the always-visible large avatar.
- `client/src/index.css:422–426` — `.avatar-idle .avatar-eyes` /
  `.avatar-waiting .avatar-eyes` ran `animation: lav-blink 5.5s infinite`, a
  persistent animation in the two *resting* states, so the compositor never went
  idle even with nothing happening.
- `client/src/index.css:434–439` — the thinking ring animated `lav-ripple`
  (already transform + opacity only); `client/src/index.css:448–455` — the
  working ring animates `lav-orbit` (transform only); `.breathe`
  (`client/src/index.css:491`) is opacity only; `.thinking-dot`
  (`client/src/index.css:495`) is transform + opacity only.

**Changed**

- `client/src/index.css:376–388`: `.avatar-glow` keeps only the 1px ring;
  the 24px blurred halo became a static
  `.avatar-glow::before { background: radial-gradient(...) }` painted once
  behind the avatar (a `z-index: -1` child inside the avatar's `isolation`
  context, so it stays visible).
- `client/src/index.css:421–425`: removed the idle/waiting blink rule and the
  `lav-blink` keyframes. The waiting state is still marked by the existing
  `.avatar-waiting .avatar-gaze` transform.
- No component change was needed for the remaining animations: ripple / orbit /
  breathe / thinking-dots are transform- or opacity-only and are mounted only
  while the corresponding state is active (`thinking` / `working` / a running
  activity row).

**Why** A perpetual animation keeps the compositor producing frames, which is
exactly what makes an idle window drag feel heavy. Everything that still moves
is now (a) compositable and (b) only present while work is in progress.

## 3. `WindowControls.tsx` resize handling

**Found** `client/src/WindowControls.tsx:12–23` registered
`window.onResized(() => void sync())`, and `sync` awaited `window.isMaximized()`
and called `setMaximized(value)`. During a drag or resize the event fires many
times a second, so each one issued an async IPC round-trip.

**Changed** `client/src/WindowControls.tsx:16–48`:

- the callback now goes through `schedule`, which coalesces a burst into one
  `requestAnimationFrame` and, if a query is already in flight, does nothing;
- the result is compared against a local `current` and `setMaximized` is only
  called when the value really changed;
- the pending frame is cancelled in the cleanup.

**Why** One IPC per frame instead of one per event, and no React state write
when the maximized flag did not move. (The resize is also no longer able to
re-render on every event.)

**Other listeners checked** `client/src/hooks/use-overflow-fade.ts` (used by the
Sidebar's subscription list via `OverflowFadeContainer`) did a synchronous
layout read plus `setState` on every `scroll` and `window.resize`
(`getOverflowState` reads `scrollWidth/Height` + `clientWidth/Height`). Changed
at `client/src/hooks/use-overflow-fade.ts:82–130` to coalesce those into one
`requestAnimationFrame` (`schedule`), with the pending frame cancelled on
cleanup; the initial measurement still runs synchronously in the layout effect.
`Chat`'s `onScroll` only writes a ref (no `setState`) and was left alone. There
is **no** JS `mousemove`/`pointerdown` drag code anywhere.

## 4. Flash and jank on open / restore

**Found** `client/src-tauri/tauri.conf.json` had no `backgroundColor` and no
`visible`, so the window was shown before the first WebView2 paint and the
default white/empty frame could flash. `decorations: false` + `shadow: true`
were already set (no transparency, no vibrancy).

**Changed**

- `client/src-tauri/tauri.conf.json`: added `"backgroundColor": "#000000"` and
  `"visible": false` to the main window.
- `client/src/main.tsx:13–22`: after `createRoot(...).render(...)`, reveal the
  window with `getCurrentWindow().show()` only after two animation frames (first
  real paint), guarded by `isTauri()`, with a 2 s safety net in case that frame
  is delayed. A second `show()` on an already-visible window is a no-op.
- `client/src-tauri/capabilities/default.json`: added
  `core:window:allow-show` (the default window permission set includes
  `allow-is-maximized` but **not** `allow-show`, so without this the reveal would
  be denied).

**Why** The OS now paints an opaque black frame until the frontend is ready, then
the already-rendered app appears, so there is no white/empty flash on open.

## 5. Drag regions

**Confirmed, no code change.** Every drag surface is the native
`data-tauri-drag-region` attribute: `client/src/App.tsx:112` and `:170` (chat
column top strip), `client/src/Sidebar.tsx:64`, `client/src/RightPanel.tsx:122`.
`rg` finds no `mousemove`/`mousedown`/`pointerdown` drag handler. The chat-top
drag strip at `client/src/App.tsx:170` sits on the plain gradient now that the
blur layer above it is gone (§1), so it never overlaps a filtered layer.

## 6. Large lists

**Found**

- `client/src/activityView.tsx` ticked a 500 ms interval while anything was
  running and re-rendered *every* `CardRow`, finished ones included.
- `client/src/Chat.tsx` re-rendered the whole message history on every activity
  frame: `App` re-renders whenever `data.activities` changes (each streamed
  output chunk), and each `Chat` render rebuilt all entry JSX even though
  `entries` itself is memoised.

**Changed**

- `client/src/activityView.tsx:123–141`, `:200`: `CardRow` is wrapped in `memo`,
  and finished rows receive a constant `now={0}` (only running rows need the
  fresh elapsed time), so a tick no longer re-renders the finished steps.
- `client/src/Chat.tsx:82–128`: the message log is extracted into
  `MessageList = memo(...)`. Its props are all either memoised in `Chat`
  (`entries`, `approvalByEntry`, `leftovers`, `persona.decided`) or stable
  (`decisions`, `onDecide`), and `App`'s `openArtifact` is now a `useCallback`
  (`client/src/App.tsx:92`) so it is stable too. A streaming activity frame now
  bails out at `MessageList` and only `LiveActivityCard` updates.

**Why** The two "hot" lists now do work proportional to what actually changed,
not to the whole history, while a turn is streaming.

## 7. Verification

Static source guard added at `client/tests/task24.test.mjs` (6 new tests,
54 total) asserting: no `backdrop-filter` in App/dialog/Inbox; no `lav-blink`
and no blurred `.avatar-glow`; rAF coalescing in `WindowControls` and
`use-overflow-fade`; memoised `CardRow` / `MessageList`; and
`backgroundColor` / `visible: false` / `show()` / `allow-show`. Existing
regression suites (`chatHeader`, `fix3`, `layout`, `task23`, …) were not changed
and still pass.

Commands (run from `client/`; node lives at `E:\Nodejs\node-v24.5.0-win-x64`):

```
pnpm run typecheck   # tsc --noEmit        -> clean
pnpm run build       # tsc && vite build   -> built in ~0.25s
pnpm test            # 54 pass / 0 fail
cd src-tauri && cargo check                -> Finished dev profile in 33.78s
```

No commit and no push, per the task. The Inbox and RightPanel interaction and
visual design were not changed — only their blur implementations.
