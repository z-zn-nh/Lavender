import assert from "node:assert/strict";
import fs from "node:fs";
import { registerHooks } from "node:module";
import { test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";
import { splitProseMath } from "../src/proseMath.ts";
import { buildCards, taskName } from "../src/workspaceModel.ts";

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

// Regression guard for TASK-18c: the previous renderer hung forever (unbounded
// node array growth -> WebView "Out of Memory") on the first `**bold**`/link
// reply, and also on a malformed "```js extra" fence line. Every case below
// must finish well under a second.

const BUDGET_MS = 5000;

function renderMarkdown(text) {
	const started = Date.now();
	const html = renderToStaticMarkup(createElement(StreamdownMarkdown, { text }));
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
		"long single line": "普通文本，包含 **重点** 和 [链接](https://example.test/a) 。".repeat(500),
		"many newlines": "\n".repeat(100000),
		"unclosed fence": "```\n" + "console.log('line');\n".repeat(20000),
		"invalid fence info string": "```js extra\n" + "code line\n".repeat(2000) + "```\n",
		"bare fence at EOF": "```",
		"asterisk heavy": ("*a*b".repeat(2000)),
		"deeply nested inline": "**".repeat(40) + "deep" + "**".repeat(40),
		"many pipe rows": "| col1 | col2 |\n".repeat(5000),
		"empty": "",
	};
	for (const [label, text] of Object.entries(cases)) {
		const { elapsed } = assertFast(label, () => renderMarkdown(text));
		assert.ok(elapsed < BUDGET_MS, `${label} took ${elapsed}ms`);
	}
	assert.ok(renderMarkdown("```js extra\nx").html.includes("x"), "malformed fence still renders its body");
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
		"| `StreamdownMarkdown.tsx` | **完成** | 12ms |",
		"| `a \\| b` | *进行中* | 5ms |",
		"",
		"```typescript",
		"const ready: boolean = true;",
		"```",
	].join("\n");

	const { value: { html } } = assertFast("enhanced markdown", () => renderMarkdown(text));
	assert.ok(html.includes("<h2"), "h2 heading renders");
	assert.ok(html.includes("<del"), "strikethrough renders as <del>");
	assert.ok(html.includes('data-slot="separator"'), "horizontal rule renders as Separator");
	assert.ok(html.includes("<table"), "GFM table renders as <table>");
	assert.ok(html.includes("text-align:center") || html.includes('align="center"'), "table center alignment applies");
	assert.ok(html.includes("text-align:right") || html.includes('align="right"'), "table right alignment applies");
	assert.ok(html.includes("a | b"), "escaped pipe inside table cell is unescaped cleanly");
	assert.ok(html.includes('data-slot="code-block"'), "fenced code block renders wrapper");
	assert.ok(html.includes(">typescript<"), "fenced code block displays language badge");
	assert.ok(html.includes('aria-label="Copy"'), "fenced code block exposes copy button");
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
		"unclosed block math": "$$\n" + "x_i + y_i = z_i\n".repeat(1500),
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
	const fenceHtml = renderMarkdown(unclosedBeforeFence).html;
	assert.equal((fenceHtml.match(/data-slot="markdown-math-block"/g) ?? []).length, 0, "unclosed $$ interrupted by fence must not consume code block");
	assert.ok(fenceHtml.includes('data-language="js"') && fenceHtml.includes("const s = "), "code block after unclosed $$ still renders");

	const unclosedAtEofHtml = renderMarkdown("$$\nx_1 + x_2").html;
	assert.equal((unclosedAtEofHtml.match(/data-slot="markdown-math-block"/g) ?? []).length, 0, "unclosed $$ at EOF must fall back to plain text");
});

test("10,000 lines with unclosed $$ blocks parse in linear time (< 50ms)", () => {
	const tenThousandUnclosed = "$$ unclosed_expr\n".repeat(10000);
	const t0 = performance.now();
	const segs = splitProseMath(tenThousandUnclosed);
	const elapsed = performance.now() - t0;
	assert.equal(segs.filter(s => s.type !== "text").length, 0);
	assert.ok(elapsed < 50, `10,000-line unclosed $$ took ${elapsed.toFixed(2)}ms (budget 50ms)`);

	const interleavedWithFences = "$$\nunclosed\n```js\n$$\n```\n".repeat(2000);
	const t1 = performance.now();
	const fencedSegs = splitProseMath(interleavedWithFences);
	const elapsedFenced = performance.now() - t1;
	assert.ok(fencedSegs.length > 0);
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
	splitProseMath("$$x ".repeat(2000));

	const small = "$$x ".repeat(20000); // 80k chars
	const large = "$$x ".repeat(40000); // 160k chars

	const measure = (input) => {
		const runs = [];
		for (let i = 0; i < 5; i += 1) {
			const start = performance.now();
			const segs = splitProseMath(input);
			runs.push(performance.now() - start);
			assert.equal(segs.filter(s => s.type !== "text").length, 0);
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
	splitProseMath(unit.repeat(2000));

	const small = unit.repeat(20000);
	const large = unit.repeat(40000);

	const measure = (input) => {
		const runs = [];
		for (let i = 0; i < 5; i += 1) {
			const start = performance.now();
			const segs = splitProseMath(input);
			runs.push(performance.now() - start);
			assert.ok(segs.length > 0);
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
	const extractProseInlineMathValues = (input) =>
		splitProseMath(input)
			.filter((seg) => seg.type === "math-inline")
			.map((seg) => seg.value);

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
		// Streamdown follows CommonMark \$ unescaping in prose while still shielding $5/$OFF from math
		{ input: "费用 $5，折扣码 \\$OFF，按$x$计算", expectedMath: ["x"], mustContainText: ["费用 $5，折扣码 $OFF，按", "计算"] },
		{ input: "$5 C:\\temp $x$", expectedMath: ["x"], mustContainText: ["$5 C:\\temp "] },
		{ input: "$5 C:\\temp$x$", expectedMath: ["x"], mustContainText: ["$5 C:\\temp"] },
		{ input: "费用 $5 见 C:\\temp\\a.txt，按$x$计算", expectedMath: ["x"], mustContainText: ["费用 $5 见 C:\\temp\\a.txt，按", "计算"] },

		// Must remain verbatim plain text / code (no math parsed)
		{ input: "$5", expectedMath: [], mustContainText: ["$5"] },
		{ input: "$5 and $10", expectedMath: [], mustContainText: ["$5 and $10"] },
		{ input: "花了 $5 和 $10", expectedMath: [], mustContainText: ["花了 $5 和 $10"] },
		{ input: "行内代码 `$2+3$` 与 `$\\alpha$`", expectedMath: [], mustContainText: [">$2+3$</code>", ">$\\alpha$</code>"], isCode: true },
		{ input: "```\n$2+3$\n$\\alpha$\n```", expectedMath: [], mustContainText: ["$2+3$", "$\\alpha$"], isCode: true },
	];

	for (const { input, expectedMath, mustContainText, isCode } of cases) {
		if (!isCode) {
			const mathValues = extractProseInlineMathValues(input);
			assert.deepEqual(mathValues, expectedMath, `unexpected inline math tokens for ${JSON.stringify(input)}`);
		}
		const { html } = renderMarkdown(input);
		const inlineCount = (html.match(/data-slot="markdown-math-inline"/g) ?? []).length;
		assert.equal(inlineCount, expectedMath.length, `unexpected rendered inline math count for ${JSON.stringify(input)}`);
		for (const snippet of mustContainText) {
			assert.ok(html.includes(snippet), `expected HTML for ${JSON.stringify(input)} to contain ${JSON.stringify(snippet)}`);
		}
	}

	// Unclosed braces must never throw or degrade to super-linear time.
	for (const malformed of ["$2\\text{未闭合$", "$2\\text{a{b$", "$2\\text{unclosed"]) {
		assert.doesNotThrow(() => splitProseMath(malformed));
		assert.doesNotThrow(() => renderMarkdown(malformed));
	}
	const makeUnclosed = (repeat) => `$2${"\\a{".repeat(repeat)} 税$`;
	splitProseMath(makeUnclosed(200));
	const measureUnclosed = (input) => {
		const runs = [];
		for (let i = 0; i < 5; i += 1) {
			const t0 = performance.now();
			splitProseMath(input);
			runs.push(performance.now() - t0);
		}
		runs.sort((a, b) => a - b);
		return runs[Math.floor(runs.length / 2)];
	};
	// Each chunk is <= MAX_MATH_LENGTH (4096); repeat chunks above sub-ms timer jitter to test linear scaling on doubling.
	const chunk = makeUnclosed(400) + " ";
	const tSmall = measureUnclosed(chunk.repeat(200));
	const tLarge = measureUnclosed(chunk.repeat(400));
	const ratio = tLarge / Math.max(tSmall, 0.5);
	assert.ok(
		ratio < 3.0 && tLarge < 500,
		`unclosed brace scaling: small=${tSmall.toFixed(2)}ms, large=${tLarge.toFixed(2)}ms, ratio=${ratio.toFixed(2)}x`,
	);
});


