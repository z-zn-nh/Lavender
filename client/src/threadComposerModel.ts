import type { Approval, ThreadDetail, ThreadSettings, ThreadUsageView } from "./api.ts";

export const THREAD_SETTING_DEFAULT_VALUE = "__default__";

export type ReasoningEffort =
  | "off"
  | "none"
  | "minimal"
  | "low"
  | "medium"
  | "high"
  | "xhigh"
  | "max";

export interface ThreadModelOption {
  id: string;
  value: string | null;
  label: string;
}

export interface ThreadReasoningOption {
  id: string;
  value: string | null;
  label: string;
}

export interface ThreadComposerSettingsView {
  settings: ThreadSettings;
  modelSelectionSupported: boolean;
  reasoningSelectionSupported: boolean;
  modelRadioValue: string;
  reasoningRadioValue: string;
  modelOptions: readonly ThreadModelOption[];
  reasoningOptions: readonly ThreadReasoningOption[];
  modelLabel: string;
  reasoningLabel: string;
}

export interface ThreadUsageSummary {
  inputTokens: number | null;
  outputTokens: number | null;
  cachedTokens: number | null;
  totalTokens: number | null;
  costUsd: number | null;
  hasUsage: boolean;
  compactLabel: string;
  detailLabel: string;
}

const ADAPTER_MODEL_PRESETS: Record<string, readonly ThreadModelOption[]> = {
  pi_rpc: [
    { id: THREAD_SETTING_DEFAULT_VALUE, value: null, label: "Pi 默认" },
    { id: "claude-sonnet-4-5", value: "claude-sonnet-4-5", label: "Claude Sonnet 4.5" },
    { id: "claude-opus-4-5", value: "claude-opus-4-5", label: "Claude Opus 4.5" },
    { id: "gpt-5.3-codex", value: "gpt-5.3-codex", label: "GPT-5.3 Codex" },
  ],
  codex_app_server: [
    { id: THREAD_SETTING_DEFAULT_VALUE, value: null, label: "Codex 默认" },
    { id: "gpt-5.3-codex", value: "gpt-5.3-codex", label: "GPT-5.3 Codex" },
    { id: "gpt-5.2-codex", value: "gpt-5.2-codex", label: "GPT-5.2 Codex" },
    { id: "o3", value: "o3", label: "o3" },
  ],
  claude_agent_sdk: [
    { id: THREAD_SETTING_DEFAULT_VALUE, value: null, label: "Claude 默认" },
    { id: "claude-sonnet-4-5", value: "claude-sonnet-4-5", label: "Claude Sonnet 4.5" },
    { id: "claude-opus-4-5", value: "claude-opus-4-5", label: "Claude Opus 4.5" },
    { id: "claude-haiku-4-5", value: "claude-haiku-4-5", label: "Claude Haiku 4.5" },
  ],
  gemini_acp: [
    { id: THREAD_SETTING_DEFAULT_VALUE, value: null, label: "Gemini 默认" },
    { id: "gemini-2.5-pro", value: "gemini-2.5-pro", label: "Gemini 2.5 Pro" },
    { id: "gemini-2.5-flash", value: "gemini-2.5-flash", label: "Gemini 2.5 Flash" },
  ],
};

const REASONING_EFFORT_LABELS: Readonly<Record<string, string>> = {
  off: "关闭",
  none: "无",
  minimal: "极低",
  low: "低",
  medium: "中",
  high: "高",
  xhigh: "极高",
  max: "最高",
};

function cleanSettingValue(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (!trimmed || trimmed === THREAD_SETTING_DEFAULT_VALUE) return null;
  return trimmed;
}

export function normalizeThreadSettings(settings?: ThreadSettings | null): ThreadSettings {
  return {
    model: cleanSettingValue(settings?.model),
    reasoning_effort: cleanSettingValue(settings?.reasoning_effort),
  };
}

export function threadModelOptions(
  adapter?: string | null,
  currentModel?: string | null,
): readonly ThreadModelOption[] {
  const key = (adapter ?? "pi_rpc").trim().toLowerCase();
  const presets = ADAPTER_MODEL_PRESETS[key] ?? ADAPTER_MODEL_PRESETS.pi_rpc;
  const normalizedCurrent = cleanSettingValue(currentModel);
  if (!normalizedCurrent || presets.some((opt) => opt.value === normalizedCurrent)) {
    return presets;
  }
  return [
    ...presets,
    { id: normalizedCurrent, value: normalizedCurrent, label: normalizedCurrent },
  ];
}

export function resolveThreadModelLabel(
  adapter: string | null | undefined,
  model: string | null | undefined,
): string {
  const options = threadModelOptions(adapter);
  const normalized = cleanSettingValue(model);
  if (!normalized) {
    return options[0].label;
  }
  return options.find((opt) => opt.value === normalized)?.label ?? normalized;
}

export function resolveReasoningLabel(effort: string | null | undefined): string {
  const normalized = cleanSettingValue(effort);
  if (!normalized) return "默认";
  return REASONING_EFFORT_LABELS[normalized.toLowerCase()] ?? "默认";
}

export function threadReasoningOptions(
  supportedEfforts?: readonly string[] | null,
  currentEffort?: string | null,
): readonly ThreadReasoningOption[] {
  const seen = new Set<string>();
  const normalizedEfforts: string[] = [];
  for (const raw of supportedEfforts ?? []) {
    const cleaned = cleanSettingValue(raw);
    if (!cleaned || seen.has(cleaned)) continue;
    seen.add(cleaned);
    normalizedEfforts.push(cleaned);
  }
  if (normalizedEfforts.length === 0) {
    return [];
  }
  const normalizedCurrent = cleanSettingValue(currentEffort);
  if (normalizedCurrent && !seen.has(normalizedCurrent)) {
    normalizedEfforts.push(normalizedCurrent);
  }
  return [
    { id: THREAD_SETTING_DEFAULT_VALUE, value: null, label: "默认" },
    ...normalizedEfforts.map((effort) => ({
      id: effort,
      value: effort,
      label: resolveReasoningLabel(effort),
    })),
  ];
}

export function resolveThreadComposerSettings(
  detail:
    | Pick<
        ThreadDetail,
        "adapter" | "settings" | "supports_model_selection" | "supported_reasoning_efforts"
      >
    | null
    | undefined,
  settingsOverride?: ThreadSettings | null,
  fallbackAdapter?: string | null,
): ThreadComposerSettingsView {
  const adapter = detail?.adapter ?? fallbackAdapter;
  const settings = normalizeThreadSettings(settingsOverride ?? detail?.settings);
  const modelSelectionSupported = detail?.supports_model_selection === true;
  const reasoningOptions = threadReasoningOptions(
    detail?.supported_reasoning_efforts,
    settings.reasoning_effort,
  );
  const reasoningSelectionSupported = reasoningOptions.length > 0;
  const modelOptions = threadModelOptions(adapter, settings.model);

  return {
    settings,
    modelSelectionSupported,
    reasoningSelectionSupported,
    modelRadioValue: settings.model ?? THREAD_SETTING_DEFAULT_VALUE,
    reasoningRadioValue: settings.reasoning_effort ?? THREAD_SETTING_DEFAULT_VALUE,
    modelOptions,
    reasoningOptions,
    modelLabel: resolveThreadModelLabel(adapter, settings.model),
    reasoningLabel: resolveReasoningLabel(settings.reasoning_effort),
  };
}

export function buildThreadSettingsPatch(
  field: "model" | "reasoning_effort",
  radioValue: string,
): Partial<ThreadSettings> {
  const nextValue = cleanSettingValue(radioValue);
  return field === "model" ? { model: nextValue } : { reasoning_effort: nextValue };
}

function nullableNonNegNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null;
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

export function formatThreadUsageSummary(
  usage: ThreadUsageView | null | undefined,
): ThreadUsageSummary {
  const inputTokens = nullableNonNegNumber(usage?.input_tokens);
  const outputTokens = nullableNonNegNumber(usage?.output_tokens);
  const cachedTokens = nullableNonNegNumber(usage?.cached_tokens);
  const costUsd = nullableNonNegNumber(usage?.cost_usd);
  const totalTokens =
    inputTokens !== null || outputTokens !== null
      ? (inputTokens ?? 0) + (outputTokens ?? 0)
      : null;

  const compactParts: string[] = [];
  if (totalTokens !== null) {
    compactParts.push(formatCompactTokens(totalTokens));
  }
  if (costUsd !== null) {
    compactParts.push(formatCostUsd(costUsd));
  }

  const detailParts: string[] = [];
  if (inputTokens !== null) detailParts.push(`输入 ${inputTokens}`);
  if (outputTokens !== null) detailParts.push(`输出 ${outputTokens}`);
  if (cachedTokens !== null) detailParts.push(`缓存 ${cachedTokens}`);
  if (costUsd !== null) detailParts.push(`费用 ${formatCostUsd(costUsd)}`);

  return {
    inputTokens,
    outputTokens,
    cachedTokens,
    totalTokens,
    costUsd,
    hasUsage: totalTokens !== null || cachedTokens !== null || costUsd !== null,
    compactLabel: compactParts.join(" · "),
    detailLabel: detailParts.join(" · "),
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
