import assert from "node:assert/strict";
import { test } from "node:test";
import { formatMalformedCardText, isHttpUrl, validateCardSpec } from "../src/cards/validator.ts";
import { buildCardSubmission, getCardQuoteLabel } from "../src/cards/summary.ts";
import { cardFreezeKey, canSubmitCard, resolveSubmittedCards } from "../src/cards/submissionState.ts";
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

test("validateCardSpec validates nested elements and rejects malformed items", () => {
  const badTimeline = validateCardSpec({
    id: "card-bad-timeline",
    title: "时间线",
    body: {
      layout: "stack",
      children: [{ type: "timeline", items: [{ title: 123 }] }],
    },
  });
  assert.equal(badTimeline.ok, false);

  const badChecklistDup = validateCardSpec({
    id: "card-bad-check",
    title: "清单",
    body: {
      layout: "stack",
      children: [
        {
          type: "checklist",
          field: "tasks",
          items: [
            { id: "dup", label: "第一项" },
            { id: "dup", label: "重复项" },
          ],
        },
      ],
    },
  });
  assert.equal(badChecklistDup.ok, false);

  const badSlider = validateCardSpec({
    id: "card-bad-slider",
    title: "预算",
    body: {
      layout: "stack",
      children: [
        {
          type: "range_slider",
          field: "budget",
          min: 100,
          max: 500,
          defaultValue: [Number.NaN, 300],
        },
      ],
    },
  });
  assert.equal(badSlider.ok, false);

  const badSourcesUrl = validateCardSpec({
    id: "card-bad-url",
    title: "来源测试",
    body: {
      layout: "stack",
      children: [
        {
          type: "sources",
          items: [{ label: "XSS", url: "javascript:alert(1)" }],
        },
      ],
    },
  });
  assert.equal(badSourcesUrl.ok, false);
  assert.equal(isHttpUrl("https://example.com/path"), true);
  assert.equal(isHttpUrl("http://127.0.0.1:8080/a"), true);
  assert.equal(isHttpUrl("javascript:alert(1)"), false);
  assert.equal(isHttpUrl("data:text/html,hi"), false);
});

test("validateCardSpec safely degrades malformed non-object JSON without throwing", () => {
  const result = validateCardSpec("not-a-card");
  assert.equal(result.ok, false);
  assert.equal(result.degraded, true);
  assert.ok(result.spec.body);
  assert.match(formatMalformedCardText({ title: "损坏卡片" }), /损坏卡片/);
  assert.match(formatMalformedCardText(null), /收到一条卡片消息/);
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

test("card submission uses composite message+card freeze key and allows retry after sendLock or HTTP failure", () => {
  const keyA = cardFreezeKey("evt-10", "card-shared");
  const keyB = cardFreezeKey("evt-20", "card-shared");
  assert.notEqual(keyA, keyB);
  assert.equal(keyA, "evt-10::card-shared");

  const inFlight = new Set();
  // Busy sendLock blocks submission without freezing the card.
  assert.equal(
    canSubmitCard({
      freezeKey: keyA,
      submittedCards: {},
      inFlightKeys: inFlight,
      sendLocked: true,
    }),
    false,
  );
  // Once sendLock clears (and HTTP previously failed so card is not in submittedCards), user can retry.
  assert.equal(
    canSubmitCard({
      freezeKey: keyA,
      submittedCards: {},
      inFlightKeys: inFlight,
      sendLocked: false,
    }),
    true,
  );
  // Submitting keyA does NOT freeze keyB even when card_id matches.
  const submitted = {
    [keyA]: { card_id: "card-shared", values: { x: 1 }, summary: "已选 1" },
  };
  assert.equal(
    canSubmitCard({ freezeKey: keyA, submittedCards: submitted, inFlightKeys: inFlight, sendLocked: false }),
    false,
  );
  assert.equal(
    canSubmitCard({ freezeKey: keyB, submittedCards: submitted, inFlightKeys: inFlight, sendLocked: false }),
    true,
  );

  // Plain-text fallback entries without reply_to/card_reply do not falsely freeze unrelated cards;
  // only entries with both replyTo.message_id and cardReply map to the composite freeze key.
  const resolved = resolveSubmittedCards(submitted, [
    { cardReply: { card_id: "card-shared", values: { x: 2 }, summary: "无 replyTo" } },
    {
      replyTo: { message_id: "evt-20" },
      cardReply: { card_id: "card-shared", values: { x: 3 }, summary: "靠窗" },
    },
  ]);
  assert.equal(resolved[keyA]?.summary, "已选 1");
  assert.equal(resolved[keyB]?.summary, "靠窗");
});

