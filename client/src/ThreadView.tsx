import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import {
  AlertCircle,
  ArrowUp,
  FolderGit2,
  MessageSquareShare,
  RefreshCw,
  ShieldX,
  Square,
} from "lucide-react";
import type {
  Approval,
  FolderView,
  LavenderEvent,
  ThreadApprovalView,
  ThreadCancelResponse,
  ThreadDetail,
  ThreadPromptResponse,
  ThreadDiffResponse,
  ThreadView as ThreadViewType,
} from "./api";
import { getThreadEvents } from "./api";
import { getThreadDiff } from "./api";
import { parseDiff } from "./panel";
import { ScrollArea } from "@/components/ui/scroll-area";
import ThreadApprovalCard from "./ThreadApprovalCard";
import { ThreadApprovalPlaceholder } from "./ThreadApprovalPlaceholder";
import type { ResourceErrorInfo } from "./useWorkspace";
import { errorText } from "./workspaceModel";
import {
  buildHiddenReconcileApprovals,
  createThreadEventSyncRunner,
  folderDisplayName,
  formatThreadEventSummary,
  isThreadCancelled,
  mergeApprovalRecord,
  mergeThreadEvents,
  threadMetaLabel,
  threadStatusKind,
  threadSteerCapabilityHint,
} from "./v5WorkspaceModel";
import type { ApprovalOwnershipHint, ApprovalSurface, ThreadEventSyncRunner } from "./v5WorkspaceModel";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Textarea } from "@/components/ui/textarea";

const EMPTY_ID_SET: ReadonlySet<string> = new Set();
const EMPTY_APPROVAL_HINTS: Readonly<Record<string, ApprovalOwnershipHint>> = {};

const THREAD_STATUS_LABELS: Record<string, string> = {
  open: "排队中",
  running: "运行中",
  waiting_user: "待确认",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
};

function formatTime(iso: string): string {
  const parsed = new Date(iso);
  if (Number.isNaN(parsed.getTime())) return iso;
  return parsed.toLocaleTimeString("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

const EMPTY_APPROVAL_MAP: ReadonlyMap<string, Approval> = new Map();
const EMPTY_DECISIONS: Record<string, string> = {};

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
  const statusKind = effectiveThreadForStatus ? threadStatusKind(effectiveThreadForStatus) : "idle";
  const metaLabel = effectiveThreadForStatus ? threadMetaLabel(effectiveThreadForStatus) : "Pi · 写";
  const statusLabel = effectiveThreadForStatus ? (THREAD_STATUS_LABELS[effectiveThreadForStatus.status] ?? effectiveThreadForStatus.status) : "读取中";
  const steerHint = threadSteerCapabilityHint(
    detail ?? (effectiveThreadForStatus ? { ...effectiveThreadForStatus, capabilities: null } : null),
  );
  const isBusyRun = Boolean(
    !isCancelled
    && effectiveThreadForStatus
    && (effectiveThreadForStatus.active
      || effectiveThreadForStatus.status === "running"
      || effectiveThreadForStatus.latest_run?.status === "running"
      || effectiveThreadForStatus.latest_run?.status === "pending"),
  );

  async function submitPrompt(event?: FormEvent) {
    event?.preventDefault();
    const requestThreadId = threadId;
    const trimmed = promptDraft.trim();
    if (!trimmed || promptBusy || isCancelled) return;
    setPromptBusy(true);
    setPromptError(null);
    setPromptFeedback(null);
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

  return (
    <section
      aria-label="线程视图"
      className={`view-enter flex min-h-0 min-w-0 flex-1 flex-col ${hasTopBanner ? "pt-2" : "pt-[var(--titlebar-h)]"}`}
    >
      <div className="min-h-0 flex-1 overflow-y-auto px-6 pb-6 pt-3">
        <div className="mx-auto flex w-full max-w-[780px] flex-col gap-4">
          <Card className="py-5">
            <CardContent className="px-5">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                    {folderName && (
                      <Badge variant="secondary">
                        <FolderGit2 className="size-3" strokeWidth={1.75} />
                        <span>{folderName}</span>
                      </Badge>
                    )}
                    <Badge variant="secondary" className="font-mono text-[11px]">
                      {metaLabel}
                    </Badge>
                    <Badge
                      variant={
                        statusKind === "error"
                          ? "destructive"
                          : statusKind === "running"
                            ? "default"
                            : statusKind === "waiting"
                              ? "outline"
                              : "secondary"
                      }
                    >
                      {statusLabel}
                    </Badge>
                    {thread && (
                      <Badge variant="outline" className="font-mono text-[11px] tabular-nums">
                        Gen {thread.generation}
                      </Badge>
                    )}
                    {detail && (
                      <span className="text-[11px] text-muted-foreground">
                        {detail.has_session ? "会话已建立" : "尚未建立会话"}
                      </span>
                    )}
                  </div>

                  <h2 className="mt-2.5 text-base font-semibold text-foreground">
                    {thread?.goal ?? threadId}
                  </h2>
                  {rootPath && (
                    <p className="mt-1 truncate font-mono text-xs text-muted-foreground">
                      {rootPath}
                    </p>
                  )}
                </div>

                <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => {
                      void onLoadDetail(threadId).catch(() => {});
                      void fetchEvents(threadEvents.length > 0 ? "incremental" : "full");
                    }}
                    className="text-muted-foreground hover:text-foreground"
                  >
                    <RefreshCw className={`size-3.5 ${eventsLoading ? "animate-spin" : ""}`} strokeWidth={1.75} />
                    <span>刷新</span>
                  </Button>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() =>
                      onAskRouter(
                        `关于线程「${thread?.goal ?? threadId}」（thread_id: ${threadId}${folderName ? `，文件夹：${folderName}` : ""}）：`,
                      )
                    }
                  >
                    <MessageSquareShare className="size-3.5" strokeWidth={1.75} />
                    <span>在主聊与 R 讨论</span>
                  </Button>
                  {isBusyRun && !isCancelled && (
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={cancelBusy !== null}
                      onClick={() => void handleStopRun()}
                    >
                      <Square className="size-3" strokeWidth={1.75} />
                      <span>{cancelBusy === "run" ? "停止中…" : "停止本轮"}</span>
                    </Button>
                  )}
                  {thread && !isCancelled && (
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      disabled={cancelBusy !== null}
                      onClick={() => void handleCancelThread()}
                      className="text-muted-foreground hover:text-destructive"
                    >
                      <ShieldX className="size-3.5" strokeWidth={1.75} />
                      <span>{cancelBusy === "thread" ? "取消中…" : "取消线程"}</span>
                    </Button>
                  )}
                </div>
              </div>

              {detailError && (
                <Alert variant="destructive" className="mt-3 flex items-center justify-between gap-2 px-3 py-2 text-xs">
                  <AlertDescription className="col-start-1 min-w-0 truncate text-xs">
                    {detailError.message}
                  </AlertDescription>
                  <Button type="button" variant="link" size="xs" onClick={() => void onLoadDetail(threadId).catch(() => {})} className="h-auto shrink-0 p-0">
                    重试
                  </Button>
                </Alert>
              )}

              {hiddenReconcileApprovals.length > 0 && onRefreshApprovalState && (
                <Alert variant="destructive" className="mt-3 flex items-center justify-between gap-2 px-3 py-2 text-xs">
                  <AlertDescription className="col-start-1 min-w-0 truncate text-xs">
                    有 {hiddenReconcileApprovals.length} 项审批状态同步失败，请刷新确认
                  </AlertDescription>
                  <Button type="button" variant="link" size="xs" onClick={() => void handleRefreshHiddenReconcileApprovals()} className="h-auto shrink-0 p-0">
                    刷新状态
                  </Button>
                </Alert>
              )}

              {actionError && (
                <Alert variant="destructive" className="mt-3 px-3 py-2 text-xs">
                  <AlertDescription className="col-start-1 text-xs">
                    {actionError}
                  </AlertDescription>
                </Alert>
              )}
            </CardContent>
          </Card>

          {thread?.id === threadId && <ThreadApprovalPlaceholder key={threadId} threadId={threadId} />}

          {stickyApprovals.length > 0 && (
            <div
              aria-label="线程待批与回执"
              className="sticky top-0 z-20 -mx-1 flex flex-col gap-2 rounded-xl bg-background/92 px-1 py-1.5 backdrop-blur-md"
            >
              {stickyApprovals.map((approval) => (
                <ThreadApprovalCard
                  key={approval.id}
                  approval={approval}
                  surface="thread"
                  folderName={folderName}
                  threadGoal={thread?.goal ?? null}
                  threadCancelled={isCancelled}
                  busy={Boolean(busyApprovalIds[approval.id])}
                  reconcileFailed={Boolean(reconcileFailedApprovalIds.has(approval.id))}
                  receipt={approvalReceipts[approval.id] ?? null}
                  optimisticDecision={decisions[approval.id] ?? approvalStateDecided[approval.id] ?? null}
                  onDecide={(apr, act, surface) => onDecide(apr, act, { surface })}
                  onRefreshState={onRefreshApprovalState}
                  onAskRouter={onAskAboutApproval}
                />
              ))}
            </div>
          )}

          <Card className="gap-3 py-4">
            <CardHeader className="flex flex-row items-center justify-between gap-2 px-4">
              <CardTitle className="text-xs font-semibold">文件差异</CardTitle>
              <div className="flex items-center gap-2">
                {threadDiff && <Badge variant="secondary">{threadDiff.scope === "shared" ? "登记目录" : "独立 worktree"}</Badge>}
                <Button type="button" variant="outline" size="xs" disabled={diffLoading}
                  onClick={() => setDiffRetry(value => value + 1)}>{diffLoading ? "读取中…" : "刷新差异"}</Button>
              </div>
            </CardHeader>
            <CardContent className="px-4">
              {diffError && <Alert variant="destructive"><AlertDescription>{diffError}</AlertDescription>
                <Button type="button" variant="outline" size="xs" onClick={() => setDiffRetry(value => value + 1)}>重试</Button></Alert>}
              {diffLoading && !threadDiff && <p role="status">正在读取有界差异…</p>}
              {threadDiff?.state !== "ready" && !diffLoading && threadDiff && <Alert><AlertDescription>{threadDiff.reason === "no_git" ? "登记目录不是 Git 仓库。" : threadDiff.reason === "worktree_missing" ? "独立 worktree 尚未创建；等待线程首次运行。" : threadDiff.reason === "no_baseline" ? "线程没有可验证的 Git 基线。" : "差异暂不可用。"}</AlertDescription></Alert>}
              {threadDiff?.state === "ready" && threadDiff.files.length === 0 && <p>当前没有文件差异。</p>}
              {threadDiff?.truncated && <Alert><AlertDescription>差异已截断；部分文件或内容未显示。</AlertDescription></Alert>}
              {threadDiff?.files.map(file => <Card key={file.path}>
                <CardHeader><CardTitle className="text-xs font-mono break-all">{file.path}</CardTitle>
                  <CardDescription>{file.change} · {file.content}</CardDescription></CardHeader>
                <CardContent>
                  {file.patch ? <ScrollArea className="max-h-64"><pre>{parseDiff(file.patch).map((line, index) => <span key={index}>{line.text}{"\n"}</span>)}</pre></ScrollArea>
                    : <CardDescription>{file.content === "binary" ? "二进制文件，未读取内容。" : file.content === "omitted" ? "文件过大或结果已截断。" : file.content === "metadata" ? "文件已变更，仅显示元数据。" : "未跟踪文件，不读取内容。"}</CardDescription>}
                </CardContent>
              </Card>)}
            </CardContent>
          </Card>

          <Card className="gap-3 py-4">
            <CardHeader className="flex flex-row items-center justify-between gap-2 px-4">
              <CardTitle className="text-xs font-semibold">线程事件流水</CardTitle>
              <span className="text-[11px] text-muted-foreground tabular-nums">
                {eventsLoading ? "同步中…" : `${threadEvents.length} 条${hasMoreEvents ? "+" : ""}`}
              </span>
            </CardHeader>

            <CardContent className="px-4">
              {eventsError && (
                <Alert variant="destructive" className="mb-3 flex items-center justify-between gap-2 px-3 py-2 text-xs">
                  <AlertDescription className="col-start-1 min-w-0 truncate text-xs">
                    {eventsError}
                  </AlertDescription>
                  <Button type="button" variant="link" size="xs" onClick={() => void fetchEvents(threadEvents.length > 0 ? "incremental" : "full")} className="h-auto shrink-0 p-0">
                    重试
                  </Button>
                </Alert>
              )}

              {threadEvents.length === 0 ? (
                <p className="py-6 text-center text-xs text-muted-foreground">
                  {eventsLoading ? "正在读取线程事件…" : eventsError ? "无法读取线程事件" : "暂无线程事件记录"}
                </p>
              ) : (
                <>
                  <ul className="flex flex-col gap-2">
                    {threadEvents.map((ev) => {
                      const display = formatThreadEventSummary(ev);
                      const dotClass =
                        display.tone === "running" || display.tone === "success"
                          ? "bg-[var(--status-running)]"
                          : display.tone === "attention"
                            ? "bg-[var(--status-attention)]"
                            : display.tone === "error"
                              ? "bg-[var(--status-error)]"
                              : "bg-[var(--status-idle)]";
                      return (
                        <li
                          key={ev.id}
                          className="flex items-start justify-between gap-3 rounded-lg bg-muted/30 px-3 py-2 text-xs"
                        >
                          <div className="flex min-w-0 flex-1 items-start gap-2.5">
                            <span
                              aria-hidden="true"
                              className={`mt-1.5 size-2 shrink-0 rounded-full ${dotClass}`}
                            />
                            <div className="min-w-0 flex-1">
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="font-medium text-foreground">{display.title}</span>
                                <span className="font-mono text-[10.5px] text-muted-foreground">
                                  {ev.kind}
                                </span>
                                {ev.trust === "untrusted" && (
                                  <Badge variant="outline" className="px-1.5 py-0 text-[10px]">
                                    untrusted
                                  </Badge>
                                )}
                              </div>
                              {display.detail && (
                                <p className="mt-0.5 whitespace-pre-wrap break-words text-[12px] leading-relaxed text-muted-foreground">
                                  {display.detail}
                                </p>
                              )}
                            </div>
                          </div>
                          <time
                            dateTime={ev.created_at}
                            className="shrink-0 text-[11px] text-muted-foreground tabular-nums"
                          >
                            {formatTime(ev.created_at)}
                          </time>
                        </li>
                      );
                    })}
                  </ul>
                  {hasMoreEvents && (
                    <Alert role="status" className="mt-3 flex items-center justify-between gap-2 px-3 py-2 text-xs">
                      <AlertDescription className="col-start-1 text-xs">
                        已加载 {threadEvents.length} 条事件，还有后续事件未加载完。
                      </AlertDescription>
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
                    </Alert>
                  )}
                </>
              )}
            </CardContent>
          </Card>
        </div>
      </div>

      <div className="shrink-0 border-t border-border bg-background px-6 py-3">
        <div className="mx-auto flex w-full max-w-[780px] flex-col gap-2">
          {steerHint.hintText && !isCancelled && (
            <div
              role="status"
              className="flex items-center gap-1.5 text-[11.5px] text-muted-foreground"
            >
              <AlertCircle className="size-3.5 shrink-0" strokeWidth={1.75} />
              <span>{steerHint.hintText}</span>
            </div>
          )}
          {isCancelled && (
            <p role="status" className="text-[11.5px] text-muted-foreground">
              线程已取消，无法继续发送指令。
            </p>
          )}
          {promptFeedback && (
            <p role="status" className="text-xs text-muted-foreground">
              {promptFeedback}
            </p>
          )}
          {promptError && (
            <Alert variant="destructive" className="px-3 py-2 text-xs">
              <AlertDescription className="col-start-1 text-xs">
                {promptError}
              </AlertDescription>
            </Alert>
          )}

          <form
            onSubmit={(event) => void submitPrompt(event)}
            className="flex items-end gap-2"
          >
            <Textarea
              rows={2}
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
                  : steerHint.queueOnly && steerHint.busy
                    ? "输入下一轮要处理的指令（当前轮结束后执行）…"
                    : "直接向该线程发送指令或反馈…（Enter 发送，Shift+Enter 换行）"
              }
              aria-label="向线程发送指令"
              className="max-h-40 min-h-[38px] flex-1 resize-none"
            />
            <Button
              type="submit"
              size="sm"
              disabled={promptBusy || isCancelled || !promptDraft.trim()}
              className="shrink-0"
            >
              <ArrowUp className="size-3.5" strokeWidth={2} />
              <span>{promptBusy ? "发送中…" : steerHint.submitLabel}</span>
            </Button>
          </form>
        </div>
      </div>
    </section>
  );
}
