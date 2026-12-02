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
  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

export type Trust = "user_typed" | "core" | "untrusted";
export type ActionTier = "spend" | "delete" | "send" | "write_outside_workspace";
export type ApprovalActionTier =
  | ActionTier
  | "outbound"
  | "push"
  | "replace_running_binary";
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
  action_tiers: ApprovalActionTier[];
  message_ids: string[];
  handle_id: string | null;
  task_id?: string | null;
  status: "pending" | "approved" | "denied";
  thread_id?: string | null;
  folder_id?: string | null;
  role?: ThreadRole | null;
  generation?: number;
  user_only?: boolean;
  decided_by?: "user" | "router_on_behalf" | null;
  authorizing_message_id?: string | null;
  authorizing_quote?: string | null;
  consumed_at?: string | null;
  proposal_id?: string | null;
  decided_at?: string | null;
  resume_run_id?: string | null;
}

export interface FolderView {
  id: string;
  root_path: string;
}

export interface FoldersResponse {
  folders: FolderView[];
}
export interface ThreadRuntime {
  adapter: "pi_rpc" | "codex_app_server" | "claude_agent_sdk";
  label: string;
  available: boolean;
  version: string | null;
  reason: string | null;
}

export interface ThreadRuntimesResponse {
  runtimes: ThreadRuntime[];
}

export type WorkerRunStatus = RunStatus;

export interface WorkerRunView {
  id: string;
  status: WorkerRunStatus;
  created_at: string;
}

export type ThreadRole = "writer" | "reviewer";
export type ThreadState = "working" | "needs_you" | "done_unread" | "idle";
export type ThreadPromptMode = "auto" | "queue" | "steer";

export interface ThreadSettings {
  model: string | null;
  reasoning_effort: string | null;
}

export interface ThreadUsageView {
  input_tokens: number | null;
  cached_tokens: number | null;
  output_tokens: number | null;
  cost_usd: number | null;
  observed_runs: number;
  unobserved_runs: number;
  unpriced_runs: number;
}

export interface ThreadHistoryEntry {
  event_id: number;
  run_id: string | null;
  kind: string;
  speaker: string;
  text: string;
  created_at: string;
}

export interface ThreadHistoryResponse {
  entries: ThreadHistoryEntry[];
  state: ThreadState;
}

export interface ThreadView {
  id: string;
  folder_id: string;
  task_id: string;
  adapter?: string;
  role: ThreadRole;
  generation: number;
  goal: string;
  status: string;
  state?: ThreadState;
  active: boolean;
  archived?: boolean;
  pending_approvals: number;
  created_at: string;
  latest_run: WorkerRunView | null;
}

export interface ThreadsResponse {
  threads: ThreadView[];
}

export interface ThreadCreateRequest {
  folder_id: string;
  goal: string;
  adapter?: "pi_rpc" | "codex_app_server" | "claude_agent_sdk";
  role?: ThreadRole;
  conversation_id?: string;
  directory_mode?: "shared" | "worktree" | "auto";
  model?: string | null;
  reasoning_effort?: string | null;
}

export interface ThreadPromptResponse {
  mode: "queued_run" | "queued_steer";
  run_id: string;
}

export interface ThreadCancelResponse {
  cancelled: boolean;
  cancel_thread: boolean;
}

export interface ThreadCapabilities {
  supports_resume: boolean;
  supports_steer: "queue_only" | "realtime";
  supports_usage: boolean;
  supports_pre_tool_hook: boolean;
}

export interface ThreadApprovalView {
  id: string;
  conversation_id: string;
  task_id: string;
  thread_id: string;
  folder_id: string;
  role: ThreadRole;
  generation: number;
  tool_name: string;
  action_tiers: ApprovalActionTier[];
  arguments: Record<string, unknown>;
  status: "pending" | "approved" | "denied";
  user_only: boolean;
  decided_by: "user" | "router_on_behalf" | null;
  authorizing_message_id?: string | null;
  authorizing_quote?: string | null;
  consumed_at?: string | null;
  proposal_id?: string | null;
  created_at: string;
  decided_at: string | null;
  resume_run_id: string | null;
}

export interface ThreadApprovalsResponse {
  approvals: ThreadApprovalView[];
}

export interface ThreadDetail extends ThreadView {
  root_path: string;
  has_session: boolean;
  capabilities: ThreadCapabilities | null;
  directory_mode: "shared" | "worktree" | "auto";
  approvals: ThreadApprovalView[];
  settings?: ThreadSettings;
  supported_reasoning_efforts?: string[];
  supports_model_selection?: boolean;
}

export interface LocalDirWatchView {
  id: string;
  folder_id: string;
  alias: string;
  enabled: boolean;
  interval_seconds: number;
  generation: number;
}

export interface EnvironmentDirectoryWatch {
  alias: string;
  enabled: true;
  interval_seconds: number;
  read_only: true;
}

export interface LocalDirWatchesResponse {
  watches: LocalDirWatchView[];
  environment: EnvironmentDirectoryWatch[];
}

export function getLocalDirWatches(signal?: AbortSignal): Promise<LocalDirWatchesResponse> {
  return request<LocalDirWatchesResponse>("/sources/local-dir/watches", { cache: "no-store", signal });
}

export interface LocalDirWatchRequest {
  folder_id: string;
  alias: string;
  enabled: boolean;
  interval_seconds: number;
}

export function setLocalDirWatch(body: LocalDirWatchRequest): Promise<LocalDirWatchView> {
  return request<LocalDirWatchView>("/sources/local-dir/watches", {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  });
}

export type WorkerKind = "async" | "schedule" | "subscribe";

export interface WorkerStatusView {
  id: string;
  kind: WorkerKind;
  executor: string;
  status: string;
  output_target: string;
  active: boolean;
  latest_run: WorkerRunView | null;
}

export interface WorkersResponse {
  workers: WorkerStatusView[];
  active_count: number;
}

export interface RssPanelItem {
  source_event_id: number;
  received_at: string;
  title: string;
  trust: "untrusted";
}

export interface RssPanelResponse {
  id: string;
  worker_id: string;
  kind: "rss";
  enabled: boolean;
  items: RssPanelItem[];
}

export interface PanelsResponse {
  panels: RssPanelResponse[];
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

export interface ServerAttachment {
  id: string;
  filename: string;
  mime: string;
  size: number;
  sha256?: string;
  created_at?: string;
  path?: string;
  url?: string;
}

export interface UploadedAttachment extends ServerAttachment {
  conversation_id: string;
  sha256: string;
  created_at: string;
  url: string;
}

export interface Message {
  id: string;
  created_at: string;
  conversation_id: string;
  content: string;
  attachments?: ServerAttachment[];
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

export interface ExternalInboxItem {
  source_event_id: number;
  source: string;
  received_at: string;
  title: string;
  author: string;
  body: string;
  retryable: boolean;
}

export interface InboxResponse {
  tasks: InboxItem[];
  external_events?: ExternalInboxItem[];
}

export interface EventScreeningSettings {
  allow_main_model: boolean;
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
  deterministic?: boolean;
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

export interface MailSourceStatus {
  enabled: boolean;
  authorization: string;
  status: string;
}

export function getMailSourceStatus(signal?: AbortSignal): Promise<MailSourceStatus> {
  return request<MailSourceStatus>("/sources/mail/status", { cache: "no-store", signal });
}

export function authorizeMail(): Promise<{ authorization_url: string }> {
  return request<{ authorization_url: string }>("/sources/mail/authorize", { method: "POST", cache: "no-store" });
}

export async function revokeMail(): Promise<void> {
  const result = await request<{ revoked: boolean }>("/sources/mail/revoke", { method: "POST", cache: "no-store" });
  if (result.revoked !== true) throw new Error("Mail revocation was not confirmed");
}

export interface GitHubSourceStatus {
  enabled: boolean;
  status: string;
  participating: boolean;
  reason?: "missing_token" | "invalid_token_config";
  next_poll_at?: string | null;
}

export interface GitHubBindingRequest {
  thread_id: string;
  task_id: string;
}

export interface GitHubBinding extends GitHubBindingRequest {
  created_at: string;
}

export function getGitHubSourceStatus(signal?: AbortSignal): Promise<GitHubSourceStatus> {
  return request<GitHubSourceStatus>("/sources/github/status", { cache: "no-store", signal });
}

export function getGitHubBindings(signal?: AbortSignal): Promise<{ bindings: GitHubBinding[] }> {
  return request<{ bindings: GitHubBinding[] }>("/sources/github/bindings", { cache: "no-store", signal });
}

export function setGitHubBinding({ thread_id, task_id }: GitHubBindingRequest): Promise<GitHubBinding> {
  return request<GitHubBinding>("/sources/github/bindings", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ thread_id, task_id }),
  });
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
  rss_feed_url: string | null;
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

export function attachmentUrl(id: string, url?: string): string {
  if (url && /^https?:\/\//i.test(url)) return url;
  const path = url && url.startsWith("/") ? url : `/attachments/${encodeURIComponent(id)}`;
  return `${API_BASE}${path}`;
}

export function uploadAttachment(
  file: File,
  options?: {
    conversationId?: string;
    filename?: string;
    onProgress?: (percent: number) => void;
    signal?: AbortSignal;
  },
): Promise<UploadedAttachment> {
  const form = new FormData();
  form.append("conversation_id", options?.conversationId ?? "default");
  form.append("file", file, options?.filename ?? (file.name || "attachment.bin"));

  if (typeof XMLHttpRequest === "undefined") {
    return request<UploadedAttachment>("/attachments", {
      method: "POST",
      body: form,
      signal: options?.signal,
    });
  }

  return new Promise<UploadedAttachment>((resolve, reject) => {
    const signal = options?.signal;
    if (signal?.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }

    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${API_BASE}/attachments`, true);

    const cleanup = () => {
      if (signal) {
        signal.removeEventListener("abort", handleAbort);
      }
    };

    const handleAbort = () => {
      cleanup();
      xhr.abort();
      reject(new DOMException("Aborted", "AbortError"));
    };

    if (signal) {
      signal.addEventListener("abort", handleAbort, { once: true });
    }

    xhr.upload.onprogress = event => {
      if (!options?.onProgress || !event.lengthComputable || event.total <= 0) return;
      const pct = Math.max(1, Math.min(99, Math.round((event.loaded / event.total) * 100)));
      options.onProgress(pct);
    };

    xhr.onload = () => {
      cleanup();
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          resolve(JSON.parse(xhr.responseText) as UploadedAttachment);
        } catch {
          reject(new ApiError(xhr.status, "上传响应解析失败"));
        }
        return;
      }
      let detail = `${xhr.status} ${xhr.statusText}`.trim();
      try {
        const body = JSON.parse(xhr.responseText) as { detail?: unknown };
        if (typeof body.detail === "string" && body.detail !== "") {
          detail = body.detail;
        }
      } catch {
        // Ignore invalid error JSON.
      }
      reject(new ApiError(xhr.status, detail));
    };

    xhr.onerror = () => {
      cleanup();
      reject(new ApiError(0, "网络错误，上传失败"));
    };

    xhr.onabort = () => {
      cleanup();
      reject(new DOMException("Aborted", "AbortError"));
    };

    xhr.send(form);
  });
}

export const ATTACHMENT_TOUCH_TIMEOUT_MS = 10_000;

export function touchAttachment(
  id: string,
  options?: { timeoutMs?: number; signal?: AbortSignal },
): Promise<{ id: string; last_touched: string }> {
  const timeoutMs = options?.timeoutMs ?? ATTACHMENT_TOUCH_TIMEOUT_MS;
  const controller = new AbortController();
  let timedOut = false;
  let timer: ReturnType<typeof setTimeout> | null = null;

  const onExternalAbort = () => controller.abort();
  if (options?.signal) {
    if (options.signal.aborted) {
      controller.abort();
    } else {
      options.signal.addEventListener("abort", onExternalAbort, { once: true });
    }
  }

  let onControllerAbort: (() => void) | null = null;
  const abortPromise = new Promise<never>((_, reject) => {
    onControllerAbort = () => {
      reject(timedOut ? new ApiError(0, "附件续租超时") : new DOMException("Aborted", "AbortError"));
    };
    if (controller.signal.aborted) {
      onControllerAbort();
    } else {
      controller.signal.addEventListener("abort", onControllerAbort, { once: true });
    }
  });

  if (timeoutMs > 0 && Number.isFinite(timeoutMs)) {
    timer = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, timeoutMs);
  }

  const reqPromise = request<{ id: string; last_touched: string }>(
    `/attachments/${encodeURIComponent(id)}/touch`,
    {
      method: "POST",
      signal: controller.signal,
    },
  );
  reqPromise.catch(() => {});

  return Promise.race([reqPromise, abortPromise]).finally(() => {
    if (timer !== null) {
      clearTimeout(timer);
    }
    options?.signal?.removeEventListener("abort", onExternalAbort);
    if (onControllerAbort) {
      controller.signal.removeEventListener("abort", onControllerAbort);
    }
  });
}

export function deleteAttachment(id: string): Promise<void> {
  return request<void>(`/attachments/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
}

export function postMessage(content: string, attachments?: string[]): Promise<PostMessageResponse> {
  const payload: { conversation_id: string; content: string; attachments?: string[] } = {
    conversation_id: "default",
    content,
  };
  if (attachments && attachments.length > 0) {
    payload.attachments = attachments;
  }
  return request<PostMessageResponse>("/messages", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function getEvents(after: number): Promise<EventsResponse> {
  return request<EventsResponse>(`/events?after=${after}`);
}

/** Transient live-activity frames from the in-memory ring buffer (TASK-20). */
export function getActivity(after: number): Promise<ActivityResponse> {
  return request<ActivityResponse>(`/activity?after=${after}`);
}

export function getEventScreeningSettings(): Promise<EventScreeningSettings> {
  return request<EventScreeningSettings>("/settings/event-screening");
}

export function setEventScreeningSettings(enabled: boolean): Promise<EventScreeningSettings> {
  return request<EventScreeningSettings>("/settings/event-screening", {
    method: "PATCH",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ allow_main_model: enabled }),
  });
}

export function retryExternalScreening(sourceEventId: number): Promise<unknown> {
  return request(`/inbox/external/${sourceEventId}/retry`, { method: "POST" });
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

export interface PromoteHandleResponse {
  handle_id: string;
  promoted: boolean;
  status: "promoted" | "completed";
  task_id: string | null;
  brief_id: string | null;
  run_id: string | null;
  handoff_path: string | null;
  shared_handoff_path?: string | null;
  task?: TaskView | null;
}

export function promoteHandle(handleId: string, conversationId = "default"): Promise<PromoteHandleResponse> {
  return request<PromoteHandleResponse>(
    `/conversations/${encodeURIComponent(conversationId)}/handles/${encodeURIComponent(handleId)}/promote`,
    {
      method: "POST",
    },
  );
}

export type HandlePromotionButtonState = "idle" | "busy" | "promoted" | "completed" | "error";

export interface ChatHandleView {
  id: string;
  toolName: string;
  label: string;
  status: "queued" | "running" | "completed" | "cancelled" | "failed" | "promoted";
  taskId: string | null;
  handoffPath: string | null;
  promotable: boolean;
}

const PROMOTABLE_HANDLE_TOOLS = new Set(["run_command"]);

export function isPromotableHandlePayload(payload: Record<string, unknown>): boolean {
  if (payload.promotable === false) {
    return false;
  }
  const toolName = typeof payload.tool_name === "string" ? payload.tool_name.trim() : "";
  if (!PROMOTABLE_HANDLE_TOOLS.has(toolName)) {
    return false;
  }
  if (typeof payload.promotable_kind === "string" && payload.promotable_kind !== "workspace_command") {
    return false;
  }
  const args = payload.arguments && typeof payload.arguments === "object" && !Array.isArray(payload.arguments)
    ? (payload.arguments as Record<string, unknown>)
    : {};
  if ("_pi_stop_run_id" in args) {
    return false;
  }
  const messageIds = Array.isArray(payload.message_ids)
    ? payload.message_ids.filter(id => typeof id === "string" && id.trim().length > 0)
    : [];
  if (messageIds.length === 0) {
    return false;
  }
  const resourceKeys = Array.isArray(payload.resource_keys) ? payload.resource_keys : [];
  for (const key of resourceKeys) {
    if (typeof key !== "string") return false;
    if (key !== "workspace" && !key.startsWith("workspace:") && !key.startsWith("file:") && !key.startsWith("cmd:")) {
      return false;
    }
  }
  return true;
}

function summarizeHandleLabel(toolName: string, args: Record<string, unknown>): string {
  if (Array.isArray(args.argv)) {
    const argvText = args.argv
      .filter((item): item is string => typeof item === "string" && item.trim().length > 0)
      .join(" ")
      .trim();
    if (argvText) {
      return `${toolName} · ${argvText.slice(0, 60)}`;
    }
  }
  const command = typeof args.command === "string" ? args.command.trim() : "";
  if (command) {
    return `${toolName} · ${command.slice(0, 60)}`;
  }
  const path = typeof args.path === "string" ? args.path.trim() : "";
  if (path) {
    return `${toolName} · ${path}`;
  }
  return toolName;
}

export function chatHandles(events: LavenderEvent[], conversationId = "default"): ChatHandleView[] {
  const byId = new Map<string, ChatHandleView>();
  const corePromotableIds = new Set<string>();
  for (const event of events) {
    if (event.conversation_id !== conversationId) continue;
    if (event.kind === "handle.promotable" && event.trust === "core") {
      const payload = event.payload && typeof event.payload === "object" ? event.payload : {};
      const handleId = typeof payload.handle_id === "string" ? payload.handle_id : "";
      const toolName = typeof payload.tool_name === "string" ? payload.tool_name : "";
      const kind = typeof payload.promotable_kind === "string" ? payload.promotable_kind : "";
      if (handleId && payload.promotable === true && PROMOTABLE_HANDLE_TOOLS.has(toolName) && kind === "workspace_command") {
        corePromotableIds.add(handleId);
      }
    }
  }
  for (const event of events) {
    if (event.conversation_id !== conversationId) continue;
    const payload = event.payload && typeof event.payload === "object" ? event.payload : {};
    if (event.kind === "handle.queued" || event.kind === "handle.running") {
      const id = typeof payload.id === "string" ? payload.id : "";
      const toolName = typeof payload.tool_name === "string" ? payload.tool_name : "";
      if (!id || !toolName) continue;
      const args = payload.arguments && typeof payload.arguments === "object" && !Array.isArray(payload.arguments)
        ? (payload.arguments as Record<string, unknown>)
        : {};
      const prior = byId.get(id);
      if (prior && (prior.status === "promoted" || prior.status === "completed" || prior.status === "cancelled" || prior.status === "failed")) {
        continue;
      }
      const payloadOk = isPromotableHandlePayload(payload);
      const promotable = payloadOk && corePromotableIds.has(id);
      byId.set(id, {
        id,
        toolName,
        label: summarizeHandleLabel(toolName, args),
        status: event.kind === "handle.running" ? "running" : "queued",
        taskId: prior?.taskId ?? null,
        handoffPath: prior?.handoffPath ?? null,
        promotable,
      });
    } else if (event.kind === "handle.completed" || event.kind === "handle.failed" || event.kind === "handle.cancelled") {
      const id = typeof payload.id === "string" ? payload.id : "";
      const current = byId.get(id);
      if (!current || current.status === "promoted") continue;
      current.status = event.kind === "handle.completed"
        ? "completed"
        : event.kind === "handle.cancelled"
          ? "cancelled"
          : "failed";
    } else if (event.kind === "handle.promoted" && event.trust === "core") {
      const id = typeof payload.handle_id === "string" ? payload.handle_id : "";
      if (!id) continue;
      const taskId = typeof payload.task_id === "string" ? payload.task_id : null;
      const handoffPath = typeof payload.handoff_path === "string" ? payload.handoff_path : null;
      const current = byId.get(id);
      if (current) {
        current.status = "promoted";
        current.taskId = taskId;
        current.handoffPath = handoffPath;
        current.promotable = true;
      } else {
        const toolName = typeof payload.tool_name === "string" ? payload.tool_name : "run_command";
        byId.set(id, {
          id,
          toolName,
          label: toolName,
          status: "promoted",
          taskId,
          handoffPath,
          promotable: PROMOTABLE_HANDLE_TOOLS.has(toolName),
        });
      }
    }
  }
  return [...byId.values()].filter(item => item.promotable);
}

export function resolveHandlePromotionState(
  current: HandlePromotionButtonState,
  response?: { promoted?: boolean; status?: string; task_id?: string | null } | null,
  handleStatus?: ChatHandleView["status"],
): HandlePromotionButtonState {
  if (handleStatus === "promoted" || response?.promoted === true || response?.status === "promoted") {
    return "promoted";
  }
  if (response?.status === "completed" || handleStatus === "completed") {
    return "completed";
  }
  return current;
}

export function handlePromotionFeedback(
  state: HandlePromotionButtonState,
  taskId?: string | null,
  error?: string | null,
): { disabled: boolean; buttonLabel: string; statusText: string | null } {
  if (state === "busy") {
    return { disabled: true, buttonLabel: "升档中…", statusText: "正在停止当前操作并交接…" };
  }
  if (state === "promoted") {
    return {
      disabled: true,
      buttonLabel: "已转入后台",
      statusText: taskId ? `已转入后台任务 · ${taskId}` : "已转入后台任务",
    };
  }
  if (state === "completed") {
    return {
      disabled: true,
      buttonLabel: "已完成",
      statusText: "当前操作已完成，无需升档",
    };
  }
  if (state === "error") {
    return {
      disabled: false,
      buttonLabel: "转入后台任务",
      statusText: error ? `未能升档：${error}` : "未能升档，请重试。",
    };
  }
  return { disabled: false, buttonLabel: "转入后台任务", statusText: null };
}

export function websocketUrl(after: number, activityAfter = 0): string {
  return `${API_BASE.replace(/^http/i, "ws")}/ws?after=${after}&activity_after=${activityAfter}&provider_waits=true`;
}

export function postConversationApproval(conversationId: string, approvalId: string,
                                         action: "approve" | "reject"): Promise<Approval | ThreadApprovalView> {
  return request<Approval | ThreadApprovalView>(`/conversations/${encodeURIComponent(conversationId)}/approvals/${encodeURIComponent(approvalId)}/actions`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ action }),
  });
}

export function getFolders(): Promise<FoldersResponse> {
  return request<FoldersResponse>("/folders");
}

export interface ThreadDirectoryOptions {
  shared_reason: string | null;
  worktree_reason: string | null;
}

export function getThreadDirectoryOptions(folderId: string, adapter: NonNullable<ThreadCreateRequest["adapter"]>,
  signal?: AbortSignal): Promise<ThreadDirectoryOptions> {
  return request<ThreadDirectoryOptions>(
    `/folders/${encodeURIComponent(folderId)}/thread-directory-options?${new URLSearchParams({ adapter })}`,
    { cache: "no-store", signal },
  );
}

export function getThreadRuntimes(): Promise<ThreadRuntimesResponse> {
  return request<ThreadRuntimesResponse>("/thread-runtimes");
}

export function registerFolder(rootPath: string): Promise<FolderView> {
  return request<FolderView>("/folders", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ root_path: rootPath }),
  });
}

export function removeFolder(folderId: string): Promise<void> {
  return request<void>(`/folders/${encodeURIComponent(folderId)}`, {
    method: "DELETE",
  });
}

export function getThreads(): Promise<ThreadsResponse> {
  return request<ThreadsResponse>("/threads");
}

export function createThread(payload: ThreadCreateRequest): Promise<ThreadDetail> {
  return request<ThreadDetail>("/threads", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export function getThread(threadId: string): Promise<ThreadDetail> {
  return request<ThreadDetail>(`/threads/${encodeURIComponent(threadId)}`);
}

export function getThreadEvents(
  threadId: string,
  after = 0,
  limit = 500,
  signal?: AbortSignal,
): Promise<EventsResponse> {
  return request<EventsResponse>(
    `/threads/${encodeURIComponent(threadId)}/events?after=${after}&limit=${limit}`,
    signal ? { signal } : undefined,
  );
}

export function getThreadApprovals(threadId: string): Promise<ThreadApprovalsResponse> {
  return request<ThreadApprovalsResponse>(`/threads/${encodeURIComponent(threadId)}/approvals`);
}

export function postThreadApproval(
  threadId: string,
  approvalId: string,
  action: "approve" | "reject",
): Promise<ThreadApprovalView> {
  return request<ThreadApprovalView>(
    `/threads/${encodeURIComponent(threadId)}/approvals/${encodeURIComponent(approvalId)}/actions`,
    {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ action }),
    },
  );
}

export function promptThread(
  threadId: string,
  text: string,
  mode: ThreadPromptMode = "auto",
): Promise<ThreadPromptResponse> {
  return request<ThreadPromptResponse>(`/threads/${encodeURIComponent(threadId)}/prompt`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ text, mode }),
  });
}

export function patchThreadSettings(
  threadId: string,
  patch: Partial<ThreadSettings>,
): Promise<ThreadSettings> {
  return request<ThreadSettings>(`/threads/${encodeURIComponent(threadId)}/settings`, {
    method: "PATCH",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(patch),
  });
}

export function getThreadUsage(
  threadId: string,
  signal?: AbortSignal,
): Promise<ThreadUsageView> {
  return request<ThreadUsageView>(`/threads/${encodeURIComponent(threadId)}/usage`, {
    cache: "no-store",
    signal,
  });
}

export function getThreadHistory(
  threadId: string,
  options?: {
    limit?: number;
    final_only?: boolean;
    mark_read?: boolean;
    signal?: AbortSignal;
  },
): Promise<ThreadHistoryResponse> {
  const params = new URLSearchParams();
  if (options?.limit !== undefined) params.set("limit", String(options.limit));
  if (options?.final_only !== undefined) params.set("final_only", String(options.final_only));
  if (options?.mark_read !== undefined) params.set("mark_read", String(options.mark_read));
  const query = params.toString();
  return request<ThreadHistoryResponse>(
    `/threads/${encodeURIComponent(threadId)}/history${query ? `?${query}` : ""}`,
    { cache: "no-store", signal: options?.signal },
  );
}

export function cancelThread(threadId: string, cancelWholeThread = false): Promise<ThreadCancelResponse> {
  return request<ThreadCancelResponse>(`/threads/${encodeURIComponent(threadId)}/cancel`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ cancel_thread: cancelWholeThread }),
  });
}

export function getWorkers(): Promise<WorkersResponse> {
  return request<WorkersResponse>("/workers");
}

export function pauseWorker(workerId: string): Promise<WorkerStatusView> {
  return request<WorkerStatusView>(`/workers/${encodeURIComponent(workerId)}/pause`, {
    method: "POST",
  });
}

export function resumeWorker(workerId: string): Promise<WorkerStatusView> {
  return request<WorkerStatusView>(`/workers/${encodeURIComponent(workerId)}/resume`, {
    method: "POST",
  });
}

export function getPanels(): Promise<PanelsResponse> {
  return request<PanelsResponse>("/panels");
}

export function getPanel(panelId: string): Promise<RssPanelResponse> {
  return request<RssPanelResponse>(`/panels/${encodeURIComponent(panelId)}`);
}
