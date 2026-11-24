import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

const settings = await readFile(new URL("../src/SettingsDialog.tsx", import.meta.url), "utf8");
const inbox = await readFile(new URL("../src/InboxDialog.tsx", import.meta.url), "utf8");

test("Flash fallback preference is rendered as an accessible slider switch", () => {
  assert.match(settings, /role="switch" aria-checked=\{allowMainModel === true\}/);
  assert.match(settings, /allowMainModel \? "bg-primary" : "bg-foreground\/\[0\.14\]"/);
  assert.doesNotMatch(settings, /<input type="checkbox" role="switch"/);
});

test("inbox title is ellipsized and its full text is available on hover", () => {
  assert.match(inbox, /<summary title=\{item\.title \|\| "无标题"\} className="cursor-pointer"><span className="block truncate">/);
  assert.match(inbox, /<span className="min-w-0 truncate" title=\{item\.name\}>/);
});
