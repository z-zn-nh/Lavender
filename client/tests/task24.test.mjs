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
  assert.match(dialog, /bg-black\/10[\s\S]*supports-backdrop-filter:backdrop-blur-xs/, "the modal overlay uses Pine's light translucent backdrop-blur-xs");
  // The chat header cover stays a solid opaque strip without backdrop-filter, border-b, or decorative gradients.
  assert.match(app, /data-chat-veil=""[^>]*className="pointer-events-none absolute inset-x-0 top-0 z-40 h-10 bg-background"/, "the header cover must use pure solid bg-background without border-b");
  assert.doesNotMatch(app, /data-chat-veil=""[^>]*\bborder-b\b/, "header cover must not add border-b");
  assert.doesNotMatch(css, /\.(?:chat-veil|titlebar-veil)\s*\{[^}]*linear-gradient\(/, "decorative header gradient veils must stay removed");
});

test("the resting avatar carries no infinite animation or blurred halo", () => {
  assert.doesNotMatch(css, /lav-blink/, "the idle/waiting blink keyframes are gone");
  assert.doesNotMatch(css, /avatar-(?:idle|waiting) \.avatar-eyes/,
    "the blinking eye rule is removed from the resting states");
  assert.doesNotMatch(css, /\.avatar-glow(?:\b|::before)/, "decorative avatar glow and radial-gradient halo are removed");
  assert.doesNotMatch(css, /\.avatar-glow-halo/, "blurred stroke halo is removed");
  assert.doesNotMatch(css, /filter:\s*blur\(|box-shadow:[^;]*24px/, "blurred avatar halo shadow is gone");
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
