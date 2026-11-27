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

test("markdown renders inline and block LaTeX formulas via KaTeX while ignoring currency and code", () => {
	const text = [
		"欧拉公式是 $e^{i\\pi} + 1 = 0$，其中 $\\alpha_1 * \\beta_2$ 不会被斜体破坏。",
		"",
		"单行块公式：",
		"",
		"$$E = mc^2$$",
		"",
		"多行块公式：",
		"",
		"$$",
		"\\int_0^\\infty e^{-x^2}\\,dx = \\frac{\\sqrt{\\pi}}{2}",
		"$$",
		"",
		"价格测试：一杯咖啡 $5，套餐范围 $5-$10，或者 $5 到 $10 之间，还有 \\$escaped\\$。",
		"",
		"行内代码 `$not_math$` 和 `$$also_not_math$$` 保持原样。",
		"",
		"```tex",
		"$code_block_math$",
		"$$x^2 + y^2$$",
		"```",
	].join("\n");

	const { value: { html } } = assertFast("latex markdown", () => renderMarkdown(text));
	assert.ok(html.includes('data-slot="markdown-math-inline"'), "inline math wrapper renders");
	assert.ok(html.includes('data-slot="markdown-math-block"'), "block math wrapper renders");
	assert.ok(html.includes("class=\"katex\""), "KaTeX markup is rendered");
	assert.ok(html.includes("katex-display"), "display math markup is rendered");
	assert.ok(html.includes("overflow-x-auto"), "wide display math scrolls horizontally");
	assert.ok(html.includes("$5-$10"), "currency range $5-$10 stays plain text");
	assert.ok(html.includes("$5 到 $10"), "currency range with spaces stays plain text");
	assert.ok(html.includes("$not_math$"), "inline code dollar expressions stay raw text");
	assert.ok(html.includes("$$also_not_math$$"), "inline code double-dollar expressions stay raw text");
	assert.ok(html.includes("$code_block_math$"), "fenced code dollar expressions stay raw text");
	assert.ok(!html.includes("<em>"), "underscores inside math do not render <em>");

	const single = renderMarkdown("$a$").html;
	assert.ok(single.includes('data-slot="markdown-math-inline"'), "single-letter inline math renders");

	const currencyOnly = renderMarkdown("单价 $5，优惠后 $10").html;
	assert.ok(!currencyOnly.includes('data-slot="markdown-math-inline"'), "currency amounts never trigger math");
});

test("pathological LaTeX inputs terminate well within budget", () => {
	const cases = {
		"many dollar signs": "$x$ ".repeat(5000),
		"many unmatched currency signs": "$5 $10 ".repeat(10000),
		"unclosed block math": "$$\n" + "x_i + y_i = z_i\n".repeat(5000),
		"huge math line": "$" + "a+".repeat(5000) + "b$",
	};
	for (const [label, sample] of Object.entries(cases)) {
		const { elapsed } = assertFast(label, () => renderMarkdown(sample));
		assert.ok(elapsed < BUDGET_MS, `${label} took ${elapsed}ms`);
	}
});

test("markdown preserves code spans and currency amounts when mixed with LaTeX", () => {
	const mixed = renderMarkdown("花了 $5 和 $10，按$x$计算").html;
	assert.equal((mixed.match(/data-slot="markdown-math-inline"/g) ?? []).length, 1);
	assert.ok(mixed.includes("花了 $5 和 $10，按"), "currency amounts before inline math must remain plain text");

	const codeAndCurrency = renderMarkdown("$5 和 `a$b`").html;
	assert.equal((codeAndCurrency.match(/data-slot="markdown-math-inline"/g) ?? []).length, 0);
	assert.ok(codeAndCurrency.includes(">a$b</code>"), "inline code span must not be split by dollar delimiters");

	const doubleBacktick = renderMarkdown("`` $x$ ``").html;
	assert.equal((doubleBacktick.match(/data-slot="markdown-math-inline"/g) ?? []).length, 0);
	assert.ok(doubleBacktick.includes(">$x$</code>"), "double-backtick code span must shield math delimiters");

	const unclosedBeforeFence = [
		"$$",
		"未闭合公式开头",
		"```js",
		'const s = "$$";',
		"```",
	].join("\n");
	const fenceBlocks = parseMarkdown(unclosedBeforeFence);
	assert.equal(fenceBlocks.filter(block => block.type === "math").length, 0, "unclosed $$ interrupted by fence must not consume code block");
	assert.ok(fenceBlocks.some(block => block.type === "code" && block.lang === "js" && block.value === 'const s = "$$";'));

	const unclosedAtEof = parseMarkdown("$$\nx_1 + x_2");
	assert.equal(unclosedAtEof.filter(block => block.type === "math").length, 0, "unclosed $$ at EOF must fall back to plain text");
});

test("10,000 lines with unclosed $$ blocks parse in linear time (< 50ms)", () => {
	const tenThousandUnclosed = "$$ unclosed_expr\n".repeat(10000);
	const t0 = performance.now();
	const blocks = parseMarkdown(tenThousandUnclosed);
	const elapsed = performance.now() - t0;
	assert.equal(blocks.filter(block => block.type === "math").length, 0);
	assert.ok(elapsed < 50, `10,000-line unclosed $$ took ${elapsed.toFixed(2)}ms (budget 50ms)`);

	const interleavedWithFences = "$$\nunclosed\n```js\n$$\n```\n".repeat(2000);
	const t1 = performance.now();
	const fencedBlocks = parseMarkdown(interleavedWithFences);
	const elapsedFenced = performance.now() - t1;
	assert.equal(fencedBlocks.filter(block => block.type === "math").length, 0);
	assert.ok(elapsedFenced < 50, `10,000-line unclosed $$ + fences took ${elapsedFenced.toFixed(2)}ms (budget 50ms)`);
});

test("unmatched $$ stays literal text and digit-led math formulas render cleanly alongside currency", () => {
	const unmatched = renderMarkdown("$$x$").html;
	assert.equal((unmatched.match(/data-slot="markdown-math-inline"/g) ?? []).length, 0, "$$x$ must not render as inline math");
	assert.ok(unmatched.includes("$$x$"), "$$x$ must stay verbatim plain text");

	const unmatchedInProse = renderMarkdown("前面 $$x$ 后面，接着 $$\nE = mc^2\n$$").html;
	assert.equal((unmatchedInProse.match(/data-slot="markdown-math-inline"/g) ?? []).length, 0);
	assert.ok(unmatchedInProse.includes("前面 $$x$ 后面"));

	for (const formula of ["$2$", "$2 x$", "$2^{10}$"]) {
		const rendered = renderMarkdown(formula).html;
		assert.equal(
			(rendered.match(/data-slot="markdown-math-inline"/g) ?? []).length,
			1,
			`${formula} must render as inline math`,
		);
	}

	const bareCurrency = renderMarkdown("$5").html;
	assert.equal((bareCurrency.match(/data-slot="markdown-math-inline"/g) ?? []).length, 0);
	assert.ok(bareCurrency.includes("$5"));

	const twoCurrencies = renderMarkdown("花了 $5 和 $10").html;
	assert.equal((twoCurrencies.match(/data-slot="markdown-math-inline"/g) ?? []).length, 0);
	assert.ok(twoCurrencies.includes("花了 $5 和 $10"));

	const mixedCurrencyAndVar = renderMarkdown("花了 $5 和 $10，按$x$计算").html;
	assert.equal((mixedCurrencyAndVar.match(/data-slot="markdown-math-inline"/g) ?? []).length, 1);
	assert.ok(mixedCurrencyAndVar.includes("花了 $5 和 $10，按"));

	const directCjkCurrency = renderMarkdown("$10，按$").html;
	assert.equal((directCjkCurrency.match(/data-slot="markdown-math-inline"/g) ?? []).length, 0);
	assert.ok(directCjkCurrency.includes("$10，按$"));

	const unitCjkCurrency = renderMarkdown("$10元，按$x$").html;
	assert.equal((unitCjkCurrency.match(/data-slot="markdown-math-inline"/g) ?? []).length, 1);
	assert.ok(unitCjkCurrency.includes("$10元，按"));

	const englishCurrencyBeforeMath = renderMarkdown("cost $5 and$x$").html;
	assert.equal((englishCurrencyBeforeMath.match(/data-slot="markdown-math-inline"/g) ?? []).length, 1);
	assert.ok(englishCurrencyBeforeMath.includes("cost $5 and"));

	const englishCurrencyBeforeTexMacro = renderMarkdown("cost $5 and$\\alpha$").html;
	assert.equal((englishCurrencyBeforeTexMacro.match(/data-slot="markdown-math-inline"/g) ?? []).length, 1);
	assert.ok(englishCurrencyBeforeTexMacro.includes("cost $5 and"));

	const digitLedCjkTex = renderMarkdown("$2\\text{元}$").html;
	assert.equal((digitLedCjkTex.match(/data-slot="markdown-math-inline"/g) ?? []).length, 1);
	assert.ok(digitLedCjkTex.includes('class="katex"'));
	assert.ok(digitLedCjkTex.includes("元"));

	const currencyPlusTaxBeforeTex = renderMarkdown("花了 $5+税，然后按$\\alpha$计算").html;
	assert.equal(
		(currencyPlusTaxBeforeTex.match(/data-slot="markdown-math-inline"/g) ?? []).length,
		1,
		"operator '+' in currency prose must not swallow trailing inline formula",
	);
	assert.ok(currencyPlusTaxBeforeTex.includes("花了 $5+税，然后按"));

	const englishCurrencyPlusTax = renderMarkdown("cost $5+tax and$\\alpha$").html;
	assert.equal((englishCurrencyPlusTax.match(/data-slot="markdown-math-inline"/g) ?? []).length, 1);
	assert.ok(englishCurrencyPlusTax.includes("cost $5+tax and"));

	const unicodeOpCurrencyPlusTax = renderMarkdown("cost $5×tax and$\\alpha$").html;
	assert.equal(
		(unicodeOpCurrencyPlusTax.match(/data-slot="markdown-math-inline"/g) ?? []).length,
		1,
		"Unicode operator '×' in currency prose must not swallow trailing inline formula",
	);
	assert.ok(unicodeOpCurrencyPlusTax.includes("cost $5×tax and"));

	for (const unitFormula of ["$2+3$kg", "$2×3$kg", "$10÷2$", "$2·3$", "$5−1$"]) {
		const rendered = renderMarkdown(unitFormula).html;
		assert.equal(
			(rendered.match(/data-slot="markdown-math-inline"/g) ?? []).length,
			1,
			`${unitFormula} must render its formula as inline math`,
		);
	}
	assert.ok(renderMarkdown("$2+3$kg").html.includes("kg"), "unit suffix after closing $ stays plain text");

	for (const basicFormula of ["$2 + 3$", "$a+b$", "$x^2$"]) {
		const rendered = renderMarkdown(basicFormula).html;
		assert.equal(
			(rendered.match(/data-slot="markdown-math-inline"/g) ?? []).length,
			1,
			`${basicFormula} must render as inline math`,
		);
	}
});

test("single-line repeated unclosed $$x scales linearly (doubling input size ratio < 3.0)", () => {
	// Warm up JIT once
	parseMarkdown("$$x ".repeat(2000));

	const small = "$$x ".repeat(20000); // 80k chars
	const large = "$$x ".repeat(40000); // 160k chars

	const measure = (input) => {
		const runs = [];
		for (let i = 0; i < 5; i += 1) {
			const start = performance.now();
			const blocks = parseMarkdown(input);
			runs.push(performance.now() - start);
			assert.equal(blocks.filter(b => b.type === "math").length, 0);
		}
		runs.sort((a, b) => a - b);
		return runs[Math.floor(runs.length / 2)];
	};

	const t80k = measure(small);
	const t160k = measure(large);
	// Linear O(n) doubles around ~2.0x; quadratic O(n^2) jumps ~4.0x.
	const ratio = t160k / Math.max(t80k, 0.05);
	assert.ok(ratio < 3.0, `80k=${t80k.toFixed(2)}ms, 160k=${t160k.toFixed(2)}ms, ratio=${ratio.toFixed(2)}x (>= 3.0x suggests non-linear scaling)`);
});

test("mixed code, emphasis, and formula long line scales linearly on doubling (20k vs 40k ratio < 3.0)", () => {
	const unit = "`c` *e* $x$ ";
	parseMarkdown(unit.repeat(2000));

	const small = unit.repeat(20000);
	const large = unit.repeat(40000);

	const measure = (input) => {
		const runs = [];
		for (let i = 0; i < 5; i += 1) {
			const start = performance.now();
			const blocks = parseMarkdown(input);
			runs.push(performance.now() - start);
			assert.equal(blocks.length, 1);
		}
		runs.sort((a, b) => a - b);
		return runs[Math.floor(runs.length / 2)];
	};

	const t20k = measure(small);
	const t40k = measure(large);
	const ratio = t40k / Math.max(t20k, 1);
	assert.ok(
		ratio < 3.0 && t40k < 500,
		`20k=${t20k.toFixed(2)}ms, 40k=${t40k.toFixed(2)}ms, ratio=${ratio.toFixed(2)}x`,
	);
});

test("table-driven LaTeX formula vs currency amount classification", () => {
	const extractInlineMathValues = (input) => {
		const values = [];
		const walk = (tokens) => {
			for (const token of tokens) {
				if (token.type === "math") {
					values.push(token.value);
				} else if ("children" in token && Array.isArray(token.children)) {
					walk(token.children);
				}
			}
		};
		for (const block of parseMarkdown(input)) {
			if (block.type === "paragraph" || block.type === "heading") {
				walk(block.content);
			}
		}
		return values;
	};

	const cases = [
		// Must render as formulas
		{ input: "$2+3$kg", expectedMath: ["2+3"], mustContainText: ["kg"] },
		{ input: "计算 $2 + sin(x)$ 的值", expectedMath: ["2 + sin(x)"], mustContainText: ["计算 ", " 的值"] },
		{ input: "在 $2 mm$ 和 $3 cm$ 之间换算", expectedMath: ["2 mm", "3 cm"], mustContainText: ["在 ", " 和 ", " 之间换算"] },
		{ input: "$2\\text{元}$", expectedMath: ["2\\text{元}"], mustContainText: ["元"] },
		{ input: "$2\\text{面积 {平方米}}$", expectedMath: ["2\\text{面积 {平方米}}"], mustContainText: ["面积", "平方米"] },
		{ input: "$2\\frac{1}{2}$", expectedMath: ["2\\frac{1}{2}"], mustContainText: [] },
		{ input: "$2\\text{a{b{c}}}$", expectedMath: ["2\\text{a{b{c}}}"], mustContainText: [] },
		{ input: "$2\\text{集合 \\{a, b\\}}$", expectedMath: ["2\\text{集合 \\{a, b\\}}"], mustContainText: ["集合"] },
		{ input: "$2\\begin{aligned}a\\\\AB \\times CD\\end{aligned}$", expectedMath: ["2\\begin{aligned}a\\\\AB \\times CD\\end{aligned}"], mustContainText: [] },
		{ input: "$2\\\\3$", expectedMath: ["2\\\\3"], mustContainText: [] },
		{ input: "$2\\quad x$", expectedMath: ["2\\quad x"], mustContainText: [] },
		{ input: "$2\\{甲,乙\\}$", expectedMath: ["2\\{甲,乙\\}"], mustContainText: ["甲", "乙"] },
		{ input: "$2\\,\\{x,y\\}:$", expectedMath: ["2\\,\\{x,y\\}:"], mustContainText: [] },
		{ input: "$2\\ x$", expectedMath: ["2\\ x"], mustContainText: [] },
		{ input: "$2$", expectedMath: ["2"], mustContainText: [] },
		{ input: "$2 x$", expectedMath: ["2 x"], mustContainText: [] },
		{ input: "$2^{10}$", expectedMath: ["2^{10}"], mustContainText: [] },
		{ input: "$2 + 3$", expectedMath: ["2 + 3"], mustContainText: [] },
		{ input: "$a+b$", expectedMath: ["a+b"], mustContainText: [] },
		{ input: "$x^2$", expectedMath: ["x^2"], mustContainText: [] },

		// Must only parse trailing formula, keeping leading currency amount verbatim
		{ input: "cost $5 and$\\alpha$", expectedMath: ["\\alpha"], mustContainText: ["cost $5 and"] },
		{ input: "花了 $5+税，然后按$\\alpha$计算", expectedMath: ["\\alpha"], mustContainText: ["花了 $5+税，然后按", "计算"] },
		{ input: "cost $5+tax and$\\alpha$", expectedMath: ["\\alpha"], mustContainText: ["cost $5+tax and"] },
		{ input: "cost $5×tax and$\\alpha$", expectedMath: ["\\alpha"], mustContainText: ["cost $5×tax and"] },
		{ input: "cost $5+tax_rate and$\\alpha$", expectedMath: ["\\alpha"], mustContainText: ["cost $5+tax_rate and"] },
		{ input: "费用 $5，折扣码 \\$OFF，按$x$计算", expectedMath: ["x"], mustContainText: ["费用 $5，折扣码 \\$OFF，按", "计算"] },
		{ input: "价格 \\$$x$", expectedMath: ["x"], mustContainText: ["价格 \\$"] },
		{ input: "前缀 \\\\$x$", expectedMath: ["x"], mustContainText: ["前缀 \\\\"] },
		{ input: "$\\$5$", expectedMath: ["\\$5"], mustContainText: [] },
		{ input: "$5 C:\\temp $x$", expectedMath: ["x"], mustContainText: ["$5 C:\\temp "] },
		{ input: "$5 C:\\temp$x$", expectedMath: ["x"], mustContainText: ["$5 C:\\temp"] },
		{ input: "$5 C:\\$Recycle.Bin $x$", expectedMath: ["x"], mustContainText: ["$5 C:\\$Recycle.Bin "] },
		{ input: "C:\\$Recycle.Bin$x$", expectedMath: ["x"], mustContainText: ["C:\\$Recycle.Bin"] },
		{ input: "C:\\temp$\\alpha$", expectedMath: ["\\alpha"], mustContainText: ["C:\\temp"] },
		{ input: "保存到 C:\\temp$\\alpha$目录", expectedMath: ["\\alpha"], mustContainText: ["保存到 C:\\temp", "目录"] },
		{ input: "保存到 C:\\temp$\\frac{1}{2}$目录", expectedMath: ["\\frac{1}{2}"], mustContainText: ["保存到 C:\\temp", "目录"] },
		{ input: "保存到 C:\\temp$\\text{面积}$目录", expectedMath: ["\\text{面积}"], mustContainText: ["保存到 C:\\temp", "面积", "目录"] },
		{ input: "保存到 C:\\temp$\\{甲,乙\\}$目录", expectedMath: ["\\{甲,乙\\}"], mustContainText: ["保存到 C:\\temp", "甲", "乙", "目录"] },
		{ input: "保存到 C:\\temp$\\alpha + \\beta$目录", expectedMath: ["\\alpha + \\beta"], mustContainText: ["保存到 C:\\temp", "目录"] },
		{ input: "保存到 C:\\temp${x}$目录", expectedMath: ["{x}"], mustContainText: ["保存到 C:\\temp", "目录"] },
		{ input: "保存到 C:\\$Recycle.Bin$\\alpha$目录", expectedMath: ["\\alpha"], mustContainText: ["保存到 C:\\$Recycle.Bin", "目录"] },
		{ input: "$5 C:\\temp$\\alpha$", expectedMath: ["\\alpha"], mustContainText: ["$5 C:\\temp"] },
		{ input: "比值 $a:\\pi$。", expectedMath: ["a:\\pi"], mustContainText: ["比值 ", "。"] },
		{ input: "$a:\\pi$", expectedMath: ["a:\\pi"], mustContainText: [] },
		{ input: "$\\alpha$\\$5", expectedMath: ["\\alpha"], mustContainText: ["$5"] },
		{ input: "费用 $5 见 C:\\temp\\a.txt，按$x$计算", expectedMath: ["x"], mustContainText: ["费用 $5 见 C:\\temp\\a.txt，按", "计算"] },

		// Must remain verbatim plain text / code (no math parsed)
		{ input: "C:\\$Recycle.Bin", expectedMath: [], mustContainText: ["C:\\$Recycle.Bin"] },
		{ input: "清理C:\\$Recycle.Bin", expectedMath: [], mustContainText: ["清理C:\\$Recycle.Bin"] },
		{ input: "C:\\项目\\$cache\\data.txt", expectedMath: [], mustContainText: ["C:\\项目\\$cache\\data.txt"] },
		{ input: "保存到C:\\项目\\$cache\\data.txt", expectedMath: [], mustContainText: ["保存到C:\\项目\\$cache\\data.txt"] },
		{ input: '"C:\\Program Files\\$cache\\data.txt"', expectedMath: [], mustContainText: ["C:\\Program Files\\$cache\\data.txt"] },
		{ input: "'C:\\Program Files\\$cache\\data.txt'", expectedMath: [], mustContainText: ["C:\\Program Files\\$cache\\data.txt"] },
		{ input: "“C:\\Program Files\\$cache\\data.txt”", expectedMath: [], mustContainText: ["“C:\\Program Files\\$cache\\data.txt”"] },
		{ input: "「C:\\Program Files\\$cache\\data.txt」", expectedMath: [], mustContainText: ["「C:\\Program Files\\$cache\\data.txt」"] },
		{ input: "`C:\\Program Files\\$cache\\data.txt`", expectedMath: [], mustContainText: [">C:\\Program Files\\$cache\\data.txt</code>"] },
		{ input: '"\\\\server\\Program Files\\$cache\\data.txt"', expectedMath: [], mustContainText: ["\\\\server\\Program Files\\$cache\\data.txt"] },
		// Conservative per-line rule: once a literal backslash appears on a line, subsequent \$ on the same line keep their backslash.
		{ input: '".\\My Folder\\$cache\\data.txt" 和 \\$OFF', expectedMath: [], mustContainText: [".\\My Folder\\$cache\\data.txt", " 和 \\$OFF"] },
		{ input: '“US\\$5” 与 "Price:\\$5"', expectedMath: [], mustContainText: ["“US$5”", "Price:\\$5"] },
		{ input: "清理 C:\\$Recycle.Bin 和 D:\\dir\\$RECYCLE.BIN\\temp", expectedMath: [], mustContainText: ["C:\\$Recycle.Bin", "D:\\dir\\$RECYCLE.BIN\\temp"] },
		{ input: "**C:\\$Recycle.Bin**", expectedMath: [], mustContainText: ["C:\\$Recycle.Bin</strong>"] },
		{ input: "\\\\server\\c$\\share", expectedMath: [], mustContainText: ["\\\\server\\c$\\share"] },
		{ input: "\\\\server\\$share\\a.txt", expectedMath: [], mustContainText: ["\\\\server\\$share\\a.txt"] },
		{ input: "访问 \\\\server\\IPC$ 目录", expectedMath: [], mustContainText: ["\\\\server\\IPC$"] },
		{ input: "相对路径 .\\$cache\\a.txt 与 ..\\$cache\\b.txt", expectedMath: [], mustContainText: [".\\$cache\\a.txt", "..\\$cache\\b.txt"] },
		{ input: "Price:\\$5 与 US\\$5", expectedMath: [], mustContainText: ["Price:$5 与 US$5"] },
		{ input: "foo\\$bar", expectedMath: [], mustContainText: ["foo\\$bar"] },
		// Strict currency whitelist: only clear amounts with allowed trailing boundaries and no earlier literal backslash unescape.
		{ input: "\\$5。", expectedMath: [], mustContainText: ["$5。"] },
		{ input: "价格 \\$5，", expectedMath: [], mustContainText: ["价格 $5，"] },
		{ input: "\\$1,299.99", expectedMath: [], mustContainText: ["$1,299.99"] },
		{ input: "\\$3k 与 \\$2.5M 与 \\$5万 与 \\$1.2亿", expectedMath: [], mustContainText: ["$3k 与 $2.5M 与 $5万 与 $1.2亿"] },
		{ input: "\\$3kg", expectedMath: [], mustContainText: ["\\$3kg"] },
		{ input: "\\$2026.csv", expectedMath: [], mustContainText: ["\\$2026.csv"] },
		{ input: "\\Program Files\\$2026.csv", expectedMath: [], mustContainText: ["\\Program Files\\$2026.csv"] },
		{ input: "\\Program Files\\$2026", expectedMath: [], mustContainText: ["\\Program Files\\$2026"] },
		{ input: "\\$10-\\$20", expectedMath: [], mustContainText: ["\\$10-\\$20"] },
		{ input: "\\$10 - \\$20", expectedMath: [], mustContainText: ["$10 - $20"] },
		{ input: "\\$5/月", expectedMath: [], mustContainText: ["\\$5/月"] },
		{ input: "\\$2026\\report.txt", expectedMath: [], mustContainText: ["\\$2026\\report.txt"] },
		{ input: "\\$2026/report.txt", expectedMath: [], mustContainText: ["\\$2026/report.txt"] },
		{ input: "\\$2026\\$archive", expectedMath: [], mustContainText: ["\\$2026\\$archive"] },
		{ input: "\\$2026\\$2027", expectedMath: [], mustContainText: ["\\$2026\\$2027"] },
		{ input: "\\$Recycle.Bin\\$5", expectedMath: [], mustContainText: ["\\$Recycle.Bin\\$5"] },
		{ input: "D:\\客户 资料\\$archive\\订单.csv", expectedMath: [], mustContainText: ["D:\\客户 资料\\$archive\\订单.csv"] },
		{ input: '"D:\\2026 项目\\$cache\\data.txt"', expectedMath: [], mustContainText: ["D:\\2026 项目\\$cache\\data.txt"] },
		{ input: "「D:\\我的 文档\\$x」", expectedMath: [], mustContainText: ["「D:\\我的 文档\\$x」"] },
		{ input: "“C:\\a b\\$c”", expectedMath: [], mustContainText: ["“C:\\a b\\$c”"] },
		{ input: "在 C:\\Program Files\\$cache\\data.txt 里找配置", expectedMath: [], mustContainText: ["在 C:\\Program Files\\$cache\\data.txt 里找配置"] },
		{ input: "C:\\Program Files (x86)\\$cache\\data.txt", expectedMath: [], mustContainText: ["C:\\Program Files (x86)\\$cache\\data.txt"] },
		// Conservative strategy: C:\temp already left a literal backslash earlier on this line, so trailing \$5 retains backslash.
		{ input: "C:\\temp，价格\\$5", expectedMath: [], mustContainText: ["C:\\temp，价格\\$5"] },
		{ input: "C:\\temp 价格\\$5", expectedMath: [], mustContainText: ["C:\\temp 价格\\$5"] },
		{ input: "C:\\Users\\a b\\$x 和 US\\$5", expectedMath: [], mustContainText: ["C:\\Users\\a b\\$x 和 US\\$5"] },
		{ input: "C:\\temp\n\\$5", expectedMath: [], mustContainText: ["C:\\temp", "$5"] },
		{ input: "$5", expectedMath: [], mustContainText: ["$5"] },
		{ input: "$5 and $10", expectedMath: [], mustContainText: ["$5 and $10"] },
		{ input: "花了 $5 和 $10", expectedMath: [], mustContainText: ["花了 $5 和 $10"] },
		{ input: "\\$Recycle.Bin", expectedMath: [], mustContainText: ["\\$Recycle.Bin"] },
		{ input: "\\$Work Files\\2026\\notes.txt", expectedMath: [], mustContainText: ["\\$Work Files\\2026\\notes.txt"] },
		{ input: "\\$Recycle.Bin\\desktop.ini", expectedMath: [], mustContainText: ["\\$Recycle.Bin\\desktop.ini"] },
		{ input: "打开 \\$Recycle.Bin\\desktop.ini 看看", expectedMath: [], mustContainText: ["打开 \\$Recycle.Bin\\desktop.ini 看看"] },
		{ input: "\\$Recycle.Bin\\S-1-5-21\\$R1234.txt", expectedMath: [], mustContainText: ["\\$Recycle.Bin\\S-1-5-21\\$R1234.txt"] },
		{ input: "\\$cache/data.txt", expectedMath: [], mustContainText: ["\\$cache/data.txt"] },
		{ input: "\\$OFF", expectedMath: [], mustContainText: ["\\$OFF"] },
		{ input: "价格 \\$5，折扣 \\$OFF", expectedMath: [], mustContainText: ["价格 $5，折扣 \\$OFF"] },
		{ input: "\\$5", expectedMath: [], mustContainText: ["$5"] },
		{ input: "价格\\$5 与 价格：\\$5 与 (\\$5)", expectedMath: [], mustContainText: ["价格$5 与 价格：$5 与 ($5)"] },
		{ input: "折扣码 \\$OFF 与 \\$100", expectedMath: [], mustContainText: ["折扣码 \\$OFF 与 \\$100"] },
		{ input: "**\\$50** 优惠", expectedMath: [], mustContainText: ["$50</strong> 优惠"] },
		{ input: "行内代码 `\\$OFF` 与 `$2+3$` 与 `$\\alpha$`", expectedMath: [], mustContainText: [">\\$OFF</code>", ">$2+3$</code>", ">$\\alpha$</code>"] },
		{ input: "```\n\\$OFF\n$2+3$\n$\\alpha$\n```", expectedMath: [], mustContainText: ["\\$OFF", "$2+3$", "$\\alpha$"] },
	];

	for (const { input, expectedMath, mustContainText } of cases) {
		const mathValues = extractInlineMathValues(input);
		assert.deepEqual(mathValues, expectedMath, `unexpected inline math tokens for ${JSON.stringify(input)}`);
		const { html } = renderMarkdown(input);
		const inlineCount = (html.match(/data-slot="markdown-math-inline"/g) ?? []).length;
		assert.equal(inlineCount, expectedMath.length, `unexpected rendered inline math count for ${JSON.stringify(input)}`);
		for (const snippet of mustContainText) {
			assert.ok(html.includes(snippet), `expected HTML for ${JSON.stringify(input)} to contain ${JSON.stringify(snippet)}`);
		}
	}

	// Whitelist currency \$ unescaping: clear currency amounts unescape to $; filenames, paths, and ambiguous tokens stay verbatim.
	const recycleBin = renderMarkdown("C:\\$Recycle.Bin").html;
	assert.ok(recycleBin.includes("C:\\$Recycle.Bin"), "Windows path C:\\$Recycle.Bin must stay verbatim");
	assert.ok(!recycleBin.includes("C:$Recycle.Bin"), "Windows path C:\\$Recycle.Bin must not strip backslash");
	const bareRootRecycle = renderMarkdown("\\$Recycle.Bin").html;
	assert.ok(bareRootRecycle.includes("\\$Recycle.Bin"), "bare drive-root path \\$Recycle.Bin must stay verbatim");
	const spacedRootPath = renderMarkdown("\\$Work Files\\2026\\notes.txt").html;
	assert.ok(spacedRootPath.includes("\\$Work Files\\2026\\notes.txt"), "spaced drive-root path \\$Work Files\\2026\\notes.txt must stay verbatim");
	const rootCsvFile = renderMarkdown("\\$2026.csv").html;
	assert.ok(rootCsvFile.includes("\\$2026.csv"), "filename \\$2026.csv must stay verbatim");
	const programFilesCsv = renderMarkdown("\\Program Files\\$2026.csv").html;
	assert.ok(programFilesCsv.includes("\\Program Files\\$2026.csv"), "root-relative path \\Program Files\\$2026.csv must stay verbatim");
	const programFilesNoExt = renderMarkdown("\\Program Files\\$2026").html;
	assert.ok(programFilesNoExt.includes("\\Program Files\\$2026"), "earlier backslash in \\Program Files\\$2026 must prevent unescaping");
	const currencyCommaDecimal = renderMarkdown("\\$1,299.99").html;
	assert.ok(currencyCommaDecimal.includes("$1,299.99") && !currencyCommaDecimal.includes("\\$"), "formatted currency \\$1,299.99 must render as $1,299.99");
	const currencyUnitK = renderMarkdown("\\$3k").html;
	assert.ok(currencyUnitK.includes("$3k") && !currencyUnitK.includes("\\$"), "currency with suffix \\$3k must render as $3k");
	const currencyPeriodCjk = renderMarkdown("\\$5。").html;
	assert.ok(currencyPeriodCjk.includes("$5。") && !currencyPeriodCjk.includes("\\$"), "currency followed by CJK period \\$5。 must render as $5。");
	const currencyCommaCjk = renderMarkdown("价格 \\$5，").html;
	assert.ok(currencyCommaCjk.includes("价格 $5，") && !currencyCommaCjk.includes("\\$"), "currency followed by CJK comma 价格 \\$5， must render as 价格 $5，");
	const currencyPerMonth = renderMarkdown("\\$5/月").html;
	assert.ok(currencyPerMonth.includes("\\$5/月"), "whitelist rule preserves backslash in \\$5/月");
	const spacedRange = renderMarkdown("\\$10 - \\$20").html;
	assert.ok(spacedRange.includes("$10 - $20") && !spacedRange.includes("\\$"), "spaced currency range \\$10 - \\$20 must render as $10 - $20");
	const unspacedRange = renderMarkdown("\\$10-\\$20").html;
	assert.ok(unspacedRange.includes("\\$10-\\$20"), "whitelist rule preserves both backslashes in \\$10-\\$20");
	const digitRootPath = renderMarkdown("\\$2026\\report.txt").html;
	assert.ok(digitRootPath.includes("\\$2026\\report.txt"), "digit-led drive-root path \\$2026\\report.txt must stay verbatim");
	const digitSlashPath = renderMarkdown("\\$2026/report.txt").html;
	assert.ok(digitSlashPath.includes("\\$2026/report.txt"), "digit-led slash path \\$2026/report.txt must stay verbatim");
	const digitNestedArchive = renderMarkdown("\\$2026\\$archive").html;
	assert.ok(digitNestedArchive.includes("\\$2026\\$archive"), "digit-led nested path \\$2026\\$archive must stay verbatim");
	const digitNestedDigit = renderMarkdown("\\$2026\\$2027").html;
	assert.ok(digitNestedDigit.includes("\\$2026\\$2027"), "digit-led nested path \\$2026\\$2027 must stay verbatim");
	const rootRelRecycle = renderMarkdown("\\$Recycle.Bin\\desktop.ini").html;
	assert.ok(rootRelRecycle.includes("\\$Recycle.Bin\\desktop.ini"), "drive-root relative path \\$Recycle.Bin\\desktop.ini must stay verbatim");
	const rootRelNested = renderMarkdown("\\$Recycle.Bin\\S-1-5-21\\$R1234.txt").html;
	assert.ok(rootRelNested.includes("\\$Recycle.Bin\\S-1-5-21\\$R1234.txt"), "nested drive-root path with second \\$ must stay verbatim");
	const proseRootRelRecycle = renderMarkdown("打开 \\$Recycle.Bin\\desktop.ini 看看").html;
	assert.ok(proseRootRelRecycle.includes("打开 \\$Recycle.Bin\\desktop.ini 看看"), "drive-root relative path in prose must stay verbatim");
	const priceAndDiscount = renderMarkdown("价格 \\$5，折扣 \\$OFF").html;
	assert.ok(priceAndDiscount.includes("价格 $5，折扣 \\$OFF") && !priceAndDiscount.includes("\\$5"), "currency \\$5 unescapes while non-currency \\$OFF preserves backslash");
	const cjkWinPath = renderMarkdown("C:\\项目\\$cache\\data.txt").html;
	assert.ok(cjkWinPath.includes("C:\\项目\\$cache\\data.txt"), "Windows path with CJK segment must preserve \\$");
	assert.ok(!cjkWinPath.includes("C:\\项目$cache"), "Windows path with CJK segment must not strip backslash");
	const unquotedCjkSpacesPath = renderMarkdown("D:\\客户 资料\\$archive\\订单.csv").html;
	assert.ok(unquotedCjkSpacesPath.includes("D:\\客户 资料\\$archive\\订单.csv"), "unquoted Windows path with CJK+space must preserve \\$");
	assert.ok(!unquotedCjkSpacesPath.includes("资料$archive"), "unquoted Windows path with CJK+space must not strip backslash");
	const quotedSpacesPath = renderMarkdown('"C:\\Program Files\\$cache\\data.txt"').html;
	assert.ok(quotedSpacesPath.includes("C:\\Program Files\\$cache\\data.txt"), "quoted Windows path with spaces must preserve \\$");
	assert.ok(!quotedSpacesPath.includes("Program Files$cache"), "quoted Windows path with spaces must not strip backslash");
	const quotedCjkSpacesPath = renderMarkdown('"D:\\2026 项目\\$cache\\data.txt"').html;
	assert.ok(quotedCjkSpacesPath.includes("D:\\2026 项目\\$cache\\data.txt"), "quoted Windows path with space+CJK must preserve \\$");
	assert.ok(!quotedCjkSpacesPath.includes("2026 项目$cache"), "quoted Windows path with space+CJK must not strip backslash");
	const cornerQuotedCjkSpaces = renderMarkdown("「D:\\我的 文档\\$x」").html;
	assert.ok(cornerQuotedCjkSpaces.includes("「D:\\我的 文档\\$x」") && !cornerQuotedCjkSpaces.includes("文档$x"), "corner-quoted Windows path with space+CJK must preserve \\$");
	const smartQuotedPath = renderMarkdown("“C:\\a b\\$c”").html;
	assert.ok(smartQuotedPath.includes("“C:\\a b\\$c”") && !smartQuotedPath.includes("b$c"), "smart-quoted Windows path must preserve \\$");
	const unquotedSpacesPath = renderMarkdown("在 C:\\Program Files\\$cache\\data.txt 里找配置").html;
	assert.ok(unquotedSpacesPath.includes("在 C:\\Program Files\\$cache\\data.txt 里找配置"), "unquoted Windows path with spaces must preserve \\$");
	assert.ok(!unquotedSpacesPath.includes("Program Files$cache"), "unquoted Windows path with spaces must not strip backslash");
	// Conservative per-line strategy: once a literal backslash appears on a line, subsequent \$ on the same line stay verbatim.
	const pathCommaCjkPrice = renderMarkdown("C:\\temp，价格\\$5").html;
	assert.ok(pathCommaCjkPrice.includes("C:\\temp，价格\\$5"), "conservative per-line rule preserves \\$5 after C:\\temp on the same line");
	const pathSpaceCjkPrice = renderMarkdown("C:\\temp 价格\\$5").html;
	assert.ok(pathSpaceCjkPrice.includes("C:\\temp 价格\\$5"), "conservative per-line rule preserves \\$5 after C:\\temp on the same line");
	const pathNewlineDollar = renderMarkdown("C:\\temp\n\\$5").html;
	assert.ok(pathNewlineDollar.includes("$5") && !pathNewlineDollar.includes("\\$5"), "newline resets per-line backslash state before \\$5");
	const priceAndUs = renderMarkdown("Price:\\$5 US\\$5 foo\\$bar").html;
	assert.ok(priceAndUs.includes("Price:$5 US$5 foo\\$bar"), "Price:\\$5 and US\\$5 unescape while non-currency foo\\$bar stays verbatim");
	const escapedDollarFive = renderMarkdown("\\$5").html;
	assert.ok(escapedDollarFive.includes("$5") && !escapedDollarFive.includes("\\$5"), "line-start \\$5 must render as $5");
	const proseEscaped = renderMarkdown("费用 $5，折扣码 \\$OFF，按$x$计算").html;
	assert.ok(proseEscaped.includes("\\$OFF"), "non-currency \\$OFF preserves backslash to match 79b86b56");
	const inlineCodeEscaped = renderMarkdown("`\\$OFF`").html;
	assert.ok(inlineCodeEscaped.includes("\\$OFF"), "inline code must preserve \\$ verbatim");
	const fencedCodeEscaped = renderMarkdown("```txt\n\\$OFF\n```").html;
	assert.ok(fencedCodeEscaped.includes("\\$OFF"), "fenced code block must preserve \\$ verbatim");

	// Unclosed braces must never throw or degrade to super-linear time.
	for (const malformed of ["$2\\text{未闭合$", "$2\\text{a{b$", "$2\\text{unclosed"]) {
		assert.doesNotThrow(() => parseMarkdown(malformed));
		assert.doesNotThrow(() => renderMarkdown(malformed));
	}
	const makeUnclosed = (repeat) => `$2${"\\a{".repeat(repeat)} 税$`;
	parseMarkdown(makeUnclosed(200));
	const measureUnclosed = (input) => {
		const runs = [];
		for (let i = 0; i < 5; i += 1) {
			const t0 = performance.now();
			parseMarkdown(input);
			runs.push(performance.now() - t0);
		}
		runs.sort((a, b) => a - b);
		return runs[Math.floor(runs.length / 2)];
	};
	// Each chunk is <= MAX_MATH_LENGTH (4096); repeat chunks to test linear scaling on doubling.
	const chunk = makeUnclosed(400) + " ";
	const tSmall = measureUnclosed(chunk.repeat(40));
	const tLarge = measureUnclosed(chunk.repeat(80));
	const ratio = tLarge / Math.max(tSmall, 0.2);
	assert.ok(
		ratio < 3.0 && tLarge < 500,
		`unclosed brace scaling: small=${tSmall.toFixed(2)}ms, large=${tLarge.toFixed(2)}ms, ratio=${ratio.toFixed(2)}x`,
	);
});



