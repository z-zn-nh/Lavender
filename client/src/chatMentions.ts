import type { TaskStatus, TaskView } from "./api";

export const MENTION_CHIP_CLASS =
	"mx-0.5 inline-flex items-center rounded-md bg-[var(--selection-bg)] px-1.5 py-0.5 text-sm font-semibold text-foreground ring-1 ring-primary/20";

export interface MentionTaskItem {
	id: string;
	title: string;
	meta: string;
	status: TaskStatus;
}

export interface ActiveMentionMatch {
	atIndex: number;
	cursorIndex: number;
	query: string;
}

export interface TextMentionSegment {
	text: string;
	isMention: boolean;
}

const FINISHED_STATUSES = new Set<TaskStatus>(["completed", "failed", "cancelled"]);

const MENTION_STATUS_LABELS: Record<string, string> = {
	open: "排队中",
	running: "运行中",
	waiting_user: "等你处理",
	completed: "已完成",
	failed: "失败",
	cancelled: "已取消",
};

export function isUnfinishedMentionTask(view: Pick<TaskView, "archived_at" | "task">): boolean {
	return !view.archived_at && !FINISHED_STATUSES.has(view.task.status);
}

export function formatMentionTaskTitle(goal: string): string {
	return goal.split(/\r?\n/, 1)[0].trim().slice(0, 60);
}

export function filterUnfinishedMentionTasks(tasks: readonly TaskView[]): MentionTaskItem[] {
	const seen = new Set<string>();
	const items: MentionTaskItem[] = [];
	for (const view of tasks) {
		if (!isUnfinishedMentionTask(view)) continue;
		if (seen.has(view.task.id)) continue;
		const title = formatMentionTaskTitle(view.task.goal);
		if (!title) continue;
		seen.add(view.task.id);
		items.push({
			id: view.task.id,
			title,
			meta: MENTION_STATUS_LABELS[view.task.status] ?? view.task.status,
			status: view.task.status,
		});
	}
	return items;
}

export function extractKnownMentionTitles(tasks: readonly TaskView[]): string[] {
	const seen = new Set<string>();
	for (const view of tasks) {
		const title = formatMentionTaskTitle(view.task.goal);
		if (title) seen.add(title);
	}
	return [...seen].sort((a, b) => b.length - a.length);
}

export function detectAtMention(
	value: string,
	cursor: number | null | undefined,
	tasks: readonly Pick<MentionTaskItem, "title">[],
): ActiveMentionMatch | null {
	if (cursor === null || cursor === undefined || cursor < 0) return null;
	const before = value.slice(0, cursor);
	const atIndex = before.lastIndexOf("@");
	if (atIndex === -1) return null;

	if (atIndex > 0) {
		const prevChar = before[atIndex - 1];
		if (/[a-zA-Z0-9._-]/.test(prevChar)) {
			return null;
		}
	}

	const query = before.slice(atIndex + 1);
	if (query.includes("\n") || query.includes("\r")) return null;
	if (/^\s/.test(query)) return null;

	if (/\s/.test(query)) {
		const lower = query.toLowerCase();
		const matchesWithSpace = tasks.some(item => item.title.toLowerCase().includes(lower));
		if (!matchesWithSpace) return null;
	}

	return { atIndex, cursorIndex: cursor, query };
}

export function filterMentionTasks(
	tasks: readonly MentionTaskItem[],
	query: string,
): MentionTaskItem[] {
	const normalized = query.trim().toLowerCase();
	if (!normalized) return [...tasks];
	return tasks.filter(item => item.title.toLowerCase().includes(normalized));
}

export function applyMentionSelection(
	value: string,
	match: ActiveMentionMatch,
	taskTitle: string,
): { nextValue: string; nextCursor: number } {
	const before = value.slice(0, match.atIndex);
	const after = value.slice(match.cursorIndex);
	const trailingSpace = after.startsWith(" ") ? "" : " ";
	const inserted = `@${taskTitle}${trailingSpace}`;
	const nextValue = `${before}${inserted}${after}`;
	const nextCursor = before.length + inserted.length;
	return { nextValue, nextCursor };
}

export function splitTaskMentions(
	source: string,
	titles: readonly string[],
): TextMentionSegment[] {
	if (!source) return [];
	const uniqueTitles = [...new Set(titles.map(t => t.trim()).filter(Boolean))].sort(
		(a, b) => b.length - a.length,
	);
	if (uniqueTitles.length === 0) {
		return [{ text: source, isMention: false }];
	}

	const escaped = uniqueTitles.map(title => title.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
	const pattern = new RegExp(`(@(?:${escaped.join("|")}))`, "g");
	const segments: TextMentionSegment[] = [];
	let cursor = 0;

	const pushSegment = (text: string, isMention: boolean) => {
		if (!text) return;
		const prev = segments[segments.length - 1];
		if (!isMention && prev && !prev.isMention) {
			prev.text += text;
		} else {
			segments.push({ text, isMention });
		}
	};

	for (const match of source.matchAll(pattern)) {
		const index = match.index ?? 0;
		const token = match[0];
		if (index > cursor) {
			pushSegment(source.slice(cursor, index), false);
		}
		const prevChar = index > 0 ? source[index - 1] : "";
		if (prevChar && /[a-zA-Z0-9._-]/.test(prevChar)) {
			pushSegment(token, false);
		} else {
			pushSegment(token, true);
		}
		cursor = index + token.length;
	}

	if (cursor < source.length) {
		pushSegment(source.slice(cursor), false);
	}

	return segments.length > 0 ? segments : [{ text: source, isMention: false }];
}
