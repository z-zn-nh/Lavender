import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import {
  formatMalformedCardText,
  isDirectRenderableImageUrl,
  isHttpUrl,
  resolveCardEntry,
  validateCardSpec,
} from "../src/cards/validator.ts";
import { buildCardSubmission, getCardQuoteLabel } from "../src/cards/summary.ts";
import {
  cardFreezeKey,
  canSubmitCard,
  resolveSubmittedCards,
  runCardSubmitWithRollback,
} from "../src/cards/submissionState.ts";
import { createRecommendCard } from "../src/cards/presets.ts";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const chat = read("../src/Chat.tsx");
const cardRenderer = read("../src/cards/CardRenderer.tsx");
const tauriConf = JSON.parse(read("../src-tauri/tauri.conf.json"));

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

test("validateCardSpec and resolveCardEntry safely degrade hostile type/preset and malformed cards as plain text (P1-1)", () => {
  const result = validateCardSpec("not-a-card");
  assert.equal(result.ok, false);
  assert.equal(result.degraded, true);
  assert.ok(result.spec.body);
  assert.match(formatMalformedCardText({ title: "损坏卡片" }), /损坏卡片/);
  assert.match(formatMalformedCardText(null), /收到一条卡片消息/);

  const hostilePreset = {
    id: "card-hostile-preset",
    title: "[点击](https://evil.example)",
    preset: { toString: null },
    body: { layout: "stack", children: [{ type: "text", content: "hi" }] },
  };
  assert.doesNotThrow(() => validateCardSpec(hostilePreset));
  const presetValidation = validateCardSpec(hostilePreset);
  assert.equal(presetValidation.ok, false);
  assert.equal(presetValidation.degraded, true);

  const hostileBlockType = {
    id: "card-hostile-type",
    title: "畸形块",
    body: { layout: "stack", children: [{ type: { toString: null } }] },
  };
  assert.doesNotThrow(() => validateCardSpec(hostileBlockType));
  const blockValidation = validateCardSpec(hostileBlockType);
  assert.equal(blockValidation.ok, false);

  const throwingGetterCard = Object.defineProperty(
    { id: "card-throw", title: "异常属性" },
    "body",
    {
      enumerable: true,
      get() {
        throw new Error("boom");
      },
    },
  );
  const resolvedThrowing = resolveCardEntry(throwingGetterCard);
  assert.equal(resolvedThrowing.card, undefined);
  assert.equal(resolvedThrowing.plainTextOnly, true);
  assert.equal(typeof resolvedThrowing.text, "string");

  const resolvedHostile = resolveCardEntry(hostilePreset);
  assert.equal(resolvedHostile.card, undefined);
  assert.equal(resolvedHostile.plainTextOnly, true);
  assert.match(resolvedHostile.text ?? "", /\[点击\]\(https:\/\/evil\.example\)/);

  // All three chat event types share resolveCardEntry and render plainTextOnly via text span (never Markdown).
  const projection = read("../src/chatBlocks.ts");
  const eventHandlerMatches = projection.match(/resolveCardEntry\(rawCard\)/g) ?? [];
  assert.equal(eventHandlerMatches.length, 3);
  assert.match(chat, /entry\.role === "assistant" && !entry\.plainTextOnly\s*\?\s*<Markdown/);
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

test("card submission uses composite message+card freeze key and allows retrying the same option after failure (P1-2)", async () => {
  const keyA = cardFreezeKey("evt-10", "card-shared");
  const keyB = cardFreezeKey("evt-20", "card-shared");
  assert.notEqual(keyA, keyB);
  assert.equal(keyA, "evt-10::card-shared");

  const inFlight = new Set();
  assert.equal(
    canSubmitCard({
      freezeKey: keyA,
      submittedCards: {},
      inFlightKeys: inFlight,
      sendLocked: true,
    }),
    false,
  );
  assert.equal(
    canSubmitCard({
      freezeKey: keyA,
      submittedCards: {},
      inFlightKeys: inFlight,
      sendLocked: false,
    }),
    true,
  );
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

  // Real async failure (false or rejection) rolls back values so user can retry the exact same option for radio and segmented.
  for (const variant of ["radio", "segmented"]) {
    const spec = {
      id: `card-${variant}`,
      title: "选一个方案",
      body: {
        type: "single_select",
        field: "choice",
        variant,
        instantSubmit: true,
        defaultValue: "opt_a",
        options: [
          { value: "opt_a", label: "方案 A" },
          { value: "opt_b", label: "方案 B" },
        ],
      },
    };
    const prevValues = { choice: "opt_a" };
    const nextValues = { choice: "opt_b" };
    const submission = buildCardSubmission(spec, nextValues, "choice");

    let attempt = 0;
    const onSubmit = async () => {
      attempt += 1;
      if (attempt === 1) return false; // e.g. sendLock or HTTP non-OK
      if (attempt === 2) throw new Error("HTTP 500");
      return true;
    };

    const fail1 = await runCardSubmitWithRollback({
      previousValues: prevValues,
      nextValues,
      submission,
      onSubmit,
    });
    assert.equal(fail1.accepted, false);
    assert.deepEqual(fail1.values, prevValues);
    assert.equal(fail1.failedSubmission?.summary, submission.summary);

    const fail2 = await runCardSubmitWithRollback({
      previousValues: fail1.values,
      nextValues: fail1.failedSubmission.values,
      submission: fail1.failedSubmission,
      onSubmit,
    });
    assert.equal(fail2.accepted, false);
    assert.deepEqual(fail2.values, prevValues);

    const ok = await runCardSubmitWithRollback({
      previousValues: fail2.values,
      nextValues: fail2.failedSubmission.values,
      submission: fail2.failedSubmission,
      onSubmit,
    });
    assert.equal(ok.accepted, true);
    assert.deepEqual(ok.values, nextValues);
    assert.equal(ok.failedSubmission, null);
  }

  // Verify CardRenderer wires radio/segmented same-option re-click and explicit retry action, and Chat returns boolean result.
  assert.match(cardRenderer, /runCardSubmitWithRollback/);
  assert.match(cardRenderer, /block\.instantSubmit && current === opt\.value/);
  assert.match(cardRenderer, /else if \(block\.instantSubmit && current\)/);
  assert.match(cardRenderer, /handleRetryFailed/);
  assert.match(chat, /handleCardSubmit[\s\S]*?return false;[\s\S]*?return ok;/);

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

test("CSP and CardRenderer block external images while pinning Core origin to :8000 (P2-7)", () => {
  const csp = tauriConf.app?.security?.csp ?? "";
  const imgSrc = /img-src\s+([^;]+)/.exec(csp)?.[1] ?? "";
  const connectSrc = /connect-src\s+([^;]+)/.exec(csp)?.[1] ?? "";
  assert.doesNotMatch(imgSrc, /https:|\*/, "img-src must not permit arbitrary https or wildcard ports");
  assert.equal(connectSrc.trim(), "'self' http://127.0.0.1:8000 ws://127.0.0.1:8000");

  assert.equal(isDirectRenderableImageUrl("http://127.0.0.1:8000/a.png"), false);
  assert.equal(isDirectRenderableImageUrl("https://example.com/a.png"), false);
  assert.equal(isDirectRenderableImageUrl("/assets/demo.png"), true);
  assert.equal(isDirectRenderableImageUrl("data:image/png;base64,AA=="), true);
  assert.equal(isDirectRenderableImageUrl("blob:http://localhost:1420/1"), true);

  assert.match(cardRenderer, /外部图片暂不显示/);
  assert.match(cardRenderer, /isDirectRenderableImageUrl/);
});

test("CSP img-src contains only 'self' data: blob: http://127.0.0.1:8000 and card validator still rejects http://127.0.0.1:8000/... (P2-7)", () => {
  const csp = tauriConf.app?.security?.csp ?? "";
  const imgSrc = /img-src\s+([^;]+)/.exec(csp)?.[1]?.trim() ?? "";
  assert.equal(imgSrc, "'self' data: blob: http://127.0.0.1:8000");
  assert.deepEqual(imgSrc.split(/\s+/), ["'self'", "data:", "blob:", "http://127.0.0.1:8000"]);

  assert.equal(isDirectRenderableImageUrl("http://127.0.0.1:8000/a.png"), false);
  assert.equal(isDirectRenderableImageUrl("http://127.0.0.1:8000/workspace/raw?path=demo.png"), false);
});

test("CardTray centralizes soft-tray card surface tokens across light, dark, and Lotion themes", () => {
  const cardTray = read("../src/cards/CardTray.tsx");
  const uiCard = read("../src/components/ui/card.tsx");
  const indexCss = read("../src/index.css");

  // Shared component & surface class live centrally in CardTray + ui/card + index.css (no framer-motion, no hardcoded colors).
  assert.match(cardTray, /export function CardTray\b/);
  assert.match(cardTray, /export const CARD_TRAY_SURFACE_CLASS\b/);
  assert.match(cardTray, /data-slot="card-tray"/);
  assert.match(cardTray, /rounded-\[20px\]/);
  assert.match(cardTray, /--card-tray-surface-bg/);
  assert.match(cardTray, /--card-tray-surface-border/);
  assert.match(cardTray, /--card-tray-shadow/);
  assert.doesNotMatch(cardTray, /framer-motion/);
  assert.doesNotMatch(cardTray, /#[0-9a-fA-F]{3,8}|rgba?\(|oklch\(/);
  assert.match(uiCard, /CARD_VARIANT_CLASSES/);
  assert.match(uiCard, /tray:/);
  assert.match(uiCard, /data-variant=\{variant\}/);

  // Light and dark CSS tokens derive from theme variables via color-mix so Monochrome & all 46 Lotion themes stay harmonious.
  assert.match(indexCss, /--card-tray-bg:\s*color-mix\(/);
  assert.match(indexCss, /--card-tray-border:\s*color-mix\(/);
  assert.match(indexCss, /--card-tray-outer-shadow:\s*none;/);
  assert.match(indexCss, /--card-tray-surface-bg:\s*var\(--card\);/);
  assert.match(indexCss, /--card-tray-surface-border:\s*color-mix\(/);
  assert.match(indexCss, /--card-tray-shadow:/);
  assert.match(indexCss, /\.dark[\s\S]*?--card-tray-bg:\s*color-mix\(in srgb, var\(--background\)/);
  assert.match(indexCss, /\.dark[\s\S]*?--card-tray-outer-shadow:\s*0 4px 18px rgb\(0 0 0 \/ 48%\);/);
  assert.match(indexCss, /\.dark[\s\S]*?--card-tray-surface-bg:\s*color-mix\(in srgb, var\(--card\)/);
  assert.match(indexCss, /\.dark[\s\S]*?--card-tray-surface-border:\s*color-mix\(in srgb, var\(--foreground\)/);
  assert.match(indexCss, /\.dark[\s\S]*?--card-tray-shadow:[\s\S]*?inset 0 1px 0 color-mix\(in srgb, var\(--foreground\)[\s\S]*?rgb\(0 0 0 \//);
  assert.match(indexCss, /\.card-tray\s*\{[\s\S]*?padding:\s*7px;[\s\S]*?border-radius:\s*27px;[\s\S]*?background:\s*var\(--card-tray-bg\);[\s\S]*?box-shadow:\s*var\(--card-tray-outer-shadow\);/);

  // CardRenderer wraps every card in CardTray, uses hairline dividers and capsule pills, and omits framer-motion.
  assert.doesNotMatch(cardRenderer, /framer-motion/);
  assert.match(cardRenderer, /<CardTray>\s*<Card[\s\S]*?className=\{CARD_TRAY_SURFACE_CLASS\}/);
  assert.match(cardRenderer, /border-b border-border/);
  assert.match(cardRenderer, /border-t border-border/);
  assert.match(cardRenderer, /<ItemSeparator \/>/);
  assert.match(cardRenderer, /rounded-full/);
  assert.match(cardRenderer, /data-\[state=on\]:bg-primary/);

  // Forwarded task header row sits outside renderSingleEntry -> CardRenderer -> CardTray.
  const forwardedSection = /seg\.kind === "forwarded"[\s\S]*?转发自 Task[\s\S]*?renderSingleEntry\(item\)/.exec(chat)?.[0] ?? "";
  assert.ok(forwardedSection.length > 0);
  assert.ok(forwardedSection.indexOf("转发自 Task") < forwardedSection.indexOf("renderSingleEntry(item)"));
});


