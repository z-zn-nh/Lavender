import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import {
  AlertCircle,
  ArrowDown,
  ArrowUp,
  Check,
  ChevronDown,
  ChevronRight,
  MessageSquareShare,
  MoreHorizontal,
  PanelRight,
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
  ThreadHistoryEntry,
  ThreadPromptMode,
  ThreadPromptResponse,
  ThreadSettings,
  ThreadUsageView,
  ThreadView as ThreadViewType,
} from "./api";
import { getThreadEvents, getThreadHistory, getThreadUsage, patchThreadSettings } from "./api";
import {
  THREAD_NEAR_BOTTOM_PX,
  chatDistanceFromBottom,
  reduceThreadAutoFollow,
  shouldThreadAutoScroll,
} from "./chatScroll";
import type { ChatAutoFollowState } from "./chatScroll";
import { Markdown } from "./markdown";
import type { ResourceErrorInfo } from "./useWorkspace";
import { errorText } from "./workspaceModel";
import {
  buildThreadSettingsPatch,
  formatThreadUsageSummary,
  resolveThreadComposerSettings,
  splitStickyApprovals,
} from "./threadComposerModel";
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
  threadSteerCapabilityHint,
} from "./v5WorkspaceModel";
import type { ApprovalOwnershipHint, ApprovalSurface, ThreadEventSyncRunner } from "./v5WorkspaceModel";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import {
  InputGroup,
  InputGroupAddon,
  InputGroupButton,
  InputGroupText,
  InputGroupTextarea,
} from "@/components/ui/input-group";
import {
  Item,
  ItemContent,
  ItemDescription,
  ItemGroup,
  ItemMedia,
  ItemTitle,
} from "@/components/ui/item";
import { Bubble, BubbleContent } from "@/components/ai-elements/bubble";
import { Message, MessageContent } from "@/components/ai-elements/message";

const EMPTY_ID_SET: ReadonlySet<string> = new Set();
const EMPTY_APPROVAL_HINTS: Readonly<Record<string, ApprovalOwnershipHint>> = {};
const EMPTY_APPROVAL_MAP: ReadonlyMap<string, Approval> = new Map();
const EMPTY_DECISIONS: Record<string, string> = {};
const PROMPT_FEEDBACK_AUTO_DISMISS_MS = 4000;
const PROMPT_ECHO_EVENT_KINDS: ReadonlySet<string> = new Set([
  "feedback.created",
  "thread.message",
  "thread.prompt_queued",
  "thread.steer",
  "pi.steer",
  "runs.created",
  "task.updated",
]);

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
  onUpdateThreadSettings,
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
  onPromptThread: (
    threadId: string,
    text: string,
    mode?: ThreadPromptMode,
  ) => Promise<ThreadPromptResponse>;
  onUpdateThreadSettings?: (
    threadId: string,
    patch: Partial<ThreadSettings>,
  ) => Promise<ThreadSettings>;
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
  const [threadHistory, setThreadHistory] = useState<ThreadHistoryEntry[]>([]);
  const [settingsOverride, setSettingsOverride] = useState<ThreadSettings | null>(null);
  const [settingsBusy, setSettingsBusy] = useState(false);
  const [threadUsage, setThreadUsage] = useState<ThreadUsageView | null>(null);

  const [eventsLoading, setEventsLoading] = useState(true);
  const [eventsError, setEventsError] = useState<string | null>(null);
  const [hasMoreEvents, setHasMoreEvents] = useState(false);
  const syncRunnerRef = useRef<ThreadEventSyncRunner | null>(null);
  const wsSyncTimerRef = useRef<number | null>(null);
  const usageAbortRef = useRef<AbortController | null>(null);
  const historyAbortRef = useRef<AbortController | null>(null);
  const markedReadRunKeyRef = useRef<string | null>(null);
  const aliveRef = useRef(true);
  const activeThreadIdRef = useRef(threadId);
  activeThreadIdRef.current = threadId;
  const currentThreadStateRef = useRef(thread?.state);
  currentThreadStateRef.current = thread?.state;
  const prevConnectedRef = useRef(connected);

  const [promptDraft, setPromptDraft] = useState("");
  const [promptBusy, setPromptBusy] = useState(false);
  const [promptFeedback, setPromptFeedback] = useState<string | null>(null);
  const promptFeedbackTimerRef = useRef<number | null>(null);
  const promptFeedbackActiveRef = useRef(false);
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
  const lastUserScrollInputAtRef = useRef(0);
  const programmaticScrollRef = useRef(false);
  const smoothJumpingRef = useRef(false);
  const [showScrollToBottom, setShowScrollToBottom] = useState(false);

  const clearPromptFeedback = useCallback(() => {
    if (promptFeedbackTimerRef.current !== null) {
      window.clearTimeout(promptFeedbackTimerRef.current);
      promptFeedbackTimerRef.current = null;
    }
    promptFeedbackActiveRef.current = false;
    setPromptFeedback(null);
  }, []);

  const showPromptFeedback = useCallback((message: string) => {
    if (promptFeedbackTimerRef.current !== null) {
      window.clearTimeout(promptFeedbackTimerRef.current);
      promptFeedbackTimerRef.current = null;
    }
    promptFeedbackActiveRef.current = true;
    setPromptFeedback(message);
    promptFeedbackTimerRef.current = window.setTimeout(() => {
      promptFeedbackTimerRef.current = null;
      promptFeedbackActiveRef.current = false;
      if (aliveRef.current) {
        setPromptFeedback(null);
      }
    }, PROMPT_FEEDBACK_AUTO_DISMISS_MS);
  }, []);

  useEffect(() => {
    aliveRef.current = true;
    return () => {
      aliveRef.current = false;
      syncRunnerRef.current?.dispose();
      syncRunnerRef.current = null;
      usageAbortRef.current?.abort();
      usageAbortRef.current = null;
      historyAbortRef.current?.abort();
      historyAbortRef.current = null;
      if (wsSyncTimerRef.current !== null) {
        window.clearTimeout(wsSyncTimerRef.current);
        wsSyncTimerRef.current = null;
      }
      if (promptFeedbackTimerRef.current !== null) {
        window.clearTimeout(promptFeedbackTimerRef.current);
        promptFeedbackTimerRef.current = null;
      }
      promptFeedbackActiveRef.current = false;
    };
  }, []);

  const fetchEvents = useCallback(async (mode: "full" | "incremental" = "full") => {
    const runner = syncRunnerRef.current;
    if (!runner) return;
    await runner.trigger(mode);
  }, []);

  const fetchUsage = useCallback(async () => {
    const requestThreadId = threadId;
    usageAbortRef.current?.abort();
    const controller = new AbortController();
    usageAbortRef.current = controller;
    try {
      const nextUsage = await getThreadUsage(requestThreadId, controller.signal);
      if (
        !aliveRef.current
        || controller.signal.aborted
        || activeThreadIdRef.current !== requestThreadId
      ) {
        return;
      }
      setThreadUsage(nextUsage);
    } catch {
      // Usage is supplemental; leave prior observed state or empty on failure/abort.
    }
  }, [threadId]);

  const fetchHistory = useCallback(async (markRead = false) => {
    const requestThreadId = threadId;
    historyAbortRef.current?.abort();
    const controller = new AbortController();
    historyAbortRef.current = controller;
    try {
      const res = await getThreadHistory(requestThreadId, {
        limit: 200,
        mark_read: markRead,
        signal: controller.signal,
      });
      if (
        !aliveRef.current
        || controller.signal.aborted
        || activeThreadIdRef.current !== requestThreadId
      ) {
        return;
      }
      setThreadHistory(res.entries);
      if (res.state !== currentThreadStateRef.current) {
        void onLoadDetail(requestThreadId).catch(() => {});
      }
    } catch {
      // Ignore transient history errors; event stream or next sync will reconcile.
    }
  }, [onLoadDetail, threadId]);

  useEffect(() => {
    setSettingsOverride(null);
  }, [detail?.settings?.model, detail?.settings?.reasoning_effort, threadId]);

  useEffect(() => {
    if (wsSyncTimerRef.current !== null) {
      window.clearTimeout(wsSyncTimerRef.current);
      wsSyncTimerRef.current = null;
    }
    usageAbortRef.current?.abort();
    usageAbortRef.current = null;
    historyAbortRef.current?.abort();
    historyAbortRef.current = null;
    activeThreadIdRef.current = threadId;
    markedReadRunKeyRef.current = null;
    stickySeenIdsRef.current = new Set();
    requestedApprovalDetailIdsRef.current = new Set();
    autoFollowRef.current = { autoFollow: true, showScrollToBottom: false };
    lastUserScrollInputAtRef.current = 0;
    programmaticScrollRef.current = false;
    smoothJumpingRef.current = false;
    setShowScrollToBottom(false);
    setThreadEvents([]);
    setThreadHistory([]);
    setThreadUsage(null);
    setSettingsOverride(null);
    setSettingsBusy(false);
    setHasMoreEvents(false);
    setEventsError(null);
    setPromptBusy(false);
    setCancelBusy(null);
    clearPromptFeedback();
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
        if (
          promptFeedbackActiveRef.current
          && pageEvents.some(ev => !PROMPT_ECHO_EVENT_KINDS.has(ev.kind))
        ) {
          clearPromptFeedback();
        }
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
    void fetchUsage();
    void fetchHistory(true);

    return () => {
      runner.dispose();
      if (syncRunnerRef.current === runner) {
        syncRunnerRef.current = null;
      }
      usageAbortRef.current?.abort();
      usageAbortRef.current = null;
      historyAbortRef.current?.abort();
      historyAbortRef.current = null;
      if (wsSyncTimerRef.current !== null) {
        window.clearTimeout(wsSyncTimerRef.current);
        wsSyncTimerRef.current = null;
      }
      if (promptFeedbackTimerRef.current !== null) {
        window.clearTimeout(promptFeedbackTimerRef.current);
        promptFeedbackTimerRef.current = null;
      }
      promptFeedbackActiveRef.current = false;
    };
  }, [clearPromptFeedback, fetchHistory, fetchUsage, onLoadDetail, threadId]);

  // If a run finishes while this thread is open, read history with mark_read=true so backend clears done_unread.
  useEffect(() => {
    if (thread?.state !== "done_unread") return;
    const runKey = `${threadId}:${thread.latest_run?.id ?? ""}`;
    if (markedReadRunKeyRef.current === runKey) return;
    markedReadRunKeyRef.current = runKey;
    void fetchHistory(true);
  }, [fetchHistory, thread?.latest_run?.id, thread?.state, threadId]);

  // Refresh /usage whenever run or thread state transitions.
  useEffect(() => {
    if (!thread) return;
    void fetchUsage();
  }, [fetchUsage, thread?.latest_run?.id, thread?.latest_run?.status, thread?.state, thread?.status]);

  // Reconcile missed events when WS connection drops and reconnects.
  useEffect(() => {
    const wasConnected = prevConnectedRef.current;
    prevConnectedRef.current = connected;
    if (!wasConnected && connected) {
      void fetchEvents("incremental");
      void onLoadDetail(threadId).catch(() => {});
      void fetchUsage();
      void fetchHistory(currentThreadStateRef.current === "done_unread");
    }
  }, [connected, fetchEvents, fetchHistory, fetchUsage, onLoadDetail, threadId]);

  // React strictly to live WS events belonging to THIS thread (never trigger from unrelated threads).
  const latestRelevantWs = useMemo(() => {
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
    let maxNonEchoId = 0;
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
        || ((ev.kind === "thread.cancelled"
          || ev.kind === "threads.updated"
          || ev.kind === "threads.created"
          || ev.kind === "thread.state_changed"
          || ev.kind === "thread.settings_changed"
          || ev.kind === "thread.read"
          || ev.kind === "thread.archived"
          || ev.kind === "thread.turn_summary")
          && (p.id === threadId || p.thread_id === threadId))
        || Boolean(thread?.task_id && p.task_id === thread.task_id)
        || Boolean(
          thread?.task_id
          && (ev.kind === "tasks.created" || ev.kind === "task.updated" || ev.kind === "task.cancelled")
          && p.id === thread.task_id,
        )
        || (typeof p.run_id === "string" && knownRunIds.has(p.run_id))
        || (typeof p.id === "string" && knownApprovalIds.has(p.id))
        || (typeof p.approval_id === "string" && knownApprovalIds.has(p.approval_id));
      if (matchesThread) {
        if (ev.id > maxId) {
          maxId = ev.id;
        }
        if (!PROMPT_ECHO_EVENT_KINDS.has(ev.kind) && ev.id > maxNonEchoId) {
          maxNonEchoId = ev.id;
        }
      }
    }
    return { maxId, maxNonEchoId };
  }, [approvalStateById, detail, events, thread?.latest_run?.id, thread?.task_id, threadEvents, threadId]);

  const lastHandledWsIdRef = useRef(0);
  const lastHandledNonEchoWsIdRef = useRef(0);
  useEffect(() => {
    lastHandledWsIdRef.current = 0;
    lastHandledNonEchoWsIdRef.current = 0;
  }, [threadId]);

  useEffect(() => {
    if (latestRelevantWs.maxNonEchoId > lastHandledNonEchoWsIdRef.current) {
      lastHandledNonEchoWsIdRef.current = latestRelevantWs.maxNonEchoId;
      if (promptFeedbackActiveRef.current) {
        clearPromptFeedback();
      }
    }
    if (latestRelevantWs.maxId <= lastHandledWsIdRef.current) return;
    lastHandledWsIdRef.current = latestRelevantWs.maxId;
    if (wsSyncTimerRef.current !== null) {
      window.clearTimeout(wsSyncTimerRef.current);
    }
    wsSyncTimerRef.current = window.setTimeout(() => {
      wsSyncTimerRef.current = null;
      void fetchEvents("incremental");
      void onLoadDetail(threadId).catch(() => {});
      void fetchUsage();
      void fetchHistory(currentThreadStateRef.current === "done_unread");
    }, 150);
  }, [clearPromptFeedback, fetchEvents, fetchHistory, fetchUsage, latestRelevantWs.maxId, latestRelevantWs.maxNonEchoId, onLoadDetail, threadId]);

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
  const steerHint = threadSteerCapabilityHint(
    detail ?? (effectiveThreadForStatus ? { ...effectiveThreadForStatus, capabilities: null } : null),
  );
  const isBusyRun = Boolean(
    !isCancelled
    && effectiveThreadForStatus
    && !(effectiveThreadForStatus.latest_run?.status === "failed" && !effectiveThreadForStatus.active)
    && (effectiveThreadForStatus.state === "working"
      || effectiveThreadForStatus.active
      || effectiveThreadForStatus.status === "running"
      || effectiveThreadForStatus.latest_run?.status === "running"
      || effectiveThreadForStatus.latest_run?.status === "pending"),
  );

  const { pendingAboveComposer, historicalInStream } = useMemo(
    () => splitStickyApprovals(stickyApprovals, decisions, approvalStateDecided, isCancelled),
    [approvalStateDecided, decisions, isCancelled, stickyApprovals],
  );

  const usageSummary = useMemo(() => formatThreadUsageSummary(threadUsage), [threadUsage]);
  const composerSettings = useMemo(
    () => resolveThreadComposerSettings(detail, settingsOverride, thread?.adapter),
    [detail, settingsOverride, thread?.adapter],
  );

  const stream = useMemo(
    () =>
      projectThreadStream({
        threadId,
        goal: thread?.goal ?? null,
        isRunning: isBusyRun,
        events: threadEvents,
        history: threadHistory,
        approvals: historicalInStream,
      }),
    [historicalInStream, isBusyRun, thread?.goal, threadEvents, threadHistory, threadId],
  );

  const markUserScrollInput = useCallback(() => {
    lastUserScrollInputAtRef.current = performance.now();
    smoothJumpingRef.current = false;
    autoFollowRef.current = {
      ...autoFollowRef.current,
      autoFollow: false,
    };
  }, []);

  const updateScrollFollow = useCallback((reason: "send" | "content" | "resize" | "scroll" | "jump") => {
    const el = scrollRef.current;
    if (!el) return;
    const next = reduceThreadAutoFollow(
      autoFollowRef.current,
      {
        scrollTop: el.scrollTop,
        scrollHeight: el.scrollHeight,
        clientHeight: el.clientHeight,
      },
      reason,
      {
        lastUserInputAt: lastUserScrollInputAtRef.current,
        now: performance.now(),
      },
    );
    autoFollowRef.current = next;
    setShowScrollToBottom(next.showScrollToBottom);
  }, []);

  const handleThreadScroll = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (programmaticScrollRef.current) {
      programmaticScrollRef.current = false;
      return;
    }
    if (smoothJumpingRef.current) {
      const dist = chatDistanceFromBottom({
        scrollTop: el.scrollTop,
        scrollHeight: el.scrollHeight,
        clientHeight: el.clientHeight,
      });
      if (dist > THREAD_NEAR_BOTTOM_PX) {
        return;
      }
      smoothJumpingRef.current = false;
    }
    updateScrollFollow("scroll");
  }, [updateScrollFollow]);

  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const metrics = {
      scrollTop: el.scrollTop,
      scrollHeight: el.scrollHeight,
      clientHeight: el.clientHeight,
    };
    if (
      shouldThreadAutoScroll(autoFollowRef.current.autoFollow, lastUserScrollInputAtRef.current, performance.now())
      && chatDistanceFromBottom(metrics) > 0
    ) {
      programmaticScrollRef.current = true;
      el.scrollTop = el.scrollHeight;
    }
    updateScrollFollow("content");
  }, [stream.items, pendingAboveComposer.length, eventsLoading, updateScrollFollow]);

  useEffect(() => {
    const contentEl = contentRef.current;
    if (!contentEl || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      const el = scrollRef.current;
      if (!el) return;
      if (shouldThreadAutoScroll(autoFollowRef.current.autoFollow, lastUserScrollInputAtRef.current, performance.now())) {
        programmaticScrollRef.current = true;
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
    lastUserScrollInputAtRef.current = 0;
    smoothJumpingRef.current = true;
    programmaticScrollRef.current = true;
    autoFollowRef.current = { autoFollow: true, showScrollToBottom: false };
    setShowScrollToBottom(false);
    el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
  }, []);

  async function handleSelectSetting(field: "model" | "reasoning_effort", radioValue: string) {
    const requestThreadId = threadId;
    if (isCancelled || settingsBusy) return;
    if (field === "model" && !composerSettings.modelSelectionSupported) return;
    if (field === "reasoning_effort" && !composerSettings.reasoningSelectionSupported) return;
    const patch = buildThreadSettingsPatch(field, radioValue);
    if (field === "model" && patch.model === composerSettings.settings.model) return;
    if (
      field === "reasoning_effort"
      && patch.reasoning_effort === composerSettings.settings.reasoning_effort
    ) {
      return;
    }
    setSettingsBusy(true);
    setActionError(null);
    try {
      const updated = onUpdateThreadSettings
        ? await onUpdateThreadSettings(requestThreadId, patch)
        : await patchThreadSettings(requestThreadId, patch);
      if (!aliveRef.current || activeThreadIdRef.current !== requestThreadId) return;
      setSettingsOverride(updated);
    } catch (exc) {
      if (!aliveRef.current || activeThreadIdRef.current !== requestThreadId) return;
      setActionError(errorText(exc));
    } finally {
      if (aliveRef.current && activeThreadIdRef.current === requestThreadId) {
        setSettingsBusy(false);
      }
    }
  }

  async function submitPrompt(event?: FormEvent) {
    event?.preventDefault();
    const requestThreadId = threadId;
    const trimmed = promptDraft.trim();
    if (!trimmed || promptBusy || isCancelled) return;
    setPromptBusy(true);
    setPromptError(null);
    clearPromptFeedback();
    lastUserScrollInputAtRef.current = 0;
    smoothJumpingRef.current = false;
    autoFollowRef.current = { autoFollow: true, showScrollToBottom: false };
    setShowScrollToBottom(false);
    try {
      const res = await onPromptThread(requestThreadId, trimmed, "auto");
      if (!aliveRef.current || activeThreadIdRef.current !== requestThreadId) return;
      setPromptDraft("");
      showPromptFeedback(
        res.mode === "queued_steer"
          ? "已发送给当前轮"
          : "已排到下一轮",
      );
      void fetchEvents("incremental");
      void fetchHistory(false);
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
      showPromptFeedback(res.cancelled ? "已请求停止本轮执行。" : "当前没有正在运行的轮次。");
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
      showPromptFeedback("线程已取消。");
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
      data-thread-view
      aria-label="线程视图"
      className="view-enter flex min-h-0 min-w-0 flex-1 flex-col bg-background text-foreground"
    >
      <header className="flex shrink-0 items-center justify-between gap-3 border-b border-border bg-background h-10">
        <div
          className={`flex min-w-0 flex-1 items-center justify-between gap-3 transition-[padding] duration-200 ease-out ${!hasTopBanner && headerLeftInset ? "pl-12" : "pl-4"} ${!hasTopBanner && headerRightReserve ? "pr-36" : "pr-4"}`}
        >
          <div className="flex min-w-0 shrink items-center gap-2">
            <h1 className="min-w-0 truncate text-sm font-semibold text-foreground">
              {thread?.goal || "未命名线程"}
            </h1>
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
                variant="secondary"
                size="xs"
                disabled={cancelBusy !== null}
                onClick={() => void handleStopRun()}
              >
                <Square className="size-3.5" strokeWidth={1.75} />
                <span>{cancelBusy === "run" ? "停止中…" : "停止"}</span>
              </Button>
            )}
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
              <DropdownMenuContent data-thread-view align="end">
                <DropdownMenuItem
                  onSelect={() => {
                    void onLoadDetail(threadId).catch(() => {});
                    void fetchEvents(threadEvents.length > 0 ? "incremental" : "full");
                    void fetchHistory(currentThreadStateRef.current === "done_unread");
                    void fetchUsage();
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

      <div className="relative flex min-h-0 min-w-0 flex-1 flex-col">
        {(detailError || (hiddenReconcileApprovals.length > 0 && onRefreshApprovalState) || actionError || eventsError) && (
          <div className="mx-auto flex w-full max-w-[46rem] shrink-0 flex-col gap-2 px-4 pt-3">
            {detailError && (
              <Alert variant="destructive">
                <AlertDescription className="flex items-center justify-between gap-2 text-xs">
                  <span className="min-w-0 truncate">{detailError.message}</span>
                  <Button
                    type="button"
                    variant="secondary"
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
                    variant="secondary"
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
                    variant="secondary"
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
          onScroll={handleThreadScroll}
          onWheel={markUserScrollInput}
          onTouchMove={markUserScrollInput}
          onPointerDown={markUserScrollInput}
          className="thread-scroll min-h-0 flex-1 overflow-y-auto px-4 py-4"
        >
          <div ref={contentRef} className="mx-auto flex min-h-full w-full max-w-[46rem] flex-col gap-4">
            {hasMoreEvents && (
              <Alert role="status">
                <AlertDescription className="flex items-center justify-between gap-2 text-xs">
                  <span>已加载 {threadEvents.length} 条记录，还有后续记录未加载。</span>
                  <Button
                    type="button"
                    variant="secondary"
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
                            variant="tinted"
                            align="end"
                            className="max-w-[72%] min-w-0"
                          >
                            <BubbleContent className="px-4 py-3">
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
                        <Message key={item.id} align="start">
                          <MessageContent>
                            <Alert variant="destructive">
                              <AlertDescription className="whitespace-pre-wrap break-words text-sm">
                                {item.text}
                              </AlertDescription>
                            </Alert>
                          </MessageContent>
                        </Message>
                      );
                    }
                    return (
                      <Message key={item.id} align="start">
                        <MessageContent className="gap-2">
                          <Bubble variant="ghost" align="start" className="w-full">
                            <BubbleContent className="w-full text-foreground">
                              <Markdown text={item.text} />
                            </BubbleContent>
                          </Bubble>
                          {item.artifacts.length > 0 && (
                            <div className="flex flex-wrap gap-1.5">
                              {item.artifacts.map((artifact) => (
                                <Badge key={artifact} variant="outline" className="font-mono">
                                  {artifact}
                                </Badge>
                              ))}
                            </div>
                          )}
                        </MessageContent>
                      </Message>
                    );
                  }

                  if (item.kind === "work_group") {
                    if (item.steps.length === 0) return null;

                    if (item.isRunning) {
                      const latestStep = [...item.steps].reverse().find((step) => step.title.trim().length > 0) ?? null;
                      if (!latestStep) return null;
                      const latestIsError = latestStep.tone === "error";
                      return (
                        <Item
                          key={item.id}
                          variant="muted"
                          size="sm"
                          data-slot="thread-work-running"
                          className="items-start"
                        >
                          <ItemMedia className="h-lh w-4 translate-y-0 self-start text-xs leading-snug">
                            {latestIsError ? (
                              <AlertCircle className="size-3.5 text-destructive" aria-hidden="true" />
                            ) : (
                              <span
                                className="size-1.5 rounded-full bg-status-running animate-pulse-steps motion-reduce:animate-none"
                                aria-hidden="true"
                              />
                            )}
                          </ItemMedia>
                          <ItemContent className="min-w-0">
                            <ItemTitle
                              className={`w-full text-xs font-semibold leading-snug ${
                                latestIsError ? "text-destructive" : "text-foreground"
                              }`}
                            >
                              {latestStep.title}
                            </ItemTitle>
                            {latestStep.detail && (
                              <ItemDescription
                                className={`line-clamp-2 text-xs ${
                                  latestIsError ? "text-destructive" : "text-muted-foreground"
                                }`}
                              >
                                {latestStep.detail}
                              </ItemDescription>
                            )}
                          </ItemContent>
                        </Item>
                      );
                    }

                    return (
                      <Collapsible
                        key={item.id}
                        defaultOpen={false}
                        data-slot="thread-work-collapsible"
                        className="flex w-full min-w-0 flex-col"
                      >
                        <CollapsibleTrigger className="group/work-trigger flex w-full min-w-0 cursor-pointer items-start gap-2 rounded-md px-2 py-1.5 text-left text-xs leading-snug text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
                          <span
                            className="flex h-lh w-4 shrink-0 items-center justify-center"
                            aria-hidden="true"
                          >
                            {item.hasError ? (
                              <AlertCircle className="size-3.5 text-destructive" />
                            ) : (
                              <Check className="size-3 text-muted-foreground" />
                            )}
                          </span>
                          <span className="min-w-0 flex-1 truncate">
                            <span
                              className={`font-semibold ${item.hasError ? "text-destructive" : "text-foreground"}`}
                            >
                              已完成 {item.steps.length} 步{item.hasError ? "（含异常）" : ""}
                            </span>
                          </span>
                          <span
                            className="flex h-lh w-4 shrink-0 items-center justify-center"
                            aria-hidden="true"
                          >
                            <ChevronRight className="size-3.5 transition-transform group-aria-expanded/work-trigger:rotate-90" />
                          </span>
                        </CollapsibleTrigger>
                        <CollapsibleContent className="pt-1 pl-4">
                          <ItemGroup className="gap-1 border-l border-border pl-2">
                            {item.steps.map((step) => {
                              const stepIsError = step.tone === "error";
                              return (
                                <Item
                                  key={step.id}
                                  size="sm"
                                  className="items-start px-2 py-1.5"
                                >
                                  <ItemMedia className="h-lh w-4 translate-y-0 self-start text-xs leading-snug">
                                    {stepIsError ? (
                                      <AlertCircle className="size-3.5 text-destructive" aria-hidden="true" />
                                    ) : (
                                      <Check className="size-3 text-muted-foreground" aria-hidden="true" />
                                    )}
                                  </ItemMedia>
                                  <ItemContent className="min-w-0">
                                    <ItemTitle
                                      className={`w-full text-xs font-semibold leading-snug ${
                                        stepIsError ? "text-destructive" : "text-foreground"
                                      }`}
                                    >
                                      {step.title}
                                    </ItemTitle>
                                    {step.detail && (
                                      <ItemDescription
                                        className={`line-clamp-none whitespace-pre-wrap break-words text-xs ${
                                          stepIsError ? "text-destructive" : "text-muted-foreground"
                                        }`}
                                      >
                                        {step.detail}
                                      </ItemDescription>
                                    )}
                                  </ItemContent>
                                </Item>
                              );
                            })}
                          </ItemGroup>
                        </CollapsibleContent>
                      </Collapsible>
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
              </>
            )}
          </div>
        </div>

        {showScrollToBottom && (
          <div className="pointer-events-none mx-auto flex w-full max-w-[46rem] justify-center px-4 pb-2">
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
          <div className="mx-auto flex w-full max-w-[46rem] flex-col gap-2">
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

            {pendingAboveComposer.length > 0 && (
              <div data-slot="thread-pinned-approvals" className="flex flex-col gap-2">
                {pendingAboveComposer.map((approval) => (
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

            <form
              data-slot="thread-composer-card"
              onSubmit={(event) => void submitPrompt(event)}
              className="w-full"
            >
              <InputGroup>
                <InputGroupTextarea
                  rows={1}
                  className="min-h-10 max-h-40"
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
                        : thread?.state === "needs_you"
                          ? "回复线程继续执行…（Enter 发送，Shift+Enter 换行）"
                          : "继续向线程发送指令…（Enter 发送，Shift+Enter 换行）"
                  }
                  aria-label="向线程发送指令"
                />
                <InputGroupAddon align="block-end" data-slot="thread-composer-footer">
                  <DropdownMenu>
                    <DropdownMenuTrigger asChild>
                      <InputGroupButton
                        type="button"
                        variant="ghost"
                        size="xs"
                        disabled={isCancelled || settingsBusy || !composerSettings.modelSelectionSupported}
                        aria-label="选择模型"
                      >
                        <span className="truncate">{composerSettings.modelLabel}</span>
                        <ChevronDown className="size-3.5" strokeWidth={1.75} />
                      </InputGroupButton>
                    </DropdownMenuTrigger>
                    <DropdownMenuContent data-thread-view side="top" align="start">
                      <DropdownMenuRadioGroup
                        value={composerSettings.modelRadioValue}
                        onValueChange={(value) => void handleSelectSetting("model", value)}
                      >
                        {composerSettings.modelOptions.map((opt) => (
                          <DropdownMenuRadioItem key={opt.id} value={opt.id}>
                            {opt.label}
                          </DropdownMenuRadioItem>
                        ))}
                      </DropdownMenuRadioGroup>
                    </DropdownMenuContent>
                  </DropdownMenu>

                  <DropdownMenu>
                    <DropdownMenuTrigger asChild>
                      <InputGroupButton
                        type="button"
                        variant="ghost"
                        size="xs"
                        disabled={isCancelled || settingsBusy || !composerSettings.reasoningSelectionSupported}
                        aria-label="选择推理强度"
                      >
                        <span>推理: {composerSettings.reasoningLabel}</span>
                        <ChevronDown className="size-3.5" strokeWidth={1.75} />
                      </InputGroupButton>
                    </DropdownMenuTrigger>
                    <DropdownMenuContent data-thread-view side="top" align="start">
                      <DropdownMenuRadioGroup
                        value={composerSettings.reasoningRadioValue}
                        onValueChange={(value) => void handleSelectSetting("reasoning_effort", value)}
                      >
                        {composerSettings.reasoningOptions.map((opt) => (
                          <DropdownMenuRadioItem key={opt.id} value={opt.id}>
                            {opt.label}
                          </DropdownMenuRadioItem>
                        ))}
                      </DropdownMenuRadioGroup>
                    </DropdownMenuContent>
                  </DropdownMenu>

                  <InputGroupText
                    data-slot="thread-usage-summary"
                    title={usageSummary.detailLabel || undefined}
                    className="ml-auto text-xs tabular-nums"
                  >
                    {usageSummary.compactLabel}
                  </InputGroupText>

                  {isBusyRun && !isCancelled ? (
                    <InputGroupButton
                      type="button"
                      variant="default"
                      size="icon-xs"
                      data-thread-accent="primary"
                      disabled={cancelBusy !== null}
                      aria-label={cancelBusy === "run" ? "停止中…" : "停止当前轮次"}
                      onClick={() => void handleStopRun()}
                    >
                      <Square className="size-3" strokeWidth={2} />
                    </InputGroupButton>
                  ) : (
                    <InputGroupButton
                      type="submit"
                      variant="default"
                      size="icon-xs"
                      data-thread-accent="primary"
                      disabled={promptBusy || isCancelled || !promptDraft.trim()}
                      aria-label={promptBusy ? "发送中…" : steerHint.submitLabel}
                    >
                      <ArrowUp className="size-3.5" strokeWidth={2} />
                    </InputGroupButton>
                  )}
                </InputGroupAddon>
              </InputGroup>
            </form>
          </div>
        </div>
      </div>
    </section>
  );
}
