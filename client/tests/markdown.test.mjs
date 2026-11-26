import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { Markdown, parseMarkdown } from "../src/markdown.ts";
import { buildCards, taskName } from "../src/workspaceModel.ts";

// Regression guard for TASK-18c: the previous renderer hung forever (unbounded
// node array growth -> WebView "Out of Memory") on the first `**bold**`/link
// reply, and also on a malformed "```js extra" fence line. Every case below
// must finish well under a second.

const BUDGET_MS = 1000;

function renderMarkdown(text) {
	const started = Date.now();
	const html = renderToStaticMarkup(createElement(Markdown, { text }));
	return { html, elapsed: Date.now() - started };
}

function assertFast(label, fn) {
	const started = Date.now();
	const value = fn();
	const elapsed = Date.now() - started;
	assert.ok(elapsed < BUDGET_MS, `${label} took ${elapsed}ms (budget ${BUDGET_MS}ms)`);
	return { value, elapsed };
}

const stamp = "2026-11-10T12:00:00Z";
const event = (id, kind, payload, conversation_id = "default") => ({ id, kind, payload, conversation_id, created_at: stamp, trust: "core" });

test("typical markdown renders real structure within budget", () => {
	const text = [
		"# 今天的结果",
		"",
		"已完成 **三件事**，其中一项是 *可选的*。",
		"",
		"- 第一项 `npm run build`",
		"- 第二项 [文档](https://example.test/docs)",
		"",
		"1. 先看结果",
		"2. 再决定",
		"",
		"> 需要我继续就说一声。",
		"",
		"```ts",
		"const ok = true;",
		"```",
	].join("\n");
	const { value: { html }, elapsed } = assertFast("typical markdown", () => renderMarkdown(text));
	assert.ok(html.includes("<strong"), "bold must render as <strong>");
	assert.ok(html.includes("<em>"), "italic must render as <em>");
	assert.ok(html.includes("<ul"), "bullets must render as <ul>");
	assert.ok(html.includes("<ol"), "ordered list must render as <ol>");
	assert.ok(html.includes("<pre"), "fence must render as <pre>");
	assert.ok(html.includes('href="https://example.test/docs"'), "links must render");
	assert.ok(elapsed < BUDGET_MS);
});

test("pathological markdown (long text, unclosed fence, many newlines) never hangs", () => {
	const cases = {
		"long single line": "普通文本，包含 **重点** 和 [链接](https://example.test/a) 。".repeat(4000),
		"many newlines": "\n".repeat(100000),
		"unclosed fence": "```\n" + "console.log('line');\n".repeat(20000),
		"invalid fence info string": "```js extra\n" + "code line\n".repeat(2000) + "```\n",
		"bare fence at EOF": "```",
		"asterisk heavy": ("*a*b" .repeat(20000)),
		"deeply nested inline": "**".repeat(40) + "deep" + "**".repeat(40),
		"many pipe rows": "| col1 | col2 |\n".repeat(5000),
		"empty": "",
	};
	for (const [label, text] of Object.entries(cases)) {
		const { elapsed } = assertFast(label, () => renderMarkdown(text));
		assert.ok(elapsed < BUDGET_MS, `${label} took ${elapsed}ms`);
	}
	assert.ok(parseMarkdown("```js extra\nx").length > 0, "malformed fence still produces a block");
});

test("enhanced markdown renders tables, task lists, strikethrough, hr and code block header cleanly", () => {
	const text = [
		"## 进度汇总",
		"",
		"- [x] 完成配色 ~~旧方案~~",
		"- [ ] 验收表格渲染",
		"",
		"---",
		"",
		"| 模块 | 状态 | 耗时 |",
		"| :--- | :---: | ---: |",
		"| `markdown.ts` | **完成** | 12ms |",
		"| `a \\| b` | *进行中* | 5ms |",
		"",
		"```typescript",
		"const ready: boolean = true;",
		"```",
	].join("\n");

	const { value: { html } } = assertFast("enhanced markdown", () => renderMarkdown(text));
	assert.ok(html.includes("<h2"), "h2 heading renders");
	assert.ok(html.includes("<del"), "strikethrough renders as <del>");
	assert.ok(html.includes("<hr"), "horizontal rule renders as <hr>");
	assert.ok(html.includes("<table"), "GFM table renders as <table>");
	assert.ok(html.includes('class="px-3 py-1.5 font-medium text-ink text-center"'), "table center alignment applies");
	assert.ok(html.includes('class="px-3 py-1.5 font-medium text-ink text-right"'), "table right alignment applies");
	assert.ok(html.includes("a | b"), "escaped pipe inside table cell is unescaped cleanly");
	assert.ok(html.includes('data-slot="markdown-code-block"'), "fenced code block renders wrapper");
	assert.ok(html.includes(">typescript<"), "fenced code block displays language badge");
	assert.ok(html.includes('aria-label="复制代码"'), "fenced code block exposes copy button");
	assert.ok(html.includes("完成配色"), "task list item text renders");
	assert.ok(!html.includes("var_name_em") && renderMarkdown("my_var_name").html.includes("my_var_name"));
	assert.ok(!renderMarkdown("my_var_name").html.includes("<em>"), "snake_case identifiers do not trigger italic emphasis");
});

test("workspace model handles typical cards within budget", () => {
	const tasks = [{ task: { id: "task-one", goal: "检查发布结果\n第二行不应出现在标题", status: "completed" } }];
	const events = [
		event(1, "result.created", { task_id: "task-one", result: { id: "r", summary: "检查已完成。第一项通过。\n第二项待处理。" } }),
		event(2, "card.inserted", { kind: "task_stuck", task_id: "task-two", question: "Which folder?\n请确认" }),
		event(3, "router.error", { reason: "缺少邮箱账号凭据" }),
	];
	const { value: cards } = assertFast("typical cards", () => buildCards(events, tasks, [], new Set()));
	assert.ok(cards.length >= 2);
	assert.equal(taskName("检查发布结果\n第二行"), "检查发布结果");
});

test("workspace model survives pathological event volume and long text", () => {
	const longGoal = ("长目标文本 ".repeat(3000) + "\n" + "尾巴".repeat(3000));
	const pathological = event(0, "card.inserted", { kind: "task_stuck", task_id: "task-x", question: "需要回复\n".repeat(5000) });
	const events = [pathological];
	for (let i = 0; i < 5000; i += 1) {
		events.push(event(i + 1, "result.created", { task_id: `task-${i}`, result: { id: `result-${i}`, summary: `结果 ${i}\n第二行` } }));
	}
	const tasks = Array.from({ length: 5000 }, (_, i) => ({ task: { id: `task-${i}`, goal: longGoal, status: "completed" } }));
	const { value: cards } = assertFast("pathological cards", () => buildCards(events, tasks, [], new Set()));
	assert.ok(cards.length >= 5000);
	assertFast("long taskName", () => taskName(longGoal + "\nmore"));
});
