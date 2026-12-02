import { useCallback, useEffect, useRef, useState } from "react";
import type { KeyboardEvent as ReactKeyboardEvent } from "react";
import type { InboxDetail, LavenderEvent, TaskView } from "./api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
	DropdownMenu,
	DropdownMenuContent,
	DropdownMenuGroup,
	DropdownMenuItem,
	DropdownMenuLabel,
	DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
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

	function handleOpenChange(next: boolean) {
		clearTimers();
		setOpen(next);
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

	function handleTriggerKeyDown(event: ReactKeyboardEvent<HTMLDivElement>) {
		if ((event.key === "ArrowDown" || event.key === "ArrowUp") && !open) {
			event.preventDefault();
			clearTimers();
			setOpen(true);
		}
	}

	return <DropdownMenu open={open} onOpenChange={handleOpenChange}>
		<div
			ref={areaRef}
			className="task-ball-menu relative inline-flex shrink-0 items-center"
			onMouseEnter={handleMouseEnter}
			onMouseLeave={handleMouseLeave}
			onKeyDown={handleTriggerKeyDown}>
			<div className="flex items-center gap-1">
				{topTasks.map((item, index) => {
					const triggerButton = <Button
						key={item.task.id}
						type="button"
						variant="ghost"
						size="icon-xs"
						onClick={index === 0 ? undefined : toggleMenu}
						aria-haspopup="menu"
						aria-expanded={open}
						aria-label={`${item.task.goal} · 查看全部进行中任务`}
						className="task-ball-trigger">
						<TaskBall working={item.task.status === "running"} color={taskBallColor(item.task.id)} size={16} index={index} />
					</Button>;
					return index === 0
						? <DropdownMenuTrigger key={item.task.id} asChild>{triggerButton}</DropdownMenuTrigger>
						: triggerButton;
				})}
				{overflowTasks > 0 && <Button
					type="button"
					variant="ghost"
					size="xs"
					onClick={toggleMenu}
					aria-haspopup="menu"
					aria-expanded={open}
					aria-label={`查看全部 ${activeTasks.length} 个进行中任务`}
					className="task-ball-overflow">
					+{overflowTasks}
				</Button>}
			</div>
		</div>

		<DropdownMenuContent
			align="start"
			className="w-72 max-h-80"
			onMouseEnter={handleMouseEnter}
			onMouseLeave={handleMouseLeave}
			onPointerDownOutside={event => {
				if (areaRef.current?.contains(event.target as Node)) event.preventDefault();
			}}>
			<DropdownMenuLabel className="text-xs font-semibold text-muted-foreground">
				进行中的 Task（{activeTasks.length}）
			</DropdownMenuLabel>
			<DropdownMenuGroup>
				{activeTasks.map((item, index) => {
					const working = item.task.status === "running";
					const status = item.task.status;
					const isWaiting = status === "waiting_user";
					const badgeVariant = isWaiting ? "default" : status === "running" ? "secondary" : "outline";
					const summary = taskLatestProgress(item, details, events);
					const elapsed = elapsedText(item.task.created_at);
					return <DropdownMenuItem
						key={item.task.id}
						onSelect={() => selectRow(item.task.id)}
						className="items-start">
						<span className="pt-0.5">
							<TaskBall working={working} color={taskBallColor(item.task.id)} size={16} index={index} />
						</span>
						<span className="flex min-w-0 flex-1 flex-col gap-0.5">
							<span className="flex items-center justify-between gap-2">
								<span className="truncate text-sm font-semibold text-foreground">{item.task.goal}</span>
								<span className="shrink-0 text-xs text-muted-foreground">{elapsed}</span>
							</span>
							<span className="flex items-center gap-1.5">
								<Badge variant={badgeVariant}>
									{taskStatusLabels[status] ?? status}
								</Badge>
								<span className="truncate text-xs text-muted-foreground">{summary}</span>
							</span>
						</span>
					</DropdownMenuItem>;
				})}
			</DropdownMenuGroup>
		</DropdownMenuContent>
	</DropdownMenu>;
}
