import type { Approval, InboxDetail, LavenderEvent, TaskView } from "./api";

export type BotState = "idle" | "thinking" | "working" | "waiting" | "stuck";
export const stateLabels: Record<BotState, string> = {
  idle: "空闲", thinking: "思考中", working: "工作中", waiting: "等你", stuck: "卡住",
};

export interface AttentionCard {
  id: string;
  kind: "approval" | "result" | "attention" | "connection" | "error";
  title: string;
  body: string;
  taskId: string | null;
  createdAt: string;
  approval?: Approval;
  read: boolean;
}

export function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown> : {};
}

export function text(value: unknown): string {
  if (typeof value === "string") return value;
  if (Array.isArray(value)) return value.map(text).filter(Boolean).join("、");
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return "";
}

export function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/** A short, one-line task name. Mirrors the server's `InboxItem.name` (goal[:60]). */
export function taskName(goal: string): string {
  return goal.split(/\r?\n/, 1)[0].trim().slice(0, 60);
}

export function needsConnection(reason: string): boolean {
  return /(?:missing|no|not configured|not connected|unavailable).{0,32}(?:credentials?|account|api[ _-]?key)|(?:credentials?|account|api[ _-]?key).{0,32}(?:missing|not configured|not connected)|(?:未连接|未配置|缺少|尚未绑定).{0,12}(?:账号|账户|凭据|密钥)|(?:账号|账户).{0,12}(?:未连接|未绑定)/i.test(reason);
}

export function approvalPreview(approval: Approval) {
  const args = approval.arguments;
  const recipient = text(args.to ?? args.recipient ?? args.recipients ?? args.email ?? args.channel);
  const draft = text(args.body ?? args.content ?? args.text ?? args.message ?? args.draft);
  const subject = text(args.subject ?? args.title);
  const outbound = approval.action_tiers.includes("send");
  const fields = Object.entries(args).filter(([key]) => !["task_id", "run_id", "handle_id"].includes(key));
  const description = fields.map(([key, value]) => `${key}：${text(value) || JSON.stringify(value, null, 2)}`).join("\n");
  return { recipient, draft, subject, outbound, description };
}

const handled = new Set(["task.retried", "task.answer", "task.cancelled", "runs.created"]);

export function buildCards(events: LavenderEvent[], tasks: TaskView[], details: InboxDetail[],
                           read: ReadonlySet<string>, decisions: Record<string, string> = {}): AttentionCard[] {
  const cards = new Map<string, AttentionCard>();
  const approvals = new Map<string, Approval>();
  const taskNames = new Map(tasks.map(view => [view.task.id, view.task.goal]));
  const taskStates = new Map(tasks.map(view => [view.task.id, view.task.status]));
  const pauses = new Map<string, LavenderEvent>();
  for (const detail of details) {
    taskNames.set(detail.task.id, detail.task.goal);
    taskStates.set(detail.task.id, detail.task.status);
    detail.approvals.forEach(approval => approvals.set(approval.id, { ...approval, task_id: detail.task.id }));
    detail.cards.forEach(event => pauses.set(detail.task.id, event));
  }
  let failure: LavenderEvent | null = null;
  for (const event of events) {
    const p = event.payload;
    const taskId = text(p.task_id);
    if (["approvals.created", "approval.reassigned", "approval.decided"].includes(event.kind) && typeof p.id === "string") {
      approvals.set(p.id, p as unknown as Approval);
    }
    if ((event.kind === "tasks.created" || event.kind === "task.updated") && typeof p.id === "string") {
      taskNames.set(p.id, text(p.goal));
      taskStates.set(p.id, text(p.status) as TaskView["task"]["status"]);
    }
    if (event.kind === "card.inserted" && taskId && p.kind !== "task_result") pauses.set(taskId, event);
    if (handled.has(event.kind) && taskId) pauses.delete(taskId);
    if (event.kind === "result.created" && taskId) {
      const result = record(p.result);
      const id = `result:${text(result.id) || event.id}:${event.created_at}`;
      const body = text(record(p.card).summary ?? result.summary);
      const summaryTitle = body.trim().split(/\r?\n|(?<=[。！？!?])|(?<=\.)\s+/u, 1)[0];
      const named = taskNames.get(taskId)?.trim();
      cards.set(id, { id, kind: "result", title: named ? taskName(named) : summaryTitle || "结果已送达",
        body, taskId,
        createdAt: event.created_at, read: read.has(id) });
    }
    if (event.conversation_id === "default") {
      if (["router.error", "epoch.failed"].includes(event.kind)) failure = event;
      if (event.kind === "reply.created") failure = null;
    }
  }
  for (const approval of approvals.values()) {
    if ((decisions[approval.id] ?? approval.status) !== "pending") continue;
    if (approval.task_id == null && approval.conversation_id !== "default") continue;
    const preview = approvalPreview(approval);
    const id = `approval:${approval.id}`;
    cards.set(id, { id, kind: "approval", title: preview.outbound ? "发送前，等你确认" : "需要你的批准",
      body: preview.draft || preview.description, taskId: approval.task_id ?? null,
      createdAt: approval.created_at, approval, read: false });
  }
  for (const [taskId, event] of pauses) {
    if (["cancelled", "completed", "running"].includes(taskStates.get(taskId) ?? "")) continue;
    const body = text(event.payload.question ?? event.payload.reason);
    const connection = needsConnection(body);
    const named = taskNames.get(taskId)?.trim();
    const id = `attention:${taskId}`;
    cards.set(id, { id, kind: connection ? "connection" : "attention",
      title: connection ? "连接账号后继续" : named ? taskName(named) : "有件事需要你",
      body, taskId, createdAt: event.created_at, read: false });
  }
  for (const detail of details) {
    const task = detail.task;
    if (taskStates.get(task.id) !== "waiting_user" || [...cards.values()].some(card => card.taskId === task.id && card.kind !== "result")) continue;
    const id = `attention:${task.id}`;
    cards.set(id, { id, kind: "attention", title: taskName(task.goal) || "有件事需要你", body: "任务正在等待你的回复。",
      taskId: task.id, createdAt: task.created_at, read: false });
  }
  if (failure !== null) {
    const body = text(failure.payload.reason ?? failure.payload.error) || "暂时无法完成这次请求，请稍后重试。";
    const id = `error:${failure.id}`;
    if (!read.has(id)) cards.set(id, { id, kind: needsConnection(body) ? "connection" : "error",
      title: needsConnection(body) ? "连接账号后继续" : "这次请求遇到了问题", body,
      taskId: null, createdAt: failure.created_at, read: false });
  }
  return [...cards.values()].sort((a, b) => Number(a.kind === "result") - Number(b.kind === "result")
    || b.createdAt.localeCompare(a.createdAt));
}

export function conversationState(events: LavenderEvent[]) {
  const messages = new Map<string, Record<string, unknown>>();
  const handles = new Map<string, string>();
  let failed = false;
  for (const event of events) {
    if (event.conversation_id !== "default") continue;
    const p = event.payload;
    if (event.kind === "message.received" || event.kind === "message.updated") {
      const message = record(p.message);
      if (typeof message.id === "string") messages.set(message.id, message);
      if (event.kind === "message.received") failed = false;
    }
    if (event.kind === "reply.created") {
      failed = false;
      for (const id of Array.isArray(p.message_ids) ? p.message_ids : []) {
        const message = messages.get(String(id));
        if (message) messages.set(String(id), { ...message, state: p.waiting_user ? "waiting_user" : "answered" });
      }
    }
    if (["handle.queued", "handle.running", "handle.completed", "handle.cancelled", "handle.failed"].includes(event.kind)) {
      handles.set(text(p.id), text(p.status));
    }
    if (["router.error", "epoch.failed"].includes(event.kind)) failed = true;
  }
  return {
    thinking: !failed && [...messages.values()].some(message => message.state === "open"),
    waiting: [...messages.values()].some(message => message.state === "waiting_user"),
    working: [...handles.values()].some(status => status === "queued" || status === "running"),
    failed,
  };
}
