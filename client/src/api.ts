export const API_BASE = resolveBase();

function resolveBase(): string {
  const configured = import.meta.env?.VITE_LAVENDER_URL;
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
export type TaskKind = "script" | "single_step" | "multi_step" | "background";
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

export interface ProviderWait {
  id: string;
  provider: string;
  source: "core" | "router" | "dreaming" | "flash" | "worker" | "pi";
  reasons: ("concurrency" | "rpm" | "fifo")[];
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
  parent_task_id?: string | null;
  archived_at?: string | null;
  viewed_at?: string | null;
  unarchived_at?: string | null;
  coordinator_enabled?: boolean;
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

export interface AttentionApproval {
  id: string;
  conversation_id: string;
  task_id: string | null;
}

export interface AttentionResponse {
  threshold_minutes: number;
  approvals: AttentionApproval[];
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
  archived_at?: string | null;
  viewed_at?: string | null;
  unarchived_at?: string | null;
  dossier_stage?: "hot" | "warm" | "cold" | null;
}

export type ScheduleSpec =
  | { kind: "once"; at: string }
  | { kind: "interval"; seconds: number }
  | { kind: "daily"; time: string; timezone: string }
  | { kind: "weekly"; days: number[]; time: string; timezone: string };

export interface EventTrigger {
  source: string;
  include?: string[];
  exclude?: string[];
  from?: string[];
}

export interface AutomationItem {
  id: string;
  name: string;
  created_at: string;
  enabled: boolean;
  trigger_kind: "time" | "event";
  trigger: Record<string, unknown>;
  action_kind: "remind" | "router_work" | "rss_watch";
  action: Record<string, unknown>;
  output_kind: "line" | "result";
  next_fire_at: string | null;
  last_fired_at: string | null;
  archived_at: string | null;
  legacy: boolean;
  source_status?: "verified" | "blocked" | "not_required";
  blocked_reason?: string | null;
  reanchor_message_id?: string | null;
  reanchor_quote?: string | null;
}

export interface CreateAutomationRequest {
  name: string;
  enabled?: boolean;
  trigger: ScheduleSpec | EventTrigger;
  action: { text: string; conversation_id?: string } | {
    prompt: string; conversation_id?: string; source_message_ids: string[];
  };
  output?: "line" | "result";
  trigger_kind?: "time" | "event";
  action_kind?: "remind" | "router_work";
}

export interface RssWatchRequest {
  feed_url: string;
  enabled: boolean;
  interval_minutes?: number;
}

export function getRssWatches(): Promise<{ watches: AutomationItem[] }> {
  return request<{ watches: AutomationItem[] }>("/sources/rss/watches");
}

export function setRssWatch(payload: RssWatchRequest): Promise<AutomationItem> {
  return request<AutomationItem>("/sources/rss/watches", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export interface LegacyBinding {
  task_id: string;
  source: string;
  thread_key: string;
  created_at: string;
  target: string | null;
  reason: string;
  disabled: true;
}

export function getLegacyBindings(): Promise<{ bindings: LegacyBinding[] }> {
  return request<{ bindings: LegacyBinding[] }>("/sources/legacy-bindings");
}

export interface RssBinding {
  feed_url: string;
  scope: "item" | "feed";
  item_id: string | null;
  task_id: string;
  created_at: string;
}

export interface RssBindingRequest {
  feed_url: string;
  scope: "item" | "feed";
  item_id?: string | null;
  task_id: string;
}

export function getRssBindings(): Promise<{ bindings: RssBinding[] }> {
  return request<{ bindings: RssBinding[] }>("/sources/rss/bindings");
}

export function setRssBinding(payload: RssBindingRequest): Promise<RssBinding> {
  return request<RssBinding>("/sources/rss/bindings", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export interface CreateTaskRequest {
  goal: string;
  instructions?: string | null;
  schedule?: ScheduleSpec | null;
  conversation_id?: string;
}

export function getTasks(archived = false): Promise<{ tasks: TaskView[] }> {
  return request<{ tasks: TaskView[] }>(archived ? "/tasks?archived=1" : "/tasks");
}

export function getAutomations(archived = false): Promise<{ automations: AutomationItem[] }> {
  return request<{ automations: AutomationItem[] }>(archived ? "/automations?archived=1" : "/automations");
}

export function createAutomation(payload: CreateAutomationRequest): Promise<AutomationItem> {
  return request<AutomationItem>("/automations", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function patchAutomation(automationId: string,
                                payload: Partial<Pick<CreateAutomationRequest, "name" | "enabled" | "trigger" | "action" | "output">>): Promise<AutomationItem> {
  return request<AutomationItem>(`/automations/${encodeURIComponent(automationId)}`, {
    method: "PATCH",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function reanchorAutomation(automationId: string, sourceMessageId: string): Promise<AutomationItem> {
  return request<AutomationItem>(`/automations/${encodeURIComponent(automationId)}/reanchor`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ source_message_id: sourceMessageId }),
  });
}

export function archiveAutomation(automationId: string): Promise<AutomationItem> {
  return request<AutomationItem>(`/automations/${encodeURIComponent(automationId)}/archive`, {
    method: "POST",
  });
}

/** Explicitly hand a task to Lavender. */
export function createTask(payload: CreateTaskRequest): Promise<TaskView> {
  return request<TaskView>("/tasks", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export interface WorkspaceFile {
  path: string;
  content: string;
  offset: number;
  truncated: boolean;
}

/** Read a text file out of the Router workspace for the document panel. */
export function getWorkspaceFile(path: string): Promise<WorkspaceFile> {
  return request<WorkspaceFile>(`/workspace/files?path=${encodeURIComponent(path)}`);
}

/** Raw URL for an image / PDF preview in the document panel. */
export function workspaceRawUrl(path: string): string {
  return `${API_BASE}/workspace/raw?path=${encodeURIComponent(path)}`;
}

export type CooldownAction = "cooldown_wait" | "cooldown_switch" | "cooldown_api";
export type InboxAction = "retry" | "answer" | "cancel" | "feedback" | "approve" | "reject"
  | "usage_continue" | "usage_stop" | CooldownAction;

export interface InboxActionRequest {
  action: InboxAction;
  episode?: string;
  adapter?: string;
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

export async function getAttention(signal: AbortSignal): Promise<AttentionResponse> {
  const response = await request<AttentionResponse>("/attention", { cache: "no-store", signal });
  if (!Number.isFinite(response?.threshold_minutes) || response.threshold_minutes <= 0 || !Array.isArray(response.approvals)) {
    throw new Error("Invalid /attention response");
  }
  return {
    threshold_minutes: response.threshold_minutes,
    approvals: response.approvals.filter(item => item && typeof item.id === "string" &&
      typeof item.conversation_id === "string" && (item.task_id === null || typeof item.task_id === "string")),
  };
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

export function cancelProviderWait(id: string): Promise<{ cancelled: boolean }> {
  return request(`/model/rate-limit/waits/${encodeURIComponent(id)}/cancel`, { method: "POST" });
}

export function websocketUrl(after: number, activityAfter = 0): string {
  return `${API_BASE.replace(/^http/i, "ws")}/ws?after=${after}&activity_after=${activityAfter}&provider_waits=true`;
}

export function postConversationApproval(conversationId: string, approvalId: string,
                                         action: "approve" | "reject"): Promise<Approval> {
  return request<Approval>(`/conversations/${encodeURIComponent(conversationId)}/approvals/${encodeURIComponent(approvalId)}/actions`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ action }),
  });
}
