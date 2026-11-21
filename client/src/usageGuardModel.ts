import type { LavenderEvent } from "./api";

export interface UsagePause {
  taskId: string;
  episode: string;
  goal: string;
  reasons: string[];
}

export interface DailyUsageWarning {
  day: string;
  tokens: number;
  limit: number;
}

const numberFormat = new Intl.NumberFormat("zh-CN");
const calendar = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai", dateStyle: "short" });

export function activeUsagePauses(events: LavenderEvent[]): Map<string, UsagePause> {
  const active = new Map<string, UsagePause>();
  const relevant = events.filter(event => event.kind.startsWith("usage_guard.task_") || event.kind === "task.cancelled");
  for (const event of relevant.sort((a, b) => a.id - b.id)) {
    const { task_id: taskId, episode, goal, reasons, decision } = event.payload;
    if (typeof taskId !== "string") continue;
    if (event.kind === "task.cancelled" && event.trust !== "untrusted") {
      active.delete(taskId);
      continue;
    }
    if (typeof episode !== "string") continue;
    if (event.kind === "usage_guard.task_paused" && event.trust === "core" && Array.isArray(reasons)) {
      const labels = reasons.flatMap(reason => {
        if (!reason || typeof reason !== "object") return [];
        const { metric, observed, limit, window_s: seconds } = reason;
        if (typeof observed !== "number" || typeof limit !== "number" || typeof seconds !== "number") return [];
        const unit = metric === "tokens" ? "Token" : metric === "requests" ? "次请求" : null;
        const duration = seconds % 3600 === 0 ? `${seconds / 3600} 小时`
          : seconds % 60 === 0 ? `${seconds / 60} 分钟` : `${seconds} 秒`;
        return unit ? [`最近 ${duration}内已使用 ${numberFormat.format(observed)} ${unit}，超过上限 ${numberFormat.format(limit)}`] : [];
      });
      if (labels.length) active.set(taskId, { taskId, episode, goal: typeof goal === "string" ? goal : "任务", reasons: labels });
    } else if (active.get(taskId)?.episode === episode && (
      (event.kind === "usage_guard.task_decided" && event.trust === "user_typed" && (decision === "continue" || decision === "stop"))
      || (event.kind === "usage_guard.task_cancelled" && event.trust === "core")
    )) {
      active.delete(taskId);
    }
  }
  return active;
}

export function dailyUsageWarning(events: LavenderEvent[], now: Date, shownDay?: string | null): DailyUsageWarning | null {
  const today = calendar.format(now);
  if (shownDay === today) return null;
  for (const event of events) {
    if (event.kind !== "usage_guard.daily_warning" || event.trust !== "core" || event.conversation_id !== "__usage_guard__") continue;
    const { day, tokens, limit } = event.payload;
    if (day === today && typeof tokens === "number" && typeof limit === "number") return { day, tokens, limit };
  }
  return null;
}
