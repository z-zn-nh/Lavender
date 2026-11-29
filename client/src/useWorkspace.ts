import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type {
  Approval,
  AttentionResponse,
  AutomationItem,
  Feedback,
  FolderView,
  InboxActionRequest,
  InboxDetail,
  InboxResponse,
  LavenderEvent,
  ProviderWait,
  RssPanelResponse,
  TaskView,
  ThreadApprovalView,
  ThreadCancelResponse,
  ThreadCreateRequest,
  ThreadDetail,
  ThreadPromptResponse,
  ThreadView,
  WorkerStatusView,
} from "./api";
import {
  API_BASE,
  ApiError,
  cancelThread as apiCancelThread,
  createThread as apiCreateThread,
  getAttention,
  getAutomations,
  getFolders,
  getInbox,
  getInboxDetail,
  getPanels,
  getTasks,
  getThread,
  getThreads,
  getWorkers,
  pauseWorker as apiPauseWorker,
  postConversationApproval,
  postInboxAction,
  postThreadApproval,
  promptThread as apiPromptThread,
  registerFolder as apiRegisterFolder,
  removeFolder as apiRemoveFolder,
  resumeWorker as apiResumeWorker,
} from "./api";
import { approvalIndicator, watchAttention } from "./approvalAttention";
import { probeCore, watchCoreHeartbeat } from "./coreHeartbeat";
import { EventStream } from "./events";
import { reduceActivity } from "./activity";
import type { ActivityItem } from "./activity";
import { createDemoFixture, isTaskDemoEnabled, setTaskDemoEnabled } from "./demoTasks";
import { buildCards, conversationState, errorText } from "./workspaceModel";
import type { AttentionCard } from "./workspaceModel";
import {
  buildApprovalState,
  computePendingApprovalGap,
  isApprovalThreadCancelled,
  resolveApprovalTarget,
} from "./v5WorkspaceModel";
import type { ApprovalSurface } from "./v5WorkspaceModel";

export type WorkspaceResourceKey = "folders" | "threads" | "workers" | "panels";

export interface ResourceErrorInfo {
  message: string;
  status: number | null;
  restrictedLocal: boolean;
}

export type ResourceErrors = Record<WorkspaceResourceKey, ResourceErrorInfo | null>;

const EMPTY_RESOURCE_ERRORS: ResourceErrors = {
  folders: null,
  threads: null,
  workers: null,
  panels: null,
};

export function classifyResourceError(exc: unknown): ResourceErrorInfo {
  const status = exc instanceof ApiError ? exc.status : null;
  if (status === 403) {
    return {
      status: 403,
      restrictedLocal: true,
      message: "仅本地受信任用户可访问该工作区资源（HTTP 403）。",
    };
  }
  return {
    status,
    restrictedLocal: false,
    message: errorText(exc),
  };
}

function isReceiptRecord(value: unknown): value is Approval | ThreadApprovalView {
  return (
    value !== null
    && typeof value === "object"
    && typeof (value as { id?: unknown }).id === "string"
    && typeof (value as { status?: unknown }).status === "string"
  );
}

const READ_KEY = `lavender.reviewed:${API_BASE}`;
function readReviewed(): Set<string> {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(READ_KEY) ?? "[]");
    return new Set(Array.isArray(saved) ? saved.filter((id): id is string => typeof id === "string") : []);
  } catch { return new Set(); }
}

export function useWorkspace() {
  const [events, setEvents] = useState<LavenderEvent[]>([]);
  const [activities, setActivities] = useState<ActivityItem[]>([]);
  const [providerWaits, setProviderWaits] = useState<ProviderWait[]>([]);
  const [tasks, setTasks] = useState<TaskView[]>([]);
  const [archivedTasks, setArchivedTasks] = useState<TaskView[]>([]);
  const [automations, setAutomations] = useState<AutomationItem[]>([]);
  const [inbox, setInbox] = useState<InboxResponse>({ tasks: [] });
  const [details, setDetails] = useState<InboxDetail[]>([]);
  const [extraDetails, setExtraDetails] = useState<Record<string, InboxDetail>>({});
  const [folders, setFolders] = useState<FolderView[]>([]);
  const [threads, setThreads] = useState<ThreadView[]>([]);
  const [threadsLoaded, setThreadsLoaded] = useState(false);
  const [threadsSnapshotEventId, setThreadsSnapshotEventId] = useState(0);
  const [threadDetails, setThreadDetails] = useState<Record<string, ThreadDetail>>({});
  const [failedThreadDetailIds, setFailedThreadDetailIds] = useState<Set<string>>(() => new Set());
  const [reconcileFailedApprovalIds, setReconcileFailedApprovalIds] = useState<Set<string>>(() => new Set());
  const [workers, setWorkers] = useState<WorkerStatusView[]>([]);
  const [activeWorkerCount, setActiveWorkerCount] = useState(0);
  const [panels, setPanels] = useState<RssPanelResponse[]>([]);
  const [resourceErrors, setResourceErrors] = useState<ResourceErrors>(EMPTY_RESOURCE_ERRORS);
  const [read, setRead] = useState(readReviewed);
  const [decisions, setDecisions] = useState<Record<string, string>>({});
  const [approvalReceipts, setApprovalReceipts] = useState<Record<string, Approval | ThreadApprovalView>>({});
  const [busyApprovalIds, setBusyApprovalIds] = useState<Record<string, boolean>>({});
  const [demoCancelled, setDemoCancelled] = useState<Set<string>>(() => new Set());
  const [demoFeedback, setDemoFeedback] = useState<Record<string, Feedback[]>>({});
  const [demoEnabled, setDemoEnabledState] = useState<boolean>(() => isTaskDemoEnabled());
  const demo = useMemo(() => (demoEnabled ? createDemoFixture() : null), [demoEnabled]);
  const setDemoEnabled = useCallback((enabled: boolean) => {
    setTaskDemoEnabled(enabled);
    setDemoEnabledState(enabled);
    if (!enabled) {
      setDemoCancelled(new Set());
      setDemoFeedback({});
    }
  }, []);
  const [loading, setLoading] = useState(true);
  const [connected, setConnected] = useState(false);
  const [coreUnresponsive, setCoreUnresponsive] = useState(false);
  const [attention, setAttention] = useState<AttentionResponse | null>(null);
  const attentionFeed = useRef<ReturnType<typeof watchAttention> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const generation = useRef(0);
  const trackedTaskIds = useRef<Set<string>>(new Set());
  const trackedThreadIds = useRef<Set<string>>(new Set());
  const threadDetailSeqRef = useRef<Record<string, number>>({});
  const threadDetailsRef = useRef(threadDetails);
  threadDetailsRef.current = threadDetails;
  const threadsRef = useRef(threads);
  threadsRef.current = threads;
  const threadsLoadedRef = useRef(threadsLoaded);
  threadsLoadedRef.current = threadsLoaded;
  const tasksRef = useRef(tasks);
  tasksRef.current = tasks;
  const detailsRef = useRef(details);
  detailsRef.current = details;
  const extraDetailsRef = useRef(extraDetails);
  extraDetailsRef.current = extraDetails;
  const eventsRef = useRef(events);
  eventsRef.current = events;
  const maxSeenEventIdRef = useRef(0);
  for (const ev of events) {
    if (ev.id > maxSeenEventIdRef.current) {
      maxSeenEventIdRef.current = ev.id;
    }
  }
  const foldersRef = useRef(folders);
  foldersRef.current = folders;
  const decisionsRef = useRef(decisions);
  decisionsRef.current = decisions;
  const approvalReceiptsRef = useRef(approvalReceipts);
  approvalReceiptsRef.current = approvalReceipts;
  const inFlightApprovalsRef = useRef<Set<string>>(new Set());

  const clearReconcileFailures = useCallback((ids: Iterable<string>) => {
    const idList = [...ids].filter(Boolean);
    if (idList.length === 0) return;
    setReconcileFailedApprovalIds(current => {
      if (current.size === 0) return current;
      let changed = false;
      const next = new Set(current);
      for (const id of idList) {
        if (next.delete(id)) changed = true;
      }
      return changed ? next : current;
    });
  }, []);

  const applyApprovalReceipt = useCallback(
    (receipt: Approval | ThreadApprovalView, fallbackThreadId?: string | null) => {
      const normalized =
        fallbackThreadId && !receipt.thread_id
          ? { ...receipt, thread_id: fallbackThreadId }
          : receipt;
      setApprovalReceipts(current => ({ ...current, [normalized.id]: normalized }));
      if (normalized.status === "approved" || normalized.status === "denied") {
        setDecisions(current => ({ ...current, [normalized.id]: normalized.status }));
        clearReconcileFailures([normalized.id]);
      }
    },
    [clearReconcileFailures],
  );

  const loadTaskDetail = useCallback(async (taskId: string) => {
    if (!taskId || taskId.startsWith("demo-")) return null;
    trackedTaskIds.current.add(taskId);
    const detail = await getInboxDetail(taskId);
    setExtraDetails(current => ({ ...current, [taskId]: detail }));
    const resolvedIds: string[] = [];
    for (const apr of detail.approvals) {
      if (apr.status === "approved" || apr.status === "denied") {
        setApprovalReceipts(current => ({ ...current, [apr.id]: apr }));
        setDecisions(current => ({ ...current, [apr.id]: apr.status }));
        resolvedIds.push(apr.id);
      } else if (detail.task.status === "cancelled") {
        resolvedIds.push(apr.id);
      }
    }
    clearReconcileFailures(resolvedIds);
    return detail;
  }, [clearReconcileFailures]);

  const loadThreadDetail = useCallback(async (threadId: string) => {
    if (!threadId) return null;
    trackedThreadIds.current.add(threadId);
    const seq = (threadDetailSeqRef.current[threadId] ?? 0) + 1;
    threadDetailSeqRef.current[threadId] = seq;
    try {
      const detail = await getThread(threadId);
      if (threadDetailSeqRef.current[threadId] !== seq) return null;
      setThreadDetails(current => ({ ...current, [threadId]: detail }));
      setFailedThreadDetailIds(current => {
        if (!current.has(threadId)) return current;
        const next = new Set(current);
        next.delete(threadId);
        return next;
      });
      const resolvedIds: string[] = [];
      for (const apr of detail.approvals) {
        if (apr.status === "approved" || apr.status === "denied") {
          setApprovalReceipts(current => ({ ...current, [apr.id]: apr }));
          setDecisions(current => ({ ...current, [apr.id]: apr.status }));
          resolvedIds.push(apr.id);
        } else if (detail.status === "cancelled") {
          resolvedIds.push(apr.id);
        }
      }
      clearReconcileFailures(resolvedIds);
      return detail;
    } catch (exc) {
      if (threadDetailSeqRef.current[threadId] === seq) {
        setFailedThreadDetailIds(current => {
          if (current.has(threadId)) return current;
          const next = new Set(current);
          next.add(threadId);
          return next;
        });
      }
      throw exc;
    }
  }, [clearReconcileFailures]);

  const refresh = useCallback(async () => {
    const request = ++generation.current;
    try {
      const [
        tasksResult,
        archivedResult,
        automationsResult,
        inboxResult,
        foldersResult,
        threadsResult,
        workersResult,
        panelsResult,
      ] = await Promise.allSettled([
        getTasks(false),
        getTasks(true),
        getAutomations(false),
        getInbox(),
        getFolders(),
        getThreads(),
        getWorkers(),
        getPanels(),
      ]);
      if (request !== generation.current) return;

      if (tasksResult.status === "fulfilled") {
        setTasks(tasksResult.value.tasks);
      }
      if (archivedResult.status === "fulfilled") {
        setArchivedTasks(archivedResult.value.tasks);
      }
      if (automationsResult.status === "fulfilled") {
        setAutomations(automationsResult.value.automations);
      }
      if (inboxResult.status === "fulfilled") {
        setInbox(inboxResult.value);
      }
      if (foldersResult.status === "fulfilled") {
        setFolders(foldersResult.value.folders);
      }

      const nextThreads = threadsResult.status === "fulfilled" ? threadsResult.value : null;
      if (nextThreads) {
        const snapshotId = Math.max(
          maxSeenEventIdRef.current,
          ...eventsRef.current.map(ev => ev.id),
          0,
        );
        setThreads(nextThreads.threads);
        setThreadsLoaded(true);
        setThreadsSnapshotEventId(snapshotId);
      }
      if (workersResult.status === "fulfilled") {
        setWorkers(workersResult.value.workers);
        setActiveWorkerCount(workersResult.value.active_count);
      }
      if (panelsResult.status === "fulfilled") {
        setPanels(panelsResult.value.panels);
      }

      setResourceErrors({
        folders: foldersResult.status === "fulfilled" ? null : classifyResourceError(foldersResult.reason),
        threads: threadsResult.status === "fulfilled" ? null : classifyResourceError(threadsResult.reason),
        workers: workersResult.status === "fulfilled" ? null : classifyResourceError(workersResult.reason),
        panels: panelsResult.status === "fulfilled" ? null : classifyResourceError(panelsResult.reason),
      });

      const legacyErrors = [tasksResult, archivedResult, automationsResult, inboxResult]
        .filter((res): res is PromiseRejectedResult => res.status === "rejected")
        .map(res => errorText(res.reason));
      setError(legacyErrors.length > 0 ? legacyErrors.join("；") : null);
      setLoading(false);

      // Push detail fetches asynchronously after committing top-level lists/errors so
      // a slow or hanging detail request never blocks list updates or resourceErrors.
      const nextInboxTasks = inboxResult.status === "fulfilled" ? inboxResult.value.tasks : [];
      const inboxIds = new Set(nextInboxTasks.map(item => item.task_id));
      const extraIds = [...trackedTaskIds.current].filter(id => !inboxIds.has(id));

      if (inboxResult.status === "fulfilled" || extraIds.length > 0) {
        void (async () => {
          const [nextDetailResults, fetchedExtras] = await Promise.all([
            inboxResult.status === "fulfilled"
              ? Promise.allSettled(nextInboxTasks.map(item => getInboxDetail(item.task_id)))
              : Promise.resolve([]),
            extraIds.length > 0
              ? Promise.allSettled(extraIds.map(id => getInboxDetail(id)))
              : Promise.resolve([]),
          ]);
          if (request !== generation.current) return;

          if (inboxResult.status === "fulfilled") {
            setDetails(currentDetails => {
              const prevByTaskId = new Map(currentDetails.map(d => [d.task.id, d]));
              const next: InboxDetail[] = [];
              nextInboxTasks.forEach((item, index) => {
                const res = nextDetailResults[index];
                if (res?.status === "fulfilled") {
                  next.push(res.value);
                } else {
                  const fallback = prevByTaskId.get(item.task_id);
                  if (fallback) next.push(fallback);
                }
              });
              return next;
            });
          }

          if (fetchedExtras.some(res => res.status === "fulfilled")) {
            setExtraDetails(current => {
              const next = { ...current };
              for (const res of fetchedExtras) {
                if (res.status === "fulfilled") next[res.value.task.id] = res.value;
              }
              return next;
            });
          }
        })();
      }

      const validThreadIds = nextThreads ? new Set(nextThreads.threads.map(t => t.id)) : null;
      if (validThreadIds) {
        for (const id of [...trackedThreadIds.current]) {
          if (!validThreadIds.has(id)) {
            trackedThreadIds.current.delete(id);
          }
        }
        setThreadDetails(current => {
          let changed = false;
          const next: Record<string, ThreadDetail> = {};
          for (const [id, item] of Object.entries(current)) {
            if (!validThreadIds.has(id)) {
              changed = true;
              continue;
            }
            next[id] = item;
          }
          return changed ? next : current;
        });
        setFailedThreadDetailIds(current => {
          let changed = false;
          const next = new Set(current);
          for (const id of [...next]) {
            if (!validThreadIds.has(id)) {
              next.delete(id);
              changed = true;
            }
          }
          return changed ? next : current;
        });
      }

      const cachedDetailsSnapshot = threadDetailsRef.current;
      const threadIdsToFetch = new Set<string>();
      const staleZeroPendingIds = new Set<string>();
      if (nextThreads) {
        for (const item of nextThreads.threads) {
          const cached = cachedDetailsSnapshot[item.id];
          const cachedHasPending = Boolean(
            cached && (cached.pending_approvals > 0 || cached.approvals.some(a => a.status === "pending")),
          );
          if (item.pending_approvals === 0 && cachedHasPending) {
            staleZeroPendingIds.add(item.id);
          }
          if (
            item.pending_approvals > 0
            || trackedThreadIds.current.has(item.id)
            || staleZeroPendingIds.has(item.id)
          ) {
            threadIdsToFetch.add(item.id);
          }
        }
      }

      for (const id of threadIdsToFetch) {
        const nextSeq = (threadDetailSeqRef.current[id] ?? 0) + 1;
        threadDetailSeqRef.current[id] = nextSeq;
        void getThread(id).then(
          fresh => {
            if (request !== generation.current || threadDetailSeqRef.current[id] !== nextSeq) return;
            setThreadDetails(current => ({ ...current, [id]: fresh }));
            setFailedThreadDetailIds(current => {
              if (!current.has(id)) return current;
              const next = new Set(current);
              next.delete(id);
              return next;
            });
            const resolvedIds: string[] = [];
            for (const apr of fresh.approvals) {
              if (apr.status === "approved" || apr.status === "denied") {
                setApprovalReceipts(current => ({ ...current, [apr.id]: apr }));
                setDecisions(current => ({ ...current, [apr.id]: apr.status }));
                resolvedIds.push(apr.id);
              } else if (fresh.status === "cancelled") {
                resolvedIds.push(apr.id);
              }
            }
            clearReconcileFailures(resolvedIds);
          },
          () => {
            if (request !== generation.current || threadDetailSeqRef.current[id] !== nextSeq) return;
            if (staleZeroPendingIds.has(id)) {
              // Re-fetch failed after /threads reported pending_approvals === 0:
              // drop stale pending items so expired cache never resurrects old approvals.
              setThreadDetails(current => {
                if (!current[id]) return current;
                const next = { ...current };
                delete next[id];
                return next;
              });
            }
            setFailedThreadDetailIds(current => {
              if (current.has(id)) return current;
              const next = new Set(current);
              next.add(id);
              return next;
            });
          },
        );
      }
    } catch (exc) {
      if (request === generation.current) {
        setError(errorText(exc));
        setLoading(false);
      }
    }
  }, [clearReconcileFailures]);

  useEffect(() => {
    // The UI is held in memory, so every mount needs history, not only a saved cursor.
    const stream = new EventStream(0);
    const heartbeat = watchCoreHeartbeat(signal => probeCore(API_BASE, signal), setCoreUnresponsive);
    const feed = watchAttention(getAttention, setAttention);
    attentionFeed.current = feed;
    const refreshVisibleAttention = () => {
      if (document.visibilityState === "visible") feed.refresh();
    };
    let timer: number | undefined;
    let disposed = false;
    const scheduleRefresh = () => {
      if (timer !== undefined) return;
      timer = window.setTimeout(() => { timer = undefined; void refresh(); }, 180);
    };
    stream.on(event => {
      if (disposed) return;
      if (event.id > maxSeenEventIdRef.current) {
        maxSeenEventIdRef.current = event.id;
      }
      setEvents(current => current.some(item => item.id === event.id) ? current : [...current, event].sort((a, b) => a.id - b.id));
      if (/^approvals?\./.test(event.kind)) feed.refresh();
      if (/^(task|run|result|approval|approvals|card|schedule|feedback|coordinator|adapter|subscription|usage_guard|automation\.|dossier\.stage|external\.inbox_|folder\.|thread\.|threads\.|worker\.|panel\.|pi\.)/.test(event.kind)) scheduleRefresh();
    });
    stream.onActivity(frame => {
      if (disposed) return;
      setActivities(current => reduceActivity(current, frame));
    });
    const unsubscribeProviderWaits = stream.onProviderWaits(waits => {
      if (!disposed) setProviderWaits(waits);
    });
    stream.onConnection(value => {
      if (disposed) return;
      setConnected(value);
      heartbeat.setConnected(value);
      feed.setConnected(value);
      if (value) scheduleRefresh();
    });
    void refresh();
    void stream.start();
    window.addEventListener("focus", scheduleRefresh);
    window.addEventListener("focus", refreshVisibleAttention);
    document.addEventListener("visibilitychange", refreshVisibleAttention);
    return () => {
      disposed = true;
      generation.current += 1;
      window.clearTimeout(timer);
      window.removeEventListener("focus", scheduleRefresh);
      window.removeEventListener("focus", refreshVisibleAttention);
      document.removeEventListener("visibilitychange", refreshVisibleAttention);
      attentionFeed.current = null;
      feed.dispose();
      heartbeat.dispose();
      unsubscribeProviderWaits();
      stream.close();
    };
  }, [refresh]);

  const ingest = useCallback((event: LavenderEvent) => {
    if (event.id > maxSeenEventIdRef.current) {
      maxSeenEventIdRef.current = event.id;
    }
    setEvents(current => current.some(item => item.id === event.id) ? current : [...current, event].sort((a, b) => a.id - b.id));
  }, []);
  const visibleTasks = useMemo(
    () => (demo ? [...demo.tasks.filter(item => !demoCancelled.has(item.task.id)), ...tasks] : tasks),
    [demo, demoCancelled, tasks],
  );
  const visibleEvents = useMemo(
    () => (demo ? [...events, ...demo.events] : events),
    [demo, events],
  );
  const visibleDetails = useMemo(() => {
    const byId = new Map<string, InboxDetail>();
    for (const item of details) byId.set(item.task.id, item);
    for (const [id, item] of Object.entries(extraDetails)) {
      if (!byId.has(id)) byId.set(id, item);
    }
    if (demo) {
      for (const item of demo.details) {
        if (demoCancelled.has(item.task.id)) continue;
        const added = demoFeedback[item.task.id];
        byId.set(item.task.id, added?.length ? { ...item, feedback: [...item.feedback, ...added] } : item);
      }
    }
    return [...byId.values()];
  }, [demo, demoCancelled, demoFeedback, details, extraDetails]);
  const cards = useMemo(() => buildCards(visibleEvents, visibleTasks, visibleDetails, read, decisions), [visibleEvents, visibleTasks, visibleDetails, read, decisions]);
  const pending = useMemo(() => cards.filter(card => !card.read), [cards]);
  const threadDetailValues = useMemo(() => Object.values(threadDetails), [threadDetails]);
  const approvalState = useMemo(
    () =>
      buildApprovalState({
        events: visibleEvents,
        threads,
        details: visibleDetails,
        decisions,
        folders,
        threadDetails: threadDetailValues,
        approvalReceipts,
        threadsLoaded,
        threadsSnapshotEventId,
      }),
    [
      approvalReceipts,
      decisions,
      folders,
      threadDetailValues,
      threads,
      threadsLoaded,
      threadsSnapshotEventId,
      visibleDetails,
      visibleEvents,
    ],
  );
  const pendingApprovals = approvalState.pending;
  const cancelledThreadIds = approvalState.cancelledThreadIds;
  const cancelledTaskIds = approvalState.cancelledTaskIds;
  const pendingApprovalGap = useMemo(
    () =>
      computePendingApprovalGap(
        threads,
        threadDetails,
        pendingApprovals,
        failedThreadDetailIds,
        resourceErrors.threads?.message ?? null,
        cancelledThreadIds,
        cancelledTaskIds,
      ),
    [
      cancelledTaskIds,
      cancelledThreadIds,
      failedThreadDetailIds,
      pendingApprovals,
      resourceErrors.threads?.message,
      threadDetails,
      threads,
    ],
  );
  const pendingApprovalList = useMemo(() => pendingApprovals.map(item => item.approval), [pendingApprovals]);
  useEffect(() => attentionFeed.current?.setPending(pendingApprovalList), [pendingApprovalList]);
  const approvalAttention = useMemo(() => approvalIndicator(pendingApprovalList, attention), [pendingApprovalList, attention]);
  const conversation = useMemo(() => conversationState(visibleEvents), [visibleEvents]);
  const markRead = useCallback((card: AttentionCard) => {
    if (card.kind !== "result" && card.kind !== "error" && !(card.kind === "connection" && !card.taskId)) return;
    setRead(current => {
      const next = new Set(current).add(card.id);
      try { localStorage.setItem(READ_KEY, JSON.stringify([...next])); } catch { /* Session still works. */ }
      return next;
    });
  }, []);

  const syncAfterMutation = useCallback(
    async (extra?: () => Promise<unknown>) => {
      try {
        await Promise.all([
          refresh(),
          extra ? extra().catch(() => null) : Promise.resolve(null),
        ]);
      } catch {
        // refresh records error state without masking primary mutation success.
      }
    },
    [refresh],
  );

  const decide = useCallback(async (
    approval: Approval,
    action: "approve" | "reject",
    options?: { surface?: ApprovalSurface },
  ) => {
    if (approval.id.startsWith("demo-")) {
      setDecisions(current => ({ ...current, [approval.id]: action === "approve" ? "approved" : "denied" }));
      return;
    }
    if (inFlightApprovalsRef.current.has(approval.id)) {
      return;
    }
    inFlightApprovalsRef.current.add(approval.id);
    setBusyApprovalIds(current => ({ ...current, [approval.id]: true }));

    let knownThreads = threadsRef.current;
    let knownThreadsLoaded = threadsLoadedRef.current;

    try {
      if (!knownThreadsLoaded && approval.task_id && !approval.thread_id) {
        try {
          const fresh = await getThreads();
          const snapshotId = Math.max(
            maxSeenEventIdRef.current,
            ...eventsRef.current.map(ev => ev.id),
            0,
          );
          knownThreads = fresh.threads;
          knownThreadsLoaded = true;
          setThreads(fresh.threads);
          setThreadsLoaded(true);
          setThreadsSnapshotEventId(snapshotId);
          setResourceErrors(current => ({ ...current, threads: null }));
        } catch (exc) {
          setResourceErrors(current => ({ ...current, threads: classifyResourceError(exc) }));
        }
      }

      const target = resolveApprovalTarget(
        approval,
        knownThreads,
        options?.surface ?? "chat",
        knownThreadsLoaded,
      );
      const matchedThread = approval.thread_id
        ? knownThreads.find(t => t.id === approval.thread_id)
        : approval.task_id
          ? knownThreads.find(t => t.task_id === approval.task_id)
          : undefined;
      const relatedThreadId =
        target.kind === "thread" ? target.threadId : approval.thread_id ?? matchedThread?.id ?? null;

      // Pre-POST terminal cancellation guard across all authoritative sources.
      const combinedDetailsMap = new Map<string, InboxDetail>();
      for (const item of detailsRef.current) combinedDetailsMap.set(item.task.id, item);
      for (const [id, item] of Object.entries(extraDetailsRef.current)) {
        if (!combinedDetailsMap.has(id)) combinedDetailsMap.set(id, item);
      }
      const liveState = buildApprovalState({
        events: eventsRef.current,
        threads: knownThreads,
        details: [...combinedDetailsMap.values()],
        decisions: decisionsRef.current,
        folders: foldersRef.current,
        threadDetails: Object.values(threadDetailsRef.current),
        approvalReceipts: approvalReceiptsRef.current,
        threadsLoaded: knownThreadsLoaded,
      });
      const cancelledByDetail = Boolean(
        relatedThreadId && threadDetailsRef.current[relatedThreadId]?.status === "cancelled",
      );
      const cancelledByTaskList = Boolean(
        approval.task_id
        && (liveState.taskStatuses.get(approval.task_id) === "cancelled"
          || tasksRef.current.find(t => t.task.id === approval.task_id)?.task.status === "cancelled"),
      );
      if (
        cancelledByDetail
        || cancelledByTaskList
        || isApprovalThreadCancelled(approval, liveState.cancelledThreadIds, liveState.cancelledTaskIds, knownThreads)
      ) {
        throw new Error("线程已取消，无法再提交审批");
      }

      try {
        if (target.kind === "thread") {
          const receipt = await postThreadApproval(target.threadId, target.approvalId, action);
          applyApprovalReceipt(receipt, target.threadId);
        } else if (target.kind === "inbox") {
          const res = await postInboxAction(target.taskId, { action, approval_id: target.approvalId });
          if (isReceiptRecord(res.result)) {
            applyApprovalReceipt(res.result);
          } else {
            setDecisions(current => ({
              ...current,
              [approval.id]: action === "approve" ? "approved" : "denied",
            }));
          }
        } else {
          const receipt = await postConversationApproval(target.conversationId, target.approvalId, action);
          applyApprovalReceipt(receipt, relatedThreadId);
        }

        clearReconcileFailures([approval.id]);
        attentionFeed.current?.refresh();
        await syncAfterMutation(relatedThreadId ? () => loadThreadDetail(relatedThreadId) : undefined);
      } catch (exc) {
        if (exc instanceof ApiError && exc.status === 409) {
          let reconciledReceipt: Approval | ThreadApprovalView | null = null;
          let reconciledCancelled = false;
          if (relatedThreadId) {
            const detail = await loadThreadDetail(relatedThreadId).catch(() => null);
            if (detail?.status === "cancelled") {
              reconciledCancelled = true;
            }
            const found = detail?.approvals.find(item => item.id === approval.id);
            if (found && (found.status === "approved" || found.status === "denied")) {
              reconciledReceipt = found;
              applyApprovalReceipt(found, relatedThreadId);
            }
          } else if (approval.task_id) {
            const detail = await loadTaskDetail(approval.task_id).catch(() => null);
            if (detail?.task.status === "cancelled") {
              reconciledCancelled = true;
            }
            const found = detail?.approvals.find(item => item.id === approval.id);
            if (found && (found.status === "approved" || found.status === "denied")) {
              reconciledReceipt = found;
              applyApprovalReceipt(found);
            }
          }
          attentionFeed.current?.refresh();
          await syncAfterMutation();
          if (reconciledReceipt || reconciledCancelled) {
            clearReconcileFailures([approval.id]);
            throw new ApiError(409, reconciledCancelled ? "线程已取消，已同步最新状态。" : "该审批已在其他位置处理，已同步最新回执。");
          }
          setReconcileFailedApprovalIds(current => new Set(current).add(approval.id));
          throw new ApiError(409, "状态同步失败，请刷新确认");
        }
        throw exc;
      }
    } finally {
      inFlightApprovalsRef.current.delete(approval.id);
      setBusyApprovalIds(current => {
        if (!current[approval.id]) return current;
        const next = { ...current };
        delete next[approval.id];
        return next;
      });
    }
  }, [applyApprovalReceipt, clearReconcileFailures, loadTaskDetail, loadThreadDetail, syncAfterMutation]);

  const reconcileApproval = useCallback(async (approval: Approval) => {
    if (approval.id.startsWith("demo-")) {
      clearReconcileFailures([approval.id]);
      return;
    }
    const matchedThread = approval.thread_id
      ? threadsRef.current.find(t => t.id === approval.thread_id)
      : approval.task_id
        ? threadsRef.current.find(t => t.task_id === approval.task_id)
        : undefined;
    const relatedThreadId = approval.thread_id ?? matchedThread?.id ?? null;

    if (relatedThreadId) {
      const detail = await loadThreadDetail(relatedThreadId);
      const found = detail?.approvals.find(item => item.id === approval.id);
      if (detail && (found || detail.status === "cancelled")) {
        clearReconcileFailures([approval.id]);
      }
    } else if (approval.task_id) {
      const detail = await loadTaskDetail(approval.task_id);
      const found = detail?.approvals.find(item => item.id === approval.id);
      if (detail && (found || detail.task.status === "cancelled")) {
        clearReconcileFailures([approval.id]);
      }
    } else {
      await refresh();
      clearReconcileFailures([approval.id]);
    }
    await syncAfterMutation();
  }, [clearReconcileFailures, loadTaskDetail, loadThreadDetail, refresh, syncAfterMutation]);

  const act = useCallback(async (taskId: string, request: InboxActionRequest) => {
    if (taskId.startsWith("demo-")) {
      if (request.action === "cancel") setDemoCancelled(current => new Set(current).add(taskId));
      return;
    }
    await postInboxAction(taskId, request);
    await syncAfterMutation();
  }, [syncAfterMutation]);

  const sendTaskInstruction = useCallback(async (taskId: string, rawText: string) => {
    const text = rawText.trim();
    if (!text) return;
    if (taskId.startsWith("demo-")) {
      const next: Feedback = {
        id: `demo-fb-${Date.now()}`,
        created_at: new Date().toISOString(),
        task_id: taskId,
        text,
        trust: "user_typed",
        mode: "immediate",
        consumed_by_run_id: null,
        goal: null,
        verify: null,
        budget: null,
      };
      setDemoFeedback(current => ({ ...current, [taskId]: [...(current[taskId] ?? []), next] }));
      return;
    }
    const taskItem = visibleTasks.find(item => item.task.id === taskId);
    const latestRun = taskItem?.runs[taskItem.runs.length - 1];
    const isStuckQuestion = taskItem?.task.status === "waiting_user" && latestRun?.status === "stuck";
    await postInboxAction(
      taskId,
      isStuckQuestion
        ? { action: "answer", answer: text }
        : { action: "feedback", text, mode: "immediate" },
    );
    await syncAfterMutation(() => loadTaskDetail(taskId));
  }, [loadTaskDetail, syncAfterMutation, visibleTasks]);

  const registerFolder = useCallback(async (rootPath: string) => {
    const folder = await apiRegisterFolder(rootPath);
    setFolders(current =>
      current.some(item => item.id === folder.id)
        ? current
        : [...current, folder].sort((a, b) => a.root_path.localeCompare(b.root_path)),
    );
    await syncAfterMutation();
    return folder;
  }, [syncAfterMutation]);

  const removeFolder = useCallback(async (folderId: string) => {
    await apiRemoveFolder(folderId);
    setFolders(current => current.filter(item => item.id !== folderId));
    await syncAfterMutation();
  }, [syncAfterMutation]);

  const createThread = useCallback(async (payload: ThreadCreateRequest) => {
    const detail = await apiCreateThread(payload);
    trackedThreadIds.current.add(detail.id);
    setThreadDetails(current => ({ ...current, [detail.id]: detail }));
    setThreads(current => (current.some(t => t.id === detail.id) ? current : [detail, ...current]));
    await syncAfterMutation();
    return detail;
  }, [syncAfterMutation]);

  const promptThread = useCallback(async (threadId: string, text: string): Promise<ThreadPromptResponse> => {
    const res = await apiPromptThread(threadId, text);
    await syncAfterMutation(() => loadThreadDetail(threadId));
    return res;
  }, [loadThreadDetail, syncAfterMutation]);

  const cancelThread = useCallback(async (threadId: string, cancelWholeThread = false): Promise<ThreadCancelResponse> => {
    const res = await apiCancelThread(threadId, cancelWholeThread);
    if (cancelWholeThread) {
      setThreads(current => current.map(item => (item.id === threadId ? { ...item, status: "cancelled", active: false } : item)));
    }
    await syncAfterMutation(() => loadThreadDetail(threadId));
    return res;
  }, [loadThreadDetail, syncAfterMutation]);

  const pauseWorker = useCallback(async (workerId: string) => {
    const updated = await apiPauseWorker(workerId);
    setWorkers(current => current.map(item => (item.id === updated.id ? updated : item)));
    await syncAfterMutation();
    return updated;
  }, [syncAfterMutation]);

  const resumeWorker = useCallback(async (workerId: string) => {
    const updated = await apiResumeWorker(workerId);
    setWorkers(current => current.map(item => (item.id === updated.id ? updated : item)));
    await syncAfterMutation();
    return updated;
  }, [syncAfterMutation]);

  return {
    events: visibleEvents,
    activities,
    providerWaits,
    tasks: visibleTasks,
    archivedTasks,
    automations,
    details: visibleDetails,
    folders,
    threads,
    threadsLoaded,
    threadDetails,
    failedThreadDetailIds,
    workers,
    activeWorkerCount,
    panels,
    resourceErrors,
    cards,
    pending,
    pendingApprovals,
    pendingApprovalGap,
    approvalAttention,
    cancelledThreadIds,
    cancelledTaskIds,
    conversation,
    loading,
    connected,
    coreUnresponsive,
    error,
    decisions,
    approvalReceipts,
    busyApprovalIds,
    reconcileFailedApprovalIds,
    demoEnabled,
    setDemoEnabled,
    refresh,
    ingest,
    markRead,
    decide,
    reconcileApproval,
    act,
    loadTaskDetail,
    loadThreadDetail,
    sendTaskInstruction,
    registerFolder,
    removeFolder,
    createThread,
    promptThread,
    cancelThread,
    pauseWorker,
    resumeWorker,
    inbox,
  };
}
