import type { ThreadRuntime } from "./api";

const RUNTIME_LABELS: Record<string, string> = {
  pi_rpc: "Pi",
  codex_app_server: "Codex",
  claude_agent_sdk: "Claude",
};
const VISIBLE_RUNTIMES = new Set(Object.keys(RUNTIME_LABELS));

export function threadRuntimeLabel(adapter?: string): string {
  return RUNTIME_LABELS[adapter ?? "pi_rpc"] ?? "Pi";
}

export function visibleThreadRuntimes(runtimes: ThreadRuntime[]): ThreadRuntime[] {
  return runtimes.filter(runtime => VISIBLE_RUNTIMES.has(runtime.adapter));
}

export function threadRuntimeOptionText(runtime: ThreadRuntime): string {
  return `${runtime.label}${runtime.version ? ` · ${runtime.version}` : ""}${runtime.reason ? ` — ${runtime.reason}` : ""}`;
}
