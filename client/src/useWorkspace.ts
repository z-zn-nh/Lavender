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
  collectPendingApprovals,
  computePendingApprovalGap,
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
  const [threadDetails, setThreadDetails] = useState<Record<string, ThreadDetail>>({});
  const [failedThreadDetailIds, setFailedThreadDetailIds] = useState<Set<string>>(() => new Set());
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
  const inFlightApprovalsRef = useRef<Set<string>>(new Set());

  const applyApprovalReceipt = useCallback(
    (receipt: Approval | ThreadApprovalView, fallbackThreadId?: string | null) => {
      const normalized =
        fallbackThreadId && !receipt.thread_id
          ? { ...receipt, thread_id: fallbackThreadId }
          : receipt;
      setApprovalReceipts(current => ({ ...current, [normalized.id]: normalized }));
      if (normalized.status === "approved" || normalized.status === "denied") {
        setDecisions(current => ({ ...current, [normalized.id]: normalized.status }));
      }
    },
    [],
  );

  const loadTaskDetail = useCallback(async (taskId: string) => {
    if (!taskId || taskId.startsWith("demo-")) return null;
    trackedTaskIds.current.add(taskId);
    const detail = await getInboxDetail(taskId);
    setExtraDetails(current => ({ ...current, [taskId]: detail }));
    return detail;
  }, []);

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
      for (const apr of detail.approvals) {
        if (apr.status === "approved" || apr.status === "denied") {
          setApprovalReceipts(current => ({ ...current, [apr.id]: apr }));
          setDecisions(current => ({ ...current, [apr.id]: apr.status }));
        }
      }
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
  }, []);

  const refresh = useCallback(async () => {
    const request = ++generation.current;
    try {
      const [
        nextTasks,
        nextArchived,
        nextAutomations,
        nextInbox,
        foldersResult,
        threadsResult,
        workersResult,
        panelsResult,
      ] = await Promise.all([
        getTasks(false),
        getTasks(true),
        getAutomations(false),
        getInbox(),
        getFolders().then(
          value => ({ ok: true as const, value }),
          reason => ({ ok: false as const, reason }),
        ),
        getThreads().then(
          value => ({ ok: true as const, value }),
          reason => ({ ok: false as const, reason }),
        ),
        getWorkers().then(
          value => ({ ok: true as const, value }),
          reason => ({ ok: false as const, reason }),
        ),
        getPanels().then(
          value => ({ ok: true as const, value }),
          reason => ({ ok: false as const, reason }),
        ),
      ]);
      if (request !== generation.current) return;

      const inboxIds = new Set(nextInbox.tasks.map(item => item.task_id));
      const extraIds = [...trackedTaskIds.current].filter(id => !inboxIds.has(id));
      const nextThreads = threadsResult.ok ? threadsResult.value : null;
      const validThreadIds = nextThreads ? new Set(nextThreads.threads.map(t => t.id)) : null;

      if (validThreadIds) {
        for (const id of [...trackedThreadIds.current]) {
          if (!validThreadIds.has(id)) {
            trackedThreadIds.current.delete(id);
          }
        }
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

      const threadFetchIds = [...threadIdsToFetch];
      const threadSeqs = new Map<string, number>();
      for (const id of threadFetchIds) {
        const nextSeq = (threadDetailSeqRef.current[id] ?? 0) + 1;
        threadDetailSeqRef.current[id] = nextSeq;
        threadSeqs.set(id, nextSeq);
      }

      const [nextDetailResults, fetchedExtras, fetchedThreadResults] = await Promise.all([
        Promise.allSettled(nextInbox.tasks.map(item => getInboxDetail(item.task_id))),
        Promise.allSettled(extraIds.map(id => getInboxDetail(id))),
        Promise.allSettled(threadFetchIds.map(id => getThread(id))),
      ]);
      if (request !== generation.current) return;

      setTasks(nextTasks.tasks);
      setArchivedTasks(nextArchived.tasks);
      setAutomations(nextAutomations.automations);
      setInbox(nextInbox);
      setDetails(currentDetails => {
        const prevByTaskId = new Map(currentDetails.map(d => [d.task.id, d]));
        const next: InboxDetail[] = [];
        nextInbox.tasks.forEach((item, index) => {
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

      if (foldersResult.ok) setFolders(foldersResult.value.folders);
      if (nextThreads) {
        setThreads(nextThreads.threads);
        setThreadsLoaded(true);
      }
      if (workersResult.ok) {
        setWorkers(workersResult.value.workers);
        setActiveWorkerCount(workersResult.value.active_count);
      }
      if (panelsResult.ok) setPanels(panelsResult.value.panels);

      setResourceErrors({
        folders: foldersResult.ok ? null : classifyResourceError(foldersResult.reason),
        threads: threadsResult.ok ? null : classifyResourceError(threadsResult.reason),
        workers: workersResult.ok ? null : classifyResourceError(workersResult.reason),
        panels: panelsResult.ok ? null : classifyResourceError(panelsResult.reason),
      });

      if (fetchedExtras.some(res => res.status === "fulfilled")) {
        setExtraDetails(current => {
          const next = { ...current };
          for (const res of fetchedExtras) {
            if (res.status === "fulfilled") next[res.value.task.id] = res.value;
          }
          return next;
        });
      }

      const succeededThreadDetails: ThreadDetail[] = [];
      const failedThreadIdsThisRound = new Set<string>();
      const succeededThreadIdsThisRound = new Set<string>();
      threadFetchIds.forEach((id, idx) => {
        if (threadDetailSeqRef.current[id] !== threadSeqs.get(id)) return;
        const res = fetchedThreadResults[idx];
        if (res?.status === "fulfilled") {
          succeededThreadDetails.push(res.value);
          succeededThreadIdsThisRound.add(id);
        } else if (res?.status === "rejected") {
          failedThreadIdsThisRound.add(id);
        }
      });

      setThreadDetails(current => {
        let changed = false;
        const next: Record<string, ThreadDetail> = {};
        for (const [id, item] of Object.entries(current)) {
          if (validThreadIds && !validThreadIds.has(id)) {
            changed = true;
            continue;
          }
          if (staleZeroPendingIds.has(id) && failedThreadIdsThisRound.has(id)) {
            // Re-fetch failed after /threads reported pending_approvals === 0:
            // drop stale pending items so expired cache never resurrects old approvals.
            changed = true;
            continue;
          }
          next[id] = item;
        }
        for (const fresh of succeededThreadDetails) {
          next[fresh.id] = fresh;
          changed = true;
        }
        return changed ? next : current;
      });

      if (succeededThreadIdsThisRound.size > 0 || failedThreadIdsThisRound.size > 0 || validThreadIds) {
        setFailedThreadDetailIds(current => {
          const next = new Set(current);
          if (validThreadIds) {
            for (const id of [...next]) {
              if (!validThreadIds.has(id)) next.delete(id);
            }
          }
          for (const id of succeededThreadIdsThisRound) next.delete(id);
          for (const id of failedThreadIdsThisRound) next.add(id);
          return next;
        });
      }

      for (const td of succeededThreadDetails) {
        for (const apr of td.approvals) {
          if (apr.status === "approved" || apr.status === "denied") {
            setApprovalReceipts(current => ({ ...current, [apr.id]: apr }));
            setDecisions(current => ({ ...current, [apr.id]: apr.status }));
          }
        }
      }

      setError(null);
    } catch (exc) {
      if (request === generation.current) setError(errorText(exc));
    } finally {
      if (request === generation.current) setLoading(false);
    }
  }, []);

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
  const pendingApprovals = useMemo(
    () =>
      collectPendingApprovals(
        visibleEvents,
        threads,
        visibleDetails,
        decisions,
        folders,
        threadDetailValues,
        approvalReceipts,
      ),
    [approvalReceipts, decisions, folders, threadDetailValues, threads, visibleDetails, visibleEvents],
  );
  const pendingApprovalGap = useMemo(
    () =>
      computePendingApprovalGap(
        threads,
        threadDetails,
        pendingApprovals,
        failedThreadDetailIds,
        resourceErrors.threads?.message ?? null,
      ),
    [failedThreadDetailIds, pendingApprovals, resourceErrors.threads?.message, threadDetails, threads],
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
          knownThreads = fresh.threads;
          knownThreadsLoaded = true;
          setThreads(fresh.threads);
          setThreadsLoaded(true);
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

        attentionFeed.current?.refresh();
        await syncAfterMutation(relatedThreadId ? () => loadThreadDetail(relatedThreadId) : undefined);
      } catch (exc) {
        if (exc instanceof ApiError && exc.status === 409) {
          let reconciledReceipt: Approval | ThreadApprovalView | null = null;
          if (relatedThreadId) {
            const detail = await loadThreadDetail(relatedThreadId).catch(() => null);
            const found = detail?.approvals.find(item => item.id === approval.id);
            if (found && (found.status === "approved" || found.status === "denied")) {
              reconciledReceipt = found;
              applyApprovalReceipt(found, relatedThreadId);
            }
          } else if (approval.task_id) {
            const detail = await loadTaskDetail(approval.task_id).catch(() => null);
            const found = detail?.approvals.find(item => item.id === approval.id);
            if (found && (found.status === "approved" || found.status === "denied")) {
              reconciledReceipt = found;
              applyApprovalReceipt(found);
            }
          }
          attentionFeed.current?.refresh();
          await syncAfterMutation();
          if (reconciledReceipt) {
            throw new ApiError(409, "该审批已在其他位置处理，已同步最新回执。");
          }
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
  }, [applyApprovalReceipt, loadTaskDetail, loadThreadDetail, syncAfterMutation]);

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
    conversation,
    loading,
    connected,
    coreUnresponsive,
    error,
    decisions,
    approvalReceipts,
    busyApprovalIds,
    demoEnabled,
    setDemoEnabled,
    refresh,
    ingest,
    markRead,
    decide,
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
