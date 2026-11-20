import { useCallback, useEffect, useRef, useState } from "react";
import type { KeyboardEvent as ReactKeyboardEvent } from "react";
import type { InboxDetail, LavenderEvent, TaskView } from "./api";
import { taskBallColor } from "./demoTasks";
import { TaskBall } from "./ui";
import { elapsedText, record, taskStatusLabels, text } from "./workspaceModel";

export const MAX_TOP_TASK_BALLS = 4;
export const POPOVER_OPEN_DELAY_MS = 120;
export const POPOVER_CLOSE_DELAY_MS = 150;

export function taskLatestProgress(item: TaskView, details: InboxDetail[], events: LavenderEvent[]): string {
	for (let i = events.length - 1; i >= 0; i--) {
		const ev = events[i];
		if (ev.payload.task_id !== item.task.id) continue;
		if (ev.kind === "worker.progress" || ev.kind === "coordinator.note") {
			const msg = text(ev.payload.message) || text(ev.payload.text) || text(ev.payload.note) || text(ev.payload.summary);
			if (msg) return msg;
		}
	}
	const detail = details.find(d => d.task.id === item.task.id);
	if (detail) {
		for (let i = detail.events.length - 1; i >= 0; i--) {
			const ev = detail.events[i];
			if (ev.kind === "worker.progress" || ev.kind === "coordinator.note") {
				const msg = text(ev.payload.message) || text(ev.payload.text) || text(ev.payload.note);
				if (msg) return msg;
			}
		}
	}
	const latestResult = item.results[item.results.length - 1]?.summary?.trim();
	if (latestResult) return latestResult;
	const instructions = text(record(item.brief?.context).instructions).trim();
	return instructions || (item.task.status === "waiting_user" ? "等待你的确认后继续" : "正在处理中…");
}

/**
 * Top-bar active Task balls (up to 4) + overflow pill "+N" that open a
 * lightweight dropdown card listing every active Task. Clicking a ball toggles
 * the card; only clicking a row inside the card opens the Task detail page.
 */
export default function TaskBallMenu({
	activeTasks,
	details,
	events,
	onSelectTask,
}: {
	activeTasks: TaskView[];
	details: InboxDetail[];
	events: LavenderEvent[];
	onSelectTask: (taskId: string) => void;
}) {
	const [open, setOpen] = useState(false);
	const areaRef = useRef<HTMLDivElement>(null);
	const menuRef = useRef<HTMLDivElement>(null);
	const firstTriggerRef = useRef<HTMLButtonElement>(null);
	const openTimer = useRef<number | null>(null);
	const closeTimer = useRef<number | null>(null);

	const clearTimers = useCallback(() => {
		if (openTimer.current !== null) {
			window.clearTimeout(openTimer.current);
			openTimer.current = null;
		}
		if (closeTimer.current !== null) {
			window.clearTimeout(closeTimer.current);
			closeTimer.current = null;
		}
	}, []);

	useEffect(() => () => clearTimers(), [clearTimers]);

	useEffect(() => {
		if (!open) return;
		const onPointerDown = (event: PointerEvent) => {
			if (areaRef.current && !areaRef.current.contains(event.target as Node)) {
				clearTimers();
				setOpen(false);
			}
		};
		document.addEventListener("pointerdown", onPointerDown);
		return () => document.removeEventListener("pointerdown", onPointerDown);
	}, [clearTimers, open]);

	if (activeTasks.length === 0) return null;

	const topTasks = activeTasks.slice(0, MAX_TOP_TASK_BALLS);
	const overflowTasks = activeTasks.length - topTasks.length;

	function handleMouseEnter() {
		if (closeTimer.current !== null) {
			window.clearTimeout(closeTimer.current);
			closeTimer.current = null;
		}
		if (open || openTimer.current !== null) return;
		openTimer.current = window.setTimeout(() => {
			openTimer.current = null;
			setOpen(true);
		}, POPOVER_OPEN_DELAY_MS);
	}

	function handleMouseLeave() {
		if (openTimer.current !== null) {
			window.clearTimeout(openTimer.current);
			openTimer.current = null;
		}
		if (!open || closeTimer.current !== null) return;
		closeTimer.current = window.setTimeout(() => {
			closeTimer.current = null;
			setOpen(false);
		}, POPOVER_CLOSE_DELAY_MS);
	}

	function toggleMenu() {
		clearTimers();
		setOpen(value => !value);
	}

	function selectRow(taskId: string) {
		clearTimers();
		setOpen(false);
		onSelectTask(taskId);
	}

	function handleKeyDown(event: ReactKeyboardEvent<HTMLDivElement>) {
		if (event.key === "Escape" && open) {
			event.preventDefault();
			clearTimers();
			setOpen(false);
			firstTriggerRef.current?.focus();
			return;
		}
		if (event.key === "ArrowDown" || event.key === "ArrowUp") {
			event.preventDefault();
			if (!open) {
				clearTimers();
				setOpen(true);
				requestAnimationFrame(() => {
					const items = menuRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]');
					const target = event.key === "ArrowUp" ? items?.[items.length - 1] : items?.[0];
					target?.focus();
				});
				return;
			}
			const items = [...(menuRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]') ?? [])];
			if (items.length === 0) return;
			const currentIndex = items.findIndex(el => el === document.activeElement);
			const nextIndex = currentIndex === -1
				? (event.key === "ArrowDown" ? 0 : items.length - 1)
				: (currentIndex + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
			items[nextIndex]?.focus();
		}
	}

	return <div
		ref={areaRef}
		className="task-ball-menu relative inline-flex shrink-0 items-center"
		onMouseEnter={handleMouseEnter}
		onMouseLeave={handleMouseLeave}
		onKeyDown={handleKeyDown}>
		<div className="flex items-center gap-1">
			{topTasks.map((item, index) => <button
				key={item.task.id}
				ref={index === 0 ? firstTriggerRef : undefined}
				type="button"
				onClick={toggleMenu}
				aria-haspopup="menu"
				aria-expanded={open}
				aria-label={`${item.task.goal} · 查看全部进行中任务`}
				className="task-ball-trigger flex size-6 items-center justify-center rounded-full outline-none transition-opacity duration-150 hover:opacity-85 focus-visible:ring-2 focus-visible:ring-ring">
				<TaskBall working={item.task.status === "running"} color={taskBallColor(item.task.id)} size={15} index={index} />
			</button>)}
			{overflowTasks > 0 && <button
				type="button"
				onClick={toggleMenu}
				aria-haspopup="menu"
				aria-expanded={open}
				aria-label={`查看全部 ${activeTasks.length} 个进行中任务`}
				className="task-ball-overflow rounded-full px-1 py-0.5 text-xs font-medium text-dim transition-colors hover:bg-foreground/[0.07] hover:text-ink focus-visible:ring-2 focus-visible:ring-ring">
				+{overflowTasks}
			</button>}
		</div>

		{/* Transparent pt-1.5 bridge inside areaRef keeps hover active between trigger and card. */}
		<div className={`absolute left-0 top-full z-[70] pt-1.5 ${open ? "pointer-events-auto" : "pointer-events-none"}`}>
			<div
				ref={menuRef}
				role="menu"
				aria-label="全部进行中任务"
				data-state={open ? "open" : "closed"}
				inert={!open}
				aria-hidden={!open}
				className="task-popover w-[300px] max-h-[340px] overflow-y-auto rounded-[12px] border border-border bg-popover p-1.5 shadow-[var(--popover-shadow)]">
				<div className="px-2.5 pb-1 pt-0.5 text-[11px] font-medium tracking-[0.04em] text-dim">
					进行中的 Task（{activeTasks.length}）
				</div>
				<div className="flex flex-col gap-0.5">
					{activeTasks.map((item, index) => {
						const working = item.task.status === "running";
						const status = item.task.status;
						const isWaiting = status === "waiting_user";
						const badgeClass = isWaiting
							? "bg-warning/20 font-semibold text-warning"
							: status === "running"
								? "bg-lav/15 text-bot"
								: "bg-foreground/[0.07] text-dim";
						const summary = taskLatestProgress(item, details, events);
						const elapsed = elapsedText(item.task.created_at);
						return <button
							key={item.task.id}
							type="button"
							role="menuitem"
							onClick={() => selectRow(item.task.id)}
							className="flex w-full items-start gap-2.5 rounded-[10px] px-2.5 py-1.5 text-left transition-colors hover:bg-foreground/[0.06] focus-visible:bg-foreground/[0.06] focus-visible:outline-none">
							<span className="pt-0.5">
								<TaskBall working={working} color={taskBallColor(item.task.id)} size={16} index={index} />
							</span>
							<span className="flex min-w-0 flex-1 flex-col gap-0.5">
								<span className="flex items-center justify-between gap-2">
									<span className="truncate text-[13px] font-medium text-ink">{item.task.goal}</span>
									<span className="shrink-0 text-[11px] text-dim">{elapsed}</span>
								</span>
								<span className="flex items-center gap-1.5">
									<span className={`shrink-0 rounded-full px-1.5 py-0.5 text-[10px] leading-none ${badgeClass}`}>
										{taskStatusLabels[status] ?? status}
									</span>
									<span className="truncate text-xs text-dim">{summary}</span>
								</span>
							</span>
						</button>;
					})}
				</div>
			</div>
		</div>
	</div>;
}
