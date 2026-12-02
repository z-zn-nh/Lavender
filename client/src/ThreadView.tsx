import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import {
  ArrowDown,
  ArrowUp,
  FileDiff,
  GitCompare,
  MessageSquareShare,
  MoreHorizontal,
  PanelRight,
  RefreshCw,
  ShieldX,
  Square,
  X,
} from "lucide-react";
import type {
  Approval,
  FolderView,
  LavenderEvent,
  ThreadApprovalView,
  ThreadCancelResponse,
  ThreadDetail,
  ThreadDiffResponse,
  ThreadPromptResponse,
  ThreadView as ThreadViewType,
} from "./api";
import { getThreadDiff, getThreadEvents } from "./api";
import { chatDistanceFromBottom, reduceChatAutoFollow } from "./chatScroll";
import type { ChatAutoFollowState } from "./chatScroll";
import { Markdown } from "./markdown";
import { parseDiff } from "./panel";
import type { ResourceErrorInfo } from "./useWorkspace";
import { errorText } from "./workspaceModel";
import { diffChangeLabel, diffContentLabel } from "./threadDiffModel";
import { projectThreadStream } from "./threadStreamModel";
import ThreadApprovalCard from "./ThreadApprovalCard";
import { desktop } from "./WindowControls";
import {
  buildHiddenReconcileApprovals,
  createThreadEventSyncRunner,
  folderDisplayName,
  isThreadCancelled,
  mergeApprovalRecord,
  mergeThreadEvents,
  resolveThreadStatus,
  threadSteerCapabilityHint,
} from "./v5WorkspaceModel";
import type { ApprovalOwnershipHint, ApprovalSurface, ThreadEventSyncRunner } from "./v5WorkspaceModel";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Skeleton } from "@/components/ui/skeleton";
import { Bubble, BubbleContent } from "@/components/ai-elements/bubble";
import { ChainOfThoughtStep } from "@/components/ai-elements/chain-of-thought";
import { Message, MessageContent } from "@/components/ai-elements/message";
import {
  Trace,
  TraceCollapsible,
  TraceCollapsibleContent,
  TraceCollapsibleTrigger,
  TraceDescription,
  TraceLine,
  TraceTitle,
} from "@/components/ai-elements/trace";

const EMPTY_ID_SET: ReadonlySet<string> = new Set();
const EMPTY_APPROVAL_HINTS: Readonly<Record<string, ApprovalOwnershipHint>> = {};
const EMPTY_APPROVAL_MAP: ReadonlyMap<string, Approval> = new Map();
const EMPTY_DECISIONS: Record<string, string> = {};

function formatTime(iso: string): string {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toLocaleTimeString("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function stepStatusFromTone(
  tone: "neutral" | "running" | "attention" | "error" | "success",
  groupRunning: boolean,
): "complete" | "active" | "pending" | "error" {
  if (tone === "error") return "error";
  if (tone === "running" && groupRunning) return "active";
  return "complete";
}

export default function ThreadView({
  threadId,
  threadSummary,
  detail,
  folders,
  events,
  decisions,
  busyApprovalIds,
  approvalReceipts,
  approvalHints = EMPTY_APPROVAL_HINTS,
  approvalStateById = EMPTY_APPROVAL_MAP,
  approvalStateDecided = EMPTY_DECISIONS,
  suppressedPendingApprovalIds = EMPTY_ID_SET,
  detailError = null,
  connected = true,
  hasTopBanner = false,
  headerLeftInset = false,
  headerRightReserve = false,
  cancelledThreadIds = EMPTY_ID_SET,
  cancelledTaskIds = EMPTY_ID_SET,
  reconcileFailedApprovalIds = EMPTY_ID_SET,
  onRefreshApprovalState,
  onLoadDetail,
  onDecide,
  onPromptThread,
  onCancelThread,
  onAskRouter,
  onAskAboutApproval,
  onOpenThreadContext,
}: {
  threadId: string;
  threadSummary: ThreadViewType | null;
  detail: ThreadDetail | null;
  folders: FolderView[];
  events: LavenderEvent[];
  decisions: Record<string, string>;
  busyApprovalIds: Record<string, boolean>;
  approvalReceipts: Record<string, Approval | ThreadApprovalView>;
  approvalHints?: Readonly<Record<string, ApprovalOwnershipHint>>;
  approvalStateById?: ReadonlyMap<string, Approval>;
  approvalStateDecided?: Record<string, string>;
  suppressedPendingApprovalIds?: ReadonlySet<string>;
  detailError?: ResourceErrorInfo | null;
  connected?: boolean;
  hasTopBanner?: boolean;
  headerLeftInset?: boolean;
  headerRightReserve?: boolean;
  cancelledThreadIds?: ReadonlySet<string>;
  cancelledTaskIds?: ReadonlySet<string>;
  reconcileFailedApprovalIds?: ReadonlySet<string>;
  onRefreshApprovalState?: (approval: Approval) => Promise<void> | void;
  onLoadDetail: (threadId: string) => Promise<ThreadDetail | null>;
  onDecide: (
    approval: Approval,
    action: "approve" | "reject",
    options?: { surface?: ApprovalSurface },
  ) => Promise<void>;
  onPromptThread: (threadId: string, text: string) => Promise<ThreadPromptResponse>;
  onCancelThread: (threadId: string, cancelWholeThread?: boolean) => Promise<ThreadCancelResponse>;
  onAskRouter: (draftText: string) => void;
  onAskAboutApproval: (
    approval: Approval,
    context: { folderName?: string | null; threadGoal?: string | null },
  ) => void;
  onOpenThreadContext?: (opener: HTMLButtonElement) => void;
}) {
  const thread = detail ?? threadSummary;
  const matchedFolder = useMemo(
    () => (thread ? folders.find(f => f.id === thread.folder_id) ?? null : null),
    [folders, thread],
  );
  const rootPath = detail?.root_path ?? matchedFolder?.root_path ?? null;
  const folderName = rootPath ? folderDisplayName(rootPath) || rootPath : null;

  const [threadEvents, setThreadEvents] = useState<LavenderEvent[]>([]);
  const [threadDiff, setThreadDiff] = useState<ThreadDiffResponse | null>(null);
  const [diffLoading, setDiffLoading] = useState(false);
  const [diffError, setDiffError] = useState<string | null>(null);
  const [diffRetry, setDiffRetry] = useState(0);
  const [diffOpen, setDiffOpen] = useState(false);
  const diffThreadIdRef = useRef(threadId);
  diffThreadIdRef.current = threadId;

  const [eventsLoading, setEventsLoading] = useState(true);
  const [eventsError, setEventsError] = useState<string | null>(null);
  const [hasMoreEvents, setHasMoreEvents] = useState(false);
  const syncRunnerRef = useRef<ThreadEventSyncRunner | null>(null);
  const wsSyncTimerRef = useRef<number | null>(null);
  const aliveRef = useRef(true);
  const activeThreadIdRef = useRef(threadId);
  activeThreadIdRef.current = threadId;
  const prevConnectedRef = useRef(connected);

  const [promptDraft, setPromptDraft] = useState("");
  const [promptBusy, setPromptBusy] = useState(false);
  const [promptFeedback, setPromptFeedback] = useState<string | null>(null);
  const [promptError, setPromptError] = useState<string | null>(null);

  const [cancelBusy, setCancelBusy] = useState<"run" | "thread" | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const stickySeenIdsRef = useRef<Set<string>>(new Set());
  const requestedApprovalDetailIdsRef = useRef<Set<string>>(new Set());
  const isComposingRef = useRef(false);

  const scrollRef = useRef<HTMLDivElement | null>(null);
  const contentRef = useRef<HTMLDivElement | null>(null);
  const moreButtonRef = useRef<HTMLButtonElement | null>(null);
  const autoFollowRef = useRef<ChatAutoFollowState>({
    autoFollow: true,
    showScrollToBottom: false,
  });
  const [showScrollToBottom, setShowScrollToBottom] = useState(false);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
      syncRunnerRef.current?.dispose();
      syncRunnerRef.current = null;
      if (wsSyncTimerRef.current !== null) {
        window.clearTimeout(wsSyncTimerRef.current);
        wsSyncTimerRef.current = null;
      }
    };
  }, []);

  const fetchEvents = useCallback(async (mode: "full" | "incremental" = "full") => {
    const runner = syncRunnerRef.current;
    if (!runner) return;
    await runner.trigger(mode);
  }, []);

  useEffect(() => {
    if (wsSyncTimerRef.current !== null) {
      window.clearTimeout(wsSyncTimerRef.current);
      wsSyncTimerRef.current = null;
    }
    activeThreadIdRef.current = threadId;
    stickySeenIdsRef.current = new Set();
    requestedApprovalDetailIdsRef.current = new Set();
    autoFollowRef.current = { autoFollow: true, showScrollToBottom: false };
    setShowScrollToBottom(false);
    setDiffOpen(false);
    setThreadEvents([]);
    setHasMoreEvents(false);
    setEventsError(null);
    setPromptBusy(false);
    setCancelBusy(null);
    setPromptFeedback(null);
    setPromptError(null);
    setActionError(null);

    const requestThreadId = threadId;
    const runner = createThreadEventSyncRunner({
      fetchPage: (after, limit, signal) => getThreadEvents(requestThreadId, after, limit, signal),
      pageSize: 500,
      maxPages: 20,
      maxQueuedRetries: 2,
      retryDelayMs: 150,
      onReplaceEvents: (nextEvents) => {
        if (!aliveRef.current || activeThreadIdRef.current !== requestThreadId) return;
        setThreadEvents(nextEvents);
      },
      onAppendEvents: (pageEvents) => {
        if (!aliveRef.current || activeThreadIdRef.current !== requestThreadId) return;
        setThreadEvents(current => mergeThreadEvents(current, pageEvents));
      },
      onHasMoreChange: (nextHasMore) => {
        if (!aliveRef.current || activeThreadIdRef.current !== requestThreadId) return;
        setHasMoreEvents(nextHasMore);
      },
      onLoadingChange: (nextLoading) => {
        if (!aliveRef.current || activeThreadIdRef.current !== requestThreadId) return;
        setEventsLoading(nextLoading);
      },
      onErrorChange: (exc) => {
        if (!aliveRef.current || activeThreadIdRef.current !== requestThreadId) return;
        setEventsError(exc ? errorText(exc) : null);
      },
    });
    syncRunnerRef.current = runner;
    void onLoadDetail(requestThreadId).catch(() => {});
    void runner.trigger("full");

    return () => {
      runner.dispose();
      if (syncRunnerRef.current === runner) {
        syncRunnerRef.current = null;
      }
      if (wsSyncTimerRef.current !== null) {
        window.clearTimeout(wsSyncTimerRef.current);
        wsSyncTimerRef.current = null;
      }
    };
  }, [onLoadDetail, threadId]);

  useEffect(() => {
    if (!thread) return;
    const controller = new AbortController();
    const activeId = threadId;
    setThreadDiff(null);
    setDiffError(null);
    setDiffLoading(true);
    void getThreadDiff(activeId, controller.signal).then(result => {
      if (!controller.signal.aborted && diffThreadIdRef.current === activeId) setThreadDiff(result);
    }).catch(() => {
      if (!controller.signal.aborted && diffThreadIdRef.current === activeId) setDiffError("无法读取线程差异。");
    }).finally(() => {
      if (!controller.signal.aborted && diffThreadIdRef.current === activeId) setDiffLoading(false);
    });
    return () => controller.abort();
  }, [threadId, detail?.directory_mode, detail?.has_session, thread?.latest_run?.id, diffRetry]);

  // Reconcile missed events when WS connection drops and reconnects.
  useEffect(() => {
    const wasConnected = prevConnectedRef.current;
    prevConnectedRef.current = connected;
    if (!wasConnected && connected) {
      void fetchEvents("incremental");
      void onLoadDetail(threadId).catch(() => {});
    }
  }, [connected, fetchEvents, onLoadDetail, threadId]);

  // React strictly to live WS events belonging to THIS thread (never trigger from unrelated threads).
  const latestRelevantWsId = useMemo(() => {
    const knownRunIds = new Set<string>();
    const knownApprovalIds = new Set<string>();
    if (thread?.latest_run?.id) knownRunIds.add(thread.latest_run.id);
    if (detail) {
      for (const apr of detail.approvals) {
        knownApprovalIds.add(apr.id);
      }
    }
    for (const apr of approvalStateById.values()) {
      if (apr.thread_id === threadId || (thread?.task_id && apr.task_id === thread.task_id)) {
        knownApprovalIds.add(apr.id);
      }
    }
    for (const ev of threadEvents) {
      if (typeof ev.payload.run_id === "string") knownRunIds.add(ev.payload.run_id);
      if (ev.kind === "runs.created" && typeof ev.payload.id === "string") {
        knownRunIds.add(ev.payload.id);
      }
      if (
        (ev.kind === "approvals.created" || ev.kind === "approval.reassigned" || ev.kind === "approval.decided")
        && (typeof ev.payload.id === "string" || typeof ev.payload.approval_id === "string")
      ) {
        knownApprovalIds.add(
          typeof ev.payload.id === "string" ? ev.payload.id : String(ev.payload.approval_id),
        );
      }
    }
    let maxId = 0;
    for (const ev of events) {
      const p = ev.payload;
      if (typeof p.thread_id === "string" && p.thread_id !== threadId) {
        continue;
      }
      if (
        thread?.task_id
        && typeof p.task_id === "string"
        && p.task_id !== thread.task_id
        && p.thread_id !== threadId
      ) {
        continue;
      }
      const matchesThread =
        p.thread_id === threadId
        || ((ev.kind === "thread.cancelled" || ev.kind === "threads.updated" || ev.kind === "threads.created")
          && p.id === threadId)
        || Boolean(thread?.task_id && p.task_id === thread.task_id)
        || Boolean(
          thread?.task_id
          && (ev.kind === "tasks.created" || ev.kind === "task.updated" || ev.kind === "task.cancelled")
          && p.id === thread.task_id,
        )
        || (typeof p.run_id === "string" && knownRunIds.has(p.run_id))
        || (typeof p.id === "string" && knownApprovalIds.has(p.id))
        || (typeof p.approval_id === "string" && knownApprovalIds.has(p.approval_id));
      if (matchesThread && ev.id > maxId) {
        maxId = ev.id;
      }
    }
    return maxId;
  }, [approvalStateById, detail, events, thread?.latest_run?.id, thread?.task_id, threadEvents, threadId]);

  const lastHandledWsIdRef = useRef(0);
  useEffect(() => {
    lastHandledWsIdRef.current = 0;
  }, [threadId]);

  useEffect(() => {
    if (latestRelevantWsId <= lastHandledWsIdRef.current) return;
    lastHandledWsIdRef.current = latestRelevantWsId;
    if (wsSyncTimerRef.current !== null) {
      window.clearTimeout(wsSyncTimerRef.current);
    }
    wsSyncTimerRef.current = window.setTimeout(() => {
      wsSyncTimerRef.current = null;
      void fetchEvents("incremental");
      void onLoadDetail(threadId).catch(() => {});
    }, 150);
  }, [fetchEvents, latestRelevantWsId, onLoadDetail, threadId]);

  // Merge all known approvals for this thread (unified approvalState, detail, timeline events, receipt cache).
  const threadApprovals = useMemo(() => {
    const byId = new Map<string, Approval>();
    if (detail) {
      for (const raw of detail.approvals) {
        // When detail refresh failed, skip stale pending records (terminal receipts stay safe).
        if (detailError && raw.status !== "approved" && raw.status !== "denied") {
          continue;
        }
        const merged = mergeApprovalRecord(byId.get(raw.id), raw, detail);
        if (merged) byId.set(merged.id, merged);
      }
    }
    for (const apr of approvalStateById.values()) {
      const matches =
        apr.thread_id === threadId
        || (thread?.task_id && apr.task_id === thread.task_id)
        || byId.has(apr.id);
      if (!matches) continue;
      const merged = mergeApprovalRecord(byId.get(apr.id), apr, thread ?? undefined);
      if (merged) byId.set(merged.id, merged);
    }
    for (const ev of [...threadEvents, ...events]) {
      if (!["approvals.created", "approval.reassigned", "approval.decided"].includes(ev.kind)) {
        continue;
      }
      const p = ev.payload;
      const matches =
        p.thread_id === threadId
        || (thread?.task_id && p.task_id === thread.task_id)
        || (typeof p.id === "string" && byId.has(p.id))
        || (typeof p.approval_id === "string" && byId.has(p.approval_id));
      if (!matches) continue;
      const approvalId =
        typeof p.id === "string"
          ? p.id
          : typeof p.approval_id === "string"
            ? p.approval_id
            : "";
      if (!approvalId) continue;
      const merged = mergeApprovalRecord(byId.get(approvalId), p, thread ?? undefined);
      if (merged) byId.set(merged.id, merged);
    }
    for (const receipt of Object.values(approvalReceipts)) {
      const matches =
        receipt.thread_id === threadId
        || (thread?.task_id && receipt.task_id === thread.task_id)
        || byId.has(receipt.id);
      if (!matches) continue;
      const merged = mergeApprovalRecord(byId.get(receipt.id), receipt, thread ?? undefined);
      if (merged) byId.set(merged.id, merged);
    }
    return [...byId.values()].sort((a, b) => b.created_at.localeCompare(a.created_at));
  }, [approvalReceipts, approvalStateById, detail, detailError, events, thread, threadEvents, threadId]);

  const confirmedDetailPendingIds = useMemo(() => {
    const ids = new Set<string>();
    if (!detail || detailError || detail.status === "cancelled") {
      return ids;
    }
    if (threadSummary && threadSummary.pending_approvals === 0) {
      return ids;
    }
    for (const apr of detail.approvals) {
      if (apr.status === "pending") {
        ids.add(apr.id);
      }
    }
    return ids;
  }, [detail, detailError, threadSummary]);

  // If threadEvents exposes an approval not yet reflected in ThreadDetail, trigger a one-shot
  // authoritative detail refresh instead of rendering unconfirmed pending buttons.
  useEffect(() => {
    const detailKnownIds = new Set(detail?.approvals.map(a => a.id) ?? []);
    let needsRefresh = false;
    for (const item of threadApprovals) {
      const effectiveStatus = decisions[item.id] ?? approvalStateDecided[item.id] ?? item.status;
      if (effectiveStatus !== "pending") continue;
      if (!detailKnownIds.has(item.id) && !requestedApprovalDetailIdsRef.current.has(item.id)) {
        requestedApprovalDetailIdsRef.current.add(item.id);
        needsRefresh = true;
      }
    }
    if (needsRefresh) {
      void onLoadDetail(threadId).catch(() => {});
    }
  }, [approvalStateDecided, decisions, detail, onLoadDetail, threadApprovals, threadId]);

  // Sticky approvals include: pending approvals authoritatively confirmed by a fresh ThreadDetail
  // (never unconfirmed threadEvents-only records), any approval seen pending during this visit
  // (once decided), any approval present in approvalReceipts, plus the latest decided approval
  // from the current generation.
  const stickyApprovals = useMemo(() => {
    const currentGen = thread?.generation;
    let latestDecidedId: string | null = null;
    for (const item of threadApprovals) {
      const effectiveStatus = decisions[item.id] ?? approvalStateDecided[item.id] ?? item.status;
      if (effectiveStatus === "pending") {
        if (suppressedPendingApprovalIds.has(item.id) || !confirmedDetailPendingIds.has(item.id)) {
          continue;
        }
        stickySeenIdsRef.current.add(item.id);
      } else if (
        latestDecidedId === null
        && (currentGen === undefined || item.generation === undefined || item.generation === currentGen)
      ) {
        latestDecidedId = item.id;
      }
    }
    return threadApprovals.filter((item) => {
      const effectiveStatus = decisions[item.id] ?? approvalStateDecided[item.id] ?? item.status;
      if (effectiveStatus === "pending") {
        return !suppressedPendingApprovalIds.has(item.id) && confirmedDetailPendingIds.has(item.id);
      }
      if (stickySeenIdsRef.current.has(item.id)) return true;
      if (approvalReceipts[item.id]) return true;
      if (latestDecidedId === item.id) return true;
      return false;
    });
  }, [approvalReceipts, approvalStateDecided, confirmedDetailPendingIds, decisions, suppressedPendingApprovalIds, thread?.generation, threadApprovals]);

  const hiddenReconcileApprovals = useMemo(() => {
    const mergedById = new Map<string, Approval>(approvalStateById);
    for (const item of threadApprovals) {
      if (!mergedById.has(item.id)) mergedById.set(item.id, item);
    }
    return buildHiddenReconcileApprovals({
      reconcileFailedIds: reconcileFailedApprovalIds,
      visibleApprovalIds: new Set(stickyApprovals.map((item) => item.id)),
      approvalById: mergedById,
      approvalHints,
      decided: { ...approvalStateDecided, ...decisions },
      threadId,
    });
  }, [
    approvalHints,
    approvalStateById,
    approvalStateDecided,
    decisions,
    reconcileFailedApprovalIds,
    stickyApprovals,
    threadApprovals,
    threadId,
  ]);

  const handleRefreshHiddenReconcileApprovals = useCallback(async () => {
    if (!onRefreshApprovalState || hiddenReconcileApprovals.length === 0) return;
    setActionError(null);
    let firstError: string | null = null;
    for (const apr of hiddenReconcileApprovals) {
      try {
        await onRefreshApprovalState(apr);
      } catch (exc) {
        if (!firstError) firstError = errorText(exc);
      }
    }
    if (firstError) setActionError(firstError);
  }, [hiddenReconcileApprovals, onRefreshApprovalState]);

  const cancelledByEvents = useMemo(() => {
    const knownTaskId = thread?.task_id ?? null;
    for (const ev of [...threadEvents, ...events]) {
      const p = ev.payload;
      if (
        ev.kind === "thread.cancelled"
        && (p.thread_id === threadId || p.id === threadId)
      ) {
        return true;
      }
      if (
        (ev.kind === "threads.updated" || ev.kind === "threads.created")
        && (p.id === threadId || p.thread_id === threadId)
        && p.status === "cancelled"
      ) {
        return true;
      }
      if (
        (ev.kind === "task.cancelled" || ev.kind === "task.updated")
        && (p.thread_id === threadId
          || (knownTaskId && (p.id === knownTaskId || p.task_id === knownTaskId)))
        && (ev.kind === "task.cancelled" || p.status === "cancelled")
      ) {
        return true;
      }
    }
    return false;
  }, [events, thread?.task_id, threadEvents, threadId]);

  const isCancelled = Boolean(
    threadSummary?.status === "cancelled"
    || detail?.status === "cancelled"
    || isThreadCancelled(threadId, thread?.task_id, cancelledThreadIds, cancelledTaskIds)
    || cancelledByEvents,
  );

  const effectiveThreadForStatus = thread
    ? (isCancelled && thread.status !== "cancelled" ? { ...thread, status: "cancelled" as const, active: false } : thread)
    : null;
  const resolvedStatus = effectiveThreadForStatus ? resolveThreadStatus(effectiveThreadForStatus) : null;
  const statusKind = resolvedStatus?.kind ?? "idle";
  const statusLabel = resolvedStatus?.label ?? "读取中";
  const steerHint = threadSteerCapabilityHint(
    detail ?? (effectiveThreadForStatus ? { ...effectiveThreadForStatus, capabilities: null } : null),
  );
  const isBusyRun = Boolean(
    !isCancelled
    && effectiveThreadForStatus
    && !(effectiveThreadForStatus.latest_run?.status === "failed" && !effectiveThreadForStatus.active)
    && (effectiveThreadForStatus.active
      || effectiveThreadForStatus.status === "running"
      || effectiveThreadForStatus.latest_run?.status === "running"
      || effectiveThreadForStatus.latest_run?.status === "pending"),
  );

  const stream = useMemo(
    () =>
      projectThreadStream({
        threadId,
        goal: thread?.goal ?? null,
        isRunning: isBusyRun,
        events: threadEvents,
        approvals: stickyApprovals,
        threadDiff,
      }),
    [isBusyRun, stickyApprovals, thread?.goal, threadDiff, threadEvents, threadId],
  );

  const updateScrollFollow = useCallback((reason: "send" | "content" | "resize" | "scroll" | "jump") => {
    const el = scrollRef.current;
    if (!el) return;
    const next = reduceChatAutoFollow(
      autoFollowRef.current,
      {
        scrollTop: el.scrollTop,
        scrollHeight: el.scrollHeight,
        clientHeight: el.clientHeight,
      },
      reason,
    );
    autoFollowRef.current = next;
    setShowScrollToBottom(next.showScrollToBottom);
  }, []);

  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (autoFollowRef.current.autoFollow && chatDistanceFromBottom({
      scrollTop: el.scrollTop,
      scrollHeight: el.scrollHeight,
      clientHeight: el.clientHeight,
    }) > 0) {
      el.scrollTop = el.scrollHeight;
    }
    updateScrollFollow("content");
  }, [stream.items, stream.diffStats.fileCount, eventsLoading, updateScrollFollow]);

  useEffect(() => {
    const contentEl = contentRef.current;
    if (!contentEl || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      const el = scrollRef.current;
      if (!el) return;
      if (autoFollowRef.current.autoFollow) {
        el.scrollTop = el.scrollHeight;
      }
      updateScrollFollow("resize");
    });
    observer.observe(contentEl);
    return () => observer.disconnect();
  }, [updateScrollFollow]);

  const snapToBottom = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    autoFollowRef.current = { autoFollow: true, showScrollToBottom: false };
    setShowScrollToBottom(false);
    el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
  }, []);

  async function submitPrompt(event?: FormEvent) {
    event?.preventDefault();
    const requestThreadId = threadId;
    const trimmed = promptDraft.trim();
    if (!trimmed || promptBusy || isCancelled) return;
    setPromptBusy(true);
    setPromptError(null);
    setPromptFeedback(null);
    autoFollowRef.current = { autoFollow: true, showScrollToBottom: false };
    setShowScrollToBottom(false);
    try {
      const res = await onPromptThread(requestThreadId, trimmed);
      if (!aliveRef.current || activeThreadIdRef.current !== requestThreadId) return;
      setPromptDraft("");
      setPromptFeedback(
        res.mode === "queued_steer"
          ? "已提交追问（queued_steer），将在当前轮次合适时机衔接。"
          : "已排队下一轮执行（queued_run）。",
      );
      void fetchEvents("incremental");
    } catch (exc) {
      if (!aliveRef.current || activeThreadIdRef.current !== requestThreadId) return;
      setPromptError(errorText(exc));
    } finally {
      if (aliveRef.current && activeThreadIdRef.current === requestThreadId) {
        setPromptBusy(false);
      }
    }
  }

  function handleComposerKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (isComposingRef.current || event.nativeEvent.isComposing || event.keyCode === 229) {
      return;
    }
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void submitPrompt();
    }
  }

  async function handleStopRun() {
    const requestThreadId = threadId;
    if (cancelBusy || !isBusyRun) return;
    setCancelBusy("run");
    setActionError(null);
    try {
      const res = await onCancelThread(requestThreadId, false);
      if (!aliveRef.current || activeThreadIdRef.current !== requestThreadId) return;
      setPromptFeedback(res.cancelled ? "已请求停止本轮执行。" : "当前没有正在运行的轮次。");
      void fetchEvents("incremental");
    } catch (exc) {
      if (!aliveRef.current || activeThreadIdRef.current !== requestThreadId) return;
      setActionError(errorText(exc));
    } finally {
      if (aliveRef.current && activeThreadIdRef.current === requestThreadId) {
        setCancelBusy(null);
      }
    }
  }

  async function handleCancelThread() {
    const requestThreadId = threadId;
    if (cancelBusy || isCancelled) return;
    if (!window.confirm("确定取消整个线程吗？取消后未执行的审批将失效，且无法继续发送指令。")) {
      return;
    }
    setCancelBusy("thread");
    setActionError(null);
    try {
      await onCancelThread(requestThreadId, true);
      if (!aliveRef.current || activeThreadIdRef.current !== requestThreadId) return;
      setPromptFeedback("线程已取消。");
      void fetchEvents("incremental");
    } catch (exc) {
      if (!aliveRef.current || activeThreadIdRef.current !== requestThreadId) return;
      setActionError(errorText(exc));
    } finally {
      if (aliveRef.current && activeThreadIdRef.current === requestThreadId) {
        setCancelBusy(null);
      }
    }
  }

  const isMultiline = promptDraft.includes("\n") || promptDraft.length > 64;

  return (
    <section
      aria-label="线程视图"
      className="view-enter flex min-h-0 min-w-0 flex-1 flex-col"
    >
      <header className="flex shrink-0 items-center justify-between gap-3 border-b border-border bg-background min-h-12">
        <div
          className={`flex min-w-0 flex-1 items-center justify-between gap-3 py-2 transition-[padding] duration-200 ease-out ${!hasTopBanner && headerLeftInset ? "pl-12" : "pl-4"} ${!hasTopBanner && headerRightReserve ? "pr-36" : "pr-4"}`}
        >
          <div className="flex min-w-0 shrink items-center gap-2">
            <h1 className="min-w-0 truncate text-sm font-semibold text-foreground">
              {thread?.goal ?? threadId}
            </h1>
            {folderName && (
              <Badge variant="secondary" className="shrink-0">
                {folderName}
              </Badge>
            )}
            <Badge
              variant={
                statusKind === "error"
                  ? "destructive"
                  : statusKind === "waiting"
                    ? "outline"
                    : statusKind === "running"
                      ? "default"
                      : "secondary"
              }
              className="shrink-0"
            >
              {statusLabel}
            </Badge>
          </div>

          <div
            className="h-8 min-w-3 flex-1"
            data-tauri-drag-region={(desktop && !hasTopBanner) || undefined}
            aria-hidden="true"
          />

          <div className="flex shrink-0 items-center gap-1.5">
            {isBusyRun && !isCancelled && (
              <Button
                type="button"
                variant="outline"
                size="xs"
                disabled={cancelBusy !== null}
                onClick={() => void handleStopRun()}
              >
                <Square className="size-3.5" strokeWidth={1.75} />
                <span>{cancelBusy === "run" ? "停止中…" : "停止"}</span>
              </Button>
            )}
            <Button
              type="button"
              variant={diffOpen ? "secondary" : "outline"}
              size="xs"
              aria-pressed={diffOpen}
              onClick={() => setDiffOpen(value => !value)}
            >
              <GitCompare className="size-3.5" strokeWidth={1.75} />
              <span>查看差异</span>
              {stream.diffStats.fileCount > 0 && (
                <span className="tabular-nums text-muted-foreground">
                  {stream.diffStats.fileCount}
                </span>
              )}
            </Button>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button
                  ref={moreButtonRef}
                  type="button"
                  variant="ghost"
                  size="icon-xs"
                  aria-label="更多操作"
                >
                  <MoreHorizontal className="size-4" strokeWidth={1.75} />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem
                  onSelect={() => {
                    void onLoadDetail(threadId).catch(() => {});
                    void fetchEvents(threadEvents.length > 0 ? "incremental" : "full");
                  }}
                >
                  <RefreshCw className="size-4" strokeWidth={1.75} />
                  <span>刷新</span>
                </DropdownMenuItem>
                {onOpenThreadContext && (
                  <DropdownMenuItem
                    onSelect={() => {
                      if (moreButtonRef.current) {
                        onOpenThreadContext(moreButtonRef.current);
                      }
                    }}
                  >
                    <PanelRight className="size-4" strokeWidth={1.75} />
                    <span>查看线程状态</span>
                  </DropdownMenuItem>
                )}
                <DropdownMenuItem
                  onSelect={() =>
                    onAskRouter(
                      `关于线程「${thread?.goal ?? threadId}」（thread_id: ${threadId}${folderName ? `，文件夹：${folderName}` : ""}）：`,
                    )
                  }
                >
                  <MessageSquareShare className="size-4" strokeWidth={1.75} />
                  <span>在主聊与 R 讨论</span>
                </DropdownMenuItem>
                {thread && !isCancelled && (
                  <>
                    <DropdownMenuSeparator />
                    <DropdownMenuItem
                      variant="destructive"
                      disabled={cancelBusy !== null}
                      onSelect={() => void handleCancelThread()}
                    >
                      <ShieldX className="size-4" strokeWidth={1.75} />
                      <span>{cancelBusy === "thread" ? "取消中…" : "取消线程"}</span>
                    </DropdownMenuItem>
                  </>
                )}
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </div>
      </header>

      <div className="flex min-h-0 flex-1 flex-col overflow-hidden lg:flex-row">
        <div className="relative flex min-h-0 min-w-0 flex-1 flex-col">
          {(detailError || (hiddenReconcileApprovals.length > 0 && onRefreshApprovalState) || actionError || eventsError) && (
            <div className="mx-auto flex w-full max-w-[760px] shrink-0 flex-col gap-2 px-4 pt-3">
              {detailError && (
                <Alert variant="destructive">
                  <AlertDescription className="flex items-center justify-between gap-2 text-xs">
                    <span className="min-w-0 truncate">{detailError.message}</span>
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      onClick={() => void onLoadDetail(threadId).catch(() => {})}
                      className="shrink-0"
                    >
                      重试
                    </Button>
                  </AlertDescription>
                </Alert>
              )}

              {hiddenReconcileApprovals.length > 0 && onRefreshApprovalState && (
                <Alert variant="destructive">
                  <AlertDescription className="flex items-center justify-between gap-2 text-xs">
                    <span className="min-w-0 truncate">
                      有 {hiddenReconcileApprovals.length} 项审批状态同步失败，请刷新确认
                    </span>
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      onClick={() => void handleRefreshHiddenReconcileApprovals()}
                      className="shrink-0"
                    >
                      刷新状态
                    </Button>
                  </AlertDescription>
                </Alert>
              )}

              {actionError && (
                <Alert variant="destructive">
                  <AlertDescription className="text-xs">
                    {actionError}
                  </AlertDescription>
                </Alert>
              )}

              {eventsError && (
                <Alert variant="destructive">
                  <AlertDescription className="flex items-center justify-between gap-2 text-xs">
                    <span className="min-w-0 truncate">{eventsError}</span>
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      onClick={() => void fetchEvents(threadEvents.length > 0 ? "incremental" : "full")}
                      className="shrink-0"
                    >
                      重试
                    </Button>
                  </AlertDescription>
                </Alert>
              )}
            </div>
          )}

          <div
            ref={scrollRef}
            onScroll={() => updateScrollFollow("scroll")}
            className="min-h-0 flex-1 overflow-y-auto px-4 py-4"
          >
            <div ref={contentRef} className="mx-auto flex min-h-full w-full max-w-[760px] flex-col gap-4">
              {hasMoreEvents && (
                <Alert role="status">
                  <AlertDescription className="flex items-center justify-between gap-2 text-xs">
                    <span>已加载 {threadEvents.length} 条记录，还有后续记录未加载。</span>
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      disabled={eventsLoading}
                      onClick={() => void fetchEvents("incremental")}
                      className="shrink-0"
                    >
                      {eventsLoading ? "加载中…" : "继续加载"}
                    </Button>
                  </AlertDescription>
                </Alert>
              )}

              {stream.isEmpty ? (
                <div className="flex flex-1 items-center justify-center py-12">
                  <p className="text-sm text-muted-foreground">
                    {eventsLoading ? "正在读取线程记录…" : "在下方输入开始"}
                  </p>
                </div>
              ) : (
                <>
                  {stream.items.map((item) => {
                    if (item.kind === "user") {
                      return (
                        <Message key={item.id} align="end">
                          <MessageContent>
                            <Bubble
                              variant="muted"
                              align="end"
                              className="max-w-[72%] min-w-0 *:data-[slot=bubble-content]:bg-bubble-user"
                            >
                              <BubbleContent>
                                <p className="whitespace-pre-wrap break-words text-sm text-foreground">
                                  {item.text}
                                </p>
                              </BubbleContent>
                            </Bubble>
                          </MessageContent>
                        </Message>
                      );
                    }

                    if (item.kind === "assistant") {
                      if (item.isError) {
                        return (
                          <Alert key={item.id} variant="destructive">
                            <AlertDescription className="whitespace-pre-wrap break-words text-sm">
                              {item.text}
                            </AlertDescription>
                          </Alert>
                        );
                      }
                      return (
                        <div key={item.id} className="flex min-w-0 flex-col gap-2">
                          <div className="min-w-0 text-sm leading-relaxed text-foreground">
                            <Markdown text={item.text} />
                          </div>
                          {item.artifacts.length > 0 && (
                            <div className="flex flex-wrap gap-1.5">
                              {item.artifacts.map((artifact) => (
                                <Badge key={artifact} variant="outline" className="font-mono">
                                  {artifact}
                                </Badge>
                              ))}
                            </div>
                          )}
                        </div>
                      );
                    }

                    if (item.kind === "work_group") {
                      return (
                        <Trace key={item.id}>
                          <TraceCollapsible>
                            <TraceCollapsibleTrigger>
                              <TraceLine
                                status={item.isRunning ? "running" : undefined}
                              >
                                <TraceTitle>工作记录</TraceTitle>
                                <TraceDescription>{item.steps.length} 步</TraceDescription>
                              </TraceLine>
                            </TraceCollapsibleTrigger>
                            <TraceCollapsibleContent>
                              <div className="flex flex-col gap-2 py-1">
                                {item.steps.map((step) => (
                                  <ChainOfThoughtStep
                                    key={step.id}
                                    status={stepStatusFromTone(step.tone, item.isRunning)}
                                    label={
                                      <div className="flex flex-wrap items-baseline justify-between gap-2">
                                        <span
                                          className={`text-xs font-semibold ${step.tone === "error" ? "text-destructive" : "text-foreground"}`}
                                        >
                                          {step.title}
                                        </span>
                                        <div className="flex shrink-0 items-center gap-2 text-xs text-muted-foreground">
                                          <span className="font-mono">{step.kind}</span>
                                          <time dateTime={step.createdAt} className="tabular-nums">
                                            {formatTime(step.createdAt)}
                                          </time>
                                        </div>
                                      </div>
                                    }
                                    description={
                                      step.detail ? (
                                        <p
                                          className={`whitespace-pre-wrap break-words text-xs ${step.tone === "error" ? "text-destructive" : "text-muted-foreground"}`}
                                        >
                                          {step.detail}
                                        </p>
                                      ) : undefined
                                    }
                                  />
                                ))}
                              </div>
                            </TraceCollapsibleContent>
                          </TraceCollapsible>
                        </Trace>
                      );
                    }

                    return (
                      <ThreadApprovalCard
                        key={item.id}
                        approval={item.approval}
                        surface="thread"
                        folderName={folderName}
                        threadGoal={thread?.goal ?? null}
                        threadCancelled={isCancelled}
                        busy={Boolean(busyApprovalIds[item.approval.id])}
                        reconcileFailed={Boolean(reconcileFailedApprovalIds.has(item.approval.id))}
                        receipt={approvalReceipts[item.approval.id] ?? null}
                        optimisticDecision={decisions[item.approval.id] ?? approvalStateDecided[item.approval.id] ?? null}
                        onDecide={(apr, act, surface) => onDecide(apr, act, { surface })}
                        onRefreshState={onRefreshApprovalState}
                        onAskRouter={onAskAboutApproval}
                      />
                    );
                  })}

                  {(stream.diffStats.fileCount > 0 || diffLoading || diffError) && (
                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      {stream.diffStats.fileCount > 0 && (
                        <Button
                          type="button"
                          variant={diffOpen ? "secondary" : "outline"}
                          size="sm"
                          onClick={() => setDiffOpen(value => !value)}
                        >
                          <FileDiff className="size-4" strokeWidth={1.75} />
                          <span>{stream.diffStats.fileCount} 个文件</span>
                          <span className="tabular-nums text-xs text-foreground">
                            +{stream.diffStats.additions}
                          </span>
                          <span className="tabular-nums text-xs text-destructive">
                            -{stream.diffStats.deletions}
                          </span>
                        </Button>
                      )}
                      {diffLoading && !threadDiff && (
                        <span role="status" className="text-xs text-muted-foreground">
                          正在检查文件变更…
                        </span>
                      )}
                    </div>
                  )}
                </>
              )}
            </div>
          </div>

          {showScrollToBottom && (
            <div className="pointer-events-none flex justify-center pb-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                aria-label="回到底部"
                onClick={snapToBottom}
                className="pointer-events-auto"
              >
                <ArrowDown className="size-3.5" aria-hidden="true" />
                <span>回到底部</span>
              </Button>
            </div>
          )}

          <div className="shrink-0 bg-background px-4 pb-4 pt-2">
            <div className="mx-auto flex w-full max-w-[760px] flex-col gap-2">
              {isCancelled && (
                <p role="status" className="text-xs text-muted-foreground">
                  线程已取消，无法继续发送指令。
                </p>
              )}
              {promptFeedback && (
                <p role="status" className="text-xs text-muted-foreground">
                  {promptFeedback}
                </p>
              )}
              {promptError && (
                <Alert variant="destructive">
                  <AlertDescription className="text-xs">
                    {promptError}
                  </AlertDescription>
                </Alert>
              )}

              <form
                data-multiline={isMultiline ? "true" : "false"}
                onSubmit={(event) => void submitPrompt(event)}
                className={`composer flex min-h-12 gap-1.5 ${isMultiline ? "items-end" : "items-center"}`}
              >
                <textarea
                  rows={1}
                  value={promptDraft}
                  disabled={promptBusy || isCancelled}
                  onChange={(event) => setPromptDraft(event.currentTarget.value)}
                  onCompositionStart={() => {
                    isComposingRef.current = true;
                  }}
                  onCompositionEnd={() => {
                    isComposingRef.current = false;
                  }}
                  onKeyDown={handleComposerKeyDown}
                  placeholder={
                    isCancelled
                      ? "线程已取消"
                      : isBusyRun
                        ? "运行中，新消息会排到下一轮"
                        : "继续向线程发送指令…（Enter 发送，Shift+Enter 换行）"
                  }
                  aria-label="向线程发送指令"
                  className="field-sizing-content min-h-8 max-h-40 flex-1 resize-none bg-transparent px-2 py-1 text-sm leading-6 text-foreground outline-none placeholder:text-muted-foreground disabled:opacity-60"
                />
                <Button
                  type="submit"
                  size="icon-sm"
                  disabled={promptBusy || isCancelled || !promptDraft.trim()}
                  aria-label={promptBusy ? "发送中…" : steerHint.submitLabel}
                  className="shrink-0"
                >
                  <ArrowUp className="size-4" strokeWidth={2} />
                </Button>
              </form>
            </div>
          </div>
        </div>

        {diffOpen && (
          <aside
            aria-label="文件差异面板"
            className="flex h-80 w-full shrink-0 flex-col border-t border-border bg-card lg:h-auto lg:w-[400px] lg:border-l lg:border-t-0"
          >
            <div className="flex shrink-0 items-center justify-between gap-2 border-b border-border px-3 py-2">
              <div className="flex min-w-0 items-center gap-2">
                <span className="text-sm font-semibold text-foreground">文件差异</span>
                {threadDiff && (
                  <Badge variant="secondary">
                    {threadDiff.scope === "shared" ? "登记目录" : "独立 worktree"}
                  </Badge>
                )}
              </div>
              <div className="flex shrink-0 items-center gap-1.5">
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  disabled={diffLoading}
                  onClick={() => setDiffRetry(value => value + 1)}
                >
                  {diffLoading ? "读取中…" : "刷新差异"}
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-xs"
                  aria-label="关闭差异面板"
                  onClick={() => setDiffOpen(false)}
                >
                  <X className="size-4" strokeWidth={1.75} />
                </Button>
              </div>
            </div>

            <ScrollArea className="min-h-0 flex-1">
              <div className="flex flex-col gap-3 p-3">
                {diffError && (
                  <Alert variant="destructive">
                    <AlertDescription className="flex items-center justify-between gap-2 text-xs">
                      <span>{diffError}</span>
                      <Button
                        type="button"
                        variant="outline"
                        size="xs"
                        onClick={() => setDiffRetry(value => value + 1)}
                      >
                        重试
                      </Button>
                    </AlertDescription>
                  </Alert>
                )}

                {diffLoading && !threadDiff && (
                  <div className="flex flex-col gap-2">
                    <Skeleton className="h-20 w-full" />
                    <p role="status" className="text-xs text-muted-foreground">
                      正在读取有界差异…
                    </p>
                  </div>
                )}

                {threadDiff && threadDiff.state !== "ready" && !diffLoading && (
                  <Alert>
                    <AlertDescription className="text-xs">
                      {threadDiff.reason === "no_git"
                        ? "登记目录不是 Git 仓库。"
                        : threadDiff.reason === "worktree_missing"
                          ? "独立 worktree 尚未创建；等待线程首次运行。"
                          : threadDiff.reason === "no_baseline"
                            ? "线程没有可验证的 Git 基线。"
                            : "差异暂不可用。"}
                    </AlertDescription>
                  </Alert>
                )}

                {threadDiff?.state === "ready" && threadDiff.files.length === 0 && (
                  <p className="py-8 text-center text-sm text-muted-foreground">
                    当前没有文件差异。
                  </p>
                )}

                {threadDiff?.truncated && (
                  <Alert>
                    <AlertDescription className="text-xs">
                      差异已截断；部分文件或内容未显示。
                    </AlertDescription>
                  </Alert>
                )}

                {threadDiff?.files.map((file) => (
                  <Card key={file.path}>
                    <CardHeader>
                      <CardTitle className="break-all font-mono text-xs font-semibold">
                        {file.path}
                      </CardTitle>
                      <CardDescription className="text-xs">
                        {diffChangeLabel(file.change)} · {diffContentLabel(file.content)}
                      </CardDescription>
                    </CardHeader>
                    <CardContent>
                      {file.patch ? (
                        <pre className="max-h-64 overflow-auto rounded-md border border-border bg-muted p-2 font-mono text-xs leading-relaxed">
                          {parseDiff(file.patch).map((line, index) => (
                            <span
                              key={index}
                              className={
                                line.type === "add"
                                  ? "block bg-foreground/10 text-foreground"
                                  : line.type === "del"
                                    ? "block bg-destructive/10 text-destructive"
                                    : "block text-muted-foreground"
                              }
                            >
                              {line.text}
                              {"\n"}
                            </span>
                          ))}
                        </pre>
                      ) : (
                        <p className="text-xs text-muted-foreground">
                          {file.content === "binary"
                            ? "二进制文件，未读取内容。"
                            : file.content === "omitted"
                              ? "文件过大或结果已截断。"
                              : file.content === "metadata"
                                ? "文件已变更，仅显示元数据。"
                                : "未跟踪文件，不读取内容。"}
                        </p>
                      )}
                    </CardContent>
                  </Card>
                ))}
              </div>
            </ScrollArea>
          </aside>
        )}
      </div>
    </section>
  );
}
