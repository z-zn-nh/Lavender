import type { Approval, LavenderEvent, ThreadDiffResponse } from "./api";
import { parseDiff } from "./panel.ts";
import { formatThreadEventSummary } from "./v5WorkspaceModel.ts";

export interface ThreadStreamWorkStep {
  id: number;
  kind: string;
  title: string;
  detail: string | null;
  tone: "neutral" | "running" | "attention" | "error" | "success";
  createdAt: string;
}

export interface ThreadStreamUserItem {
  id: string;
  kind: "user";
  text: string;
  createdAt: string;
}

export interface ThreadStreamAssistantItem {
  id: string;
  kind: "assistant";
  text: string;
  createdAt: string;
  isError: boolean;
  artifacts: string[];
}

export interface ThreadStreamWorkGroupItem {
  id: string;
  kind: "work_group";
  steps: ThreadStreamWorkStep[];
  hasError: boolean;
  isRunning: boolean;
  createdAt: string;
}

export interface ThreadStreamApprovalItem {
  id: string;
  kind: "approval";
  approval: Approval;
  createdAt: string;
}

export type ThreadStreamItem =
  | ThreadStreamUserItem
  | ThreadStreamAssistantItem
  | ThreadStreamWorkGroupItem
  | ThreadStreamApprovalItem;

export interface ThreadDiffStats {
  fileCount: number;
  additions: number;
  deletions: number;
}

export interface ThreadStreamProjection {
  items: ThreadStreamItem[];
  diffStats: ThreadDiffStats;
  isEmpty: boolean;
}

export interface ProjectThreadStreamInput {
  threadId: string;
  goal?: string | null;
  isRunning?: boolean;
  events: readonly LavenderEvent[];
  approvals: readonly Approval[];
  threadDiff: ThreadDiffResponse | null;
}

function readString(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function readArtifacts(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string" && item.trim().length > 0);
}

function eventApprovalId(ev: LavenderEvent): string {
  const p = ev.payload ?? {};
  if (typeof p.id === "string" && p.id) return p.id;
  if (typeof p.approval_id === "string" && p.approval_id) return p.approval_id;
  return "";
}

function extractAssistantCandidate(
  ev: LavenderEvent,
): { priority: number; text: string; isError: boolean; artifacts: string[] } | null {
  const p = ev.payload ?? {};
  if (ev.kind === "result.created") {
    const resultObj = p.result && typeof p.result === "object" ? (p.result as Record<string, unknown>) : p;
    const text = readString(resultObj.summary ?? resultObj.text ?? p.summary ?? p.text);
    if (!text) return null;
    return {
      priority: 4,
      text,
      isError: false,
      artifacts: readArtifacts(resultObj.artifacts ?? p.artifacts),
    };
  }
  if (ev.kind === "worker.report") {
    const text = readString(p.summary ?? p.detail ?? p.message);
    if (!text) return null;
    return {
      priority: 3,
      text,
      isError: false,
      artifacts: readArtifacts(p.artifacts),
    };
  }
  if (ev.kind === "thread.turn_summary") {
    const text = readString(p.summary ?? p.text);
    if (!text) return null;
    return {
      priority: 2,
      text,
      isError: p.status === "failed",
      artifacts: [],
    };
  }
  if (ev.kind === "run.failed") {
    const text = readString(p.reason ?? p.error ?? p.message) || "轮次执行失败";
    return {
      priority: 1,
      text,
      isError: true,
      artifacts: [],
    };
  }
  return null;
}

export function computeThreadDiffStats(threadDiff: ThreadDiffResponse | null): ThreadDiffStats {
  if (!threadDiff || threadDiff.state !== "ready") {
    return { fileCount: 0, additions: 0, deletions: 0 };
  }
  let additions = 0;
  let deletions = 0;
  for (const file of threadDiff.files) {
    if (!file.patch) continue;
    for (const line of parseDiff(file.patch)) {
      if (line.type === "add") additions += 1;
      else if (line.type === "del") deletions += 1;
    }
  }
  return {
    fileCount: threadDiff.files.length,
    additions,
    deletions,
  };
}

export function projectThreadStream({
  threadId,
  goal = null,
  isRunning = false,
  events,
  approvals,
  threadDiff,
}: ProjectThreadStreamInput): ThreadStreamProjection {
  const diffStats = computeThreadDiffStats(threadDiff);
  if (events.length === 0 && approvals.length === 0) {
    return { items: [], diffStats, isEmpty: true };
  }

  const sortedEvents = [...events].sort((a, b) => a.id - b.id);
  const approvalById = new Map<string, Approval>();
  for (const apr of approvals) {
    approvalById.set(apr.id, apr);
  }

  // Pass 1: choose the canonical assistant reply event per run_id and locate chronological
  // anchor points for inline approvals.
  const bestAssistantByRun = new Map<
    string,
    { evId: number; priority: number; text: string; isError: boolean; artifacts: string[] }
  >();
  const approvalAnchorEventByApprovalId = new Map<string, number>();
  let hasThreadCreatedEvent = false;

  for (const ev of sortedEvents) {
    const p = ev.payload ?? {};
    if (ev.kind === "threads.created") {
      hasThreadCreatedEvent = true;
    }
    if (ev.kind === "approvals.created" || ev.kind === "approval.reassigned") {
      const aprId = eventApprovalId(ev);
      if (aprId && approvalById.has(aprId) && !approvalAnchorEventByApprovalId.has(aprId)) {
        approvalAnchorEventByApprovalId.set(aprId, ev.id);
      }
    }
    const candidate = extractAssistantCandidate(ev);
    if (candidate) {
      const runKey = typeof p.run_id === "string" && p.run_id ? p.run_id : `ev:${ev.id}`;
      const existing = bestAssistantByRun.get(runKey);
      if (!existing || candidate.priority >= existing.priority) {
        bestAssistantByRun.set(runKey, {
          evId: ev.id,
          ...candidate,
        });
      }
    }
  }

  const winnerByEventId = new Map<
    number,
    { text: string; isError: boolean; artifacts: string[] }
  >();
  for (const winner of bestAssistantByRun.values()) {
    winnerByEventId.set(winner.evId, {
      text: winner.text,
      isError: winner.isError,
      artifacts: winner.artifacts,
    });
  }

  const approvalsAtEvent = new Map<number, Approval[]>();
  for (const [aprId, evId] of approvalAnchorEventByApprovalId.entries()) {
    const apr = approvalById.get(aprId);
    if (!apr) continue;
    const list = approvalsAtEvent.get(evId) ?? [];
    list.push(apr);
    approvalsAtEvent.set(evId, list);
  }

  // Pass 2: emit chronological conversation stream items.
  const items: ThreadStreamItem[] = [];
  let pendingSteps: ThreadStreamWorkStep[] = [];
  const placedApprovalIds = new Set<string>();
  let hasEmittedUserItem = false;

  const flushWorkGroup = () => {
    if (pendingSteps.length === 0) return;
    items.push({
      id: `work:${pendingSteps[0].id}`,
      kind: "work_group",
      steps: pendingSteps,
      hasError: pendingSteps.some(step => step.tone === "error"),
      isRunning: false,
      createdAt: pendingSteps[0].createdAt,
    });
    pendingSteps = [];
  };

  if (sortedEvents.length > 0 && !hasThreadCreatedEvent) {
    const trimmedGoal = readString(goal);
    if (trimmedGoal) {
      items.push({
        id: `user:goal:${threadId}`,
        kind: "user",
        text: trimmedGoal,
        createdAt: sortedEvents[0].created_at,
      });
      hasEmittedUserItem = true;
    }
  }

  for (const ev of sortedEvents) {
    const p = ev.payload ?? {};

    const anchoredApprovals = approvalsAtEvent.get(ev.id);
    if (anchoredApprovals && anchoredApprovals.length > 0) {
      flushWorkGroup();
      for (const apr of anchoredApprovals) {
        if (placedApprovalIds.has(apr.id)) continue;
        placedApprovalIds.add(apr.id);
        items.push({
          id: `approval:${apr.id}`,
          kind: "approval",
          approval: apr,
          createdAt: apr.created_at || ev.created_at,
        });
      }
    }

    if (ev.kind === "threads.created") {
      const text = readString(p.goal) || readString(goal);
      if (text) {
        if (hasEmittedUserItem) {
          flushWorkGroup();
        }
        items.push({
          id: `user:${ev.id}`,
          kind: "user",
          text,
          createdAt: ev.created_at,
        });
        hasEmittedUserItem = true;
        continue;
      }
    }

    if (ev.kind === "feedback.created" || ev.kind === "thread.prompt_queued" || ev.kind === "pi.steer") {
      const text = readString(p.text);
      if (text) {
        flushWorkGroup();
        items.push({
          id: `user:${ev.id}`,
          kind: "user",
          text,
          createdAt: ev.created_at,
        });
        hasEmittedUserItem = true;
        continue;
      }
    }

    const winner = winnerByEventId.get(ev.id);
    if (winner) {
      flushWorkGroup();
      items.push({
        id: `assistant:${ev.id}`,
        kind: "assistant",
        text: winner.text,
        createdAt: ev.created_at,
        isError: winner.isError,
        artifacts: winner.artifacts,
      });
      continue;
    }

    if (ev.kind === "approvals.created" || ev.kind === "approval.reassigned") {
      const aprId = eventApprovalId(ev);
      if (aprId && (placedApprovalIds.has(aprId) || approvalById.has(aprId))) {
        continue;
      }
    }

    const display = formatThreadEventSummary(ev);
    pendingSteps.push({
      id: ev.id,
      kind: ev.kind,
      title: display.title,
      detail: display.detail,
      tone: display.tone,
      createdAt: ev.created_at,
    });
  }

  flushWorkGroup();

  const remainingApprovals = [...approvals]
    .filter(apr => !placedApprovalIds.has(apr.id))
    .sort((a, b) => a.created_at.localeCompare(b.created_at) || a.id.localeCompare(b.id));
  for (const apr of remainingApprovals) {
    placedApprovalIds.add(apr.id);
    items.push({
      id: `approval:${apr.id}`,
      kind: "approval",
      approval: apr,
      createdAt: apr.created_at,
    });
  }

  if (isRunning && items.length > 0) {
    const last = items[items.length - 1];
    if (last.kind === "work_group") {
      const terminalStep = last.steps[last.steps.length - 1];
      if (
        terminalStep
        && terminalStep.kind !== "run.cancelled"
        && terminalStep.kind !== "run.failed"
        && terminalStep.kind !== "pi.owner_unconfirmed"
      ) {
        last.isRunning = true;
      }
    }
  }

  return {
    items,
    diffStats,
    isEmpty: items.length === 0,
  };
}
