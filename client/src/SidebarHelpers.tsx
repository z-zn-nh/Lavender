import type { PointerEvent as ReactPointerEvent } from "react";
import { Loader2 } from "lucide-react";
import type { AutomationItem, FolderView, RssPanelResponse, TaskView, ThreadCreateRequest, ThreadDetail, ThreadView } from "./api";
import type { AttentionCard } from "./workspaceModel";
import type { PendingApprovalItem } from "./v5WorkspaceModel";
import { threadStatusKind } from "./v5WorkspaceModel";
import type { ResourceErrors } from "./useWorkspace";

export type SettingsPage = "rename" | "persona" | "settings";
export type NavTarget = "library" | "automation" | "connectors" | "plugins";
export type SidebarTab = "threads" | "outputs";

export interface SidebarProps {
	view: string;
	collapsed?: boolean;
	onToggleCollapsed?: (collapsed: boolean) => void;
	folders?: FolderView[];
	threads?: ThreadView[];
	panels?: RssPanelResponse[];
	pendingApprovals?: PendingApprovalItem[];
	pendingApprovalTotal?: number;
	resourceErrors?: ResourceErrors;
	onRetryResource?: () => void;
	workersCount?: number;
	selectedThreadId?: string | null;
	selectedPanelId?: string | null;
	activeTasks?: TaskView[];
	tasks?: TaskView[];
	archivedTasks?: TaskView[];
	automations?: AutomationItem[];
	pendingCards?: AttentionCard[];
	selectedTaskId?: string | null;
	width?: number;
	resizing?: boolean;
	searchOpen?: boolean;
	onOpenSearchChange?: (open: boolean) => void;
	onGoChat?: () => void;
	onNavigate: (view: NavTarget) => void;
	onSelectTask?: (taskId: string) => void;
	onSelectThread?: (threadId: string) => void;
	onSelectPanel?: (panelId: string) => void;
	onOpenSearch?: () => void;
	onOpenSettings?: (page: SettingsPage) => void;
	onOpenWorkers?: () => void;
	onRegisterFolder?: (rootPath: string) => Promise<FolderView>;
	onRemoveFolder?: (folderId: string) => Promise<void>;
	onCreateThread?: (payload: ThreadCreateRequest) => Promise<ThreadDetail>;
	onResizeStart?: (event: ReactPointerEvent<HTMLButtonElement>) => void;
	onResizeReset?: () => void;
}

export const THREAD_STATUS_LABELS: Record<string, string> = {
	open: "排队中",
	running: "运行中",
	waiting_user: "待确认",
	completed: "已完成",
	failed: "失败",
	cancelled: "已取消",
};

export function formatThreadTime(iso: string): string {
	const parsed = new Date(iso);
	if (Number.isNaN(parsed.getTime())) return iso;
	return parsed.toLocaleTimeString("zh-CN", {
		hour: "2-digit",
		minute: "2-digit",
	});
}

export function ThreadStatusBall({ thread }: { thread: ThreadView }) {
	const kind = threadStatusKind(thread);
	if (kind === "running") {
		return (
			<Loader2
				aria-hidden="true"
				strokeWidth={2}
				className="size-[13px] animate-spin text-[var(--status-running)]"
			/>
		);
	}
	if (kind === "waiting") {
		return (
			<span
				aria-hidden="true"
				className="size-[6px] rounded-full bg-[var(--status-attention)] shadow-[0_0_0_2.5px_var(--status-attention-soft)]"
			/>
		);
	}
	if (kind === "error") {
		return (
			<span
				aria-hidden="true"
				className="size-[6px] rounded-full bg-[var(--status-error)]"
			/>
		);
	}
	return (
		<span
			aria-hidden="true"
			className="size-[4.5px] rounded-full bg-[var(--status-idle)]"
		/>
	);
}
