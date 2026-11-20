import assert from "node:assert/strict";
import { test } from "node:test";
import { artifactExt, artifactKind, artifactName, cardKindLabel, parseDiff } from "../src/panel.ts";

test("artifact names survive windows and posix paths", () => {
  assert.equal(artifactName("docs/report.pdf"), "report.pdf");
  assert.equal(artifactName("bg\\task-1\\shot.png"), "shot.png");
  assert.equal(artifactName("readme.md"), "readme.md");
  assert.equal(artifactName(""), "");
});

test("artifact extension is lower-cased and dotfiles have none", () => {
  assert.equal(artifactExt("docs/Report.PDF"), "pdf");
  assert.equal(artifactExt(".gitignore"), "");
  assert.equal(artifactExt("noext"), "");
});

test("documents are classified for the preview panel", () => {
  assert.equal(artifactKind("shot.png"), "image");
  assert.equal(artifactKind("logo.SVG"), "image");
  assert.equal(artifactKind("spec.pdf"), "pdf");
  assert.equal(artifactKind("notes.md"), "markdown");
  assert.equal(artifactKind("data.json"), "text");
  assert.equal(artifactKind("archive.zip"), "other");
});

test("a unified diff keeps the + / - column and flags hunks", () => {
  const diff = "--- a\n+++ b\n@@ -1,2 +1,2 @@\n-old\n+new\n same";
  assert.deepEqual(parseDiff(diff), [
    { type: "hunk", text: "--- a" },
    { type: "hunk", text: "+++ b" },
    { type: "hunk", text: "@@ -1,2 +1,2 @@" },
    { type: "del", text: "-old" },
    { type: "add", text: "+new" },
    { type: "context", text: " same" },
  ]);
  assert.deepEqual(parseDiff(""), []);
});

test("inbox card kinds get a short Chinese label", () => {
  assert.equal(cardKindLabel("approval"), "审批");
  assert.equal(cardKindLabel("result"), "结果");
  assert.equal(cardKindLabel("connection"), "连接");
  assert.equal(cardKindLabel("error"), "出错");
  assert.equal(cardKindLabel("attention"), "等你处理");
});
