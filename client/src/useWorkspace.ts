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
  createCoalescedThreadDetailScheduler,
  isApprovalThreadCancelled,
  REPLAY_REFRESH_RETRY_DELAYS_MS,
  reconcileApprovalEventsPaginated,
  reconcileRefreshedThreads,
  resolveApprovalTarget,
} from "./v5WorkspaceModel";
import type { ApprovalOwnershipHint, ApprovalSurface } from "./v5WorkspaceModel";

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
  const [approvalHints, setApprovalHints] = useState<Record<string, ApprovalOwnershipHint>>({});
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
  const threadFreshnessCounterRef = useRef(0);
  const threadDetailVersionRef = useRef<Record<string, number>>({});
  const inFlightThreadDetailVersionRef = useRef<Record<string, number>>({});
  const lastCommittedThreadsFetchVersionRef = useRef(0);
  const reconcileFallbackCursorRef = useRef<Record<string, number>>({});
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
  const approvalHintsRef = useRef(approvalHints);
  approvalHintsRef.current = approvalHints;
  const inFlightApprovalsRef = useRef<Set<string>>(new Set());
  const onRefreshSettledRef = useRef<((threadsOk: boolean, requestGen: number) => void) | null>(null);

  const recordApprovalHints = useCallback(
    (entries: ReadonlyArray<{ id: string; hint: Partial<ApprovalOwnershipHint> }>) => {
      if (entries.length === 0) return;
      const mergeInto = (current: Record<string, ApprovalOwnershipHint>) => {
        let next: Record<string, ApprovalOwnershipHint> | null = null;
        for (const { id, hint } of entries) {
          if (!id) continue;
          const base = next ?? current;
          const prev = base[id];
          const thread_id = hint.thread_id ?? prev?.thread_id ?? null;
          const task_id = hint.task_id ?? prev?.task_id ?? null;
          const folder_id = hint.folder_id ?? prev?.folder_id ?? null;
          const role = hint.role ?? prev?.role ?? null;
          const generation = hint.generation ?? prev?.generation ?? null;
          if (!thread_id && !task_id && !folder_id && !role && generation == null) continue;
          if (
            prev
            && prev.thread_id === thread_id
            && prev.task_id === task_id
            && prev.folder_id === folder_id
            && prev.role === role
            && prev.generation === generation
          ) {
            continue;
          }
          if (!next) next = { ...current };
          next[id] = { thread_id, task_id, folder_id, role, generation };
        }
        return next ?? current;
      };
      const updatedRef = mergeInto(approvalHintsRef.current);
      if (updatedRef !== approvalHintsRef.current) {
        approvalHintsRef.current = updatedRef;
      }
      setApprovalHints(mergeInto);
    },
    [],
  );

  const syncThreadRowFromDetail = useCallback((fresh: ThreadDetail, detailFetchVersion?: number) => {
    if (
      detailFetchVersion !== undefined
      && threadsLoadedRef.current
      && detailFetchVersion < lastCommittedThreadsFetchVersionRef.current
    ) {
      return;
    }
    const locallyCancelled = locallyCancelledThreadIdsRef.current.has(fresh.id);
    const effectiveStatus = locallyCancelled ? "cancelled" : fresh.status;
    const effectiveActive = locallyCancelled ? false : fresh.active;
    const effectivePending = locallyCancelled ? 0 : fresh.pending_approvals;
    const toThreadView = (): ThreadView => {
      const {
        root_path: _rootPath,
        has_session: _hasSession,
        capabilities: _capabilities,
        approvals: _approvals,
        ...baseView
      } = fresh;
      return {
        ...baseView,
        status: effectiveStatus,
        active: effectiveActive,
        pending_approvals: effectivePending,
      };
    };
    const updateRows = (current: ThreadView[]) => {
      let found = false;
      let changed = false;
      const next = current.map(item => {
        if (item.id !== fresh.id) return item;
        found = true;
        const alreadySame =
          item.status === effectiveStatus
          && item.active === effectiveActive
          && item.pending_approvals === effectivePending
          && item.generation === fresh.generation
          && item.latest_run?.id === fresh.latest_run?.id
          && item.latest_run?.status === fresh.latest_run?.status;
        if (alreadySame) return item;
        changed = true;
        return {
          ...item,
          status: effectiveStatus,
          active: effectiveActive,
          pending_approvals: effectivePending,
          generation: fresh.generation,
          latest_run: fresh.latest_run,
        };
      });
      if (!found) {
        return [toThreadView(), ...current];
      }
      return changed ? next : current;
    };
    const nextRef = updateRows(threadsRef.current);
    if (nextRef !== threadsRef.current) {
      threadsRef.current = nextRef;
    }
    setThreads(updateRows);
  }, []);

  const mergeFetchedEvents = useCallback((incoming: readonly LavenderEvent[]) => {
    if (incoming.length === 0) return;
    for (const ev of incoming) {
      if (ev.id > maxSeenEventIdRef.current) {
        maxSeenEventIdRef.current = ev.id;
      }
    }
    setEvents(current => {
      const byId = new Map<number, LavenderEvent>();
      for (const ev of current) byId.set(ev.id, ev);
      for (const ev of incoming) byId.set(ev.id, ev);
      return [...byId.values()].sort((a, b) => a.id - b.id);
    });
  }, []);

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
    for (const id of idList) {
      delete reconcileFallbackCursorRef.current[id];
    }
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
      recordApprovalHints([
        {
          id: normalized.id,
          hint: {
            thread_id: normalized.thread_id ?? null,
            task_id: normalized.task_id ?? null,
            folder_id: normalized.folder_id ?? null,
            role: normalized.role ?? null,
            generation: normalized.generation ?? null,
          },
        },
      ]);
      setApprovalReceipts(current => ({ ...current, [normalized.id]: normalized }));
      if (normalized.status === "approved" || normalized.status === "denied") {
        setDecisions(current => ({ ...current, [normalized.id]: normalized.status }));
        clearReconcileFailures([normalized.id]);
      }
    },
    [clearReconcileFailures, recordApprovalHints],
  );

  const loadTaskDetail = useCallback(async (taskId: string) => {
    if (!taskId || taskId.startsWith("demo-")) return null;
    trackedTaskIds.current.add(taskId);
    const detail = await getInboxDetail(taskId);
    setExtraDetails(current => ({ ...current, [taskId]: detail }));
    recordApprovalHints(
      detail.approvals.map(apr => ({
        id: apr.id,
        hint: {
          thread_id: apr.thread_id ?? null,
          task_id: apr.task_id ?? detail.task.id,
          folder_id: apr.folder_id ?? null,
          role: apr.role ?? null,
          generation: apr.generation ?? null,
        },
      })),
    );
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
  }, [clearReconcileFailures, recordApprovalHints]);

  const loadThreadDetail = useCallback(async (threadId: string) => {
    if (!threadId) return null;
    trackedThreadIds.current.add(threadId);
    const seq = (threadDetailSeqRef.current[threadId] ?? 0) + 1;
    threadDetailSeqRef.current[threadId] = seq;
    const fetchVersion = ++threadFreshnessCounterRef.current;
    inFlightThreadDetailVersionRef.current[threadId] = fetchVersion;
    try {
      const detail = await getThread(threadId);
      if (threadDetailSeqRef.current[threadId] !== seq) return null;
      delete inFlightThreadDetailVersionRef.current[threadId];
      threadDetailVersionRef.current[threadId] = Math.max(
        threadDetailVersionRef.current[threadId] ?? 0,
        fetchVersion,
      );
      recordApprovalHints(
        detail.approvals.map(apr => ({
          id: apr.id,
          hint: {
            thread_id: detail.id,
            task_id: detail.task_id,
            folder_id: detail.folder_id,
            role: detail.role,
            generation: detail.generation,
          },
        })),
      );
      threadDetailsRef.current = { ...threadDetailsRef.current, [threadId]: detail };
      setThreadDetails(current => ({ ...current, [threadId]: detail }));
      syncThreadRowFromDetail(detail, fetchVersion);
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
        delete inFlightThreadDetailVersionRef.current[threadId];
        setFailedThreadDetailIds(current => {
          if (current.has(threadId)) return current;
          const next = new Set(current);
          next.add(threadId);
          return next;
        });
      }
      throw exc;
    }
  }, [clearReconcileFailures, recordApprovalHints, syncThreadRowFromDetail]);

  const refresh = useCallback(async (): Promise<boolean> => {
    const request = ++generation.current;
    const threadsFetchVersion = ++threadFreshnessCounterRef.current;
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

      const cachedDetailsSnapshot = threadDetailsRef.current;
      const nextThreads =
        threadsResult.status === "fulfilled"
        && threadsFetchVersion >= lastCommittedThreadsFetchVersionRef.current
          ? threadsResult.value
          : null;
      const reconciledThreads = nextThreads
        ? reconcileRefreshedThreads({
            fetchedThreads: nextThreads.threads,
            threadsFetchVersion,
            cachedDetails: cachedDetailsSnapshot,
            threadDetailVersions: threadDetailVersionRef.current,
            inFlightThreadDetailVersions: inFlightThreadDetailVersionRef.current,
            trackedThreadIds: trackedThreadIds.current,
            locallyCancelledThreadIds: locallyCancelledThreadIdsRef.current,
            currentThreads: threadsRef.current,
          })
        : null;
      if (reconciledThreads) {
        lastCommittedThreadsFetchVersionRef.current = Math.max(
          lastCommittedThreadsFetchVersionRef.current,
          threadsFetchVersion,
        );
        threadsRef.current = reconciledThreads.threads;
        threadsLoadedRef.current = true;
        setThreads(reconciledThreads.threads);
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

          const inboxHintEntries: Array<{ id: string; hint: Partial<ApprovalOwnershipHint> }> = [];
          for (const res of [...nextDetailResults, ...fetchedExtras]) {
            if (res?.status !== "fulfilled") continue;
            for (const apr of res.value.approvals) {
              inboxHintEntries.push({
                id: apr.id,
                hint: {
                  thread_id: apr.thread_id ?? null,
                  task_id: apr.task_id ?? res.value.task.id,
                  folder_id: apr.folder_id ?? null,
                  role: apr.role ?? null,
                  generation: apr.generation ?? null,
                },
              });
            }
          }
          recordApprovalHints(inboxHintEntries);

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

      // Persist ownership hints before any pending cache stripping or deletion so
      // ID-less approval events keep their thread/task ownership monotonically.
      const cachedHintEntries: Array<{ id: string; hint: Partial<ApprovalOwnershipHint> }> = [];
      for (const cached of Object.values(cachedDetailsSnapshot)) {
        for (const apr of cached.approvals) {
          cachedHintEntries.push({
            id: apr.id,
            hint: {
              thread_id: cached.id,
              task_id: cached.task_id,
              folder_id: cached.folder_id,
              role: cached.role,
              generation: cached.generation,
            },
          });
        }
      }
      recordApprovalHints(cachedHintEntries);

      const threadIdsToFetch = reconciledThreads?.threadIdsToFetch ?? new Set<string>();
      const staleZeroPendingIds = reconciledThreads?.staleZeroPendingIds ?? new Set<string>();
      const validThreadIds = reconciledThreads
        ? new Set(reconciledThreads.threads.map(t => t.id))
        : null;
      if (validThreadIds) {
        for (const id of [...trackedThreadIds.current]) {
          if (
            !validThreadIds.has(id)
            && (threadDetailVersionRef.current[id] ?? 0) <= threadsFetchVersion
            && (inFlightThreadDetailVersionRef.current[id] ?? 0) <= threadsFetchVersion
          ) {
            trackedThreadIds.current.delete(id);
          }
        }
        setThreadDetails(current => {
          let changed = false;
          const next: Record<string, ThreadDetail> = {};
          for (const [id, item] of Object.entries(current)) {
            const hasFresher =
              (threadDetailVersionRef.current[id] ?? 0) > threadsFetchVersion
              || (inFlightThreadDetailVersionRef.current[id] ?? 0) > threadsFetchVersion;
            if (!validThreadIds.has(id) && !hasFresher) {
              changed = true;
              continue;
            }
            if (staleZeroPendingIds.has(id) && !hasFresher) {
              const nonPending = item.approvals.filter(a => a.status !== "pending");
              if (item.pending_approvals !== 0 || nonPending.length !== item.approvals.length) {
                changed = true;
                next[id] = { ...item, pending_approvals: 0, approvals: nonPending };
                continue;
              }
            }
            next[id] = item;
          }
          if (changed) {
            threadDetailsRef.current = next;
            return next;
          }
          return current;
        });
        setFailedThreadDetailIds(current => {
          let changed = false;
          const next = new Set(current);
          for (const id of [...next]) {
            if (
              !validThreadIds.has(id)
              && (threadDetailVersionRef.current[id] ?? 0) <= threadsFetchVersion
              && (inFlightThreadDetailVersionRef.current[id] ?? 0) <= threadsFetchVersion
            ) {
              next.delete(id);
              changed = true;
            }
          }
          return changed ? next : current;
        });
      }

      for (const id of threadIdsToFetch) {
        // Never preempt a newer detail commit or newer in-flight detail fetch.
        if (
          (threadDetailVersionRef.current[id] ?? 0) > threadsFetchVersion
          || (inFlightThreadDetailVersionRef.current[id] ?? 0) > threadsFetchVersion
        ) {
          continue;
        }
        const nextSeq = (threadDetailSeqRef.current[id] ?? 0) + 1;
        threadDetailSeqRef.current[id] = nextSeq;
        const detailFetchVersion = ++threadFreshnessCounterRef.current;
        inFlightThreadDetailVersionRef.current[id] = detailFetchVersion;
        void getThread(id).then(
          fresh => {
            if (threadDetailSeqRef.current[id] === nextSeq) {
              delete inFlightThreadDetailVersionRef.current[id];
            }
            if (request !== generation.current || threadDetailSeqRef.current[id] !== nextSeq) return;
            threadDetailVersionRef.current[id] = Math.max(
              threadDetailVersionRef.current[id] ?? 0,
              detailFetchVersion,
            );
            recordApprovalHints(
              fresh.approvals.map(apr => ({
                id: apr.id,
                hint: {
                  thread_id: fresh.id,
                  task_id: fresh.task_id,
                  folder_id: fresh.folder_id,
                  role: fresh.role,
                  generation: fresh.generation,
                },
              })),
            );
            threadDetailsRef.current = { ...threadDetailsRef.current, [id]: fresh };
            setThreadDetails(current => ({ ...current, [id]: fresh }));
            syncThreadRowFromDetail(fresh, detailFetchVersion);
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
            if (threadDetailSeqRef.current[id] === nextSeq) {
              delete inFlightThreadDetailVersionRef.current[id];
            }
            if (request !== generation.current || threadDetailSeqRef.current[id] !== nextSeq) return;
            if (
              staleZeroPendingIds.has(id)
              && (threadDetailVersionRef.current[id] ?? 0) <= threadsFetchVersion
            ) {
              setThreadDetails(current => {
                if (!current[id]) return current;
                const next = { ...current };
                delete next[id];
                threadDetailsRef.current = next;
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
      const threadsOk = threadsResult.status === "fulfilled";
      onRefreshSettledRef.current?.(threadsOk, request);
      return legacyErrors.length === 0 && threadsOk;
    } catch (exc) {
      if (request === generation.current) {
        setError(errorText(exc));
        setLoading(false);
        onRefreshSettledRef.current?.(false, request);
      }
      return false;
    }
  }, [clearReconcileFailures, recordApprovalHints, syncThreadRowFromDetail]);

  useEffect(() => {
    // The UI is held in memory, so every mount needs history, not only a saved cursor.
    const stream = new EventStream(0);
    const heartbeat = watchCoreHeartbeat(signal => probeCore(API_BASE, signal), setCoreUnresponsive);
    const feed = watchAttention(getAttention, setAttention);
    let timer: number | undefined;
    let replayRetryTimer: number | undefined;
    let disposed = false;
    let streamConnected = false;
    let deferredStreamRefresh = false;
    let deferredAttentionRefresh = false;
    let deferredAttentionConnect = false;
    let currentFrameHistoricalAfterSync = false;
    let replaySyncPending = false;
    let replaySyncMinGen = 0;
    let replayRetryAttempt = 0;
    const clearReplayRetryTimer = () => {
      if (replayRetryTimer !== undefined) {
        window.clearTimeout(replayRetryTimer);
        replayRetryTimer = undefined;
      }
    };
    const resetReplayRetry = () => {
      clearReplayRetryTimer();
      replaySyncPending = false;
      replayRetryAttempt = 0;
    };
    const enqueueRefresh = () => {
      if (timer !== undefined) return;
      timer = window.setTimeout(() => { timer = undefined; void refresh(); }, 180);
    };
    const pausePendingStreamRefreshForReplay = () => {
      if (timer !== undefined) {
        window.clearTimeout(timer);
        timer = undefined;
        deferredStreamRefresh = true;
      }
    };
    const detailScheduler = createCoalescedThreadDetailScheduler({
      loadDetail: loadThreadDetail,
      onReplayComplete: () => {
        if (disposed) return;
        if (deferredAttentionConnect) {
          deferredAttentionConnect = false;
          deferredAttentionRefresh = false;
          feed.setConnected(true);
        } else if (deferredAttentionRefresh) {
          deferredAttentionRefresh = false;
          feed.refresh();
        }
        if (deferredStreamRefresh) {
          deferredStreamRefresh = false;
          clearReplayRetryTimer();
          replaySyncPending = true;
          replaySyncMinGen = generation.current;
          replayRetryAttempt = 0;
          enqueueRefresh();
        }
      },
    });
    onRefreshSettledRef.current = (threadsOk, requestGen) => {
      if (disposed) return;
      if (!replaySyncPending || requestGen <= replaySyncMinGen) return;
      if (threadsOk) {
        resetReplayRetry();
        return;
      }
      if (!streamConnected || detailScheduler.isInReplayWindow()) return;
      if (timer !== undefined || replayRetryTimer !== undefined) return;
      if (replayRetryAttempt >= REPLAY_REFRESH_RETRY_DELAYS_MS.length) {
        replaySyncPending = false;
        return;
      }
      const delayMs = REPLAY_REFRESH_RETRY_DELAYS_MS[replayRetryAttempt];
      replayRetryAttempt += 1;
      replayRetryTimer = window.setTimeout(() => {
        replayRetryTimer = undefined;
        if (disposed || !streamConnected || !replaySyncPending || detailScheduler.isInReplayWindow()) return;
        if (timer !== undefined) return;
        void refresh();
      }, delayMs);
    };
    const scheduleRefresh = () => {
      if (detailScheduler.isInReplayWindow()) {
        pausePendingStreamRefreshForReplay();
        deferredStreamRefresh = true;
        return;
      }
      if (currentFrameHistoricalAfterSync) {
        return;
      }
      enqueueRefresh();
    };
    attentionFeed.current = feed;
    const refreshVisibleAttention = () => {
      if (document.visibilityState !== "visible") return;
      if (detailScheduler.isInReplayWindow()) {
        deferredAttentionRefresh = true;
        return;
      }
      feed.refresh();
    };
    stream.on(event => {
      if (disposed) return;
      if (event.id > maxSeenEventIdRef.current) {
        maxSeenEventIdRef.current = event.id;
      }
      const isHistoricalReplayFrame = detailScheduler.noteStreamFrame(event.created_at);
      if (detailScheduler.isInReplayWindow()) {
        pausePendingStreamRefreshForReplay();
      }
      currentFrameHistoricalAfterSync = isHistoricalReplayFrame && !detailScheduler.isInReplayWindow();
      try {
        setEvents(current => current.some(item => item.id === event.id) ? current : [...current, event].sort((a, b) => a.id - b.id));
        if (
          event.kind === "approvals.created"
          || event.kind === "approval.reassigned"
          || event.kind === "approval.decided"
          || event.kind === "approvals.router_approved"
        ) {
          const p = event.payload ?? {};
          const approvalId =
            typeof p.id === "string"
              ? p.id
              : typeof p.approval_id === "string"
                ? p.approval_id
                : "";
          const payloadThreadId = typeof p.thread_id === "string" ? p.thread_id : null;
          const payloadTaskId = typeof p.task_id === "string" ? p.task_id : null;
          const matchedThread = payloadThreadId
            ? threadsRef.current.find(t => t.id === payloadThreadId)
            : payloadTaskId
              ? threadsRef.current.find(t => t.task_id === payloadTaskId)
              : undefined;
          const resolvedThreadId =
            payloadThreadId
            ?? matchedThread?.id
            ?? (approvalId ? approvalHintsRef.current[approvalId]?.thread_id ?? null : null);
          if (approvalId) {
            recordApprovalHints([
              {
                id: approvalId,
                hint: {
                  thread_id: resolvedThreadId,
                  task_id: payloadTaskId ?? matchedThread?.task_id ?? null,
                  folder_id:
                    typeof p.folder_id === "string"
                      ? p.folder_id
                      : matchedThread?.folder_id ?? null,
                  role:
                    (p.role === "writer" || p.role === "reviewer" ? p.role : null)
                    ?? matchedThread?.role
                    ?? null,
                  generation:
                    typeof p.generation === "number"
                      ? p.generation
                      : matchedThread?.generation ?? null,
                },
              },
            ]);
          }
          detailScheduler.onApprovalEvent({
            threadId: resolvedThreadId,
            approvalId: approvalId || null,
            eventKind: event.kind,
            createdAt: event.created_at,
          });
        }
        if (/^approvals?\./.test(event.kind)) {
          if (detailScheduler.isInReplayWindow()) {
            deferredAttentionRefresh = true;
          } else if (!isHistoricalReplayFrame) {
            feed.refresh();
          }
        }
        if (/^(task|run|result|approval|approvals|card|schedule|feedback|coordinator|adapter|subscription|usage_guard|automation\.|dossier\.stage|external\.inbox_|folder\.|thread\.|threads\.|worker\.|panel\.|pi\.)/.test(event.kind)) scheduleRefresh();
      } finally {
        currentFrameHistoricalAfterSync = false;
      }
    });
    stream.onActivity(frame => {
      if (disposed) return;
      setActivities(current => reduceActivity(current, frame));
    });
    const unsubscribeProviderWaits = stream.onProviderWaits(waits => {
      if (!disposed) setProviderWaits(waits);
    });
    stream.onConnection((value, meta) => {
      if (disposed) return;
      streamConnected = value;
      resetReplayRetry();
      if (value) {
        detailScheduler.onConnected(meta?.catchUpSucceeded ?? true);
        if (detailScheduler.isInReplayWindow()) {
          pausePendingStreamRefreshForReplay();
          deferredStreamRefresh = true;
          deferredAttentionConnect = true;
          deferredAttentionRefresh = true;
        } else {
          deferredAttentionConnect = false;
          feed.setConnected(value);
        }
      } else {
        deferredStreamRefresh = false;
        deferredAttentionRefresh = false;
        deferredAttentionConnect = false;
        detailScheduler.onDisconnected();
        feed.setConnected(value);
      }
      setConnected(value);
      heartbeat.setConnected(value);
      if (value) scheduleRefresh();
    });
    void refresh();
    void stream.start();
    window.addEventListener("focus", enqueueRefresh);
    window.addEventListener("focus", refreshVisibleAttention);
    document.addEventListener("visibilitychange", refreshVisibleAttention);
    return () => {
      disposed = true;
      generation.current += 1;
      window.clearTimeout(timer);
      resetReplayRetry();
      onRefreshSettledRef.current = null;
      window.removeEventListener("focus", enqueueRefresh);
      window.removeEventListener("focus", refreshVisibleAttention);
      document.removeEventListener("visibilitychange", refreshVisibleAttention);
      attentionFeed.current = null;
      detailScheduler.dispose();
      feed.dispose();
      heartbeat.dispose();
      unsubscribeProviderWaits();
      stream.close();
    };
  }, [loadThreadDetail, recordApprovalHints, refresh]);

  const ingest = useCallback((event: LavenderEvent) => {
    if (event.id > maxSeenEventIdRef.current) {
      maxSeenEventIdRef.current = event.id;
    }
    if (
      event.kind === "approvals.created"
      || event.kind === "approval.reassigned"
      || event.kind === "approval.decided"
    ) {
      const p = event.payload ?? {};
      const approvalId =
        typeof p.id === "string"
          ? p.id
          : typeof p.approval_id === "string"
            ? p.approval_id
            : "";
      if (approvalId) {
        recordApprovalHints([
          {
            id: approvalId,
            hint: {
              thread_id: typeof p.thread_id === "string" ? p.thread_id : null,
              task_id: typeof p.task_id === "string" ? p.task_id : null,
              folder_id: typeof p.folder_id === "string" ? p.folder_id : null,
              role: p.role === "writer" || p.role === "reviewer" ? p.role : null,
              generation: typeof p.generation === "number" ? p.generation : null,
            },
          },
        ]);
      }
    }
    setEvents(current => current.some(item => item.id === event.id) ? current : [...current, event].sort((a, b) => a.id - b.id));
  }, [recordApprovalHints]);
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
        approvalHints,
        threadsLoaded,
        threadsSnapshotEventId,
        threadsSnapshotTimeMs,
        locallyCancelledThreadIds,
        failedThreadDetailIds,
      }),
    [
      approvalHints,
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
        const threadsFetchVersion = ++threadFreshnessCounterRef.current;
        const threadsFetchStartedEventId = Math.max(
          maxSeenEventIdRef.current,
          ...eventsRef.current.map(ev => ev.id),
          0,
        );
        const threadsFetchStartedAtMs = Date.now();
        try {
          const fresh = await getThreads();
          if (threadsFetchVersion >= lastCommittedThreadsFetchVersionRef.current) {
            const reconciled = reconcileRefreshedThreads({
              fetchedThreads: fresh.threads,
              threadsFetchVersion,
              cachedDetails: threadDetailsRef.current,
              threadDetailVersions: threadDetailVersionRef.current,
              inFlightThreadDetailVersions: inFlightThreadDetailVersionRef.current,
              trackedThreadIds: trackedThreadIds.current,
              locallyCancelledThreadIds: locallyCancelledThreadIdsRef.current,
              currentThreads: threadsRef.current,
            });
            lastCommittedThreadsFetchVersionRef.current = threadsFetchVersion;
            knownThreads = reconciled.threads;
            knownThreadsLoaded = true;
            liveSnapshotEventId = threadsFetchStartedEventId;
            liveSnapshotTimeMs = threadsFetchStartedAtMs;
            threadsRef.current = reconciled.threads;
            threadsLoadedRef.current = true;
            threadsSnapshotEventIdRef.current = threadsFetchStartedEventId;
            threadsSnapshotTimeMsRef.current = threadsFetchStartedAtMs;
            setThreads(reconciled.threads);
            setThreadsLoaded(true);
            setThreadsSnapshotEventId(threadsFetchStartedEventId);
            setThreadsSnapshotTimeMs(threadsFetchStartedAtMs);
          } else {
            knownThreads = threadsRef.current;
            knownThreadsLoaded = threadsLoadedRef.current;
            liveSnapshotEventId = threadsSnapshotEventIdRef.current;
            liveSnapshotTimeMs = threadsSnapshotTimeMsRef.current;
          }
          setResourceErrors(current => ({ ...current, threads: null }));
        } catch (exc) {
          setResourceErrors(current => ({ ...current, threads: classifyResourceError(exc) }));
        }
      }

      // Build unified approval state BEFORE target resolution and cancellation checks so
      // raw approvals missing thread_id/task_id are normalized via persistent hints/details/byId first.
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
        approvalHints: approvalHintsRef.current,
        threadsLoaded: knownThreadsLoaded,
        threadsSnapshotEventId: liveSnapshotEventId,
        threadsSnapshotTimeMs: liveSnapshotTimeMs,
        locallyCancelledThreadIds: locallyCancelledThreadIdsRef.current,
        failedThreadDetailIds: failedThreadDetailIdsRef.current,
      });
      const baseNormalized = liveState.byId.get(approval.id) ?? approval;
      const persistedHint = approvalHintsRef.current[approval.id];
      const normalizedApproval: Approval =
        persistedHint && (!baseNormalized.thread_id || !baseNormalized.task_id || !baseNormalized.folder_id)
          ? {
              ...baseNormalized,
              thread_id: baseNormalized.thread_id ?? persistedHint.thread_id ?? null,
              task_id: baseNormalized.task_id ?? persistedHint.task_id ?? null,
              folder_id: baseNormalized.folder_id ?? persistedHint.folder_id ?? undefined,
              role: baseNormalized.role ?? persistedHint.role ?? undefined,
              generation: baseNormalized.generation ?? persistedHint.generation ?? undefined,
            }
          : baseNormalized;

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

      const effectiveStatus =
        decisionsRef.current[approval.id] ?? liveState.decided[approval.id] ?? normalizedApproval.status;
      if (
        effectiveStatus === "approved"
        || effectiveStatus === "denied"
        || effectiveStatus === "router_approved"
      ) {
        throw new ApiError(409, "该审批已在其他位置处理。");
      }

      if (liveState.suppressedPendingIds.has(approval.id)) {
        throw new ApiError(409, "审批状态尚未同步确认，请刷新后再试。");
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
          let reconciledByEvents = false;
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

          if (!reconciledReceipt && !reconciledCancelled) {
            try {
              const evRes = await reconcileApprovalEventsPaginated(getEvents, approval.id, {
                initialAfter: maxSeenEventIdRef.current,
                fallbackAfter: reconcileFallbackCursorRef.current[approval.id] ?? 0,
                relatedTaskId: normalizedApproval.task_id,
                relatedThreadId,
              });
              if (evRes.nextFallbackCursor != null) {
                reconcileFallbackCursorRef.current[approval.id] = evRes.nextFallbackCursor;
              } else {
                delete reconcileFallbackCursorRef.current[approval.id];
              }
              mergeFetchedEvents(evRes.events);
              if (evRes.cancelled) {
                reconciledCancelled = true;
              }
              if (evRes.decidedStatus) {
                reconciledByEvents = true;
                setDecisions(current => ({ ...current, [approval.id]: evRes.decidedStatus! }));
              }
            } catch {
              // Keep lock engaged when paginated event sync fails.
            }
          }

          attentionFeed.current?.refresh();
          await syncAfterMutation();
          if (reconciledReceipt || reconciledCancelled || reconciledByEvents) {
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
  }, [applyApprovalReceipt, clearReconcileFailures, loadTaskDetail, loadThreadDetail, markReconcileFailed, mergeFetchedEvents, syncAfterMutation]);

  const reconcileApproval = useCallback(async (approval: Approval) => {
    if (approval.id.startsWith("demo-")) {
      clearReconcileFailures([approval.id]);
      return;
    }
    const persistedHint = approvalHintsRef.current[approval.id];
    const baseNormalized = approvalStateRef.current.byId.get(approval.id) ?? approval;
    const normalized: Approval =
      persistedHint && (!baseNormalized.thread_id || !baseNormalized.task_id)
        ? {
            ...baseNormalized,
            thread_id: baseNormalized.thread_id ?? persistedHint.thread_id ?? null,
            task_id: baseNormalized.task_id ?? persistedHint.task_id ?? null,
          }
        : baseNormalized;
    const matchedThread = normalized.thread_id
      ? threadsRef.current.find(t => t.id === normalized.thread_id)
      : normalized.task_id
        ? threadsRef.current.find(t => t.task_id === normalized.task_id)
        : undefined;
    const relatedThreadId = normalized.thread_id ?? matchedThread?.id ?? null;

    if (relatedThreadId) {
      const detail = await loadThreadDetail(relatedThreadId).catch(() => null);
      const found = detail?.approvals.find(item => item.id === approval.id);
      if (
        detail
        && (detail.status === "cancelled"
          || (found && (found.status === "approved" || found.status === "denied")))
      ) {
        clearReconcileFailures([approval.id]);
      } else {
        const evRes = await reconcileApprovalEventsPaginated(getEvents, approval.id, {
          initialAfter: maxSeenEventIdRef.current,
          fallbackAfter: reconcileFallbackCursorRef.current[approval.id] ?? 0,
          relatedThreadId,
          relatedTaskId: normalized.task_id,
        });
        if (evRes.nextFallbackCursor != null) {
          reconcileFallbackCursorRef.current[approval.id] = evRes.nextFallbackCursor;
        } else {
          delete reconcileFallbackCursorRef.current[approval.id];
        }
        mergeFetchedEvents(evRes.events);
        if (evRes.decidedStatus) {
          setDecisions(current => ({ ...current, [approval.id]: evRes.decidedStatus! }));
        }
        if (evRes.resolved || (detail && found?.status === "pending")) {
          clearReconcileFailures([approval.id]);
        } else {
          throw new Error("未能确认该线程审批的最新状态，请稍后重试。");
        }
      }
    } else if (normalized.task_id) {
      const detail = await loadTaskDetail(normalized.task_id).catch(() => null);
      const found = detail?.approvals.find(item => item.id === approval.id);
      if (
        detail
        && (detail.task.status === "cancelled"
          || (found && (found.status === "approved" || found.status === "denied")))
      ) {
        clearReconcileFailures([approval.id]);
      } else {
        const evRes = await reconcileApprovalEventsPaginated(getEvents, approval.id, {
          initialAfter: maxSeenEventIdRef.current,
          fallbackAfter: reconcileFallbackCursorRef.current[approval.id] ?? 0,
          relatedTaskId: normalized.task_id,
        });
        if (evRes.nextFallbackCursor != null) {
          reconcileFallbackCursorRef.current[approval.id] = evRes.nextFallbackCursor;
        } else {
          delete reconcileFallbackCursorRef.current[approval.id];
        }
        mergeFetchedEvents(evRes.events);
        if (evRes.decidedStatus) {
          setDecisions(current => ({ ...current, [approval.id]: evRes.decidedStatus! }));
        }
        if (evRes.resolved || (detail && found?.status === "pending")) {
          clearReconcileFailures([approval.id]);
        } else {
          throw new Error("未能确认该任务审批的最新状态，请稍后重试。");
        }
      }
    } else {
      const evRes = await reconcileApprovalEventsPaginated(getEvents, approval.id, {
        initialAfter: maxSeenEventIdRef.current,
        fallbackAfter: reconcileFallbackCursorRef.current[approval.id] ?? 0,
      });
      if (evRes.nextFallbackCursor != null) {
        reconcileFallbackCursorRef.current[approval.id] = evRes.nextFallbackCursor;
      } else {
        delete reconcileFallbackCursorRef.current[approval.id];
      }
      mergeFetchedEvents(evRes.events);
      if (evRes.decidedStatus) {
        setDecisions(current => ({ ...current, [approval.id]: evRes.decidedStatus! }));
      }
      await refresh();
      if (evRes.resolved || Boolean(approvalStateRef.current.decided[approval.id])) {
        clearReconcileFailures([approval.id]);
      } else {
        throw new Error("未能确认该审批的最新状态，请稍后重试。");
      }
      return;
    }
    await syncAfterMutation();
  }, [clearReconcileFailures, loadTaskDetail, loadThreadDetail, mergeFetchedEvents, refresh, syncAfterMutation]);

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
    const version = ++threadFreshnessCounterRef.current;
    threadDetailVersionRef.current[detail.id] = Math.max(
      threadDetailVersionRef.current[detail.id] ?? 0,
      version,
    );
    threadDetailsRef.current = { ...threadDetailsRef.current, [detail.id]: detail };
    if (!threadsRef.current.some(t => t.id === detail.id)) {
      threadsRef.current = [detail, ...threadsRef.current];
    }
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
      const existingDetail = threadDetailsRef.current[threadId];
      if (existingDetail) {
        recordApprovalHints(
          existingDetail.approvals.map(apr => ({
            id: apr.id,
            hint: {
              thread_id: existingDetail.id,
              task_id: existingDetail.task_id,
              folder_id: existingDetail.folder_id,
              role: existingDetail.role,
              generation: existingDetail.generation,
            },
          })),
        );
      }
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
      threadsRef.current = threadsRef.current.map(item =>
        item.id === threadId ? { ...item, status: "cancelled", active: false, pending_approvals: 0 } : item,
      );
      setThreads(current =>
        current.map(item =>
          item.id === threadId ? { ...item, status: "cancelled", active: false, pending_approvals: 0 } : item,
        ),
      );
      if (threadDetailsRef.current[threadId]) {
        threadDetailsRef.current = {
          ...threadDetailsRef.current,
          [threadId]: {
            ...threadDetailsRef.current[threadId],
            status: "cancelled",
            active: false,
            pending_approvals: 0,
          },
        };
      }
      setThreadDetails(current => {
        const existing = current[threadId];
        if (!existing) return current;
        return {
          ...current,
          [threadId]: { ...existing, status: "cancelled", active: false, pending_approvals: 0 },
        };
      });
    }
    await syncAfterMutation(() => loadThreadDetail(threadId));
    return res;
  }, [loadThreadDetail, recordApprovalHints, syncAfterMutation]);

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
    approvalHints,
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
