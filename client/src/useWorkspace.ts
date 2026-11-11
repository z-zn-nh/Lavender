import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Approval, InboxActionRequest, InboxDetail, LavenderEvent, TaskView } from "./api";
import { API_BASE, getInbox, getInboxDetail, getTasks, postConversationApproval, postInboxAction } from "./api";
import { EventStream } from "./events";
import { reduceActivity } from "./activity";
import type { ActivityItem } from "./activity";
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
  const [tasks, setTasks] = useState<TaskView[]>([]);
  const [details, setDetails] = useState<InboxDetail[]>([]);
  const [read, setRead] = useState(readReviewed);
  const [decisions, setDecisions] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [connected, setConnected] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const generation = useRef(0);

  const refresh = useCallback(async () => {
    const request = ++generation.current;
    try {
      const [nextTasks, inbox] = await Promise.all([getTasks(), getInbox()]);
      const nextDetails = await Promise.all(inbox.tasks.map(item => getInboxDetail(item.task_id)));
      if (request !== generation.current) return;
      setTasks(nextTasks.tasks);
      setDetails(nextDetails);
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
    let timer: number | undefined;
    let disposed = false;
    const scheduleRefresh = () => {
      if (timer !== undefined) return;
      timer = window.setTimeout(() => { timer = undefined; void refresh(); }, 180);
    };
    stream.on(event => {
      if (disposed) return;
      setEvents(current => current.some(item => item.id === event.id) ? current : [...current, event].sort((a, b) => a.id - b.id));
      if (/^(task|run|result|approval|card|schedule|feedback)/.test(event.kind)) scheduleRefresh();
    });
    stream.onActivity(frame => {
      if (disposed) return;
      setActivities(current => reduceActivity(current, frame));
    });
    stream.onConnection(value => {
      if (disposed) return;
      setConnected(value);
      if (value) scheduleRefresh();
    });
    void refresh();
    void stream.start();
    window.addEventListener("focus", scheduleRefresh);
    return () => {
      disposed = true;
      generation.current += 1;
      window.clearTimeout(timer);
      window.removeEventListener("focus", scheduleRefresh);
      stream.close();
    };
  }, [refresh]);

  const ingest = useCallback((event: LavenderEvent) => {
    setEvents(current => current.some(item => item.id === event.id) ? current : [...current, event].sort((a, b) => a.id - b.id));
  }, []);
  const cards = useMemo(() => buildCards(events, tasks, details, read, decisions), [events, tasks, details, read, decisions]);
  const pending = useMemo(() => cards.filter(card => !card.read), [cards]);
  const conversation = useMemo(() => conversationState(events), [events]);
  const markRead = useCallback((card: AttentionCard) => {
    if (card.kind !== "result" && card.kind !== "error" && !(card.kind === "connection" && !card.taskId)) return;
    setRead(current => {
      const next = new Set(current).add(card.id);
      try { localStorage.setItem(READ_KEY, JSON.stringify([...next])); } catch { /* Session still works. */ }
      return next;
    });
  }, []);

  const decide = useCallback(async (approval: Approval, action: "approve" | "reject") => {
    if (approval.task_id) await postInboxAction(approval.task_id, { action, approval_id: approval.id });
    else await postConversationApproval(approval.conversation_id, approval.id, action);
    setDecisions(current => ({ ...current, [approval.id]: action === "approve" ? "approved" : "denied" }));
    await refresh();
  }, [refresh]);

  const act = useCallback(async (taskId: string, request: InboxActionRequest) => {
    await postInboxAction(taskId, request);
    await refresh();
  }, [refresh]);

  return { events, activities, tasks, details, cards, pending, conversation, loading, connected, error,
    refresh, ingest, markRead, decide, act };
}
