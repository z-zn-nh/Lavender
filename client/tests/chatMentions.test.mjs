import assert from "node:assert/strict";
import fs, { readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";
import {
	applyMentionSelection,
	detectAtMention,
	extractKnownMentionTitles,
	filterMentionTasks,
	filterUnfinishedMentionTasks,
	isUnfinishedMentionTask,
	splitTaskMentions,
} from "../src/chatMentions.ts";

const srcRoot = new URL("../src/", import.meta.url);
const srcHref = srcRoot.href;
function resolveTsTarget(basePath) {
	for (const candidate of [basePath, `${basePath}.tsx`, `${basePath}.ts`, `${basePath}/index.tsx`, `${basePath}/index.ts`]) {
		if (fs.existsSync(candidate) && fs.statSync(candidate).isFile()) {
			return pathToFileURL(candidate).href;
		}
	}
	return null;
}

const hooks = registerHooks({
	resolve(specifier, context, nextResolve) {
		if (specifier.startsWith("@/")) {
			const target = resolveTsTarget(fileURLToPath(new URL(specifier.slice(2), srcRoot)));
			if (target) return nextResolve(target, context);
		}
		if (context.parentURL?.startsWith(srcHref) && /^\.\.?\//.test(specifier) && !/\.[^/]+$/.test(specifier)) {
			const target = resolveTsTarget(fileURLToPath(new URL(specifier, context.parentURL)));
			if (target) return nextResolve(target, context);
		}
		return nextResolve(specifier, context);
	},
	load(url, context, nextLoad) {
		if (url.endsWith(".css")) {
			return { format: "module", source: "export default {};", shortCircuit: true };
		}
		if (url.startsWith(srcHref) && (url.endsWith(".tsx") || url.endsWith(".ts"))) {
			const source = fs.readFileSync(fileURLToPath(url), "utf8");
			const transpiled = ts.transpileModule(source, {
				fileName: fileURLToPath(url),
				compilerOptions: {
					target: ts.ScriptTarget.ES2022,
					module: ts.ModuleKind.ESNext,
					jsx: ts.JsxEmit.ReactJSX,
					esModuleInterop: true,
				},
			});
			return { format: "module", source: transpiled.outputText, shortCircuit: true };
		}
		return nextLoad(url, context);
	},
});

let StreamdownMarkdown;
try {
	({ StreamdownMarkdown } = await import("../src/components/StreamdownMarkdown.tsx"));
} finally {
	hooks.deregister();
}

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const chat = read("../src/Chat.tsx");

function makeTaskView(id, goal, status, archivedAt = null) {
	return {
		task: {
			id,
			goal,
			status,
			created_at: "2026-11-26T00:00:00Z",
			updated_at: "2026-11-26T00:00:00Z",
		},
		archived_at: archivedAt,
	};
}

test("filterUnfinishedMentionTasks keeps only active non-archived tasks (open/running/waiting_user)", () => {
	const views = [
		makeTaskView("t1", "书房台灯选购对比\n第二行细节", "running"),
		makeTaskView("t2", "已归档任务", "open", "2026-11-26T01:00:00Z"),
		makeTaskView("t3", "已完成任务", "completed"),
		makeTaskView("t4", "失败任务", "failed"),
		makeTaskView("t5", "已取消任务", "cancelled"),
		makeTaskView("t6", "季度预算审批", "waiting_user"),
		makeTaskView("t7", "日程同步检查", "open"),
		makeTaskView("t1", "重复ID应去重", "running"),
	];

	assert.equal(isUnfinishedMentionTask(views[0]), true);
	assert.equal(isUnfinishedMentionTask(views[1]), false);
	assert.equal(isUnfinishedMentionTask(views[2]), false);
	assert.equal(isUnfinishedMentionTask(views[3]), false);
	assert.equal(isUnfinishedMentionTask(views[4]), false);

	const unfinished = filterUnfinishedMentionTasks(views);
	assert.deepEqual(unfinished, [
		{ id: "t1", title: "书房台灯选购对比", meta: "运行中", status: "running" },
		{ id: "t6", title: "季度预算审批", meta: "等你处理", status: "waiting_user" },
		{ id: "t7", title: "日程同步检查", meta: "排队中", status: "open" },
	]);

	// Known titles for sent message highlight include finished/archived titles too, sorted longest-first
	const known = extractKnownMentionTitles(views);
	assert.equal(known.includes("已完成任务"), true);
	assert.equal(known.includes("书房台灯选购对比"), true);
	assert.ok(known[0].length >= known[known.length - 1].length);
});

test("detectAtMention and filterMentionTasks handle trigger boundaries, emails, spaces, and mid-string edits", () => {
	const tasks = [
		{ id: "t1", title: "书房台灯选购", meta: "运行中", status: "running" },
		{ id: "t2", title: "Q4 预算核对", meta: "排队中", status: "open" },
	];

	// Bare @ triggers with empty query
	assert.deepEqual(detectAtMention("@", 1, tasks), { atIndex: 0, cursorIndex: 1, query: "" });
	assert.deepEqual(detectAtMention("帮我看下 @", 6, tasks), { atIndex: 5, cursorIndex: 6, query: "" });

	// Word/email prefix does not trigger
	assert.equal(detectAtMention("name@example", 12, tasks), null);

	// Space right after @ does not trigger
	assert.equal(detectAtMention("@ 看看", 4, tasks), null);

	// Query with newline does not trigger
	assert.equal(detectAtMention("@书房\n继续", 6, tasks), null);

	// Space inside query is allowed only if some task title contains that multi-word substring
	assert.deepEqual(detectAtMention("@Q4 预算", 6, tasks), { atIndex: 0, cursorIndex: 6, query: "Q4 预算" });
	assert.equal(detectAtMention("@书房 已经结束", 8, tasks), null);

	// Mid-string caret (cursor 7 points right after @书房)
	assert.deepEqual(detectAtMention("请推进 @书房 任务", 7, tasks), { atIndex: 4, cursorIndex: 7, query: "书房" });
	assert.equal(detectAtMention("请推进 @书房 任务", null, tasks), null);

	// Filtering
	assert.deepEqual(
		filterMentionTasks(tasks, "q4 预算").map(t => t.id),
		["t2"],
	);
	assert.deepEqual(filterMentionTasks(tasks, "不存在"), []);
});

test("applyMentionSelection inserts @任务名 with single trailing space and accurate cursor position", () => {
	const match = { atIndex: 4, cursorIndex: 7, query: "书房" };
	assert.deepEqual(applyMentionSelection("请查看 @书房进度如何", match, "书房台灯选购对比"), {
		nextValue: "请查看 @书房台灯选购对比 进度如何",
		nextCursor: 14,
	});

	// Avoid duplicate trailing space when text after cursor already starts with space
	assert.deepEqual(applyMentionSelection("请查看 @书房 进度如何", match, "书房台灯选购对比"), {
		nextValue: "请查看 @书房台灯选购对比 进度如何",
		nextCursor: 13,
	});
});

test("splitTaskMentions and Markdown render chip pills in text while skipping code and math", () => {
	const titles = ["预算", "预算审批流程"];

	const segments = splitTaskMentions("请看 @预算审批流程 和 @未知 和 user@预算 以及 @预算。", titles);
	assert.deepEqual(segments, [
		{ text: "请看 ", isMention: false },
		{ text: "@预算审批流程", isMention: true },
		{ text: " 和 @未知 和 user@预算 以及 ", isMention: false },
		{ text: "@预算", isMention: true },
		{ text: "。", isMention: false },
	]);

	const html = renderToStaticMarkup(
		createElement(StreamdownMarkdown, {
			text: "请推进 @预算审批流程 吧，但不要高亮 `@预算` 或 $@预算$。\n\n```txt\n@预算\n```",
			mentionTitles: titles,
		}),
	);

	// Only the real text occurrence should render as a mention chip
	const chipMatches = html.match(/data-slot="task-mention-chip"/g) ?? [];
	assert.equal(chipMatches.length, 1);
	assert.match(html, /data-slot="task-mention-chip"[^>]*>@预算审批流程<\/span>/);
	assert.match(html, /<code[^>]*>@预算<\/code>/);
});

test("Chat.tsx wires @mention Popover, live unfinished getTasks(false) fetch, keyboard navigation, and empty states", () => {
	assert.match(chat, /getTasks\(false\)/);
	assert.match(chat, /filterUnfinishedMentionTasks/);
	assert.match(chat, /<Popover\s+open=\{mentionOpen\}/);
	assert.match(chat, /<PopoverAnchor asChild>/);
	assert.match(chat, /<PopoverContent[\s\S]*?role="listbox"/);
	assert.match(chat, /event\.key === "ArrowDown"/);
	assert.match(chat, /event\.key === "ArrowUp"/);
	assert.match(chat, /event\.key === "Enter" && !event\.shiftKey && filteredMentionTasks\.length > 0/);
	assert.match(chat, /event\.key === "Escape"/);
	assert.match(chat, /暂无任务/);
	assert.match(chat, /没有匹配的任务/);
	assert.match(chat, /mentionTitles=\{knownMentionTitles\}/);
	assert.match(chat, /MentionHighlightedText/);
	// Ensure no z-40/z-50 outside the first createPortal (chatHeader.test.mjs rule)
	const chatWithoutPortal = chat.replace(/createPortal\([\s\S]*?document\.body,\s*\)/, "");
	assert.doesNotMatch(chatWithoutPortal, /\bz-(?:4|5)\d\b/);
});
