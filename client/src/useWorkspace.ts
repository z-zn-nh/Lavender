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
  ThreadCreateRequest,
  ThreadDetail,
  ThreadView,
  WorkerStatusView,
} from "./api";
import {
  API_BASE,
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
import { collectPendingApprovals, resolveApprovalTarget } from "./v5WorkspaceModel";
import type { ApprovalSurface } from "./v5WorkspaceModel";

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
  const [threadDetails, setThreadDetails] = useState<Record<string, ThreadDetail>>({});
  const [workers, setWorkers] = useState<WorkerStatusView[]>([]);
  const [activeWorkerCount, setActiveWorkerCount] = useState(0);
  const [panels, setPanels] = useState<RssPanelResponse[]>([]);
  const [read, setRead] = useState(readReviewed);
  const [decisions, setDecisions] = useState<Record<string, string>>({});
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
    const detail = await getThread(threadId);
    setThreadDetails(current => ({ ...current, [threadId]: detail }));
    return detail;
  }, []);

  const refresh = useCallback(async () => {
    const request = ++generation.current;
    try {
      const [
        nextTasks,
        nextArchived,
        nextAutomations,
        nextInbox,
        nextFolders,
        nextThreads,
        nextWorkers,
        nextPanels,
      ] = await Promise.all([
        getTasks(false),
        getTasks(true),
        getAutomations(false),
        getInbox(),
        getFolders().catch(() => null),
        getThreads().catch(() => null),
        getWorkers().catch(() => null),
        getPanels().catch(() => null),
      ]);
      const inboxIds = new Set(nextInbox.tasks.map(item => item.task_id));
      const extraIds = [...trackedTaskIds.current].filter(id => !inboxIds.has(id));
      const threadIdsToFetch = new Set<string>();
      if (nextThreads) {
        for (const item of nextThreads.threads) {
          if (item.pending_approvals > 0 || trackedThreadIds.current.has(item.id)) {
            threadIdsToFetch.add(item.id);
          }
        }
      }
      const [nextDetails, fetchedExtras, fetchedThreadDetails] = await Promise.all([
        Promise.all(nextInbox.tasks.map(item => getInboxDetail(item.task_id))),
        Promise.all(extraIds.map(id => getInboxDetail(id).catch(() => null))),
        Promise.all([...threadIdsToFetch].map(id => getThread(id).catch(() => null))),
      ]);
      if (request !== generation.current) return;
      setTasks(nextTasks.tasks);
      setArchivedTasks(nextArchived.tasks);
      setAutomations(nextAutomations.automations);
      setInbox(nextInbox);
      setDetails(nextDetails);
      if (nextFolders) setFolders(nextFolders.folders);
      if (nextThreads) setThreads(nextThreads.threads);
      if (nextWorkers) {
        setWorkers(nextWorkers.workers);
        setActiveWorkerCount(nextWorkers.active_count);
      }
      if (nextPanels) setPanels(nextPanels.panels);
      if (fetchedExtras.some(Boolean)) {
        setExtraDetails(current => {
          const next = { ...current };
          for (const item of fetchedExtras) {
            if (item) next[item.task.id] = item;
          }
          return next;
        });
      }
      if (fetchedThreadDetails.some(Boolean)) {
        setThreadDetails(current => {
          const next = { ...current };
          for (const item of fetchedThreadDetails) {
            if (item) next[item.id] = item;
          }
          return next;
        });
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
      if (/^(task|run|result|approval|approvals|card|schedule|feedback|coordinator|adapter|subscription|usage_guard|automation\.|dossier\.stage|external\.inbox_|folder\.|thread\.|worker\.|panel\.|pi\.)/.test(event.kind)) scheduleRefresh();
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
  const pendingApprovals = useMemo(
    () => collectPendingApprovals(visibleEvents, threads, visibleDetails, decisions, folders, Object.values(threadDetails)),
    [decisions, folders, threadDetails, threads, visibleDetails, visibleEvents],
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

  const decide = useCallback(async (
    approval: Approval,
    action: "approve" | "reject",
    options?: { surface?: ApprovalSurface },
  ) => {
    if (approval.id.startsWith("demo-")) {
      setDecisions(current => ({ ...current, [approval.id]: action === "approve" ? "approved" : "denied" }));
      return;
    }
    const target = resolveApprovalTarget(approval, threads, options?.surface ?? "chat");
    if (target.kind === "thread") {
      await postThreadApproval(target.threadId, target.approvalId, action);
    } else if (target.kind === "inbox") {
      await postInboxAction(target.taskId, { action, approval_id: target.approvalId });
    } else {
      await postConversationApproval(target.conversationId, target.approvalId, action);
    }
    setDecisions(current => ({ ...current, [approval.id]: action === "approve" ? "approved" : "denied" }));
    attentionFeed.current?.refresh();
    await refresh();
  }, [refresh, threads]);

  const act = useCallback(async (taskId: string, request: InboxActionRequest) => {
    if (taskId.startsWith("demo-")) {
      if (request.action === "cancel") setDemoCancelled(current => new Set(current).add(taskId));
      return;
    }
    await postInboxAction(taskId, request);
    await refresh();
  }, [refresh]);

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
    await Promise.all([refresh(), loadTaskDetail(taskId)]);
  }, [loadTaskDetail, refresh, visibleTasks]);

  const registerFolder = useCallback(async (rootPath: string) => {
    const folder = await apiRegisterFolder(rootPath);
    await refresh();
    return folder;
  }, [refresh]);

  const removeFolder = useCallback(async (folderId: string) => {
    await apiRemoveFolder(folderId);
    await refresh();
  }, [refresh]);

  const createThread = useCallback(async (payload: ThreadCreateRequest) => {
    const detail = await apiCreateThread(payload);
    trackedThreadIds.current.add(detail.id);
    setThreadDetails(current => ({ ...current, [detail.id]: detail }));
    await refresh();
    return detail;
  }, [refresh]);

  const pauseWorker = useCallback(async (workerId: string) => {
    const updated = await apiPauseWorker(workerId);
    setWorkers(current => current.map(item => (item.id === updated.id ? updated : item)));
    await refresh();
    return updated;
  }, [refresh]);

  const resumeWorker = useCallback(async (workerId: string) => {
    const updated = await apiResumeWorker(workerId);
    setWorkers(current => current.map(item => (item.id === updated.id ? updated : item)));
    await refresh();
    return updated;
  }, [refresh]);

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
    threadDetails,
    workers,
    activeWorkerCount,
    panels,
    cards,
    pending,
    pendingApprovals,
    approvalAttention,
    conversation,
    loading,
    connected,
    coreUnresponsive,
    error,
    decisions,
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
    pauseWorker,
    resumeWorker,
    inbox,
  };
}
