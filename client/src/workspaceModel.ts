import type { Approval, InboxDetail, LavenderEvent, ProviderWait, TaskView } from "./api";
import {
  DEFAULT_COLOR_THEME_ID,
  THEME_CSS_VAR_KEYS,
  deriveThemeCssVars,
  isValidColorThemeId,
  resolveThemePalette,
} from "./lotionThemes.ts";
import type { ColorThemeId } from "./lotionThemes.ts";

export type BotState = "idle" | "thinking" | "working" | "waiting" | "stuck";
export const stateLabels: Record<BotState, string> = {
  idle: "空闲", thinking: "思考中", working: "工作中", waiting: "等你", stuck: "卡住",
};

export const taskStatusLabels: Record<string, string> = {
  open: "排队中",
  running: "运行中",
  waiting_user: "等你处理",
  completed: "已完成",
  failed: "失败",
  cancelled: "已取消",
};

const providerWaitReasons: Record<ProviderWait["reasons"][number], string> = {
  concurrency: "并发已满",
  rpm: "每分钟请求数已达上限",
  fifo: "等候前序请求",
};
const providerWaitSources: Record<ProviderWait["source"], string> = {
  core: "核心", router: "对话", dreaming: "记忆整理", flash: "事件判定", worker: "内建 Worker", pi: "Pi",
};

export function providerWaitLabel(wait: ProviderWait): string {
  const reasons = wait.reasons.map(reason => providerWaitReasons[reason]).filter(Boolean);
  return `${wait.provider} · ${providerWaitSources[wait.source] ?? "模型请求"} · ${reasons.join("、") || "等待供应商许可"}`;
}

export interface AttentionCard {
  id: string;
  kind: "approval" | "result" | "attention" | "connection" | "error";
  title: string;
  body: string;
  taskId: string | null;
  createdAt: string;
  approval?: Approval;
  artifacts?: string[];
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

export const SIDEBAR_WIDTH_KEY = "lavender.sidebarWidth";
export type ThemeMode = "dark" | "light";
export const THEME_KEY = "lavender.theme";
export const COLOR_THEME_KEY = "lavender.colorTheme";
export const COLOR_THEME_BG_KEY = "lavender.colorThemeBg";
export type ChatBgPreset = "photo" | "ascii" | "clear" | "grain" | "frosted" | "vignette" | "none";
export const CHAT_BG_KEY = "lavender.chatBg";
export type ChatWallpaperId = "lavender" | "cosmos";
export const CHAT_WALLPAPER_KEY = "lavender.chatWallpaper";

export interface ChatBgOption {
	id: ChatBgPreset;
	label: string;
	shortLabel: string;
	description: string;
}

export interface ChatWallpaperOption {
	id: ChatWallpaperId;
	label: string;
	src: string;
	description: string;
}

export const CHAT_WALLPAPERS: readonly ChatWallpaperOption[] = [
	{ id: "lavender", label: "薰衣草暮色", src: "/wallpapers/lavender-mist.svg", description: "暮紫山岚与微光月影" },
	{ id: "cosmos", label: "星际暮光", src: "/wallpapers/cosmos-horizon.jpg", description: "双月天际线与暖橘晚霞" },
];

const CHAT_WALLPAPER_IDS = new Set<string>(CHAT_WALLPAPERS.map(w => w.id));

export function chatWallpaperSrc(id: ChatWallpaperId): string {
	return CHAT_WALLPAPERS.find(w => w.id === id)?.src ?? CHAT_WALLPAPERS[0].src;
}

export function readChatWallpaper(storage?: Pick<Storage, "getItem"> | null): ChatWallpaperId {
	try {
		const store = storage ?? (typeof localStorage !== "undefined" ? localStorage : null);
		const raw = store?.getItem(CHAT_WALLPAPER_KEY);
		return raw && CHAT_WALLPAPER_IDS.has(raw) ? (raw as ChatWallpaperId) : "lavender";
	} catch {
		return "lavender";
	}
}

export function applyChatWallpaper(wallpaper: ChatWallpaperId, persist = true): ChatWallpaperId {
	if (persist && typeof localStorage !== "undefined") {
		try {
			localStorage.setItem(CHAT_WALLPAPER_KEY, wallpaper);
		} catch {
			// Ignore storage quota errors in restricted webviews.
		}
	}
	return wallpaper;
}

export const CHAT_BG_OPTIONS: readonly ChatBgOption[] = [
	{ id: "photo", label: "照片氛围", shortLabel: "照片", description: "顶部照片渐隐至纯黑背景" },
	{ id: "clear", label: "原图清透", shortLabel: "原图", description: "锐利原图 + 柔顺天际渐变" },
	{ id: "frosted", label: "柔焦磨砂", shortLabel: "磨砂", description: "虚化晕影底图 + 玻璃拟态卡片" },
	{ id: "vignette", label: "深邃聚光", shortLabel: "聚光", description: "深色四周暗角 + 极简高对比" },
	{ id: "grain", label: "胶片噪点", shortLabel: "噪点", description: "细腻颗粒噪点 + 半透明气泡" },
	{ id: "ascii", label: "ASCII 字符", shortLabel: "字符", description: "原图转彩色等宽字符画背景" },
	{ id: "none", label: "默认纯色", shortLabel: "纯色", description: "纯色主题背景" },
];

const CHAT_BG_IDS = new Set<string>(CHAT_BG_OPTIONS.map(o => o.id));

export function readChatBg(storage?: Pick<Storage, "getItem"> | null): ChatBgPreset {
	try {
		if (typeof window !== "undefined" && window.location?.search) {
			const urlBg = new URLSearchParams(window.location.search).get("bg");
			if (urlBg && CHAT_BG_IDS.has(urlBg)) return urlBg as ChatBgPreset;
		}
		const store = storage ?? (typeof localStorage !== "undefined" ? localStorage : null);
		const raw = store?.getItem(CHAT_BG_KEY);
		return raw && CHAT_BG_IDS.has(raw) ? (raw as ChatBgPreset) : "photo";
	} catch {
		return "photo";
	}
}

export function applyChatBg(preset: ChatBgPreset, persist = true): ChatBgPreset {
	if (typeof document !== "undefined") {
		if (preset === "none") {
			delete document.documentElement.dataset.chatBg;
		} else {
			document.documentElement.dataset.chatBg = preset;
		}
	}
	if (persist && typeof localStorage !== "undefined") {
		try {
			localStorage.setItem(CHAT_BG_KEY, preset);
		} catch {
			// Ignore storage quota errors in restricted webviews.
		}
	}
	return preset;
}

export function readTheme(storage?: Pick<Storage, "getItem"> | null): ThemeMode {
  try {
    if (typeof window !== "undefined" && window.location?.search) {
      const urlTheme = new URLSearchParams(window.location.search).get("theme");
      if (urlTheme === "white" || urlTheme === "light") return "light";
      if (urlTheme === "black" || urlTheme === "dark") return "dark";
    }
    const store = storage ?? (typeof localStorage !== "undefined" ? localStorage : null);
    const saved = store?.getItem(THEME_KEY);
    return saved === "light" || saved === "white" ? "light" : "dark";
  } catch {
    return "dark";
  }
}

export function applyTheme(theme: ThemeMode, persist = true): ThemeMode {
  if (typeof document !== "undefined") {
    const root = document.documentElement;
    root.dataset.theme = theme;
    root.classList.toggle("dark", theme === "dark");
    root.classList.toggle("light", theme === "light");
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", theme === "light" ? "#ffffff" : "#0b0b0c");
  }
  if (persist) {
    try { localStorage.setItem(THEME_KEY, theme); } catch { /* ignore */ }
  }
  return theme;
}

export function readColorTheme(storage?: Pick<Storage, "getItem"> | null): ColorThemeId {
  try {
    if (typeof window !== "undefined" && window.location?.search) {
      const urlColor = new URLSearchParams(window.location.search).get("colorTheme");
      if (isValidColorThemeId(urlColor)) return urlColor;
    }
    const store = storage ?? (typeof localStorage !== "undefined" ? localStorage : null);
    const saved = store?.getItem(COLOR_THEME_KEY);
    return isValidColorThemeId(saved) ? saved : DEFAULT_COLOR_THEME_ID;
  } catch {
    return DEFAULT_COLOR_THEME_ID;
  }
}

export function applyColorTheme(
  colorThemeId: ColorThemeId,
  mode: ThemeMode,
  persist = true,
): { colorTheme: ColorThemeId; theme: ThemeMode } {
  const { palette, effectiveMode } = resolveThemePalette(colorThemeId, mode);
  const resolvedId: ColorThemeId = palette ? colorThemeId : DEFAULT_COLOR_THEME_ID;

  if (typeof document !== "undefined") {
    const root = document.documentElement;
    root.dataset.colorTheme = resolvedId;
    root.dataset.theme = effectiveMode;
    root.classList.toggle("dark", effectiveMode === "dark");
    root.classList.toggle("light", effectiveMode === "light");

    if (palette) {
      const vars = deriveThemeCssVars(palette);
      for (const key of THEME_CSS_VAR_KEYS) {
        root.style.setProperty(key, vars[key]);
      }
      const meta = document.querySelector('meta[name="theme-color"]');
      if (meta) meta.setAttribute("content", palette.background);
    } else {
      for (const key of THEME_CSS_VAR_KEYS) {
        root.style.removeProperty(key);
      }
      const meta = document.querySelector('meta[name="theme-color"]');
      if (meta) meta.setAttribute("content", effectiveMode === "light" ? "#ffffff" : "#0b0b0c");
    }
  }

  if (persist) {
    try {
      localStorage.setItem(COLOR_THEME_KEY, resolvedId);
      localStorage.setItem(THEME_KEY, effectiveMode);
      if (palette) {
        localStorage.setItem(COLOR_THEME_BG_KEY, palette.background);
      } else {
        localStorage.removeItem(COLOR_THEME_BG_KEY);
      }
    } catch {
      /* ignore */
    }
  }

  return { colorTheme: resolvedId, theme: effectiveMode };
}

export function clampSidebarWidth(value: number, min = 200, max = 300, fallback = 240): number {
  if (!Number.isFinite(value)) return fallback;
  return Math.min(max, Math.max(min, Math.round(value)));
}

export function readSidebarWidth(
  storage?: Pick<Storage, "getItem"> | null,
  min = 200,
  max = 300,
  fallback = 240,
): number {
  try {
    const store = storage ?? (typeof localStorage !== "undefined" ? localStorage : null);
    const raw = store?.getItem(SIDEBAR_WIDTH_KEY) ?? null;
    if (raw === null) return fallback;
    const parsed = Number(raw);
    return Number.isFinite(parsed) ? clampSidebarWidth(parsed, min, max, fallback) : fallback;
  } catch {
    return fallback;
  }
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
  const description = approval.tool_name === "workspace_delivery"
    ? [args.operation === "overwrite" ? "覆盖工作区文件" : "新建工作区文件", text(args.path),
       `${Number(args.size)} 字节` + (typeof args.baseline_size === "number" ? `（原文件 ${args.baseline_size} 字节）` : ""),
       text(args.preview) || "（空文件）"].join("\n")
    : fields.map(([key, value]) => `${key}：${text(value) || JSON.stringify(value, null, 2)}`).join("\n");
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
    detail.cards.forEach(event => {
      if (event.kind !== "usage_guard.task_paused") pauses.set(detail.task.id, event);
    });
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
        artifacts: Array.isArray(result.artifacts) ? result.artifacts.filter((item): item is string => typeof item === "string") : [],
        createdAt: event.created_at, read: read.has(id) });
    }
    if (event.conversation_id === "default") {
      if (["router.error", "epoch.failed"].includes(event.kind)) failure = event;
      if (event.kind === "reply.created") failure = null;
    }
  }
  for (const approval of approvals.values()) {
    if (approval.task_id && taskStates.get(approval.task_id) === "cancelled") continue;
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
    const id = `error:${failure.id}`;
    // Diagnostic text can classify the failure, but must not become card copy.
    const connection = [failure.payload.reason, failure.payload.error].some(value => needsConnection(text(value)));
    if (!read.has(id)) cards.set(id, { id, kind: connection ? "connection" : "error",
      title: connection ? "连接账号后继续" : "这次请求遇到了问题",
      body: connection ? "请检查账号或密钥配置，连接后再试。" : "这次请求未完成，请稍后重试。",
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

export function elapsedText(since: string): string {
  const seconds = Math.max(0, Math.round((Date.now() - new Date(since).getTime()) / 1000));
  if (seconds < 60) return "不到 1 分钟";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟`;
  return `${Math.floor(seconds / 3600)} 小时`;
}
