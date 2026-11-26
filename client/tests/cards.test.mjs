import assert from "node:assert/strict";
import { test } from "node:test";
import { validateCardSpec } from "../src/cards/validator.ts";
import { buildCardSubmission, getCardQuoteLabel } from "../src/cards/summary.ts";
import { createRecommendCard } from "../src/cards/presets.ts";

test("validateCardSpec accepts valid mid-granularity card JSON", () => {
  const spec = createRecommendCard({
    id: "card-lamp-1",
    title: "三款桌面台灯对比",
    items: [
      { id: "opt-1", title: "Aster Air", subtitle: "Ra 95 · 无级调光", value: "aster" },
      { id: "opt-2", title: "Lumen Bar", subtitle: "磁吸底座", value: "lumen" },
    ],
  });
  const result = validateCardSpec(spec);
  assert.equal(result.ok, true);
  assert.equal(result.degraded, false);
  assert.equal(result.spec.id, "card-lamp-1");
});

test("validateCardSpec rejects forbidden style fields on card and blocks", () => {
  const withStyle = {
    id: "card-bad-style",
    title: "样式注入测试",
    style: { color: "purple" },
    body: {
      layout: "stack",
      children: [{ type: "text", content: "hello", className: "bg-red-500" }],
    },
  };
  const result = validateCardSpec(withStyle);
  assert.equal(result.ok, false);
  assert.equal(result.degraded, true);
  assert.ok(result.errors.some((err) => err.includes("style") || err.includes("className")));
});

test("validateCardSpec safely degrades malformed non-object JSON without throwing", () => {
  const result = validateCardSpec("not-a-card");
  assert.equal(result.ok, false);
  assert.equal(result.degraded, true);
  assert.ok(result.spec.body);
});

test("buildCardSubmission and getCardQuoteLabel produce concise Chinese summaries", () => {
  const spec = createRecommendCard({
    id: "card-choice",
    title: "选一款桌面灯",
    items: [
      { id: "a", title: "Aster Air", value: "aster" },
      { id: "b", title: "Halo Mini", value: "halo" },
    ],
  });
  assert.equal(getCardQuoteLabel(spec), "选一款桌面灯");
  const sub = buildCardSubmission(spec, { selected_item: "aster" }, "selected_item");
  assert.equal(sub.card_id, "card-choice");
  assert.match(sub.summary, /Aster Air/);
});
