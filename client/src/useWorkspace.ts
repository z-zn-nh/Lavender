import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Approval, AttentionResponse, AutomationItem, Feedback, InboxActionRequest, InboxDetail, InboxResponse, LavenderEvent, ProviderWait, TaskView } from "./api";
import { API_BASE, getAttention, getAutomations, getInbox, getInboxDetail, getTasks, postConversationApproval, postInboxAction } from "./api";
import { approvalIndicator, watchAttention } from "./approvalAttention";
import { probeCore, watchCoreHeartbeat } from "./coreHeartbeat";
import { EventStream } from "./events";
import { reduceActivity } from "./activity";
import type { ActivityItem } from "./activity";
import { createDemoFixture, isTaskDemoEnabled, setTaskDemoEnabled } from "./demoTasks";
import { buildCards, conversationState, errorText } from "./workspaceModel";
import type { AttentionCard } from "./workspaceModel";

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

  const loadTaskDetail = useCallback(async (taskId: string) => {
    if (!taskId || taskId.startsWith("demo-")) return null;
    trackedTaskIds.current.add(taskId);
    const detail = await getInboxDetail(taskId);
    setExtraDetails(current => ({ ...current, [taskId]: detail }));
    return detail;
  }, []);

  const refresh = useCallback(async () => {
    const request = ++generation.current;
    try {
      const [nextTasks, nextArchived, nextAutomations, inbox] = await Promise.all([
        getTasks(false),
        getTasks(true),
        getAutomations(false),
        getInbox(),
      ]);
      const inboxIds = new Set(inbox.tasks.map(item => item.task_id));
      const extraIds = [...trackedTaskIds.current].filter(id => !inboxIds.has(id));
      const [nextDetails, fetchedExtras] = await Promise.all([
        Promise.all(inbox.tasks.map(item => getInboxDetail(item.task_id))),
        Promise.all(extraIds.map(id => getInboxDetail(id).catch(() => null))),
      ]);
      if (request !== generation.current) return;
      setTasks(nextTasks.tasks);
      setArchivedTasks(nextArchived.tasks);
      setAutomations(nextAutomations.automations);
      setInbox(inbox);
      setDetails(nextDetails);
      if (fetchedExtras.some(Boolean)) {
        setExtraDetails(current => {
          const next = { ...current };
          for (const item of fetchedExtras) {
            if (item) next[item.task.id] = item;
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
      if (/^(task|run|result|approval|card|schedule|feedback|coordinator|adapter|subscription|usage_guard|automation\.|dossier\.stage|external\.inbox_)/.test(event.kind)) scheduleRefresh();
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
  const pendingApprovals = useMemo(() => pending.flatMap(card => card.approval ? [card.approval] : []), [pending]);
  useEffect(() => attentionFeed.current?.setPending(pendingApprovals), [pendingApprovals]);
  const approvalAttention = useMemo(() => approvalIndicator(pendingApprovals, attention), [pendingApprovals, attention]);
  const conversation = useMemo(() => conversationState(visibleEvents), [visibleEvents]);
  const markRead = useCallback((card: AttentionCard) => {
    if (card.kind !== "result" && card.kind !== "error" && !(card.kind === "connection" && !card.taskId)) return;
    setRead(current => {
      const next = new Set(current).add(card.id);
      try { localStorage.setItem(READ_KEY, JSON.stringify([...next])); } catch { /* Session still works. */ }
      return next;
    });
  }, []);

  const decide = useCallback(async (approval: Approval, action: "approve" | "reject") => {
    if (approval.id.startsWith("demo-")) {
      setDecisions(current => ({ ...current, [approval.id]: action === "approve" ? "approved" : "denied" }));
      return;
    }
    if (approval.task_id) await postInboxAction(approval.task_id, { action, approval_id: approval.id });
    else await postConversationApproval(approval.conversation_id, approval.id, action);
    setDecisions(current => ({ ...current, [approval.id]: action === "approve" ? "approved" : "denied" }));
    attentionFeed.current?.refresh();
    await refresh();
  }, [refresh]);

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

  return { events: visibleEvents, activities, providerWaits, tasks: visibleTasks, archivedTasks, automations, details: visibleDetails, cards, pending, approvalAttention, conversation, loading, connected, coreUnresponsive, error,
    decisions, demoEnabled, setDemoEnabled, refresh, ingest, markRead, decide, act, loadTaskDetail, sendTaskInstruction, inbox };
}
