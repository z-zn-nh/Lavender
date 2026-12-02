import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

// Regression guards for TASK-24: the window drag / restore / open stutter.
// The reported machine was idle, so the cost was per-frame compositing and IPC,
// not CPU. These checks are static: they read the real sources and assert the
// properties that keep WebView2 off the expensive paths.

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const css = read("../src/index.css");
const app = read("../src/App.tsx");
const chat = read("../src/Chat.tsx");
const controls = read("../src/WindowControls.tsx");
const activityView = read("../src/activityView.tsx");
const overflowFade = read("../src/hooks/use-overflow-fade.ts");
const dialog = read("../src/components/ui/dialog.tsx");
const main = read("../src/main.tsx");
const tauriConf = JSON.parse(read("../src-tauri/tauri.conf.json"));
const capabilities = JSON.parse(read("../src-tauri/capabilities/default.json"));

test("no backdrop-filter is left on any full-width surface", () => {
  // The chat-top veil was a full-column `backdrop-filter: blur(12px)` and is
  // re-run every frame while the window is dragged or resized.
  assert.doesNotMatch(app, /backdropFilter|WebkitBackdropFilter/, "App must not set a backdrop-filter");
  assert.doesNotMatch(dialog, /backdrop-blur/, "the modal overlay must not blur the whole window");
  // The veil itself stays a plain gradient without inline style.
  assert.match(app, /className="chat-veil pointer-events-none absolute inset-x-0 top-0 z-40 h-\[var\(--chat-content-top\)\]"/, "the veil must use .chat-veil");
  assert.match(css, /\.chat-veil\s*\{[^}]*background:\s*linear-gradient\(/, "the veil must stay a plain gradient");
});

test("the resting avatar carries no infinite animation or blurred halo", () => {
  assert.doesNotMatch(css, /lav-blink/, "the idle/waiting blink keyframes are gone");
  assert.doesNotMatch(css, /avatar-(?:idle|waiting) \.avatar-eyes/,
    "the blinking eye rule is removed from the resting states");
  // The halo is a static radial gradient, not a 24px box-shadow blur.
  assert.match(css, /\.avatar-glow\s*\{[^}]*box-shadow:\s*0 0 0 1px/, "only the 1px ring remains on .avatar-glow");
  assert.doesNotMatch(css, /\.avatar-glow\s*\{[^}]*24px/, "the 24px blurred halo is gone");
  assert.match(css, /\.avatar-glow::before\s*\{[^}]*radial-gradient/, "the halo is a radial gradient");
});

test("window resizes only re-query the maximized state once per frame", () => {
  assert.match(controls, /requestAnimationFrame/, "onResized must be coalesced with rAF");
  assert.match(controls, /cancelAnimationFrame/, "the pending frame must be cancelled on unmount");
  assert.match(controls, /value !== current/, "state must only be written when the value changed");
});

test("the streaming activity list does not re-render finished rows every tick", () => {
  assert.match(activityView, /const CardRow = memo\(/, "CardRow must be memoised");
  assert.match(activityView, /now=\{item\.status === "running" \? now : 0\}/,
    "finished rows must get a constant `now` so their memo holds");
  assert.match(chat, /const MessageList = memo\(/, "the message log must be memoised behind stable props");
});

test("the overflow-fade observers coalesce into one measurement per frame", () => {
  assert.match(overflowFade, /requestAnimationFrame/, "scroll/resize must be coalesced with rAF");
  assert.match(overflowFade, /addEventListener\("scroll", schedule/, "scroll must use the throttled handler");
  assert.match(overflowFade, /addEventListener\("resize", schedule/, "window resize must use the throttled handler");
});

test("the window opens already painted on an opaque black background", () => {
  const window = tauriConf.app.windows[0];
  assert.equal(window.backgroundColor, "#000000", "backgroundColor must match the shell black");
  assert.equal(window.visible, false, "the window must start hidden");
  assert.match(main, /getCurrentWindow\(\)\.show\(\)/, "the frontend must reveal the window after first paint");
  assert.ok(capabilities.permissions.includes("core:window:allow-show"), "showing the window needs the permission");
});
