// Live-activity state for the chat column. Pure and framework-free so it can be
// unit-tested directly; `Activity.tsx` only renders what this reduces.
//
// Activities are transient: they come from the WebSocket `activity` frames and
// are never stored, replayed against the Ledger, or allowed to change message
// state. The reducer must therefore survive out-of-order and duplicate frames.

export type ActivityStatus = "running" | "ok" | "failed";
export type ActivityKind = "activity.started" | "activity.output" | "activity.finished";

export interface ActivityEvent {
  seq: number;
  kind: ActivityKind;
  activity_id: string;
  conversation_id?: string;
  tool?: string;
  summary?: string;
  message_ids?: string[];
  started_at?: string;
  ok?: boolean;
  duration_ms?: number;
  short_result?: string | null;
  stream?: string;
  chunk?: string;
}

export interface ActivityChunk {
  stream: string;
  text: string;
}

export interface ActivityItem {
  id: string;
  tool: string;
  summary: string;
  messageIds: string[];
  status: ActivityStatus;
  startedAt: number;
  durationMs: number | null;
  shortResult: string;
  chunks: ActivityChunk[];
  output: string;
}

export function activitiesSince(items: ActivityItem[], boundary: number): ActivityItem[] {
  return items.filter(item => item.status === "running" || item.startedAt >= boundary);
}

const MAX_ACTIVITIES = 50;
const MAX_OUTPUT_CHARS = 70_000;

function startedAt(event: ActivityEvent): number {
  const parsed = event.started_at === undefined ? Number.NaN : Date.parse(event.started_at);
  return Number.isNaN(parsed) ? Date.now() : parsed;
}

function replace(items: ActivityItem[], index: number, item: ActivityItem): ActivityItem[] {
  const next = items.slice();
  next[index] = item;
  return next;
}

function matching(items: ActivityItem[], id: string): number {
  return items.findIndex(item => item.id === id);
}

function withChunk(item: ActivityItem, stream: string, text: string): ActivityItem {
  const chunks = item.chunks.slice();
  const last = chunks[chunks.length - 1];
  if (last !== undefined && last.stream === stream) chunks[chunks.length - 1] = { stream, text: last.text + text };
  else chunks.push({ stream, text });
  const output = (item.output + text).slice(-MAX_OUTPUT_CHARS);
  return { ...item, chunks, output };
}

/** Apply one activity frame. Returns the same array when it is a no-op. */
export function reduceActivity(items: ActivityItem[], event: ActivityEvent): ActivityItem[] {
  const index = matching(items, event.activity_id);
  if (event.kind === "activity.started") {
    if (index >= 0) {
      const existing = items[index];
      // A duplicate start after a finish must not reopen the row.
      if (existing.status !== "running") return items;
      return replace(items, index, {
        ...existing,
        tool: event.tool ?? existing.tool,
        summary: event.summary ?? existing.summary,
        messageIds: event.message_ids?.length ? event.message_ids : existing.messageIds,
      });
    }
    const item: ActivityItem = {
      id: event.activity_id,
      tool: event.tool ?? "",
      summary: event.summary ?? "",
      messageIds: event.message_ids ?? [],
      status: "running",
      startedAt: startedAt(event),
      durationMs: null,
      shortResult: "",
      chunks: [],
      output: "",
    };
    return [...items, item].slice(-MAX_ACTIVITIES);
  }
  if (event.kind === "activity.output") {
    const text = event.chunk ?? "";
    const stream = event.stream ?? "stdout";
    if (index < 0) {
      // Out-of-order: output arrived before its start; keep it, still running.
      const item: ActivityItem = {
        id: event.activity_id, tool: "", summary: "", messageIds: [], status: "running",
        startedAt: Date.now(), durationMs: null, shortResult: "", chunks: [], output: "",
      };
      return [...items, withChunk(item, stream, text)].slice(-MAX_ACTIVITIES);
    }
    const existing = items[index];
    if (existing.status !== "running" || text === "") return items;
    return replace(items, index, withChunk(existing, stream, text));
  }
  // activity.finished
  if (index < 0) {
    const item: ActivityItem = {
      id: event.activity_id, tool: event.tool ?? "", summary: "", messageIds: [],
      status: event.ok ? "ok" : "failed", startedAt: Date.now(),
      durationMs: event.duration_ms ?? null, shortResult: event.short_result ?? "",
      chunks: [], output: "",
    };
    return [...items, item].slice(-MAX_ACTIVITIES);
  }
  const existing = items[index];
  if (existing.status !== "running") return items; // ignore a duplicate finish
  return replace(items, index, {
    ...existing,
    status: event.ok ? "ok" : "failed",
    durationMs: event.duration_ms ?? existing.durationMs,
    shortResult: event.short_result ?? existing.shortResult,
    tool: event.tool ?? existing.tool,
  });
}

/** Activities still in flight, newest first. */
export function runningActivities(items: ActivityItem[]): ActivityItem[] {
  return items.filter(item => item.status === "running").sort((a, b) => b.startedAt - a.startedAt);
}

/** Finished activities, newest first; these collapse under the reply. */
export function finishedActivities(items: ActivityItem[]): ActivityItem[] {
  return items.filter(item => item.status !== "running").sort((a, b) => b.startedAt - a.startedAt);
}

/** The strip shows at most `max` running rows; the rest become `+N`. */
export function visibleRunning(items: ActivityItem[], max = 3): { visible: ActivityItem[]; hidden: number } {
  const running = runningActivities(items);
  return { visible: running.slice(0, max), hidden: Math.max(0, running.length - max) };
}

export function formatDuration(ms: number | null): string {
  if (ms === null || !Number.isFinite(ms)) return "";
  return `${(Math.max(0, ms) / 1000).toFixed(1)}s`;
}

export function elapsedSeconds(item: ActivityItem, now: number = Date.now()): number {
  return Math.max(0, (now - item.startedAt) / 1000);
}

/**
 * The workspace file a finished write produced, parsed from its summary. The
 * server summarises `ws_write`/`ws_edit` as `写入 <path>` / `修改 <path>`
 * (TASK-20 §2.2), so the client can surface the documented file as a pill next
 * to the activity without a new field on the frame. Returns `null` for any
 * other tool or a still-running row.
 */
export function activityArtifact(item: ActivityItem): string | null {
  if (item.status === "running") return null;
  if (item.tool !== "ws_write" && item.tool !== "ws_edit") return null;
  const match = /^(?:写入|修改)\s+(.+)$/.exec(item.summary);
  const path = match?.[1]?.trim() ?? "";
  return path === "" ? null : path;
}

export function activityStatusToStepStatus(status: ActivityStatus): "active" | "complete" | "error" {
  if (status === "running") return "active";
  if (status === "ok") return "complete";
  return "error";
}
