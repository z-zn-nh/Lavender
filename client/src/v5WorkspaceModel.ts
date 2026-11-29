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

function findMatchingThread(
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

function normalizeApproval(
  raw: Approval | ThreadApprovalView | Record<string, unknown>,
  matchedThread?: ThreadView,
): Approval | null {
  const obj = raw as Partial<Approval>;
  if (typeof obj.id !== "string" || !obj.id) return null;
  if (typeof obj.tool_name !== "string") return null;
  const status = obj.status === "approved" || obj.status === "denied" ? obj.status : "pending";
  return {
    ...(obj as Approval),
    id: obj.id,
    created_at: typeof obj.created_at === "string" ? obj.created_at : "",
    conversation_id: typeof obj.conversation_id === "string" && obj.conversation_id ? obj.conversation_id : "default",
    tool_name: obj.tool_name,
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
  };
}

export function collectPendingApprovals(
  events: readonly LavenderEvent[],
  threads: readonly ThreadView[],
  details: readonly InboxDetail[],
  decisions: Record<string, string> = {},
  folders: readonly FolderView[] = [],
  threadDetails: readonly ThreadDetail[] = [],
): PendingApprovalItem[] {
  const byId = new Map<string, Approval>();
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
      const normalized = normalizeApproval(
        { ...raw, task_id: raw.task_id ?? detail.task.id },
        findMatchingThread({ thread_id: raw.thread_id, task_id: raw.task_id ?? detail.task.id }, threads),
      );
      if (normalized) {
        byId.set(normalized.id, normalized);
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
      const normalized = normalizeApproval(raw, td);
      if (normalized) {
        const prev = byId.get(normalized.id);
        byId.set(normalized.id, prev ? { ...prev, ...normalized } : normalized);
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
      ["approvals.created", "approval.reassigned", "approval.decided"].includes(event.kind) &&
      typeof payload.id === "string"
    ) {
      const prev = byId.get(payload.id);
      const matched = findMatchingThread(
        {
          thread_id: typeof payload.thread_id === "string" ? payload.thread_id : prev?.thread_id ?? null,
          task_id: typeof payload.task_id === "string" ? payload.task_id : prev?.task_id ?? null,
        },
        threads,
      );
      const normalized = normalizeApproval(
        prev ? { ...prev, ...(payload as Record<string, unknown>) } : payload,
        matched,
      );
      if (normalized) {
        byId.set(normalized.id, normalized);
      }
    }
  }

  const items: PendingApprovalItem[] = [];
  for (const approval of byId.values()) {
    const effectiveStatus = decisions[approval.id] ?? approval.status;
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

    items.push({
      approval: matchedThread && (!approval.thread_id || !approval.folder_id)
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

  return items.sort((a, b) => b.approval.created_at.localeCompare(a.approval.created_at));
}
