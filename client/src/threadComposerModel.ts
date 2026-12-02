import type { Approval, LavenderEvent } from "./api.ts";

export type ReasoningEffort = "low" | "medium" | "high" | "xhigh";

export interface ThreadModelOption {
  id: string;
  label: string;
}

export interface ThreadReasoningOption {
  value: ReasoningEffort;
  label: string;
}

export interface ThreadComposerPreference {
  model: string;
  reasoningEffort: ReasoningEffort;
}

export interface ThreadUsageSummary {
  inputTokens: number;
  outputTokens: number;
  cachedTokens: number;
  totalTokens: number;
  costUsd: number;
  hasUsage: boolean;
  compactLabel: string;
  detailLabel: string;
}

const ADAPTER_MODEL_PRESETS: Record<string, readonly ThreadModelOption[]> = {
  pi_rpc: [
    { id: "default", label: "Pi 默认" },
    { id: "claude-sonnet-4-5", label: "Claude Sonnet 4.5" },
    { id: "claude-opus-4-5", label: "Claude Opus 4.5" },
    { id: "gpt-5.3-codex", label: "GPT-5.3 Codex" },
  ],
  codex_app_server: [
    { id: "default", label: "Codex 默认" },
    { id: "gpt-5.3-codex", label: "GPT-5.3 Codex" },
    { id: "gpt-5.2-codex", label: "GPT-5.2 Codex" },
    { id: "o3", label: "o3" },
  ],
  claude_agent_sdk: [
    { id: "default", label: "Claude 默认" },
    { id: "claude-sonnet-4-5", label: "Claude Sonnet 4.5" },
    { id: "claude-opus-4-5", label: "Claude Opus 4.5" },
    { id: "claude-haiku-4-5", label: "Claude Haiku 4.5" },
  ],
  gemini_acp: [
    { id: "default", label: "Gemini 默认" },
    { id: "gemini-2.5-pro", label: "Gemini 2.5 Pro" },
    { id: "gemini-2.5-flash", label: "Gemini 2.5 Flash" },
  ],
};

export const THREAD_REASONING_OPTIONS: readonly ThreadReasoningOption[] = [
  { value: "low", label: "低" },
  { value: "medium", label: "中" },
  { value: "high", label: "高" },
  { value: "xhigh", label: "极高" },
];

export const DEFAULT_REASONING_EFFORT: ReasoningEffort = "high";

export function threadModelOptions(adapter?: string | null): readonly ThreadModelOption[] {
  const key = (adapter ?? "pi_rpc").trim().toLowerCase();
  return ADAPTER_MODEL_PRESETS[key] ?? ADAPTER_MODEL_PRESETS.pi_rpc;
}

export function resolveThreadModelLabel(adapter: string | null | undefined, modelId: string): string {
  const options = threadModelOptions(adapter);
  return options.find(opt => opt.id === modelId)?.label ?? options[0].label;
}

export function resolveReasoningLabel(effort: ReasoningEffort): string {
  return THREAD_REASONING_OPTIONS.find(opt => opt.value === effort)?.label ?? "高";
}

function isReasoningEffort(value: unknown): value is ReasoningEffort {
  return value === "low" || value === "medium" || value === "high" || value === "xhigh";
}

function preferenceStorageKey(threadId: string): string {
  return `lavender.thread.composer.${threadId}`;
}

export function loadThreadComposerPreference(
  threadId: string,
  adapter?: string | null,
): ThreadComposerPreference {
  const options = threadModelOptions(adapter);
  const fallback: ThreadComposerPreference = {
    model: options[0].id,
    reasoningEffort: DEFAULT_REASONING_EFFORT,
  };
  if (typeof window === "undefined") return fallback;
  try {
    const raw = window.localStorage.getItem(preferenceStorageKey(threadId));
    if (!raw) return fallback;
    const parsed = JSON.parse(raw) as { model?: unknown; reasoningEffort?: unknown };
    const model =
      typeof parsed.model === "string" && options.some(opt => opt.id === parsed.model)
        ? parsed.model
        : fallback.model;
    const reasoningEffort = isReasoningEffort(parsed.reasoningEffort)
      ? parsed.reasoningEffort
      : fallback.reasoningEffort;
    return { model, reasoningEffort };
  } catch {
    return fallback;
  }
}

export function saveThreadComposerPreference(
  threadId: string,
  preference: ThreadComposerPreference,
): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(preferenceStorageKey(threadId), JSON.stringify(preference));
  } catch {
    // Ignore storage quota or sandbox access failures.
  }
}

function nonNegNumber(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : 0;
}

interface UsageBucket {
  inputTokens: number;
  outputTokens: number;
  cachedTokens: number;
  costUsd: number;
  hasTotal: boolean;
}

export function formatCompactTokens(tokens: number): string {
  if (!Number.isFinite(tokens) || tokens <= 0) return "0";
  if (tokens < 1000) return String(Math.round(tokens));
  if (tokens < 1_000_000) {
    const k = tokens / 1000;
    const formatted = k >= 100 ? k.toFixed(0) : k.toFixed(1);
    return `${formatted.replace(/\.0$/, "")}k`;
  }
  const m = tokens / 1_000_000;
  return `${m.toFixed(2).replace(/0$/, "").replace(/\.$/, "")}M`;
}

export function formatCostUsd(costUsd: number): string {
  if (!Number.isFinite(costUsd) || costUsd <= 0) return "$0.00";
  if (costUsd < 0.01) return `$${costUsd.toFixed(4)}`;
  return `$${costUsd.toFixed(2)}`;
}

export function aggregateThreadUsage(events: readonly LavenderEvent[]): ThreadUsageSummary {
  const byRun = new Map<string, UsageBucket>();
  const ordered = [...events].sort((a, b) => a.id - b.id);
  let hasUsage = false;

  for (const ev of ordered) {
    if (ev.kind !== "worker.usage") continue;
    const payload = ev.payload ?? {};
    const runKey = typeof payload.run_id === "string" && payload.run_id ? payload.run_id : "__default__";
    const bucket = byRun.get(runKey) ?? {
      inputTokens: 0,
      outputTokens: 0,
      cachedTokens: 0,
      costUsd: 0,
      hasTotal: false,
    };

    const totalObj =
      payload.total && typeof payload.total === "object" && !Array.isArray(payload.total)
        ? (payload.total as Record<string, unknown>)
        : null;
    const deltaObj =
      payload.usage && typeof payload.usage === "object" && !Array.isArray(payload.usage)
        ? (payload.usage as Record<string, unknown>)
        : null;

    if (totalObj) {
      hasUsage = true;
      bucket.hasTotal = true;
      bucket.inputTokens = nonNegNumber(totalObj.input_tokens);
      bucket.outputTokens = nonNegNumber(totalObj.output_tokens);
      bucket.cachedTokens = nonNegNumber(totalObj.cached_tokens);
      bucket.costUsd = nonNegNumber(totalObj.cost_usd);
    } else if (deltaObj) {
      hasUsage = true;
      bucket.inputTokens += nonNegNumber(deltaObj.input_tokens);
      bucket.outputTokens += nonNegNumber(deltaObj.output_tokens);
      bucket.cachedTokens += nonNegNumber(deltaObj.cached_tokens);
      bucket.costUsd += nonNegNumber(deltaObj.cost_usd);
    }

    byRun.set(runKey, bucket);
  }

  let inputTokens = 0;
  let outputTokens = 0;
  let cachedTokens = 0;
  let costUsd = 0;
  for (const bucket of byRun.values()) {
    inputTokens += bucket.inputTokens;
    outputTokens += bucket.outputTokens;
    cachedTokens += bucket.cachedTokens;
    costUsd += bucket.costUsd;
  }
  const totalTokens = inputTokens + outputTokens;
  const compactLabel = `${formatCompactTokens(totalTokens)} · ${formatCostUsd(costUsd)}`;
  const detailLabel = `输入 ${inputTokens} · 输出 ${outputTokens} · 缓存 ${cachedTokens} · 费用 ${formatCostUsd(costUsd)}`;

  return {
    inputTokens,
    outputTokens,
    cachedTokens,
    totalTokens,
    costUsd,
    hasUsage,
    compactLabel,
    detailLabel,
  };
}

export function splitStickyApprovals(
  stickyApprovals: readonly Approval[],
  decisions: Record<string, string>,
  approvalStateDecided: Record<string, string>,
  isCancelled: boolean,
): { pendingAboveComposer: Approval[]; historicalInStream: Approval[] } {
  const pendingAboveComposer: Approval[] = [];
  const historicalInStream: Approval[] = [];

  for (const item of stickyApprovals) {
    const effectiveStatus = decisions[item.id] ?? approvalStateDecided[item.id] ?? item.status;
    if (effectiveStatus === "pending" && !isCancelled) {
      pendingAboveComposer.push(item);
    } else {
      historicalInStream.push(item);
    }
  }

  pendingAboveComposer.sort(
    (a, b) => a.created_at.localeCompare(b.created_at) || a.id.localeCompare(b.id),
  );

  return { pendingAboveComposer, historicalInStream };
}
