import { useEffect, useMemo, useRef, useState } from "react";
import type { KeyboardEvent as ReactKeyboardEvent } from "react";
import type { AutomationItem, FolderView, LavenderEvent, TaskView, ThreadView } from "./api";
import { taskBallColor } from "./demoTasks";
import type { NavTarget, SettingsPage } from "./Sidebar";
import { Icon, TaskBall } from "./ui";
import { folderDisplayName, threadMetaLabel } from "./v5WorkspaceModel";
import { elapsedText, record, taskStatusLabels, text } from "./workspaceModel";

type SearchGroup = "线程" | "任务" | "聊天" | "自动化" | "导航";

interface SearchResult {
	id: string;
	group: SearchGroup;
	title: string;
	subtitle?: string;
	trailing?: string;
	badgeColor?: string;
	working?: boolean;
	icon?: "chat" | "clock" | "plug" | "settings" | "file" | "sparkle";
	onSelect: () => void;
}

const WEEKDAYS = ["一", "二", "三", "四", "五", "六", "日"];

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

function formatDateKey(year: number, monthIndex: number, day: number): string {
	return `${year}-${String(monthIndex + 1).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
}

function buildCalendarCells(year: number, monthIndex: number): Array<{ day: number; key: string } | null> {
	const firstDay = new Date(year, monthIndex, 1);
	// Monday-first offset: Sun (0) -> 6, Mon (1) -> 0 ... Sat (6) -> 5.
	const offset = (firstDay.getDay() + 6) % 7;
	const totalDays = new Date(year, monthIndex + 1, 0).getDate();
	const cells: Array<{ day: number; key: string } | null> = [];
	for (let i = 0; i < offset; i += 1) cells.push(null);
	for (let day = 1; day <= totalDays; day += 1) {
		cells.push({ day, key: formatDateKey(year, monthIndex, day) });
	}
	return cells;
}

function highlightMatch(value: string, query: string) {
	if (!query) return value;
	const idx = value.toLowerCase().indexOf(query.toLowerCase());
	if (idx === -1) return value;
	const end = idx + query.length;
	return <>
		{value.slice(0, idx)}
		<mark className="rounded-[3px] bg-accent px-0.5 text-foreground">{value.slice(idx, end)}</mark>
		{value.slice(end)}
	</>;
}

/**
 * Left-docked animated Search drawer matching the CAD prototype:
 * pill `搜索框` + adjacent circular close button at top-left,
 * scrollable results list in the middle, and `日期选择器` monthly calendar at bottom-left.
 */
export default function SearchDialog({
	open,
	collapsed,
	onOpenChange,
	folders = [],
	threads = [],
	tasks,
	archivedTasks,
	automations,
	events,
	onSelectThread,
	onSelectTask,
	onNavigate,
	onGoChat,
	onOpenSettings,
}: {
	open: boolean;
	collapsed: boolean;
	onOpenChange: (open: boolean) => void;
	folders?: FolderView[];
	threads?: ThreadView[];
	tasks: TaskView[];
	archivedTasks: TaskView[];
	automations: AutomationItem[];
	events: LavenderEvent[];
	onSelectThread?: (threadId: string) => void;
	onSelectTask: (taskId: string) => void;
	onNavigate: (view: NavTarget) => void;
	onGoChat: () => void;
	onOpenSettings: (page: SettingsPage) => void;
}) {
	const [mounted, setMounted] = useState(open);
	const [query, setQuery] = useState("");
	const [selectedDate, setSelectedDate] = useState<string | null>(null);
	const [monthCursor, setMonthCursor] = useState(() => {
		const now = new Date();
		return { year: now.getFullYear(), month: now.getMonth() };
	});
	const [activeIndex, setActiveIndex] = useState(0);
	const inputRef = useRef<HTMLInputElement>(null);
	const rowRefs = useRef<(HTMLButtonElement | null)[]>([]);

	useEffect(() => {
		if (open) {
			setMounted(true);
			setQuery("");
			setSelectedDate(null);
			setActiveIndex(0);
			const now = new Date();
			setMonthCursor({ year: now.getFullYear(), month: now.getMonth() });
			const frame = requestAnimationFrame(() => inputRef.current?.focus());
			return () => cancelAnimationFrame(frame);
		}
		const timer = window.setTimeout(() => setMounted(false), 160);
		return () => window.clearTimeout(timer);
	}, [open]);

	useEffect(() => {
		if (!open) return;
		const onKey = (event: KeyboardEvent) => {
			if (event.key === "Escape") {
				event.preventDefault();
				onOpenChange(false);
			}
		};
		window.addEventListener("keydown", onKey);
		return () => window.removeEventListener("keydown", onKey);
	}, [open, onOpenChange]);

	const todayKey = useMemo(() => toLocalDateKey(new Date().toISOString()), []);

	const folderNameMap = useMemo(() => {
		const map = new Map<string, string>();
		for (const folder of folders) {
			map.set(folder.id, folderDisplayName(folder.root_path) || folder.root_path);
		}
		return map;
	}, [folders]);

	const activityDays = useMemo(() => {
		const days = new Set<string>();
		for (const thread of threads) {
			const c = toLocalDateKey(thread.created_at);
			if (c) days.add(c);
		}
		for (const item of [...tasks, ...archivedTasks]) {
			const c = toLocalDateKey(item.task.created_at);
			if (c) days.add(c);
		}
		for (const ev of events) {
			if (ev.conversation_id !== "default") continue;
			const d = toLocalDateKey(ev.created_at);
			if (d) days.add(d);
		}
		for (const auto of automations) {
			const d = toLocalDateKey(auto.next_fire_at ?? auto.created_at);
			if (d) days.add(d);
		}
		return days;
	}, [archivedTasks, automations, events, tasks, threads]);

	const calendarCells = useMemo(
		() => buildCalendarCells(monthCursor.year, monthCursor.month),
		[monthCursor.month, monthCursor.year],
	);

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

		// 1. Legacy Tasks (active first, then archived, filtered by keyword and/or selected date)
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
				badgeColor: taskBallColor(item.task.id),
				working: item.task.status === "running",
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

		// 3. Automations
		for (const auto of automations) {
			if (selectedDate && toLocalDateKey(auto.next_fire_at ?? auto.created_at) !== selectedDate) continue;
			const hay = `${auto.name} ${text(auto.action.goal)} ${auto.trigger_kind}`.toLowerCase();
			if (q && !hay.includes(q)) continue;
			if (!q && !selectedDate && list.length >= 9) break;
			list.push({
				id: `auto:${auto.id}`,
				group: "自动化",
				title: auto.name,
				subtitle: auto.enabled ? "已开启" : "已暂停",
				icon: "clock",
				onSelect: () => {
					close();
					onNavigate("automation");
				},
			});
		}

		// 4. Quick workspace navigation
		const navItems: Array<{ id: string; title: string; subtitle: string; keywords: string; icon: SearchResult["icon"]; action: () => void }> = [
			{ id: "nav:chat", title: "回到聊天", subtitle: "Lavender 对话主视图", keywords: "聊天 chat lavender 对话", icon: "chat", action: onGoChat },
			{ id: "nav:library", title: "打开 Library", subtitle: "已归档任务与资料", keywords: "library 空间 库 归档 文档", icon: "file", action: () => onNavigate("library") },
			{ id: "nav:automation", title: "打开自动化", subtitle: "定时与事件触发任务", keywords: "自动化 automation 定时", icon: "clock", action: () => onNavigate("automation") },
			{ id: "nav:connectors", title: "打开连接器", subtitle: "外部服务与账号", keywords: "连接器 connectors 服务", icon: "plug", action: () => onNavigate("connectors") },
			{ id: "nav:settings", title: "打开设置", subtitle: "外观与服务状态", keywords: "设置 settings 外观 亮色 暗色 演示", icon: "settings", action: () => onOpenSettings("settings") },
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
	}, [archivedTasks, automations, events, folderNameMap, onGoChat, onNavigate, onOpenChange, onOpenSettings, onSelectTask, onSelectThread, q, selectedDate, tasks, threads]);

	useEffect(() => {
		setActiveIndex(current => (results.length === 0 ? 0 : Math.min(current, results.length - 1)));
	}, [results.length]);

	useEffect(() => {
		rowRefs.current[activeIndex]?.scrollIntoView({ block: "nearest" });
	}, [activeIndex]);

	function handleInputKeyDown(event: ReactKeyboardEvent<HTMLInputElement>) {
		if (event.key === "ArrowDown") {
			event.preventDefault();
			if (results.length > 0) setActiveIndex(i => (i + 1) % results.length);
		} else if (event.key === "ArrowUp") {
			event.preventDefault();
			if (results.length > 0) setActiveIndex(i => (i - 1 + results.length) % results.length);
		} else if (event.key === "Enter") {
			const target = results[activeIndex];
			if (target) {
				event.preventDefault();
				target.onSelect();
			}
		} else if (event.key === "Escape") {
			event.preventDefault();
			onOpenChange(false);
		}
	}

	function stepMonth(delta: number) {
		setMonthCursor(prev => {
			const d = new Date(prev.year, prev.month + delta, 1);
			return { year: d.getFullYear(), month: d.getMonth() };
		});
	}

	if (!mounted) return null;

	return <aside
		role="search"
		aria-label="搜索任务、对话与日期"
		data-state={open ? "open" : "closed"}
		data-collapsed={collapsed ? "true" : "false"}
		className="search-drawer absolute inset-y-0 left-0 z-[55] flex w-[var(--left-w)] flex-col gap-2.5 px-3 pb-3 pt-[48px]">
		{/* CAD Top row: capsule 搜索框 + adjacent small circular close button */}
		<div className="flex shrink-0 items-center gap-2">
			<div className="search-pill flex h-9 min-w-0 flex-1 items-center gap-2 rounded-full border border-border bg-foreground/[0.04] px-3.5 transition-colors focus-within:border-ring/60 focus-within:bg-background/60">
				<Icon name="search" size={14} className="shrink-0 text-muted-foreground" />
				<input
					ref={inputRef}
					type="text"
					value={query}
					aria-label="搜索任务、对话或页面"
					placeholder="搜索…"
					onChange={event => { setQuery(event.currentTarget.value); setActiveIndex(0); }}
					onKeyDown={handleInputKeyDown}
					className="h-full min-w-0 flex-1 bg-transparent text-xs text-foreground outline-none placeholder:text-muted-foreground"
				/>
				{trimmed && <button
					type="button"
					aria-label="清空关键词"
					onClick={() => { setQuery(""); inputRef.current?.focus(); }}
					className="flex size-5 shrink-0 items-center justify-center rounded-full text-muted-foreground transition-colors hover:bg-foreground/[0.08] hover:text-foreground">
					<Icon name="close" size={11} />
				</button>}
			</div>
			<button
				type="button"
				aria-label="关闭搜索"
				onClick={() => onOpenChange(false)}
				className="search-close-circle flex size-9 shrink-0 items-center justify-center rounded-full border border-border bg-foreground/[0.04] text-muted-foreground transition-colors hover:bg-foreground/[0.08] hover:text-foreground">
				<Icon name="close" size={14} />
			</button>
		</div>

		{selectedDate && <div className="flex shrink-0 items-center justify-between rounded-full border border-border bg-foreground/[0.04] px-3 py-1 text-xs">
			<span className="truncate text-foreground">日期：{selectedDate}</span>
			<button type="button" onClick={() => setSelectedDate(null)}
				className="shrink-0 text-foreground transition-colors hover:text-muted-foreground">清除</button>
		</div>}

		{/* Scrollable results list */}
		<div className="min-h-0 flex-1 overflow-y-auto py-0.5" role="listbox" aria-label="搜索结果">
			{results.length === 0 ? <div className="flex h-full min-h-[120px] flex-col items-center justify-center px-3 text-center">
				<p className="text-xs text-muted-foreground">没有找到匹配的内容</p>
			</div> : results.map((item, idx) => {
				const selected = idx === activeIndex;
				const prevGroup = idx > 0 ? results[idx - 1].group : null;
				const showHeader = item.group !== prevGroup;
				return <div key={item.id}>
					{showHeader && <div className="px-2 pb-1 pt-2 text-xs font-semibold text-muted-foreground first:pt-0.5">
						{item.group}
					</div>}
					<button
						ref={el => { rowRefs.current[idx] = el; }}
						type="button"
						role="option"
						aria-selected={selected}
						onMouseEnter={() => setActiveIndex(idx)}
						onClick={item.onSelect}
						className={`search-result-row flex w-full items-center gap-2 rounded-[10px] px-2 py-1.5 text-left transition-colors duration-100 ${selected ? "bg-foreground/[0.08] text-foreground" : "text-muted-foreground hover:bg-foreground/[0.05] hover:text-foreground"}`}>
						{item.badgeColor
							? <TaskBall working={Boolean(item.working)} color={item.badgeColor} size={16} />
							: <span className="flex size-5 shrink-0 items-center justify-center rounded-md bg-foreground/[0.05] text-muted-foreground">
								<Icon name={item.icon === "chat" ? "sparkle" : (item.icon ?? "search")} size={12} />
							</span>}
						<span className="min-w-0 flex-1">
							<span className="block truncate text-xs text-foreground">{highlightMatch(item.title, trimmed)}</span>
							{item.subtitle && <span className="block truncate text-xs text-muted-foreground">{item.subtitle}</span>}
						</span>
						{item.trailing && <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{item.trailing}</span>}
					</button>
				</div>;
			})}
		</div>

		{/* CAD Bottom-left card: compact monthly 日期选择器 */}
		<section aria-label="日期选择器" className="search-date-picker shrink-0 rounded-[14px] border border-border bg-foreground/[0.03] p-2.5">
			<div className="mb-1.5 flex items-center justify-between px-0.5">
				<span className="text-xs font-semibold text-foreground">{monthCursor.year}年{monthCursor.month + 1}月</span>
				<div className="flex items-center gap-0.5">
					<button type="button" aria-label="上个月" onClick={() => stepMonth(-1)}
						className="flex size-6 items-center justify-center rounded-full text-muted-foreground transition-colors hover:bg-foreground/[0.06] hover:text-foreground">
						<Icon name="back" size={12} />
					</button>
					<button type="button" aria-label="下个月" onClick={() => stepMonth(1)}
						className="flex size-6 items-center justify-center rounded-full text-muted-foreground transition-colors hover:bg-foreground/[0.06] hover:text-foreground">
						<Icon name="back" size={12} className="rotate-180" />
					</button>
				</div>
			</div>
			<div className="mb-1 grid grid-cols-7 text-center text-xs text-muted-foreground">
				{WEEKDAYS.map(w => <span key={w}>{w}</span>)}
			</div>
			<div className="grid grid-cols-7 gap-0.5">
				{calendarCells.map((cell, idx) => {
					if (!cell) return <span key={`blank:${idx}`} className="h-6" aria-hidden="true" />;
					const isSelected = selectedDate === cell.key;
					const isToday = todayKey === cell.key;
					const hasActivity = activityDays.has(cell.key);
					return <button
						key={cell.key}
						type="button"
						aria-label={cell.key}
						aria-pressed={isSelected}
						onClick={() => setSelectedDate(prev => (prev === cell.key ? null : cell.key))}
						className={`relative flex h-6 w-full items-center justify-center rounded-full text-xs tabular-nums transition-colors ${isSelected ? "bg-primary font-semibold text-primary-foreground" : isToday ? "ring-1 ring-ring/50 text-foreground hover:bg-foreground/[0.06]" : "text-muted-foreground hover:bg-foreground/[0.06] hover:text-foreground"}`}>
						<span>{cell.day}</span>
						{hasActivity && !isSelected && <span aria-hidden="true" className="absolute bottom-0.5 size-1 rounded-full bg-primary" />}
					</button>;
				})}
			</div>
		</section>
	</aside>;
}
