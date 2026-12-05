import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import {
  buildThreadSettingsPatch,
  formatCompactTokens,
  formatCostUsd,
  formatThreadUsageSummary,
  resolveReasoningLabel,
  resolveThreadComposerSettings,
  resolveThreadModelLabel,
  splitStickyApprovals,
  THREAD_SETTING_DEFAULT_VALUE,
  threadModelOptions,
  threadReasoningOptions,
} from "../src/threadComposerModel.ts";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const clientRoot = path.resolve(__dirname, "..");

function makeApproval(id, status = "pending", created_at = "2026-12-02T12:00:05Z") {
  return {
    id,
    created_at,
    conversation_id: "conv-1",
    tool_name: "shell",
    arguments: { command: "echo ok" },
    action_tiers: ["spend"],
    message_ids: [],
    handle_id: null,
    thread_id: "thread-1",
    status,
  };
}

test("formatCompactTokens and formatCostUsd format edge and normal values", () => {
  assert.equal(formatCompactTokens(0), "0");
  assert.equal(formatCompactTokens(840), "840");
  assert.equal(formatCompactTokens(12_400), "12.4k");
  assert.equal(formatCompactTokens(105_000), "105k");
  assert.equal(formatCompactTokens(1_250_000), "1.25M");

  assert.equal(formatCostUsd(0), "$0.00");
  assert.equal(formatCostUsd(0.0042), "$0.0042");
  assert.equal(formatCostUsd(0.08), "$0.08");
});

test("formatThreadUsageSummary leaves null fields empty and formats observed values accurately", () => {
  const emptyNull = formatThreadUsageSummary(null);
  assert.equal(emptyNull.hasUsage, false);
  assert.equal(emptyNull.compactLabel, "");
  assert.equal(emptyNull.detailLabel, "");
  assert.equal(emptyNull.totalTokens, null);
  assert.equal(emptyNull.costUsd, null);

  const unobserved = formatThreadUsageSummary({
    input_tokens: null,
    cached_tokens: null,
    output_tokens: null,
    cost_usd: null,
    observed_runs: 0,
    unobserved_runs: 1,
    unpriced_runs: 1,
  });
  assert.equal(unobserved.hasUsage, false);
  assert.equal(unobserved.compactLabel, "");
  assert.equal(unobserved.detailLabel, "");

  const unpriced = formatThreadUsageSummary({
    input_tokens: 7000,
    cached_tokens: 600,
    output_tokens: 1400,
    cost_usd: null,
    observed_runs: 1,
    unobserved_runs: 0,
    unpriced_runs: 1,
  });
  assert.equal(unpriced.hasUsage, true);
  assert.equal(unpriced.totalTokens, 8400);
  assert.equal(unpriced.costUsd, null);
  assert.equal(unpriced.compactLabel, "8.4k");
  assert.equal(unpriced.detailLabel, "输入 7000 · 输出 1400 · 缓存 600");

  const costOnly = formatThreadUsageSummary({
    input_tokens: null,
    cached_tokens: null,
    output_tokens: null,
    cost_usd: 0.05,
    observed_runs: 1,
    unobserved_runs: 0,
    unpriced_runs: 0,
  });
  assert.equal(costOnly.hasUsage, true);
  assert.equal(costOnly.compactLabel, "$0.05");
  assert.equal(costOnly.detailLabel, "费用 $0.05");

  const full = formatThreadUsageSummary({
    input_tokens: 7000,
    cached_tokens: 600,
    output_tokens: 1400,
    cost_usd: 0.06,
    observed_runs: 2,
    unobserved_runs: 0,
    unpriced_runs: 0,
  });
  assert.equal(full.hasUsage, true);
  assert.equal(full.inputTokens, 7000);
  assert.equal(full.outputTokens, 1400);
  assert.equal(full.cachedTokens, 600);
  assert.equal(full.totalTokens, 8400);
  assert.ok(Math.abs((full.costUsd ?? 0) - 0.06) < 1e-9);
  assert.equal(full.compactLabel, "8.4k · $0.06");
  assert.equal(full.detailLabel, "输入 7000 · 输出 1400 · 缓存 600 · 费用 $0.06");

  const observedZero = formatThreadUsageSummary({
    input_tokens: 0,
    cached_tokens: 0,
    output_tokens: 0,
    cost_usd: 0,
    observed_runs: 1,
    unobserved_runs: 0,
    unpriced_runs: 0,
  });
  assert.equal(observedZero.hasUsage, true);
  assert.equal(observedZero.compactLabel, "0 · $0.00");
});

test("resolveThreadComposerSettings backfills server settings, gates capabilities, and builds single-field patches", () => {
  const codexOpts = threadModelOptions("codex_app_server");
  assert.ok(codexOpts.length > 1);
  assert.equal(resolveThreadModelLabel("codex_app_server", codexOpts[1].value), codexOpts[1].label);
  assert.equal(resolveThreadModelLabel("unknown_adapter", null), "Pi 默认");
  assert.equal(resolveThreadModelLabel("pi_rpc", "anthropic/claude-sonnet-4-5"), "anthropic/claude-sonnet-4-5");
  assert.equal(resolveReasoningLabel(null), "默认");
  assert.equal(resolveReasoningLabel("off"), "关闭");
  assert.equal(resolveReasoningLabel("none"), "无");
  assert.equal(resolveReasoningLabel("minimal"), "极低");
  assert.equal(resolveReasoningLabel("xhigh"), "极高");
  assert.equal(resolveReasoningLabel("max"), "最高");
  assert.equal(resolveReasoningLabel("HIGH"), "高");
  assert.equal(resolveReasoningLabel("unknown_effort"), "默认");

  const claudeView = resolveThreadComposerSettings({
    adapter: "claude_agent_sdk",
    settings: { model: "claude-opus-4-5", reasoning_effort: "max" },
    supports_model_selection: true,
    supported_reasoning_efforts: ["low", "medium", "high", "max"],
  });
  assert.equal(claudeView.modelSelectionSupported, true);
  assert.equal(claudeView.reasoningSelectionSupported, true);
  assert.equal(claudeView.modelLabel, "Claude Opus 4.5");
  assert.equal(claudeView.reasoningLabel, "最高");
  assert.equal(claudeView.modelRadioValue, "claude-opus-4-5");
  assert.equal(claudeView.reasoningRadioValue, "max");
  assert.deepEqual(
    claudeView.reasoningOptions.map((opt) => opt.value),
    [null, "low", "medium", "high", "max"],
  );

  // PATCH response override takes precedence over stale detail.settings
  const patchedView = resolveThreadComposerSettings(
    {
      adapter: "pi_rpc",
      settings: { model: null, reasoning_effort: null },
      supports_model_selection: true,
      supported_reasoning_efforts: ["off", "minimal", "low", "medium", "high", "xhigh"],
    },
    { model: "openai/gpt-5.3-codex", reasoning_effort: "xhigh" },
  );
  assert.equal(patchedView.modelLabel, "openai/gpt-5.3-codex");
  assert.equal(patchedView.reasoningLabel, "极高");
  assert.ok(patchedView.modelOptions.some((opt) => opt.id === "openai/gpt-5.3-codex"));

  // Unsupported adapter (e.g. gemini_acp) disables both selectors without dropping default labels
  const unsupportedView = resolveThreadComposerSettings({
    adapter: "gemini_acp",
    settings: { model: null, reasoning_effort: null },
    supports_model_selection: false,
    supported_reasoning_efforts: [],
  });
  assert.equal(unsupportedView.modelSelectionSupported, false);
  assert.equal(unsupportedView.reasoningSelectionSupported, false);
  assert.equal(unsupportedView.modelLabel, "Gemini 默认");
  assert.equal(unsupportedView.reasoningLabel, "默认");
  assert.deepEqual(threadReasoningOptions([]), []);

  assert.deepEqual(buildThreadSettingsPatch("model", THREAD_SETTING_DEFAULT_VALUE), { model: null });
  assert.deepEqual(buildThreadSettingsPatch("model", "o3"), { model: "o3" });
  assert.deepEqual(buildThreadSettingsPatch("reasoning_effort", THREAD_SETTING_DEFAULT_VALUE), {
    reasoning_effort: null,
  });
  assert.deepEqual(buildThreadSettingsPatch("reasoning_effort", "high"), { reasoning_effort: "high" });
});

test("splitStickyApprovals pins pending non-cancelled approvals above composer and keeps decided ones in stream", () => {
  const pendingEarly = makeApproval("apr-1", "pending", "2026-12-02T12:00:01Z");
  const pendingLate = makeApproval("apr-2", "pending", "2026-12-02T12:00:03Z");
  const decidedOptimistic = makeApproval("apr-3", "pending", "2026-12-02T12:00:02Z");
  const decidedServer = makeApproval("apr-4", "approved", "2026-12-02T12:00:00Z");

  const activeSplit = splitStickyApprovals(
    [pendingLate, decidedOptimistic, pendingEarly, decidedServer],
    { "apr-3": "approved" },
    {},
    false,
  );

  assert.deepEqual(activeSplit.pendingAboveComposer.map(a => a.id), ["apr-1", "apr-2"]);
  assert.deepEqual(activeSplit.historicalInStream.map(a => a.id), ["apr-3", "apr-4"]);

  const cancelledSplit = splitStickyApprovals(
    [pendingEarly, decidedServer],
    {},
    {},
    true,
  );
  assert.equal(cancelledSplit.pendingAboveComposer.length, 0);
  assert.deepEqual(cancelledSplit.historicalInStream.map(a => a.id), ["apr-1", "apr-4"]);
});

test("ThreadView satisfies F1 Batch 1 layout and anti-slop structural contracts", () => {
  const source = readFileSync(path.join(clientRoot, "src/ThreadView.tsx"), "utf8");

  // 1. Header: 40px height, no status Badge, no diff button
  assert.match(source, /<header[^>]*\bh-10\b/);
  assert.doesNotMatch(source, /查看差异/);
  assert.doesNotMatch(source, /文件差异/);
  assert.doesNotMatch(source, /resolveThreadStatus/);

  // 2. Unified 736px (46rem) column width across alerts, stream, scroll button, and composer
  assert.match(source, /max-w-\[46rem\]/);
  assert.doesNotMatch(source, /max-w-\[760px\]/);

  // 3. Dual-zone composer via official InputGroup: InputGroupTextarea upper zone + InputGroupAddon block-end footer
  assert.match(source, /<InputGroup\b/);
  assert.match(source, /<InputGroupTextarea\b/);
  assert.match(source, /<InputGroupAddon\s+align="block-end"/);
  assert.match(source, /<InputGroupButton\b/);
  assert.match(source, /<InputGroupText\b/);
  assert.doesNotMatch(source, /<textarea\b/);
  assert.doesNotMatch(source, /rounded-xl border border-border bg-card/);
  assert.doesNotMatch(source, /focus-visible:ring-0/);
  assert.match(source, /aria-label="选择模型"/);
  assert.match(source, /aria-label="选择推理强度"/);
  assert.match(source, /data-slot="thread-usage-summary"/);
  assert.match(source, /data-slot="thread-pinned-approvals"/);
});

test("ThreadView and index.css satisfy F2 Batch 2 step-row, font-stack, scrollbar, and color-mix contracts", () => {
  const threadViewSource = readFileSync(path.join(clientRoot, "src/ThreadView.tsx"), "utf8");
  const traceSource = readFileSync(path.join(clientRoot, "src/components/ai-elements/trace.tsx"), "utf8");
  const mainSource = readFileSync(path.join(clientRoot, "src/main.tsx"), "utf8");
  const pkgJson = JSON.parse(readFileSync(path.join(clientRoot, "package.json"), "utf8"));
  const cssSource = readFileSync(path.join(clientRoot, "src/index.css"), "utf8");

  // 1. Thread work_group: running shows latest human-readable step only; finished uses collapsed single-line Collapsible + Item
  assert.match(threadViewSource, /const latestStep = \[\.\.\.item\.steps\]\.reverse\(\)\.find\(/);
  assert.match(threadViewSource, /if \(item\.isRunning\)/);
  assert.match(threadViewSource, /data-slot="thread-work-running"/);
  assert.match(threadViewSource, /data-slot="thread-work-collapsible"/);
  assert.match(threadViewSource, /<Collapsible\b[\s\S]*defaultOpen=\{false\}/);
  assert.match(threadViewSource, /已完成 \{item\.steps\.length\} 步/);
  assert.match(threadViewSource, /className="thread-scroll\b/);
  assert.match(threadViewSource, /\bh-lh\b/);
  assert.match(traceSource, /\bh-lh\b/);
  assert.match(traceSource, /animate-pulse-steps/);
  assert.doesNotMatch(threadViewSource, /ChainOfThoughtStep|<TraceLine|<TraceTitle|\bstep\.kind\b|\bformatTime\b/);

  // 2. Font stack puts CJK fonts ahead of Segoe UI and drops dead @fontsource/inter deps
  const fontSansMatch = /--font-sans:\s*("PingFang SC"[^;]+);/.exec(cssSource);
  assert.ok(fontSansMatch, "index.css must define --font-sans starting with CJK fonts");
  const fontSans = fontSansMatch[1];
  assert.ok(fontSans.indexOf('"PingFang SC"') !== -1 && fontSans.indexOf('"Segoe UI"') !== -1);
  assert.ok(fontSans.indexOf('"PingFang SC"') < fontSans.indexOf('"Segoe UI"'));
  assert.ok(fontSans.indexOf('"HarmonyOS Sans SC"') < fontSans.indexOf('"Segoe UI"'));
  assert.ok(fontSans.indexOf('"Microsoft YaHei UI"') < fontSans.indexOf('"Segoe UI"'));
  assert.doesNotMatch(mainSource, /@fontsource\/inter/);
  assert.equal(pkgJson.dependencies["@fontsource/inter"], undefined);
  assert.equal(pkgJson.dependencies["@fontsource-variable/inter"], undefined);

  // 3. Global scrollbar hiding removed; global thin scrollbar unified with .thread-scroll, Pine auto-hiding ScrollArea overlay, & color-mix tokens present
  assert.doesNotMatch(cssSource, /\*\s*\{\s*scrollbar-width:\s*none;/);
  assert.doesNotMatch(cssSource, /\*::-webkit-scrollbar\s*\{\s*display:\s*none;/);
  assert.match(cssSource, /\[data-slot="scroll-area-scrollbar"\]\s*\{[^}]*opacity:\s*0;/);
  assert.match(cssSource, /\*\s*\{[^}]*scrollbar-width:\s*thin;[^}]*scrollbar-color:\s*color-mix\(/);
  assert.match(cssSource, /\*::-webkit-scrollbar\s*\{[^}]*width:\s*6px;/);
  assert.match(cssSource, /\*::-webkit-scrollbar-button\s*\{[^}]*display:\s*none;/);
  assert.match(cssSource, /\.thread-scroll\s*\{[^}]*scrollbar-gutter:\s*stable;/);
  assert.match(cssSource, /@keyframes lav-pulse-steps\b/);
  assert.match(cssSource, /--inline-code:\s*color-mix\(in srgb, var\(--foreground\) 4%, var\(--background\)\);/);
  assert.match(cssSource, /--composer-border:\s*color-mix\(in srgb, var\(--foreground\) 11%, var\(--background\)\);/);
});

