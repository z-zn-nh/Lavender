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
  getEvents,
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
  const [threadsSnapshotTimeMs, setThreadsSnapshotTimeMs] = useState<number | undefined>(undefined);
  const [locallyCancelledThreadIds, setLocallyCancelledThreadIds] = useState<Set<string>>(() => new Set());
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
  const threadsSnapshotEventIdRef = useRef(threadsSnapshotEventId);
  threadsSnapshotEventIdRef.current = threadsSnapshotEventId;
  const threadsSnapshotTimeMsRef = useRef(threadsSnapshotTimeMs);
  threadsSnapshotTimeMsRef.current = threadsSnapshotTimeMs;
  const locallyCancelledThreadIdsRef = useRef(locallyCancelledThreadIds);
  locallyCancelledThreadIdsRef.current = locallyCancelledThreadIds;
  const failedThreadDetailIdsRef = useRef(failedThreadDetailIds);
  failedThreadDetailIdsRef.current = failedThreadDetailIds;
  const reconcileFailedApprovalIdsRef = useRef(reconcileFailedApprovalIds);
  reconcileFailedApprovalIdsRef.current = reconcileFailedApprovalIds;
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

  const markReconcileFailed = useCallback((approvalId: string) => {
    if (!approvalId) return;
    if (!reconcileFailedApprovalIdsRef.current.has(approvalId)) {
      const next = new Set(reconcileFailedApprovalIdsRef.current);
      next.add(approvalId);
      reconcileFailedApprovalIdsRef.current = next;
    }
    setReconcileFailedApprovalIds(current => {
      if (current.has(approvalId)) return current;
      const next = new Set(current);
      next.add(approvalId);
      return next;
    });
  }, []);

  const clearReconcileFailures = useCallback((ids: Iterable<string>) => {
    const idList = [...ids].filter(Boolean);
    if (idList.length === 0) return;
    if (reconcileFailedApprovalIdsRef.current.size > 0) {
      const nextRef = new Set(reconcileFailedApprovalIdsRef.current);
      let refChanged = false;
      for (const id of idList) {
        if (nextRef.delete(id)) refChanged = true;
      }
      if (refChanged) {
        reconcileFailedApprovalIdsRef.current = nextRef;
      }
    }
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

  const refresh = useCallback(async (): Promise<boolean> => {
    const request = ++generation.current;
    const threadsFetchStartedEventId = Math.max(
      maxSeenEventIdRef.current,
      ...eventsRef.current.map(ev => ev.id),
      0,
    );
    const threadsFetchStartedAtMs = Date.now();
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
      if (request !== generation.current) return false;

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
        setThreads(nextThreads.threads);
        setThreadsLoaded(true);
        threadsSnapshotEventIdRef.current = threadsFetchStartedEventId;
        threadsSnapshotTimeMsRef.current = threadsFetchStartedAtMs;
        setThreadsSnapshotEventId(threadsFetchStartedEventId);
        setThreadsSnapshotTimeMs(threadsFetchStartedAtMs);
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
            if (staleZeroPendingIds.has(id)) {
              const nonPending = item.approvals.filter(a => a.status !== "pending");
              if (item.pending_approvals !== 0 || nonPending.length !== item.approvals.length) {
                changed = true;
                next[id] = { ...item, pending_approvals: 0, approvals: nonPending };
                continue;
              }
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
      return legacyErrors.length === 0 && threadsResult.status === "fulfilled";
    } catch (exc) {
      if (request === generation.current) {
        setError(errorText(exc));
        setLoading(false);
      }
      return false;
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
        threadsSnapshotTimeMs,
        locallyCancelledThreadIds,
        failedThreadDetailIds,
      }),
    [
      approvalReceipts,
      decisions,
      failedThreadDetailIds,
      folders,
      locallyCancelledThreadIds,
      threadDetailValues,
      threads,
      threadsLoaded,
      threadsSnapshotEventId,
      threadsSnapshotTimeMs,
      visibleDetails,
      visibleEvents,
    ],
  );
  const approvalStateRef = useRef(approvalState);
  approvalStateRef.current = approvalState;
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
    if (reconcileFailedApprovalIdsRef.current.has(approval.id)) {
      throw new ApiError(409, "状态同步失败，请刷新确认");
    }
    if (inFlightApprovalsRef.current.has(approval.id)) {
      return;
    }
    inFlightApprovalsRef.current.add(approval.id);
    setBusyApprovalIds(current => ({ ...current, [approval.id]: true }));

    let knownThreads = threadsRef.current;
    let knownThreadsLoaded = threadsLoadedRef.current;
    let liveSnapshotEventId = threadsSnapshotEventIdRef.current;
    let liveSnapshotTimeMs = threadsSnapshotTimeMsRef.current;

    try {
      if (!knownThreadsLoaded && approval.task_id && !approval.thread_id) {
        const threadsFetchStartedEventId = Math.max(
          maxSeenEventIdRef.current,
          ...eventsRef.current.map(ev => ev.id),
          0,
        );
        const threadsFetchStartedAtMs = Date.now();
        try {
          const fresh = await getThreads();
          knownThreads = fresh.threads;
          knownThreadsLoaded = true;
          liveSnapshotEventId = threadsFetchStartedEventId;
          liveSnapshotTimeMs = threadsFetchStartedAtMs;
          threadsSnapshotEventIdRef.current = threadsFetchStartedEventId;
          threadsSnapshotTimeMsRef.current = threadsFetchStartedAtMs;
          setThreads(fresh.threads);
          setThreadsLoaded(true);
          setThreadsSnapshotEventId(threadsFetchStartedEventId);
          setThreadsSnapshotTimeMs(threadsFetchStartedAtMs);
          setResourceErrors(current => ({ ...current, threads: null }));
        } catch (exc) {
          setResourceErrors(current => ({ ...current, threads: classifyResourceError(exc) }));
        }
      }

      // Build unified approval state BEFORE target resolution and cancellation checks so
      // raw approvals missing thread_id/task_id are normalized via threadDetails/byId first.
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
        threadsSnapshotEventId: liveSnapshotEventId,
        threadsSnapshotTimeMs: liveSnapshotTimeMs,
        locallyCancelledThreadIds: locallyCancelledThreadIdsRef.current,
        failedThreadDetailIds: failedThreadDetailIdsRef.current,
      });
      const normalizedApproval = liveState.byId.get(approval.id) ?? approval;

      const target = resolveApprovalTarget(
        normalizedApproval,
        knownThreads,
        options?.surface ?? "chat",
        knownThreadsLoaded,
      );
      const matchedThread = normalizedApproval.thread_id
        ? knownThreads.find(t => t.id === normalizedApproval.thread_id)
        : normalizedApproval.task_id
          ? knownThreads.find(t => t.task_id === normalizedApproval.task_id)
          : undefined;
      const relatedThreadId =
        target.kind === "thread" ? target.threadId : normalizedApproval.thread_id ?? matchedThread?.id ?? null;

      const cancelledByDetail = Boolean(
        relatedThreadId
        && (threadDetailsRef.current[relatedThreadId]?.status === "cancelled"
          || locallyCancelledThreadIdsRef.current.has(relatedThreadId)),
      );
      const cancelledByTaskList = Boolean(
        normalizedApproval.task_id
        && (liveState.taskStatuses.get(normalizedApproval.task_id) === "cancelled"
          || tasksRef.current.find(t => t.task.id === normalizedApproval.task_id)?.task.status === "cancelled"),
      );
      if (
        cancelledByDetail
        || cancelledByTaskList
        || isApprovalThreadCancelled(normalizedApproval, liveState.cancelledThreadIds, liveState.cancelledTaskIds, knownThreads)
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
          } else if (normalizedApproval.task_id) {
            const detail = await loadTaskDetail(normalizedApproval.task_id).catch(() => null);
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
          markReconcileFailed(approval.id);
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
  }, [applyApprovalReceipt, clearReconcileFailures, loadTaskDetail, loadThreadDetail, markReconcileFailed, syncAfterMutation]);

  const reconcileApproval = useCallback(async (approval: Approval) => {
    if (approval.id.startsWith("demo-")) {
      clearReconcileFailures([approval.id]);
      return;
    }
    const normalized = approvalStateRef.current.byId.get(approval.id) ?? approval;
    const matchedThread = normalized.thread_id
      ? threadsRef.current.find(t => t.id === normalized.thread_id)
      : normalized.task_id
        ? threadsRef.current.find(t => t.task_id === normalized.task_id)
        : undefined;
    const relatedThreadId = normalized.thread_id ?? matchedThread?.id ?? null;

    if (relatedThreadId) {
      const detail = await loadThreadDetail(relatedThreadId);
      const found = detail?.approvals.find(item => item.id === approval.id);
      if (detail && (found || detail.status === "cancelled")) {
        clearReconcileFailures([approval.id]);
      } else {
        throw new Error("未能确认该线程审批的最新状态，请稍后重试。");
      }
    } else if (normalized.task_id) {
      const detail = await loadTaskDetail(normalized.task_id);
      const found = detail?.approvals.find(item => item.id === approval.id);
      if (detail && (found || detail.task.status === "cancelled")) {
        clearReconcileFailures([approval.id]);
      } else {
        throw new Error("未能确认该任务审批的最新状态，请稍后重试。");
      }
    } else {
      const delta = await getEvents(maxSeenEventIdRef.current);
      const fetchedEvents = [...delta.events];
      const hasDecisionInEvents = (list: readonly LavenderEvent[]) =>
        list.some(ev => {
          const p = ev.payload;
          const id = typeof p.id === "string" ? p.id : typeof p.approval_id === "string" ? p.approval_id : "";
          return (
            id === approval.id
            && (ev.kind === "approval.decided" || ev.kind === "approvals.router_approved")
          );
        });
      let resolvedInStream = hasDecisionInEvents(fetchedEvents);
      if (!resolvedInStream) {
        const full = await getEvents(0);
        fetchedEvents.push(...full.events);
        resolvedInStream = hasDecisionInEvents(full.events);
      }
      if (fetchedEvents.length > 0) {
        for (const ev of fetchedEvents) {
          if (ev.id > maxSeenEventIdRef.current) {
            maxSeenEventIdRef.current = ev.id;
          }
        }
        setEvents(current => {
          const byId = new Map<number, LavenderEvent>();
          for (const ev of current) byId.set(ev.id, ev);
          for (const ev of fetchedEvents) byId.set(ev.id, ev);
          return [...byId.values()].sort((a, b) => a.id - b.id);
        });
      }
      const refreshed = await refresh();
      if (resolvedInStream || refreshed) {
        clearReconcileFailures([approval.id]);
      } else {
        throw new Error("状态同步失败，请稍后重试。");
      }
      return;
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
      if (!locallyCancelledThreadIdsRef.current.has(threadId)) {
        const nextCancelled = new Set(locallyCancelledThreadIdsRef.current);
        nextCancelled.add(threadId);
        locallyCancelledThreadIdsRef.current = nextCancelled;
      }
      setLocallyCancelledThreadIds(current => {
        if (current.has(threadId)) return current;
        const next = new Set(current);
        next.add(threadId);
        return next;
      });
      setThreads(current =>
        current.map(item => (item.id === threadId ? { ...item, status: "cancelled", active: false } : item)),
      );
      setThreadDetails(current => {
        const existing = current[threadId];
        if (!existing) return current;
        return {
          ...current,
          [threadId]: { ...existing, status: "cancelled", active: false },
        };
      });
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
    approvalState,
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
