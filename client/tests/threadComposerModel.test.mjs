import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import {
  aggregateThreadUsage,
  formatCompactTokens,
  formatCostUsd,
  resolveReasoningLabel,
  resolveThreadModelLabel,
  splitStickyApprovals,
  threadModelOptions,
} from "../src/threadComposerModel.ts";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const clientRoot = path.resolve(__dirname, "..");

function makeUsageEvent(id, payload, created_at = `2026-12-02T12:00:${String(id).padStart(2, "0")}Z`) {
  return {
    id,
    conversation_id: "conv-1",
    kind: "worker.usage",
    trust: "core",
    payload,
    created_at,
  };
}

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

test("aggregateThreadUsage uses latest cumulative total per run_id and sums across runs", () => {
  const events = [
    makeUsageEvent(1, {
      run_id: "run-1",
      usage: { input_tokens: 1000, output_tokens: 200, cached_tokens: 0, cost_usd: 0.01 },
      total: { input_tokens: 1000, output_tokens: 200, cached_tokens: 0, cost_usd: 0.01 },
    }),
    makeUsageEvent(2, {
      run_id: "run-1",
      usage: { input_tokens: 4000, output_tokens: 800, cached_tokens: 500, cost_usd: 0.03 },
      total: { input_tokens: 5000, output_tokens: 1000, cached_tokens: 500, cost_usd: 0.04 },
    }),
    makeUsageEvent(3, {
      run_id: "run-2",
      usage: { input_tokens: 2000, output_tokens: 400, cached_tokens: 100, cost_usd: 0.02 },
    }),
  ];

  const summary = aggregateThreadUsage(events);
  assert.equal(summary.hasUsage, true);
  assert.equal(summary.inputTokens, 7000);
  assert.equal(summary.outputTokens, 1400);
  assert.equal(summary.cachedTokens, 600);
  assert.equal(summary.totalTokens, 8400);
  assert.ok(Math.abs(summary.costUsd - 0.06) < 1e-9);
  assert.equal(summary.compactLabel, "8.4k · $0.06");
});

test("threadModelOptions and label resolvers handle known and unknown adapters", () => {
  const codexOpts = threadModelOptions("codex_app_server");
  assert.ok(codexOpts.length > 1);
  assert.equal(resolveThreadModelLabel("codex_app_server", codexOpts[1].id), codexOpts[1].label);
  assert.equal(resolveThreadModelLabel("unknown_adapter", "nonexistent"), "Pi 默认");
  assert.equal(resolveReasoningLabel("xhigh"), "极高");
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
