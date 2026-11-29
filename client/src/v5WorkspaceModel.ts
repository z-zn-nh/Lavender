import type {
  Approval,
  FolderView,
  InboxDetail,
  LavenderEvent,
  ThreadApprovalView,
  ThreadDetail,
  ThreadView,
} from "./api";

export type ThreadStatusKind = "waiting" | "running" | "error" | "idle";
export type ApprovalSurface = "thread" | "chat" | "topbar";

export type ApprovalTarget =
  | { kind: "thread"; threadId: string; approvalId: string }
  | { kind: "conversation"; conversationId: string; approvalId: string }
  | { kind: "inbox"; taskId: string; approvalId: string };

export interface FolderThreadGroup {
  folder: FolderView;
  displayName: string;
  threads: ThreadView[];
  activeCount: number;
  waitingCount: number;
  defaultExpanded: boolean;
}

export interface PendingApprovalItem {
  approval: Approval;
  threadId: string | null;
  folderId: string | null;
  folderName: string | null;
  threadGoal: string | null;
  taskId: string | null;
  sourceKind: "thread" | "task" | "chat";
}

export interface ApprovalState {
  byId: Map<string, Approval>;
  decided: Record<string, string>;
  taskStatuses: Map<string, string>;
  taskGoals: Map<string, string>;
  folderNameById: Map<string, string>;
  pending: PendingApprovalItem[];
}

export interface UnresolvedThreadPending {
  thread: ThreadView;
  missingCount: number;
  reason: "syncing" | "error";
}

export interface PendingApprovalGap {
  resolvedCount: number;
  unresolvedCount: number;
  totalCount: number;
  unresolvedThreads: UnresolvedThreadPending[];
  hasError: boolean;
}

export interface ApprovalReceiptSummary {
  headline: string;
  continuationText: string | null;
  proxyQuote: string | null;
  isProxy: boolean;
  decidedAt: string | null;
}

export interface ThreadSteerHint {
  supportsSteer: boolean;
  queueOnly: boolean;
  busy: boolean;
  submitLabel: string;
  hintText: string | null;
}

const TERMINAL_THREAD_STATUSES = new Set(["completed", "cancelled", "failed"]);

const ADAPTER_LABELS: Record<string, string> = {
  pi_rpc: "Pi",
  pi: "Pi",
  codex: "Codex",
  claude: "Claude",
  gemini: "Gemini",
};

const ROLE_LABELS: Record<string, string> = {
  writer: "写",
  reviewer: "审",
};

export function folderDisplayName(rootPath: string): string {
  const trimmed = rootPath.trim();
  if (!trimmed) return "";
  if (/^[\\/]+$/.test(trimmed)) return "/";
  const withoutTrailing = trimmed.replace(/[\\/]+$/, "");
  if (/^[A-Za-z]:$/.test(withoutTrailing)) {
    return `${withoutTrailing}\\`;
  }
  const parts = withoutTrailing.split(/[\\/]+/).filter(Boolean);
  return parts[parts.length - 1] ?? withoutTrailing;
}

export function threadStatusKind(
  thread: Pick<ThreadView, "active" | "pending_approvals" | "status">,
): ThreadStatusKind {
  if (thread.pending_approvals > 0 || thread.status === "waiting_user") {
    return "waiting";
  }
  if (thread.active || thread.status === "running") {
    return "running";
  }
  if (thread.status === "failed") {
    return "error";
  }
  return "idle";
}

export function threadMetaLabel(thread: Pick<ThreadView, "adapter" | "role">): string {
  const adapterKey = thread.adapter.trim().toLowerCase();
  const adapterLabel = ADAPTER_LABELS[adapterKey] ?? (thread.adapter.trim() || "CLI");
  const roleLabel = ROLE_LABELS[thread.role] ?? "";
  return roleLabel ? `${adapterLabel} · ${roleLabel}` : adapterLabel;
}

function threadSortRank(thread: ThreadView): number {
  const kind = threadStatusKind(thread);
  if (kind === "waiting") return 0;
  if (kind === "running") return 1;
  if (!TERMINAL_THREAD_STATUSES.has(thread.status)) return 2;
  if (kind === "error") return 3;
  return 4;
}

function compareThreads(a: ThreadView, b: ThreadView): number {
  const rankDiff = threadSortRank(a) - threadSortRank(b);
  if (rankDiff !== 0) return rankDiff;
  const aMs = Date.parse(a.created_at);
  const bMs = Date.parse(b.created_at);
  if (Number.isFinite(aMs) && Number.isFinite(bMs) && aMs !== bMs) {
    return bMs - aMs;
  }
  return b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id);
}

export function groupThreadsByFolder(
  folders: FolderView[],
  threads: ThreadView[],
): FolderThreadGroup[] {
  const threadsByFolder = new Map<string, ThreadView[]>();
  for (const folder of folders) {
    threadsByFolder.set(folder.id, []);
  }
  for (const thread of threads) {
    const bucket = threadsByFolder.get(thread.folder_id);
    if (bucket) {
      bucket.push(thread);
    }
  }

  let hasDefaultExpanded = false;
  const groups: FolderThreadGroup[] = folders.map((folder) => {
    const folderThreads = [...(threadsByFolder.get(folder.id) ?? [])].sort(compareThreads);
    const activeCount = folderThreads.filter((t) => t.active || t.status === "running").length;
    const waitingCount = folderThreads.filter(
      (t) => t.pending_approvals > 0 || t.status === "waiting_user",
    ).length;
    const hasRecentOpen = folderThreads.some((t) => !TERMINAL_THREAD_STATUSES.has(t.status));
    const defaultExpanded = activeCount > 0 || waitingCount > 0 || hasRecentOpen;
    if (defaultExpanded) hasDefaultExpanded = true;
    return {
      folder,
      displayName: folderDisplayName(folder.root_path) || folder.root_path,
      threads: folderThreads,
      activeCount,
      waitingCount,
      defaultExpanded,
    };
  });

  if (!hasDefaultExpanded) {
    const firstNonEmpty = groups.find((group) => group.threads.length > 0);
    if (firstNonEmpty) {
      firstNonEmpty.defaultExpanded = true;
    }
  }

  return groups;
}

export function findMatchingThread(
  approval: Pick<Approval, "thread_id" | "task_id">,
  threads: readonly ThreadView[],
): ThreadView | undefined {
  if (approval.thread_id) {
    const byThreadId = threads.find((t) => t.id === approval.thread_id);
    if (byThreadId) return byThreadId;
  }
  if (approval.task_id) {
    return threads.find((t) => t.task_id === approval.task_id);
  }
  return undefined;
}

export function resolveApprovalTarget(
  approval: Pick<Approval, "id" | "conversation_id" | "task_id" | "thread_id">,
  threads: readonly ThreadView[],
  surface: ApprovalSurface,
  threadsLoaded = true,
): ApprovalTarget {
  const matchedThread = findMatchingThread(approval, threads);
  const threadId = matchedThread?.id ?? (approval.thread_id ? approval.thread_id : null);

  if (threadId) {
    if (surface === "thread") {
      return {
        kind: "thread",
        threadId,
        approvalId: approval.id,
      };
    }
    return {
      kind: "conversation",
      conversationId: approval.conversation_id || "default",
      approvalId: approval.id,
    };
  }

  if (approval.task_id) {
    if (!threadsLoaded) {
      return {
        kind: "conversation",
        conversationId: approval.conversation_id || "default",
        approvalId: approval.id,
      };
    }
    return {
      kind: "inbox",
      taskId: approval.task_id,
      approvalId: approval.id,
    };
  }

  return {
    kind: "conversation",
    conversationId: approval.conversation_id || "default",
    approvalId: approval.id,
  };
}

function isTerminalStatus(status: unknown): status is "approved" | "denied" {
  return status === "approved" || status === "denied";
}

function pickString(a: unknown, b: unknown): string | null | undefined {
  if (typeof a === "string" && a.length > 0) return a;
  if (typeof b === "string" && b.length > 0) return b;
  if (a === null || b === null) return null;
  return undefined;
}

function normalizeApprovalRecord(
  raw: Approval | ThreadApprovalView | Record<string, unknown>,
  matchedThread?: ThreadView,
  fallbackToolName?: string,
): Approval | null {
  const obj = raw as Partial<Approval> & { approval_id?: unknown };
  const id = typeof obj.id === "string" && obj.id
    ? obj.id
    : typeof obj.approval_id === "string" && obj.approval_id
      ? obj.approval_id
      : null;
  const toolName =
    typeof obj.tool_name === "string" && obj.tool_name
      ? obj.tool_name
      : fallbackToolName ?? null;
  if (!id || !toolName) return null;
  const status = isTerminalStatus(obj.status) ? obj.status : "pending";
  return {
    ...(obj as Approval),
    id,
    created_at: typeof obj.created_at === "string" ? obj.created_at : "",
    conversation_id:
      typeof obj.conversation_id === "string" && obj.conversation_id ? obj.conversation_id : "default",
    tool_name: toolName,
    arguments:
      obj.arguments && typeof obj.arguments === "object" && !Array.isArray(obj.arguments)
        ? (obj.arguments as Record<string, unknown>)
        : {},
    action_tiers: Array.isArray(obj.action_tiers) ? obj.action_tiers : [],
    message_ids: Array.isArray(obj.message_ids) ? obj.message_ids : [],
    handle_id: typeof obj.handle_id === "string" ? obj.handle_id : null,
    task_id: typeof obj.task_id === "string" ? obj.task_id : matchedThread?.task_id ?? null,
    status,
    thread_id: typeof obj.thread_id === "string" ? obj.thread_id : matchedThread?.id ?? null,
    folder_id: typeof obj.folder_id === "string" ? obj.folder_id : matchedThread?.folder_id ?? null,
    role: obj.role ?? matchedThread?.role ?? null,
    generation: typeof obj.generation === "number" ? obj.generation : matchedThread?.generation,
    user_only: typeof obj.user_only === "boolean" ? obj.user_only : undefined,
    decided_by: obj.decided_by === "user" || obj.decided_by === "router_on_behalf" ? obj.decided_by : null,
    authorizing_message_id:
      typeof obj.authorizing_message_id === "string" ? obj.authorizing_message_id : null,
    authorizing_quote: typeof obj.authorizing_quote === "string" ? obj.authorizing_quote : null,
    consumed_at: typeof obj.consumed_at === "string" ? obj.consumed_at : null,
    proposal_id: typeof obj.proposal_id === "string" ? obj.proposal_id : null,
    decided_at: typeof obj.decided_at === "string" ? obj.decided_at : null,
    resume_run_id: typeof obj.resume_run_id === "string" ? obj.resume_run_id : null,
  };
}

/**
 * Merge two snapshots of the same approval with terminal-state precedence:
 * a non-pending status ("approved" | "denied") can never be downgraded back
 * to "pending" by a stale cache or replayed approvals.created event, and
 * receipt metadata fields are preserved across partial updates.
 */
export function mergeApprovalRecord(
  prev: Approval | undefined,
  rawIncoming: Approval | ThreadApprovalView | Record<string, unknown>,
  matchedThread?: ThreadView,
): Approval | null {
  const incoming = normalizeApprovalRecord(rawIncoming, matchedThread, prev?.tool_name);
  if (!incoming) {
    return prev ?? null;
  }
  if (!prev) {
    return incoming;
  }

  const prevTerminal = isTerminalStatus(prev.status);
  const incomingTerminal = isTerminalStatus(incoming.status);

  // If a prior authoritative source is terminal and the incoming snapshot is pending
  // (e.g. an approvals.created replay), preserve terminal status and receipt fields.
  const status: Approval["status"] = incomingTerminal
    ? incoming.status
    : prevTerminal
      ? prev.status
      : "pending";

  const primary = !incomingTerminal && prevTerminal ? prev : incoming;
  const secondary = !incomingTerminal && prevTerminal ? incoming : prev;

  return {
    ...secondary,
    ...primary,
    id: prev.id || incoming.id,
    created_at: primary.created_at || secondary.created_at,
    conversation_id: primary.conversation_id || secondary.conversation_id,
    tool_name: primary.tool_name || secondary.tool_name,
    arguments:
      Object.keys(primary.arguments).length > 0 ? primary.arguments : secondary.arguments,
    action_tiers:
      primary.action_tiers.length > 0 ? primary.action_tiers : secondary.action_tiers,
    message_ids:
      primary.message_ids.length > 0 ? primary.message_ids : secondary.message_ids,
    handle_id: primary.handle_id ?? secondary.handle_id ?? null,
    task_id: primary.task_id ?? secondary.task_id ?? matchedThread?.task_id ?? null,
    status,
    thread_id: primary.thread_id ?? secondary.thread_id ?? matchedThread?.id ?? null,
    folder_id: primary.folder_id ?? secondary.folder_id ?? matchedThread?.folder_id ?? null,
    role: primary.role ?? secondary.role ?? matchedThread?.role ?? null,
    generation: primary.generation ?? secondary.generation ?? matchedThread?.generation,
    user_only:
      typeof primary.user_only === "boolean"
        ? primary.user_only
        : typeof secondary.user_only === "boolean"
          ? secondary.user_only
          : undefined,
    decided_by: primary.decided_by ?? secondary.decided_by ?? null,
    authorizing_message_id:
      pickString(primary.authorizing_message_id, secondary.authorizing_message_id) ?? null,
    authorizing_quote:
      pickString(primary.authorizing_quote, secondary.authorizing_quote) ?? null,
    consumed_at: pickString(primary.consumed_at, secondary.consumed_at) ?? null,
    proposal_id: pickString(primary.proposal_id, secondary.proposal_id) ?? null,
    decided_at: pickString(primary.decided_at, secondary.decided_at) ?? null,
    resume_run_id: pickString(primary.resume_run_id, secondary.resume_run_id) ?? null,
  };
}

export function buildApprovalState({
  events,
  threads,
  details = [],
  decisions = {},
  folders = [],
  threadDetails = [],
  approvalReceipts = {},
}: {
  events: readonly LavenderEvent[];
  threads: readonly ThreadView[];
  details?: readonly InboxDetail[];
  decisions?: Record<string, string>;
  folders?: readonly FolderView[];
  threadDetails?: readonly ThreadDetail[];
  approvalReceipts?: Record<string, Approval | ThreadApprovalView>;
}): ApprovalState {
  const byId = new Map<string, Approval>();
  const decided: Record<string, string> = {};
  const taskStatuses = new Map<string, string>();
  const taskGoals = new Map<string, string>();
  const folderNameById = new Map<string, string>();

  for (const folder of folders) {
    folderNameById.set(folder.id, folderDisplayName(folder.root_path) || folder.root_path);
  }
  for (const thread of threads) {
    taskStatuses.set(thread.task_id, thread.status);
    taskGoals.set(thread.task_id, thread.goal);
  }

  for (const detail of details) {
    taskStatuses.set(detail.task.id, detail.task.status);
    taskGoals.set(detail.task.id, detail.task.goal);
    for (const raw of detail.approvals) {
      const matched = findMatchingThread(
        { thread_id: raw.thread_id, task_id: raw.task_id ?? detail.task.id },
        threads,
      );
      const merged = mergeApprovalRecord(
        byId.get(raw.id),
        { ...raw, task_id: raw.task_id ?? detail.task.id },
        matched,
      );
      if (merged) {
        byId.set(merged.id, merged);
        if (isTerminalStatus(merged.status)) decided[merged.id] = merged.status;
      }
    }
  }

  for (const td of threadDetails) {
    taskStatuses.set(td.task_id, td.status);
    taskGoals.set(td.task_id, td.goal);
    if (td.root_path && !folderNameById.has(td.folder_id)) {
      folderNameById.set(td.folder_id, folderDisplayName(td.root_path) || td.root_path);
    }
    for (const raw of td.approvals) {
      const merged = mergeApprovalRecord(byId.get(raw.id), raw, td);
      if (merged) {
        byId.set(merged.id, merged);
        if (isTerminalStatus(merged.status)) decided[merged.id] = merged.status;
      }
    }
  }

  for (const event of events) {
    const payload = event.payload;
    if ((event.kind === "tasks.created" || event.kind === "task.updated") && typeof payload.id === "string") {
      if (typeof payload.status === "string") taskStatuses.set(payload.id, payload.status);
      if (typeof payload.goal === "string") taskGoals.set(payload.id, payload.goal);
    }
    if (
      (event.kind === "approvals.created"
        || event.kind === "approval.reassigned"
        || event.kind === "approval.decided")
      && (typeof payload.id === "string" || typeof payload.approval_id === "string")
    ) {
      const approvalId = typeof payload.id === "string" ? payload.id : String(payload.approval_id);
      const prev = byId.get(approvalId);
      const matched = findMatchingThread(
        {
          thread_id: typeof payload.thread_id === "string" ? payload.thread_id : prev?.thread_id ?? null,
          task_id: typeof payload.task_id === "string" ? payload.task_id : prev?.task_id ?? null,
        },
        threads,
      );
      const merged = mergeApprovalRecord(prev, payload, matched);
      if (merged) {
        byId.set(merged.id, merged);
        if (isTerminalStatus(merged.status)) {
          decided[merged.id] = merged.status;
        }
      }
    }
    if (event.kind === "approvals.router_approved" && typeof payload.approval_id === "string") {
      if (!decided[payload.approval_id]) {
        decided[payload.approval_id] = "router_approved";
      }
    }
  }

  for (const receipt of Object.values(approvalReceipts)) {
    const prev = byId.get(receipt.id);
    const matched = findMatchingThread(
      {
        thread_id: receipt.thread_id ?? prev?.thread_id ?? null,
        task_id: receipt.task_id ?? prev?.task_id ?? null,
      },
      threads,
    );
    const merged = mergeApprovalRecord(prev, receipt, matched);
    if (merged) {
      byId.set(merged.id, merged);
      if (isTerminalStatus(merged.status)) {
        decided[merged.id] = merged.status;
      }
    }
  }

  for (const [id, status] of Object.entries(decisions)) {
    if (isTerminalStatus(status)) {
      decided[id] = status;
      const existing = byId.get(id);
      if (existing && existing.status === "pending") {
        byId.set(id, { ...existing, status });
      }
    } else if (status === "router_approved" && !decided[id]) {
      decided[id] = "router_approved";
    }
  }

  const pending: PendingApprovalItem[] = [];
  for (const approval of byId.values()) {
    const effectiveStatus = decisions[approval.id] ?? decided[approval.id] ?? approval.status;
    if (effectiveStatus !== "pending") continue;
    const matchedThread = findMatchingThread(approval, threads);
    const taskId = approval.task_id ?? matchedThread?.task_id ?? null;
    if (taskId && taskStatuses.get(taskId) === "cancelled") continue;
    if (matchedThread && matchedThread.status === "cancelled") continue;
    const threadId = approval.thread_id ?? matchedThread?.id ?? null;
    if (!taskId && !threadId && approval.conversation_id !== "default") continue;

    const folderId = approval.folder_id ?? matchedThread?.folder_id ?? null;
    const folderName = folderId ? folderNameById.get(folderId) ?? null : null;
    const threadGoal = matchedThread?.goal ?? (taskId ? taskGoals.get(taskId) ?? null : null);
    const sourceKind: PendingApprovalItem["sourceKind"] = threadId
      ? "thread"
      : taskId
        ? "task"
        : "chat";

    pending.push({
      approval:
        matchedThread && (!approval.thread_id || !approval.folder_id)
          ? {
              ...approval,
              thread_id: threadId,
              folder_id: folderId,
              role: approval.role ?? matchedThread.role,
              generation: approval.generation ?? matchedThread.generation,
            }
          : approval,
      threadId,
      folderId,
      folderName,
      threadGoal,
      taskId,
      sourceKind,
    });
  }

  pending.sort((a, b) => b.approval.created_at.localeCompare(a.approval.created_at));
  return { byId, decided, taskStatuses, taskGoals, folderNameById, pending };
}

export function collectPendingApprovals(
  events: readonly LavenderEvent[],
  threads: readonly ThreadView[],
  details: readonly InboxDetail[],
  decisions: Record<string, string> = {},
  folders: readonly FolderView[] = [],
  threadDetails: readonly ThreadDetail[] = [],
  approvalReceipts: Record<string, Approval | ThreadApprovalView> = {},
): PendingApprovalItem[] {
  return buildApprovalState({
    events,
    threads,
    details,
    decisions,
    folders,
    threadDetails,
    approvalReceipts,
  }).pending;
}

export function computePendingApprovalGap(
  threads: readonly ThreadView[],
  threadDetails: Record<string, ThreadDetail>,
  pendingApprovals: readonly PendingApprovalItem[],
  failedThreadIds?: ReadonlySet<string>,
  threadsErrorMessage?: string | null,
): PendingApprovalGap {
  const unresolvedThreads: UnresolvedThreadPending[] = [];
  let unresolvedCount = 0;

  for (const thread of threads) {
    if (thread.status === "cancelled" || thread.pending_approvals <= 0) {
      continue;
    }
    const resolvedForThread = pendingApprovals.filter(
      (item) => item.threadId === thread.id || (item.taskId !== null && item.taskId === thread.task_id),
    ).length;
    const detail = threadDetails[thread.id];
    const detailKnownPending = detail
      ? Math.max(
          detail.pending_approvals,
          detail.approvals.filter((a) => a.status === "pending").length,
        )
      : 0;
    const knownForThread = Math.max(resolvedForThread, detailKnownPending);
    const missingCount = Math.max(0, thread.pending_approvals - knownForThread);
    if (missingCount > 0) {
      const reason: UnresolvedThreadPending["reason"] =
        failedThreadIds?.has(thread.id) || Boolean(threadsErrorMessage) ? "error" : "syncing";
      unresolvedThreads.push({ thread, missingCount, reason });
      unresolvedCount += missingCount;
    }
  }

  const resolvedCount = pendingApprovals.length;
  return {
    resolvedCount,
    unresolvedCount,
    totalCount: resolvedCount + unresolvedCount,
    unresolvedThreads,
    hasError: Boolean(threadsErrorMessage) || unresolvedThreads.some((item) => item.reason === "error"),
  };
}

function conciseArgText(value: unknown): string {
  if (typeof value === "string") return value.trim();
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  if (Array.isArray(value)) return value.map(conciseArgText).filter(Boolean).join("、");
  return "";
}

export function summarizeApprovalArguments(approval: Pick<Approval, "tool_name" | "arguments">): string {
  const args = approval.arguments ?? {};
  const question = conciseArgText(args.question ?? args.reason);
  if (question) return question;
  const subject = conciseArgText(args.subject ?? args.title);
  const recipient = conciseArgText(args.to ?? args.recipient ?? args.recipients);
  const draft = conciseArgText(args.body ?? args.content ?? args.text ?? args.message ?? args.draft);
  const path = conciseArgText(args.path ?? args.command);
  const parts = [subject, recipient ? `收件人: ${recipient}` : "", path, draft].filter(Boolean);
  if (parts.length > 0) {
    return parts.join(" · ").slice(0, 220);
  }
  const entries = Object.entries(args)
    .filter(([key]) => !["task_id", "run_id", "handle_id"].includes(key))
    .slice(0, 3)
    .map(([key, val]) => `${key}: ${conciseArgText(val) || JSON.stringify(val)}`);
  return entries.join("，").slice(0, 220) || approval.tool_name;
}

export function buildAskRouterApprovalDraft(
  approval: Pick<Approval, "id" | "tool_name" | "action_tiers" | "arguments" | "thread_id" | "user_only">,
  context?: { folderName?: string | null; threadGoal?: string | null },
): string {
  const source = context?.folderName && context?.threadGoal
    ? `${context.folderName} · ${context.threadGoal}`
    : context?.threadGoal
      ? context.threadGoal
      : approval.thread_id
        ? `线程 ${approval.thread_id}`
        : "主聊天";
  const tiers = approval.action_tiers.length > 0 ? ` [${approval.action_tiers.join(", ")}]` : "";
  const summary = summarizeApprovalArguments(approval);
  const restriction = approval.user_only ? "\n> 限制：仅本人确认（不可由 R 代批）" : "";
  return `> 引用待确认审批（${source}）\n> 工具：${approval.tool_name}${tiers}（approval_id: ${approval.id}）\n> 摘要：${summary}${restriction}\n\n请帮我评估这项操作是否安全、是否建议批准；如果可以由你代批或需要补充说明，请告诉我理由。`;
}

export function formatApprovalReceiptSummary(
  approval: Pick<
    Approval,
    "status" | "decided_by" | "authorizing_quote" | "decided_at" | "resume_run_id" | "thread_id" | "tool_name" | "arguments"
  >,
): ApprovalReceiptSummary {
  const isProxy = approval.decided_by === "router_on_behalf";
  const isApproved = approval.status === "approved";
  const headline = isProxy
    ? isApproved
      ? "由 R 代批 · 已批准"
      : "由 R 代批 · 已拒绝"
    : isApproved
      ? "已由你批准"
      : "已由你拒绝";

  const isThreadApproval = Boolean(
    approval.thread_id || approval.decided_by != null || approval.resume_run_id != null,
  );

  let continuationText: string | null = null;
  if (isThreadApproval) {
    continuationText = approval.resume_run_id ? "已排队续跑" : "已记录回执（未自动续跑）";
  } else if (approval.tool_name === "workspace_delivery") {
    continuationText = isApproved ? "已同意" : "已拒绝 · 未落盘";
  } else if (
    approval.tool_name === "external_outsource" &&
    Boolean(approval.arguments?.cooldown_episode)
  ) {
    continuationText = isApproved ? "已同意" : "已拒绝";
  } else {
    continuationText = isApproved ? "继续执行" : "已取消这一步";
  }

  const proxyQuote =
    isProxy && typeof approval.authorizing_quote === "string" && approval.authorizing_quote.trim()
      ? approval.authorizing_quote.trim()
      : null;

  return {
    headline,
    continuationText,
    proxyQuote,
    isProxy,
    decidedAt: approval.decided_at ?? null,
  };
}

export function threadSteerCapabilityHint(
  thread: Pick<ThreadDetail, "capabilities" | "active" | "status" | "latest_run"> | null,
): ThreadSteerHint {
  const queueOnly = thread?.capabilities?.supports_steer === "queue_only";
  const supportsSteer = Boolean(thread?.capabilities && !queueOnly);
  const busy = Boolean(
    thread
    && (thread.active
      || thread.status === "running"
      || thread.latest_run?.status === "running"
      || thread.latest_run?.status === "pending"),
  );

  if (queueOnly && busy) {
    return {
      supportsSteer: false,
      queueOnly: true,
      busy: true,
      submitLabel: "排队下一轮",
      hintText: "当前适配器不支持打断运行中的轮次（supports_steer: queue_only），新消息将排队下一轮。",
    };
  }
  if (queueOnly) {
    return {
      supportsSteer: false,
      queueOnly: true,
      busy: false,
      submitLabel: "发送给线程",
      hintText: "当前适配器不支持运行中实时 steer（运行中再发消息会排队下一轮）。",
    };
  }
  return {
    supportsSteer,
    queueOnly: false,
    busy,
    submitLabel: busy ? "发送插话" : "发送给线程",
    hintText: null,
  };
}

export interface ThreadEventDisplay {
  title: string;
  detail: string | null;
  tone: "neutral" | "running" | "attention" | "error" | "success";
}

export function formatThreadEventSummary(event: LavenderEvent): ThreadEventDisplay {
  const p = event.payload ?? {};
  switch (event.kind) {
    case "threads.created":
      return {
        title: "已创建线程",
        detail: conciseArgText(p.goal) || null,
        tone: "neutral",
      };
    case "feedback.created":
      return {
        title: p.mode === "immediate" ? "用户追加指令" : "用户排队指令",
        detail: conciseArgText(p.text) || null,
        tone: "neutral",
      };
    case "runs.created":
      return {
        title: "已创建执行轮次",
        detail: typeof p.id === "string" ? `Run ${p.id.slice(0, 8)}` : null,
        tone: "neutral",
      };
    case "run.started":
      return {
        title: "开始执行轮次",
        detail: typeof p.run_id === "string" ? `Run ${p.run_id.slice(0, 8)}` : null,
        tone: "running",
      };
    case "worker.report":
      return {
        title: conciseArgText(p.step ?? p.summary) || "执行汇报",
        detail: conciseArgText(p.summary ?? p.detail ?? p.message) || null,
        tone: "neutral",
      };
    case "approvals.created":
      return {
        title: `发起审批 · ${conciseArgText(p.tool_name) || "操作确认"}`,
        detail: conciseArgText(p.question) || null,
        tone: "attention",
      };
    case "approval.authorization_bound":
      return {
        title: "已绑定代批授权",
        detail: conciseArgText(p.authorizing_quote) || null,
        tone: "attention",
      };
    case "approval.authorization_consumed":
      return {
        title: "已使用代批授权",
        detail: conciseArgText(p.decision) || null,
        tone: "success",
      };
    case "approval.decided": {
      const approved = p.status === "approved";
      const byRouter = p.decided_by === "router_on_behalf";
      return {
        title: `${byRouter ? "由 R 代批" : "用户决定"} · ${approved ? "已批准" : "已拒绝"}`,
        detail: p.resume_run_id ? "已排队续跑" : "已记录回执（未自动续跑）",
        tone: approved ? "success" : "neutral",
      };
    }
    case "pi.approval_applied":
      return {
        title: "线程会话已接收审批回执",
        detail: conciseArgText(p.tool_name ?? p.status) || null,
        tone: "success",
      };
    case "pi.turn_completed":
      return {
        title: "Pi 完成轮次",
        detail: conciseArgText(p.text ?? p.summary) || null,
        tone: "success",
      };
    case "pi.session_checkpoint":
      return {
        title: "已保存 Pi 会话检查点",
        detail: null,
        tone: "neutral",
      };
    case "pi.owner_unconfirmed":
      return {
        title: "进程退出状态未确认，暂停自动续跑",
        detail: null,
        tone: "error",
      };
    case "result.created": {
      const resultObj = p.result && typeof p.result === "object" ? (p.result as Record<string, unknown>) : p;
      return {
        title: "线程轮次产出结果",
        detail: conciseArgText(resultObj.summary) || null,
        tone: "success",
      };
    }
    case "thread.turn_summary":
      return {
        title: "本轮摘要（已同步给 R）",
        detail: conciseArgText(p.summary) || null,
        tone: p.status === "failed" ? "error" : "success",
      };
    case "run.failed":
      return {
        title: "轮次执行失败",
        detail: conciseArgText(p.reason ?? p.error) || null,
        tone: "error",
      };
    case "run.cancelled":
      return {
        title: "轮次已取消",
        detail: null,
        tone: "neutral",
      };
    case "task.updated":
      return {
        title: `线程状态更新 · ${conciseArgText(p.status) || ""}`.trim(),
        detail: null,
        tone: p.status === "failed" ? "error" : p.status === "waiting_user" ? "attention" : "neutral",
      };
    default:
      return {
        title: event.kind,
        detail: conciseArgText(p.summary ?? p.message ?? p.reason) || null,
        tone: "neutral",
      };
  }
}
