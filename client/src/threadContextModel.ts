import type { LavenderEvent, RunStatus, TaskStatus, ThreadApprovalView, ThreadView, WorkerKind, WorkersResponse, WorkerStatusView } from "./api";
import { artifactKind, artifactName } from "./panel.ts";
import type { ArtifactKind } from "./panel.ts";

const THREAD_STATUSES: ReadonlySet<string> = new Set<TaskStatus>(["open", "running", "waiting_user", "completed", "failed", "cancelled"]);
const RUN_STATUSES: ReadonlySet<string> = new Set<RunStatus>(["pending", "running", "delivered", "stuck", "failed", "cancelled"]);
const WORKER_KINDS: ReadonlySet<string> = new Set<WorkerKind>(["async", "schedule", "subscribe"]);

function record(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

function text(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function safeTime(value: unknown): string | null {
  return typeof value === "string" && Number.isFinite(Date.parse(value)) ? value : null;
}

function projectRun(value: unknown) {
  const run = record(value);
  const id = text(run.id);
  const status = text(run.status);
  if (!id || !status || !RUN_STATUSES.has(status)) return null;
  return {
    id, status: status as RunStatus, createdAt: safeTime(run.created_at),
    isCurrent: status === "pending" || status === "running",
  };
}

interface ArtifactPreview {
  runId: string;
  path: string;
  name: string;
  kind: ArtifactKind;
}

/** Only Core result references qualify; the workspace endpoint still checks the resolved file. */
function artifactPath(value: unknown): string | null {
  if (typeof value !== "string" || value !== value.trim() || /[\x00-\x1f\x7f:?#]|%[0-9a-f]{2}/i.test(value)) return null;
  const path = value.replace(/\\/g, "/").replace(/^(?:\.\/)+/, "");
  const parts = path.split("/");
  if (parts.some(part => !part || part.startsWith(".") || /[ .]$/.test(part)
    || /^(?:memory|topics|profile\.md|index\.md|core\.db)$/i.test(part))) return null;
  return path;
}

function projectArtifacts(thread: Pick<ThreadView, "id" | "task_id">, latestRunId: string | undefined,
  events: readonly LavenderEvent[]): ArtifactPreview[] {
  // A result's own run_id is not evidence of ownership. Use the matching snapshot or runs.created.
  const ownedRuns = new Set<string>();
  if (latestRunId) ownedRuns.add(latestRunId);
  for (const event of events) {
    const payload = event.payload;
    const runId = text(payload.id);
    if (event.kind === "runs.created" && payload.task_id === thread.task_id && runId
      && (payload.thread_id === undefined || payload.thread_id === thread.id)) ownedRuns.add(runId);
  }

  const artifacts = new Map<string, ArtifactPreview>();
  const seenEvents = new Set<number>();
  for (const event of [...events].sort((a, b) => a.id - b.id)) {
    if (event.kind !== "result.created" || seenEvents.has(event.id)) continue;
    seenEvents.add(event.id);
    const payload = event.payload;
    const result = payload.result === undefined ? payload : record(payload.result);
    const runId = text(result.run_id);
    if (result.task_id !== thread.task_id || !runId || !ownedRuns.has(runId)
      || (payload.task_id !== undefined && payload.task_id !== result.task_id)
      || (payload.run_id !== undefined && payload.run_id !== runId)
      || (payload.thread_id !== undefined && payload.thread_id !== thread.id)
      || (result.thread_id !== undefined && result.thread_id !== thread.id)
      || !Array.isArray(result.artifacts)) continue;
    for (const value of result.artifacts) {
      const path = artifactPath(value);
      if (path && !artifacts.has(path)) {
        artifacts.set(path, { runId, path, name: artifactName(path), kind: artifactKind(path) });
      }
    }
  }
  return [...artifacts.values()];
}

function projectWorker(worker: WorkerStatusView) {
  const kind = text(worker.kind);
  return {
    id: worker.id, kind: kind && WORKER_KINDS.has(kind) ? kind as WorkerKind : null,
    executor: text(worker.executor), status: text(worker.status), outputTarget: text(worker.output_target),
    active: worker.active === true, latestRun: projectRun(worker.latest_run),
  };
}

/** Global panel projection. The active count is the Core count, not a tally of rendered rows. */
export function projectWorkerPanel(snapshot?: WorkersResponse | null) {
  const count = snapshot?.active_count;
  return {
    activeCount: typeof count === "number" && Number.isSafeInteger(count) && count >= 0 ? count : null,
    workers: (snapshot?.workers ?? []).filter(worker => Boolean(text(worker.id))).map(projectWorker),
  };
}

interface ThreadContextSnapshot {
  /** Request-start order from the same freshness clock for list and detail. */
  version: number;
  thread: Pick<ThreadView, "id" | "task_id" | "goal" | "status" | "latest_run">;
}

export function projectThreadContext({ threadId, snapshots, events = [], approvals = [], workers = [], workerLinks = [], cancelled = false }: {
  threadId: string;
  snapshots: readonly ThreadContextSnapshot[];
  events?: readonly LavenderEvent[];
  approvals?: readonly Pick<ThreadApprovalView, "id" | "thread_id" | "task_id">[];
  workers?: readonly WorkerStatusView[];
  workerLinks?: readonly { threadId: string; workerId: string }[];
  cancelled?: boolean;
}) {
  let newest: ThreadContextSnapshot | undefined;
  for (const snapshot of snapshots) {
    if (snapshot.thread.id === threadId && Number.isSafeInteger(snapshot.version) && snapshot.version >= 0
      && (!newest || snapshot.version > newest.version)) newest = snapshot;
  }
  if (!newest || !text(newest.thread.task_id)) return null;
  const thread = newest.thread;
  const status = text(thread.status);
  const latestRun = projectRun(thread.latest_run);
  // IDs only: the shared approval store owns status, receipts and action eligibility.
  const approvalIds = new Set<string>();
  for (const approval of approvals) {
    if (approval.thread_id === threadId && approval.task_id === thread.task_id && text(approval.id)) approvalIds.add(approval.id);
  }
  // /workers itself has no thread link. Never infer one from IDs with coincidental matches or output labels.
  const relatedIds = new Set(workerLinks.filter(link => link.threadId === threadId).map(link => link.workerId));
  return {
    threadId, name: text(thread.goal), status: cancelled ? "cancelled" as const
      : status && THREAD_STATUSES.has(status) ? status as TaskStatus : null,
    latestRun: cancelled && latestRun ? { ...latestRun, isCurrent: false } : latestRun,
    approvalIds: [...approvalIds], artifacts: projectArtifacts(thread, latestRun?.id, events),
    relatedWorkers: workers.filter(worker => text(worker.id) && relatedIds.has(worker.id)).map(projectWorker),
  };
}
