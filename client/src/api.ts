export const API_BASE = resolveBase();

function resolveBase(): string {
  const configured = import.meta.env.VITE_LAVENDER_URL;
  if (typeof configured === "string" && configured.trim() !== "") {
    return configured.trim().replace(/\/+$/, "");
  }
  return "http://127.0.0.1:8000";
}

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(API_BASE + path, init);
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body.detail === "string" && body.detail !== "") detail = body.detail;
    } catch {
      // Not a JSON error body; keep the status line.
    }
    throw new ApiError(response.status, detail);
  }
  return (await response.json()) as T;
}

export type Trust = "user_typed" | "core" | "untrusted";
export type ActionTier = "spend" | "delete" | "send" | "write_outside_workspace";
export type TaskKind = "script" | "single_step" | "multi_step";
export type TaskStatus = "open" | "running" | "waiting_user" | "completed" | "failed" | "cancelled";
export type RunStatus = "pending" | "running" | "delivered" | "stuck" | "failed" | "cancelled";
export type MessageState = "open" | "waiting_handle" | "waiting_user" | "answered";
export type MessageKind = "new_work" | "question" | "correction" | "revoke" | "ambiguous";
export type FeedbackMode = "next_run" | "immediate";

export interface Usage {
  input_tokens: number;
  output_tokens: number;
  cached_tokens: number;
  cost_usd: number;
}

export interface Budget {
  max_tokens: number | null;
  max_cost_usd: number | null;
  max_seconds: number | null;
}

export interface Permissions {
  tools: string[];
  read_paths: string[];
  write_paths: string[];
  actions: ActionTier[];
}

export interface LavenderEvent {
  id: number;
  conversation_id: string;
  kind: string;
  trust: Trust;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface Task {
  id: string;
  created_at: string;
  conversation_id: string;
  goal: string;
  kind: TaskKind;
  status: TaskStatus;
  one_shot: boolean;
}

export interface Brief {
  id: string;
  created_at: string;
  task_id: string;
  version: number;
  goal: string;
  verify: string[][];
  permissions: Permissions;
  budget: Budget;
  context: Record<string, unknown>;
  created_by: Trust;
  reason: string | null;
  parent_version: number | null;
}

export interface Run {
  id: string;
  created_at: string;
  task_id: string;
  brief_id: string;
  status: RunStatus;
  lease_until: string | null;
  usage: Usage;
  snapshot_ref: string | null;
  retry_count: number;
}

export interface Schedule {
  task_id: string;
  next_fire_at: string | null;
  last_fire_at: string | null;
  enabled: boolean;
}

export interface Result {
  id: string;
  created_at: string;
  task_id: string;
  run_id: string | null;
  summary: string;
  artifacts: string[];
}

export interface Feedback {
  id: string;
  created_at: string;
  task_id: string;
  text: string;
  trust: Trust;
  mode: FeedbackMode;
  consumed_by_run_id: string | null;
  goal: string | null;
  verify: string[][] | null;
  budget: Budget | null;
}

export interface SideEffect {
  id: string;
  created_at: string;
  conversation_id: string;
  run_id: string | null;
  handle_id: string | null;
  action: string;
  resource_key: string;
  details: Record<string, unknown>;
}

export interface Approval {
  id: string;
  created_at: string;
  conversation_id: string;
  tool_name: string;
  arguments: Record<string, unknown>;
  action_tiers: ActionTier[];
  message_ids: string[];
  handle_id: string | null;
  task_id?: string | null;
  status: "pending" | "approved" | "denied";
}

export interface Message {
  id: string;
  created_at: string;
  conversation_id: string;
  content: string;
  state: MessageState;
  covered_by: number | null;
  waiting_handle_id: string | null;
  classification: MessageKind | null;
  target_handle_id: string | null;
  revoke_scope: string | null;
}

export interface PostMessageResponse {
  message: Message;
  event_id: number;
}

export interface EventsResponse {
  events: LavenderEvent[];
  last_event_id: number;
}

export interface ActivityResponse {
  activities: unknown[];
  last_seq: number;
}

export interface InboxItem {
  task_id: string;
  name: string;
  kind: string;
  status: string;
  conversation_id: string;
  last_step: LavenderEvent | null;
  needs_user: boolean;
}

export interface InboxResponse {
  tasks: InboxItem[];
}

export interface InboxDetail {
  task: Task;
  briefs: Brief[];
  schedule: Schedule | null;
  events: LavenderEvent[];
  runs: Run[];
  results: Result[];
  feedback: Feedback[];
  cards: LavenderEvent[];
  side_effects: SideEffect[];
  approvals: Approval[];
}

export interface TaskView {
  task: Task;
  brief: Brief | null;
  schedule: Schedule | null;
  runs: Run[];
  results: Result[];
}

export function getTasks(): Promise<{ tasks: TaskView[] }> {
  return request<{ tasks: TaskView[] }>("/tasks");
}

export type InboxAction = "retry" | "answer" | "cancel" | "feedback" | "approve" | "reject";

export interface InboxActionRequest {
  action: InboxAction;
  answer?: string | null;
  text?: string | null;
  mode?: FeedbackMode;
  goal?: string | null;
  verify?: string[][] | null;
  budget?: Budget | null;
  approval_id?: string | null;
  reason?: string | null;
}

export interface InboxActionResponse {
  task_id: string;
  action: string;
  result: Record<string, unknown>;
}

export function postMessage(content: string): Promise<PostMessageResponse> {
  return request<PostMessageResponse>("/messages", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ conversation_id: "default", content }),
  });
}

export function getEvents(after: number): Promise<EventsResponse> {
  return request<EventsResponse>(`/events?after=${after}`);
}

/** Transient live-activity frames from the in-memory ring buffer (TASK-20). */
export function getActivity(after: number): Promise<ActivityResponse> {
  return request<ActivityResponse>(`/activity?after=${after}`);
}

export function getInbox(): Promise<InboxResponse> {
  return request<InboxResponse>("/inbox");
}

export function getInboxDetail(taskId: string): Promise<InboxDetail> {
  return request<InboxDetail>(`/inbox/${encodeURIComponent(taskId)}`);
}

export function postInboxAction(taskId: string,
                                 action: InboxActionRequest): Promise<InboxActionResponse> {
  return request<InboxActionResponse>(`/inbox/${encodeURIComponent(taskId)}/actions`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(action),
  });
}

export function websocketUrl(after: number, activityAfter = 0): string {
  return `${API_BASE.replace(/^http/i, "ws")}/ws?after=${after}&activity_after=${activityAfter}`;
}

export function postConversationApproval(conversationId: string, approvalId: string,
                                         action: "approve" | "reject"): Promise<Approval> {
  return request<Approval>(`/conversations/${encodeURIComponent(conversationId)}/approvals/${encodeURIComponent(approvalId)}/actions`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ action }),
  });
}
