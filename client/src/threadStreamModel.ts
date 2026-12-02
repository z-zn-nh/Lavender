import type { Approval, LavenderEvent, ThreadHistoryEntry } from "./api";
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

export interface ThreadStreamProjection {
  items: ThreadStreamItem[];
  isEmpty: boolean;
}

export interface ProjectThreadStreamInput {
  threadId: string;
  goal?: string | null;
  isRunning?: boolean;
  events: readonly LavenderEvent[];
  history?: readonly ThreadHistoryEntry[];
  approvals: readonly Approval[];
}

const NON_STEP_EVENT_KINDS = new Set([
  "card.inserted",
  "worker.usage",
  "thread.state_changed",
  "thread.read",
  "thread.settings_changed",
  "thread.archived",
  "threads.updated",
  "task.updated",
  "pi.session_checkpoint",
]);

const SETUP_STEP_KINDS = new Set([
  "runs.created",
  "task.created",
  "tasks.created",
  "brief.created",
  "briefs.created",
]);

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

function eventRunKey(ev: LavenderEvent): string {
  const p = ev.payload ?? {};
  return typeof p.run_id === "string" && p.run_id ? p.run_id : `ev:${ev.id}`;
}

function historyEntryToSyntheticEvent(entry: ThreadHistoryEntry): LavenderEvent | null {
  const text = readString(entry.text);
  if (!text) return null;
  const runPayload = entry.run_id ? { run_id: entry.run_id } : {};
  if (entry.kind === "question") {
    return {
      id: entry.event_id,
      conversation_id: "default",
      kind: "thread.state_changed",
      trust: "core",
      payload: {
        ...runPayload,
        reason: "question",
        summary: text,
      },
      created_at: entry.created_at,
    };
  }
  if (entry.kind === "result" || entry.kind === "error") {
    return {
      id: entry.event_id,
      conversation_id: "default",
      kind: "thread.turn_summary",
      trust: "untrusted",
      payload: {
        ...runPayload,
        status: entry.kind === "error" ? "failed" : "delivered",
        summary: text,
      },
      created_at: entry.created_at,
    };
  }
  if (entry.kind === "message") {
    return {
      id: entry.event_id,
      conversation_id: "default",
      kind: "thread.message",
      trust: "core",
      payload: {
        ...runPayload,
        speaker: entry.speaker || "user",
        text,
      },
      created_at: entry.created_at,
    };
  }
  return null;
}

function extractAssistantCandidate(
  ev: LavenderEvent,
  historyEntry?: ThreadHistoryEntry,
): { priority: number; text: string; isError: boolean; artifacts: string[] } | null {
  const p = ev.payload ?? {};
  const historyText = historyEntry && historyEntry.speaker === "adapter"
    ? readString(historyEntry.text)
    : "";

  if (ev.kind === "result.created") {
    const resultObj = p.result && typeof p.result === "object" ? (p.result as Record<string, unknown>) : p;
    const text = historyText || readString(resultObj.summary ?? resultObj.text ?? p.summary ?? p.text);
    if (!text) return null;
    return {
      priority: 5,
      text,
      isError: false,
      artifacts: readArtifacts(resultObj.artifacts ?? p.artifacts),
    };
  }
  if (ev.kind === "thread.state_changed" && p.reason === "question") {
    const text = historyText || readString(p.summary ?? p.question ?? p.text);
    if (!text) return null;
    return {
      priority: 5,
      text,
      isError: false,
      artifacts: [],
    };
  }
  if (ev.kind === "card.inserted" && p.kind === "task_stuck") {
    const text = readString(p.question ?? p.summary);
    if (!text) return null;
    return {
      priority: 4,
      text,
      isError: false,
      artifacts: [],
    };
  }
  if (ev.kind === "worker.report") {
    const reportType = readString(p.type);
    const question = readString(p.question);
    const summary = readString(p.summary ?? p.detail ?? p.message);
    const reason = readString(p.reason ?? p.error);
    if (reportType === "stuck" || (question && !summary)) {
      if (!question) return null;
      return {
        priority: 3,
        text: question,
        isError: false,
        artifacts: [],
      };
    }
    if (reportType === "failed" || (reason && !summary)) {
      if (!reason) return null;
      return {
        priority: 3,
        text: reason,
        isError: true,
        artifacts: [],
      };
    }
    if (!summary) return null;
    return {
      priority: 3,
      text: summary,
      isError: false,
      artifacts: readArtifacts(p.artifacts),
    };
  }
  if (ev.kind === "thread.turn_summary") {
    const text = historyText || readString(p.summary ?? p.text);
    if (!text) return null;
    return {
      priority: 2,
      text,
      isError: historyEntry ? historyEntry.kind === "error" : p.status === "failed",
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

export function projectThreadStream({
  threadId,
  goal = null,
  isRunning = false,
  events,
  history = [],
  approvals,
}: ProjectThreadStreamInput): ThreadStreamProjection {
  if (events.length === 0 && history.length === 0 && approvals.length === 0) {
    return { items: [], isEmpty: true };
  }

  const historyByEventId = new Map<number, ThreadHistoryEntry>();
  for (const entry of history) {
    historyByEventId.set(entry.event_id, entry);
  }

  const mergedById = new Map<number, LavenderEvent>();
  for (const ev of events) {
    mergedById.set(ev.id, ev);
  }
  for (const entry of history) {
    if (mergedById.has(entry.event_id)) continue;
    const synthetic = historyEntryToSyntheticEvent(entry);
    if (synthetic) {
      mergedById.set(synthetic.id, synthetic);
    }
  }

  const sortedEvents = [...mergedById.values()].sort((a, b) => a.id - b.id);
  const approvalById = new Map<string, Approval>();
  for (const apr of approvals) {
    approvalById.set(apr.id, apr);
  }

  // Pass 1: choose the canonical assistant reply/question/error event per run_id and locate
  // chronological anchor points for inline approvals.
  const bestAssistantByRun = new Map<
    string,
    { evId: number; priority: number; text: string; isError: boolean; artifacts: string[] }
  >();
  const approvalAnchorEventByApprovalId = new Map<string, number>();
  let hasThreadCreatedEvent = false;
  let hasInitialThreadMessage = false;

  for (const ev of sortedEvents) {
    const p = ev.payload ?? {};
    if (ev.kind === "threads.created") {
      hasThreadCreatedEvent = true;
    }
    if (ev.kind === "thread.message" && p.speaker !== "adapter" && readString(p.text)) {
      hasInitialThreadMessage = true;
    }
    if (ev.kind === "approvals.created" || ev.kind === "approval.reassigned") {
      const aprId = eventApprovalId(ev);
      if (aprId && approvalById.has(aprId) && !approvalAnchorEventByApprovalId.has(aprId)) {
        approvalAnchorEventByApprovalId.set(aprId, ev.id);
      }
    }
    const candidate = extractAssistantCandidate(ev, historyByEventId.get(ev.id));
    if (candidate) {
      const runKey = eventRunKey(ev);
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
  let lastUserMessage: { text: string; hadSubstantiveActivity: boolean } | null = null;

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

  if (sortedEvents.length > 0 && !hasThreadCreatedEvent && !hasInitialThreadMessage) {
    const trimmedGoal = readString(goal);
    if (trimmedGoal) {
      items.push({
        id: `user:goal:${threadId}`,
        kind: "user",
        text: trimmedGoal,
        createdAt: sortedEvents[0].created_at,
      });
      hasEmittedUserItem = true;
      lastUserMessage = { text: trimmedGoal, hadSubstantiveActivity: false };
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
        if (lastUserMessage) lastUserMessage.hadSubstantiveActivity = true;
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
        lastUserMessage = { text, hadSubstantiveActivity: false };
        continue;
      }
      continue;
    }

    if (
      ev.kind === "feedback.created"
      || ev.kind === "thread.prompt_queued"
      || ev.kind === "pi.steer"
      || ev.kind === "thread.steer"
      || ev.kind === "thread.message"
    ) {
      const text = readString(p.text);
      if (text) {
        if (ev.kind === "thread.message" && p.speaker === "adapter") {
          const prevItem = pendingSteps.length === 0 ? items[items.length - 1] : null;
          if (prevItem && prevItem.kind === "assistant" && prevItem.text === text) {
            continue;
          }
          flushWorkGroup();
          items.push({
            id: `assistant:${ev.id}`,
            kind: "assistant",
            text,
            createdAt: ev.created_at,
            isError: false,
            artifacts: [],
          });
          if (lastUserMessage) lastUserMessage.hadSubstantiveActivity = true;
          continue;
        }
        // Deduplicate back-to-back paired events (threads.created + thread.message,
        // or feedback.created + thread.message) emitted for the same user submission.
        if (
          (ev.kind === "thread.message" || ev.kind === "feedback.created")
          && lastUserMessage
          && !lastUserMessage.hadSubstantiveActivity
          && lastUserMessage.text === text
        ) {
          continue;
        }
        flushWorkGroup();
        items.push({
          id: `user:${ev.id}`,
          kind: "user",
          text,
          createdAt: ev.created_at,
        });
        hasEmittedUserItem = true;
        lastUserMessage = { text, hadSubstantiveActivity: false };
        continue;
      }
      continue;
    }

    const winner = winnerByEventId.get(ev.id);
    if (winner) {
      const prevItem = pendingSteps.length === 0 ? items[items.length - 1] : null;
      if (prevItem && prevItem.kind === "assistant" && prevItem.text === winner.text) {
        if (winner.artifacts.length > 0 && prevItem.artifacts.length === 0) {
          prevItem.artifacts = winner.artifacts;
        }
        continue;
      }
      flushWorkGroup();
      items.push({
        id: `assistant:${ev.id}`,
        kind: "assistant",
        text: winner.text,
        createdAt: ev.created_at,
        isError: winner.isError,
        artifacts: winner.artifacts,
      });
      if (lastUserMessage) lastUserMessage.hadSubstantiveActivity = true;
      continue;
    }

    // Suppress duplicate/post-winner assistant candidates for a run so they never create a
    // trailing work_group after the turn's final reply, question, or error.
    const runWinner = bestAssistantByRun.get(eventRunKey(ev));
    if (runWinner) {
      if (
        ev.id > runWinner.evId
        && (ev.kind === "result.created"
          || ev.kind === "thread.turn_summary"
          || ev.kind === "worker.report"
          || ev.kind === "run.failed")
      ) {
        continue;
      }
      if (
        ev.kind === "worker.report"
        && (p.type === "stuck" || p.type === "failed")
      ) {
        continue;
      }
    }

    if (ev.kind === "approvals.created" || ev.kind === "approval.reassigned") {
      const aprId = eventApprovalId(ev);
      if (aprId && (placedApprovalIds.has(aprId) || approvalById.has(aprId))) {
        continue;
      }
    }

    if (NON_STEP_EVENT_KINDS.has(ev.kind)) {
      continue;
    }

    const display = formatThreadEventSummary(ev);
    if (!display.title.trim()) {
      continue;
    }

    pendingSteps.push({
      id: ev.id,
      kind: ev.kind,
      title: display.title,
      detail: display.detail,
      tone: display.tone,
      createdAt: ev.created_at,
    });
    if (lastUserMessage && !SETUP_STEP_KINDS.has(ev.kind)) {
      lastUserMessage.hadSubstantiveActivity = true;
    }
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
    isEmpty: items.length === 0,
  };
}
