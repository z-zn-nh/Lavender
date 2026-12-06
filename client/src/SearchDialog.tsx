/**
 * Styled after Pine (https://github.com/pmndre/pine, commit 2f42823d), desktop/src/Palette.tsx.
 * MIT License, Copyright (c) 2026 Paul Henschel.
 * See client/THIRD_PARTY_NOTICES.md for the full license text.
 */
import { useEffect, useMemo, useState } from "react";
import {
	CalendarIcon,
	ClockIcon,
	FileTextIcon,
	MessageSquareIcon,
	PlugIcon,
	SettingsIcon,
} from "lucide-react";
import type { AutomationItem, FolderView, LavenderEvent, TaskView, ThreadView } from "./api";
import type { NavTarget, SettingsPage } from "./Sidebar";
import { folderDisplayName, threadMetaLabel } from "./v5WorkspaceModel";
import { elapsedText, record, taskStatusLabels, text } from "./workspaceModel";
import { Button } from "@/components/ui/button";
import { Calendar } from "@/components/ui/calendar";
import {
	Command,
	CommandDialog,
	CommandEmpty,
	CommandGroup,
	CommandInput,
	CommandItem,
	CommandList,
	CommandShortcut,
} from "@/components/ui/command";
import { Empty, EmptyDescription } from "@/components/ui/empty";
import { Kbd, KbdGroup } from "@/components/ui/kbd";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

type SearchGroup = "线程" | "任务" | "聊天" | "导航";
type SearchIconKind = "chat" | "clock" | "plug" | "settings" | "file";

interface SearchResult {
	id: string;
	group: SearchGroup;
	title: string;
	subtitle?: string;
	trailing?: string;
	icon: SearchIconKind;
	onSelect: () => void;
}

function toLocalDateKey(iso: string | null | undefined): string | null {
	if (!iso) return null;
	const ms = Date.parse(iso);
	if (!Number.isFinite(ms)) return null;
	const d = new Date(ms);
	const y = d.getFullYear();
	const m = String(d.getMonth() + 1).padStart(2, "0");
	const day = String(d.getDate()).padStart(2, "0");
	return `${y}-${m}-${day}`;
}

function formatDateKey(date: Date): string {
	return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

function parseDateKey(key: string | null): Date | undefined {
	if (!key) return undefined;
	const [y, m, d] = key.split("-").map(Number);
	if (!y || !m || !d) return undefined;
	return new Date(y, m - 1, d);
}

function highlightMatch(value: string, query: string) {
	if (!query) return value;
	const idx = value.toLowerCase().indexOf(query.toLowerCase());
	if (idx === -1) return value;
	const end = idx + query.length;
	return <>
		{value.slice(0, idx)}
		<mark className="rounded-xs bg-accent px-0.5 text-foreground">{value.slice(idx, end)}</mark>
		{value.slice(end)}
	</>;
}

function ResultIcon({ kind }: { kind: SearchIconKind }) {
	switch (kind) {
		case "chat":
			return <MessageSquareIcon className="size-4 shrink-0 text-muted-foreground" />;
		case "clock":
			return <ClockIcon className="size-4 shrink-0 text-muted-foreground" />;
		case "plug":
			return <PlugIcon className="size-4 shrink-0 text-muted-foreground" />;
		case "settings":
			return <SettingsIcon className="size-4 shrink-0 text-muted-foreground" />;
		case "file":
		default:
			return <FileTextIcon className="size-4 shrink-0 text-muted-foreground" />;
	}
}

/**
 * Centered Pine-style Command palette for searching threads, tasks, chat messages,
 * workspace navigation, and optional on-demand date filtering via Popover + Calendar.
 */
export default function SearchDialog({
	open,
	onOpenChange,
	folders = [],
	threads = [],
	tasks,
	archivedTasks,
	events,
	onSelectThread,
	onSelectTask,
	onNavigate,
	onGoChat,
	onOpenSettings,
}: {
	open: boolean;
	collapsed?: boolean;
	onOpenChange: (open: boolean) => void;
	folders?: FolderView[];
	threads?: ThreadView[];
	tasks: TaskView[];
	archivedTasks: TaskView[];
	automations?: AutomationItem[];
	events: LavenderEvent[];
	onSelectThread?: (threadId: string) => void;
	onSelectTask: (taskId: string) => void;
	onNavigate: (view: NavTarget) => void;
	onGoChat: () => void;
	onOpenSettings: (page: SettingsPage) => void;
}) {
	const [query, setQuery] = useState("");
	const [selectedDate, setSelectedDate] = useState<string | null>(null);
	const [datePickerOpen, setDatePickerOpen] = useState(false);

	useEffect(() => {
		if (open) {
			setQuery("");
			setSelectedDate(null);
			setDatePickerOpen(false);
		}
	}, [open]);

	const folderNameMap = useMemo(() => {
		const map = new Map<string, string>();
		for (const folder of folders) {
			map.set(folder.id, folderDisplayName(folder.root_path) || folder.root_path);
		}
		return map;
	}, [folders]);

	const activityDates = useMemo(() => {
		const keys = new Set<string>();
		for (const thread of threads) {
			const c = toLocalDateKey(thread.created_at);
			if (c) keys.add(c);
		}
		for (const item of [...tasks, ...archivedTasks]) {
			const c = toLocalDateKey(item.task.created_at);
			if (c) keys.add(c);
		}
		for (const ev of events) {
			if (ev.conversation_id !== "default") continue;
			const d = toLocalDateKey(ev.created_at);
			if (d) keys.add(d);
		}
		const dates: Date[] = [];
		for (const key of keys) {
			const parsed = parseDateKey(key);
			if (parsed) dates.push(parsed);
		}
		return dates;
	}, [archivedTasks, events, tasks, threads]);

	const trimmed = query.trim();
	const q = trimmed.toLowerCase();

	const results = useMemo<SearchResult[]>(() => {
		const list: SearchResult[] = [];
		const close = () => onOpenChange(false);

		// 0. Registered v5 threads
		const threadTaskIds = new Set<string>();
		let threadCount = 0;
		for (const thread of threads) {
			threadTaskIds.add(thread.task_id);
			if (selectedDate) {
				const created = toLocalDateKey(thread.created_at);
				if (created !== selectedDate) continue;
			}
			const folderName = folderNameMap.get(thread.folder_id) ?? "";
			const meta = threadMetaLabel(thread);
			const statusLabel = taskStatusLabels[thread.status] ?? thread.status;
			const hay = `${thread.goal} ${folderName} ${meta} ${statusLabel}`.toLowerCase();
			if (q && !hay.includes(q)) continue;
			threadCount += 1;
			list.push({
				id: `thread:${thread.id}`,
				group: "线程",
				title: thread.goal,
				subtitle: folderName ? `${folderName} · ${meta}` : meta,
				trailing: elapsedText(thread.created_at),
				icon: "file",
				onSelect: () => {
					close();
					onSelectThread?.(thread.id);
				},
			});
			if (!q && !selectedDate && threadCount >= 6) break;
		}

		// 1. Legacy Tasks (active first, then archived)
		const seenTasks = new Set<string>();
		const allTasks = [...tasks, ...archivedTasks];
		for (const item of allTasks) {
			if (seenTasks.has(item.task.id) || threadTaskIds.has(item.task.id)) continue;
			seenTasks.add(item.task.id);
			if (selectedDate) {
				const created = toLocalDateKey(item.task.created_at);
				if (created !== selectedDate) continue;
			}
			const statusLabel = taskStatusLabels[item.task.status] ?? item.task.status;
			const hay = `${item.task.goal} ${statusLabel}`.toLowerCase();
			if (q && !hay.includes(q)) continue;
			list.push({
				id: `task:${item.task.id}`,
				group: "任务",
				title: item.task.goal,
				subtitle: statusLabel,
				trailing: elapsedText(item.task.created_at),
				icon: "clock",
				onSelect: () => {
					close();
					onSelectTask(item.task.id);
				},
			});
			if (!q && !selectedDate && list.length >= 6) break;
		}

		// 2. Chat snippets (shown when searching by keyword or filtering by date)
		if (q || selectedDate) {
			let chatCount = 0;
			for (let i = events.length - 1; i >= 0 && chatCount < 8; i -= 1) {
				const ev = events[i];
				if (ev.conversation_id !== "default") continue;
				if (selectedDate && toLocalDateKey(ev.created_at) !== selectedDate) continue;
				let snippet = "";
				let who = "";
				if (ev.kind === "message.received") {
					snippet = text(record(ev.payload.message).content);
					who = "你";
				} else if (ev.kind === "reply.created") {
					snippet = text(ev.payload.text);
					who = "Lavender";
				} else if (ev.kind === "result.created") {
					snippet = text(record(ev.payload.result).summary);
					who = "任务结果";
				}
				if (!snippet) continue;
				if (q && !snippet.toLowerCase().includes(q)) continue;
				chatCount += 1;
				list.push({
					id: `msg:${ev.id}`,
					group: "聊天",
					title: snippet.replace(/\s+/g, " ").trim(),
					subtitle: who,
					trailing: elapsedText(ev.created_at),
					icon: "chat",
					onSelect: () => {
						close();
						onGoChat();
					},
				});
			}
		}

		// 3. Quick workspace navigation
		const navItems: Array<{
			id: string;
			title: string;
			subtitle: string;
			keywords: string;
			icon: SearchIconKind;
			action: () => void;
		}> = [
			{ id: "nav:chat", title: "回到聊天", subtitle: "Lavender 对话主视图", keywords: "聊天 chat lavender 对话", icon: "chat", action: onGoChat },
			{ id: "nav:library", title: "打开 Library", subtitle: "已归档任务与资料", keywords: "library 空间 库 归档 文档", icon: "file", action: () => onNavigate("library") },
			{ id: "nav:connectors", title: "打开连接器", subtitle: "外部服务与账号", keywords: "连接器 connectors 服务", icon: "plug", action: () => onNavigate("connectors") },
			{ id: "nav:settings", title: "打开设置", subtitle: "外观与服务状态", keywords: "设置 settings 外观 亮色 暗色", icon: "settings", action: () => onOpenSettings("settings") },
		];
		if (!selectedDate) {
			for (const nav of navItems) {
				if (q && !nav.keywords.includes(q) && !nav.title.toLowerCase().includes(q)) continue;
				list.push({
					id: nav.id,
					group: "导航",
					title: nav.title,
					subtitle: nav.subtitle,
					icon: nav.icon,
					onSelect: () => {
						close();
						nav.action();
					},
				});
			}
		}

		return list;
	}, [archivedTasks, events, folderNameMap, onGoChat, onNavigate, onOpenChange, onOpenSettings, onSelectTask, onSelectThread, q, selectedDate, tasks, threads]);

	const groups = useMemo(() => {
		const out: Array<{ name: SearchGroup; rows: SearchResult[] }> = [];
		for (const item of results) {
			const prev = out[out.length - 1];
			if (prev && prev.name === item.group) prev.rows.push(item);
			else out.push({ name: item.group, rows: [item] });
		}
		return out;
	}, [results]);

	const selectedDateObj = useMemo(() => parseDateKey(selectedDate), [selectedDate]);

	return (
		<CommandDialog
			open={open}
			onOpenChange={onOpenChange}
			title="搜索"
			description="搜索线程、任务、对话与页面"
			className="sm:max-w-xl"
		>
			<Command shouldFilter={false} loop>
				<CommandInput
					value={query}
					onValueChange={setQuery}
					aria-label="搜索任务、对话或页面"
					placeholder="搜索线程、任务、对话或页面…"
				/>
				<CommandList className="scrollbar-thin max-h-80">
					{groups.map((group) => (
						<CommandGroup key={group.name} heading={group.name}>
							{group.rows.map((item) => (
								<CommandItem key={item.id} value={item.id} onSelect={item.onSelect}>
									<ResultIcon kind={item.icon} />
									<span className="max-w-3/5 flex-none truncate text-foreground">
										{highlightMatch(item.title, trimmed)}
									</span>
									{item.subtitle ? (
										<span className="min-w-0 truncate text-xs text-muted-foreground">
											{item.subtitle}
										</span>
									) : null}
									{item.trailing ? (
										<CommandShortcut className="shrink-0 whitespace-nowrap tabular-nums tracking-normal">
											{item.trailing}
										</CommandShortcut>
									) : null}
								</CommandItem>
							))}
						</CommandGroup>
					))}
					<CommandEmpty>
						<Empty className="py-4">
							<EmptyDescription>没有找到匹配的内容</EmptyDescription>
						</Empty>
					</CommandEmpty>
				</CommandList>
				<div className="flex items-center justify-between gap-2 border-t border-border px-2 py-1.5 text-xs text-muted-foreground">
					<div className="flex items-center gap-1.5">
						<Popover open={datePickerOpen} onOpenChange={setDatePickerOpen}>
							<PopoverTrigger asChild>
								<Button
									type="button"
									variant={selectedDate ? "secondary" : "ghost"}
									size="xs"
									aria-label="按日期筛选"
								>
									<CalendarIcon className="size-3.5" />
									<span className="tabular-nums">{selectedDate ? `日期：${selectedDate}` : "按日期筛选"}</span>
								</Button>
							</PopoverTrigger>
							<PopoverContent align="start" className="w-auto p-0" aria-label="日期选择器">
								<Calendar
									mode="single"
									selected={selectedDateObj}
									onSelect={(date) => {
										setSelectedDate(date ? formatDateKey(date) : null);
										setDatePickerOpen(false);
									}}
									modifiers={{ activity: activityDates }}
									modifiersClassNames={{
										activity: "font-semibold underline decoration-primary underline-offset-4",
									}}
								/>
							</PopoverContent>
						</Popover>
						{selectedDate && (
							<Button type="button" variant="ghost" size="xs" onClick={() => setSelectedDate(null)}>
								清除日期
							</Button>
						)}
					</div>
					<div className="hidden items-center gap-2 sm:flex">
						<span className="inline-flex items-center gap-1">
							<KbdGroup>
								<Kbd>↑</Kbd>
								<Kbd>↓</Kbd>
							</KbdGroup>
							<span>选择</span>
						</span>
						<span className="inline-flex items-center gap-1">
							<Kbd>↵</Kbd>
							<span>打开</span>
						</span>
						<span className="inline-flex items-center gap-1">
							<Kbd>Esc</Kbd>
							<span>关闭</span>
						</span>
					</div>
				</div>
			</Command>
		</CommandDialog>
	);
}
