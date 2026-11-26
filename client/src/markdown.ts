import katex from "katex";
import { createElement, useEffect, useRef, useState, type ReactNode } from "react";

/**
 * Markdown renderer for Lavender chat replies.
 *
 * The client has no external Markdown dependency (keeping the dependency list
 * small), so this renders the full chat subset: headings, paragraphs,
 * ordered/unordered/task lists, fenced code blocks with language badge & copy
 * action, inline code, GFM tables, horizontal rules, blockquotes, bold/italic/
 * strikethrough emphasis, inline & block LaTeX formulas (via KaTeX), and safe
 * links. Everything is built from data structures via `createElement`, except
 * local KaTeX output (rendered strictly with `trust: false`).
 *
 * This module is deliberately a plain `.ts` file (element trees via
 * `createElement`, no JSX) so the parse + render path can be unit-tested under
 * `node --experimental-strip-types` — see `tests/markdown.test.mjs` and
 * `tests/chatPolish.test.mjs`.
 *
 * TASK-18c: `parseInline` creates a fresh local `/g` regex per call and bounds
 * recursion depth, guaranteeing linear-time termination even on pathological
 * inputs.
 */

export type TableAlign = "left" | "center" | "right";

export type InlineToken =
	| { type: "text"; value: string }
	| { type: "code"; value: string }
	| { type: "math"; value: string }
	| { type: "strong"; children: InlineToken[] }
	| { type: "em"; children: InlineToken[] }
	| { type: "del"; children: InlineToken[] }
	| { type: "link"; href: string; children: InlineToken[] };

export interface MarkdownListItem {
	content: InlineToken[];
	checked?: boolean;
}

export type MarkdownBlock =
	| { type: "code"; lang?: string; value: string }
	| { type: "math"; value: string }
	| { type: "heading"; level: number; content: InlineToken[] }
	| { type: "hr" }
	| { type: "list"; ordered: boolean; start: number; items: MarkdownListItem[] }
	| { type: "quote"; lines: InlineToken[][] }
	| { type: "table"; headers: InlineToken[][]; alignments: TableAlign[]; rows: InlineToken[][][] }
	| { type: "paragraph"; content: InlineToken[] };

const MAX_INLINE_DEPTH = 6;
const MAX_MATH_LENGTH = 4096;
const INLINE_SOURCE =
	"(" +
	"`[^`\\n]+`" +
	"|(?<!\\\\)\\$\\$(?=\\S)(?:\\\\[^\\n]|[^$\\\\\\n]|\\$(?!\\$))+?(?<=\\S)\\$\\$" +
	"|(?<![\\\\$])\\$(?=\\S)(?!\\$)(?:\\\\[^\\n]|[^$\\\\\\n])+?(?<=\\S)\\$(?!\\$|\\d)" +
	"|\\*\\*[^*\\n]+\\*\\*" +
	"|__[^_\\n]+__" +
	"|~~[^~\\n]+~~" +
	"|\\*[^*\\n]+\\*" +
	"|(?<![A-Za-z0-9_])_[^_\\n]+_(?![A-Za-z0-9_])" +
	"|\\[[^\\]\\n]+\\]\\((?:https?:\\/\\/|\\/)[^)\\s]+\\)" +
	")";
const LINK = /^\[([^\]\n]+)\]\(([^)\s]+)\)$/;

/** Splits one line/paragraph into inline tokens. */
export function parseInline(source: string, depth = 0): InlineToken[] {
	if (depth >= MAX_INLINE_DEPTH) {
		return source ? [{ type: "text", value: source }] : [];
	}
	const tokens: InlineToken[] = [];
	// A fresh, local regex per call. A shared `/g` regex would have its
	// `lastIndex` clobbered by the recursive calls below, restarting the loop
	// from 0 and never terminating.
	const pattern = new RegExp(INLINE_SOURCE, "g");
	let cursor = 0;
	for (let match = pattern.exec(source); match !== null; match = pattern.exec(source)) {
		if (match.index > cursor) tokens.push({ type: "text", value: source.slice(cursor, match.index) });
		const token = match[0];
		if (token.startsWith("`")) {
			tokens.push({ type: "code", value: token.slice(1, -1) });
		} else if (token.startsWith("$$") && token.endsWith("$$") && token.length > 4) {
			tokens.push({ type: "math", value: token.slice(2, -2).trim() });
		} else if (token.startsWith("$") && token.endsWith("$") && token.length > 2) {
			tokens.push({ type: "math", value: token.slice(1, -1) });
		} else if (token.startsWith("**") || token.startsWith("__")) {
			tokens.push({ type: "strong", children: parseInline(token.slice(2, -2), depth + 1) });
		} else if (token.startsWith("~~")) {
			tokens.push({ type: "del", children: parseInline(token.slice(2, -2), depth + 1) });
		} else if (token.startsWith("[")) {
			const link = LINK.exec(token);
			if (link) tokens.push({ type: "link", href: link[2], children: parseInline(link[1], depth + 1) });
			else tokens.push({ type: "text", value: token });
		} else {
			tokens.push({ type: "em", children: parseInline(token.slice(1, -1), depth + 1) });
		}
		cursor = match.index + token.length;
	}
	if (cursor < source.length) tokens.push({ type: "text", value: source.slice(cursor) });
	return tokens;
}

const isFence = (line: string) => /^\s*```/.test(line);
const isBlockMathStart = (line: string) => {
	const trimmed = line.trim();
	if (!trimmed.startsWith("$$")) return false;
	const afterOpen = trimmed.slice(2);
	if (!afterOpen.includes("$$")) return true;
	return afterOpen.endsWith("$$") && !afterOpen.slice(0, -2).includes("$$");
};
const isRule = (line: string) => /^\s{0,3}(?:([-*_])(?:\s*\1){2,})\s*$/.test(line);
const isHeading = (line: string) => /^#{1,6}\s+/.test(line);
const isBullet = (line: string) => /^\s*[-*+]\s+/.test(line);
const isOrdered = (line: string) => /^\s*\d+[.)]\s+/.test(line);
const isQuote = (line: string) => /^\s*>\s?/.test(line);

function splitTableCells(line: string): string[] | null {
	if (!line.includes("|")) return null;
	let trimmed = line.trim();
	if (!trimmed) return null;
	if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
	if (trimmed.endsWith("|") && !trimmed.endsWith("\\|")) trimmed = trimmed.slice(0, -1);

	const cells: string[] = [];
	let current = "";
	let inCode = false;
	for (let i = 0; i < trimmed.length; i += 1) {
		const ch = trimmed[i];
		if (ch === "\\" && i + 1 < trimmed.length && trimmed[i + 1] === "|") {
			current += "|";
			i += 1;
			continue;
		}
		if (ch === "`") {
			inCode = !inCode;
			current += ch;
			continue;
		}
		if (ch === "|" && !inCode) {
			cells.push(current.trim());
			current = "";
			continue;
		}
		current += ch;
	}
	cells.push(current.trim());
	return cells.length > 0 ? cells : null;
}

function parseTableAlignments(line: string): TableAlign[] | null {
	const cells = splitTableCells(line);
	if (!cells || cells.length === 0) return null;
	const alignments: TableAlign[] = [];
	for (const cell of cells) {
		if (!/^:?-+:?$/.test(cell)) return null;
		const left = cell.startsWith(":");
		const right = cell.endsWith(":");
		if (left && right) alignments.push("center");
		else if (right) alignments.push("right");
		else alignments.push("left");
	}
	return alignments;
}

function isTableStart(lines: string[], i: number): boolean {
	if (i + 1 >= lines.length) return false;
	if (!lines[i].includes("|") || !lines[i + 1].includes("|")) return false;
	const headers = splitTableCells(lines[i]);
	const alignments = parseTableAlignments(lines[i + 1]);
	return Boolean(headers && alignments && headers.length === alignments.length && alignments.length >= 1);
}

/** Parses a whole reply into block tokens. Always advances; never loops. */
export function parseMarkdown(text: string): MarkdownBlock[] {
	const lines = text.replace(/\r\n?/g, "\n").split("\n");
	const blocks: MarkdownBlock[] = [];
	let i = 0;

	while (i < lines.length) {
		const line = lines[i];
		if (line.trim() === "") { i += 1; continue; }

		// Every ```-prefixed line opens a fence, whatever trails it. The old
		// strict info-string regex let "```js extra" fall through every branch
		// while still guarding the paragraph loop, so `i` never advanced.
		if (isFence(line)) {
			const langMatch = /^\s*```([^\s`]*)/.exec(line);
			const lang = langMatch?.[1]?.trim() || undefined;
			const value: string[] = [];
			i += 1;
			while (i < lines.length && !isFence(lines[i])) { value.push(lines[i]); i += 1; }
			if (i < lines.length) i += 1;
			blocks.push({ type: "code", lang, value: value.join("\n") });
			continue;
		}

		if (isBlockMathStart(line)) {
			const trimmed = line.trim();
			const afterOpen = trimmed.slice(2);
			if (afterOpen.endsWith("$$") && afterOpen.length >= 2 && !afterOpen.slice(0, -2).includes("$$")) {
				blocks.push({ type: "math", value: afterOpen.slice(0, -2).trim() });
				i += 1;
				continue;
			}
			const mathLines: string[] = [];
			if (afterOpen.trim() !== "") mathLines.push(afterOpen);
			i += 1;
			while (i < lines.length) {
				const currentTrimmed = lines[i].trim();
				if (currentTrimmed.endsWith("$$")) {
					const beforeClose = currentTrimmed.slice(0, -2).trim();
					if (beforeClose !== "") mathLines.push(beforeClose);
					i += 1;
					break;
				}
				mathLines.push(lines[i]);
				i += 1;
			}
			blocks.push({ type: "math", value: mathLines.join("\n").trim() });
			continue;
		}

		const heading = /^(#{1,6})\s+(.*)$/.exec(line);
		if (heading) {
			blocks.push({ type: "heading", level: heading[1].length, content: parseInline(heading[2]) });
			i += 1;
			continue;
		}

		if (isRule(line)) {
			blocks.push({ type: "hr" });
			i += 1;
			continue;
		}

		if (isTableStart(lines, i)) {
			const headerRaw = splitTableCells(lines[i]) ?? [];
			const alignments = parseTableAlignments(lines[i + 1]) ?? [];
			const headers = headerRaw.map(cell => parseInline(cell));
			i += 2;
			const rows: InlineToken[][][] = [];
			while (
				i < lines.length
				&& lines[i].trim() !== ""
				&& !isFence(lines[i])
				&& !isBlockMathStart(lines[i])
				&& !isHeading(lines[i])
				&& !isQuote(lines[i])
				&& !isRule(lines[i])
				&& lines[i].includes("|")
			) {
				const rawCells = splitTableCells(lines[i]);
				if (!rawCells) break;
				const row: InlineToken[][] = [];
				for (let col = 0; col < alignments.length; col += 1) {
					row.push(parseInline(rawCells[col] ?? ""));
				}
				rows.push(row);
				i += 1;
			}
			blocks.push({ type: "table", headers, alignments, rows });
			continue;
		}

		if (isBullet(line)) {
			const items: MarkdownListItem[] = [];
			while (i < lines.length && isBullet(lines[i]) && !isRule(lines[i])) {
				const task = /^\s*[-*+]\s+\[([ xX])\]\s+(.*)$/.exec(lines[i]);
				if (task) {
					items.push({
						checked: task[1].toLowerCase() === "x",
						content: parseInline(task[2]),
					});
				} else {
					items.push({
						content: parseInline(lines[i].replace(/^\s*[-*+]\s+/, "")),
					});
				}
				i += 1;
			}
			blocks.push({ type: "list", ordered: false, start: 1, items });
			continue;
		}

		if (isOrdered(line)) {
			const items: MarkdownListItem[] = [];
			let start = Number.parseInt(/^\s*(\d+)/.exec(line)?.[1] ?? "1", 10);
			if (!Number.isFinite(start)) start = 1;
			while (i < lines.length && isOrdered(lines[i])) {
				items.push({
					content: parseInline(lines[i].replace(/^\s*\d+[.)]\s+/, "")),
				});
				i += 1;
			}
			blocks.push({ type: "list", ordered: true, start, items });
			continue;
		}

		if (isQuote(line)) {
			const quoteLines: InlineToken[][] = [];
			while (i < lines.length && isQuote(lines[i])) {
				quoteLines.push(parseInline(lines[i].replace(/^\s*>\s?/, "")));
				i += 1;
			}
			blocks.push({ type: "quote", lines: quoteLines });
			continue;
		}

		const paragraph: string[] = [];
		while (
			i < lines.length
			&& lines[i].trim() !== ""
			&& !isFence(lines[i])
			&& !isBlockMathStart(lines[i])
			&& !isHeading(lines[i])
			&& !isRule(lines[i])
			&& !isTableStart(lines, i)
			&& !isBullet(lines[i])
			&& !isOrdered(lines[i])
			&& !isQuote(lines[i])
		) {
			paragraph.push(lines[i]);
			i += 1;
		}
		// Belt and braces: guarantee forward progress even if a future block
		// predicate ever disagrees with this guard.
		if (paragraph.length === 0) { paragraph.push(line); i += 1; }
		blocks.push({ type: "paragraph", content: parseInline(paragraph.join("\n")) });
	}

	return blocks;
}

const headingClass = (level: number): string => {
	if (level === 1) return "mt-3.5 mb-1.5 text-base font-semibold leading-snug text-ink first:mt-0";
	if (level === 2) return "mt-3 mb-1 text-[15px] font-semibold leading-snug text-ink first:mt-0";
	return "mt-2.5 mb-1 text-sm font-semibold leading-snug text-ink first:mt-0";
};

const headingTag = (level: number): "h1" | "h2" | "h3" | "h4" => {
	if (level === 1) return "h1";
	if (level === 2) return "h2";
	if (level === 3) return "h3";
	return "h4";
};

const alignClass = (align: TableAlign): string => {
	if (align === "center") return "text-center";
	if (align === "right") return "text-right";
	return "text-left";
};

async function copyTextSafe(value: string): Promise<boolean> {
	if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
		try {
			await navigator.clipboard.writeText(value);
			return true;
		} catch {
			// Fall back to execCommand below for restricted webviews.
		}
	}
	if (typeof document !== "undefined") {
		try {
			const textarea = document.createElement("textarea");
			textarea.value = value;
			textarea.setAttribute("readonly", "");
			textarea.style.position = "fixed";
			textarea.style.opacity = "0";
			document.body.appendChild(textarea);
			textarea.select();
			const ok = document.execCommand("copy");
			document.body.removeChild(textarea);
			return ok;
		} catch {
			return false;
		}
	}
	return false;
}

function CodeBlockView({ lang, value }: { lang?: string; value: string }) {
	const [copied, setCopied] = useState(false);
	const timerRef = useRef<number | null>(null);

	useEffect(() => {
		return () => {
			if (timerRef.current !== null && typeof window !== "undefined") {
				window.clearTimeout(timerRef.current);
			}
		};
	}, []);

	function handleCopy() {
		void copyTextSafe(value).then(ok => {
			if (!ok) return;
			setCopied(true);
			if (typeof window !== "undefined") {
				if (timerRef.current !== null) window.clearTimeout(timerRef.current);
				timerRef.current = window.setTimeout(() => {
					setCopied(false);
					timerRef.current = null;
				}, 1600);
			}
		});
	}

	return createElement(
		"div",
		{
			"data-slot": "markdown-code-block",
			className: "my-2 overflow-hidden rounded-lg border border-border bg-[var(--surface-code)]",
		},
		createElement(
			"div",
			{
				className:
					"flex items-center justify-between gap-2 border-b border-border/70 bg-[var(--surface-code-deep)] px-3 py-1 text-[11px] text-dim",
			},
			createElement("span", { className: "font-mono lowercase tracking-wide" }, lang || "code"),
			createElement(
				"button",
				{
					type: "button",
					onClick: handleCopy,
					"aria-label": copied ? "已复制代码" : "复制代码",
					className:
						"rounded px-1.5 py-0.5 text-[11px] font-medium text-dim transition-colors hover:bg-accent hover:text-ink",
				},
				copied ? "已复制" : "复制",
			),
		),
		createElement(
			"pre",
			{ className: "overflow-x-auto px-3 py-2.5 text-[0.82em] leading-relaxed" },
			createElement("code", { className: "font-mono whitespace-pre text-ink" }, value),
		),
	);
}

function TaskCheckIcon({ checked }: { checked: boolean }) {
	return createElement(
		"span",
		{
			"aria-hidden": "true",
			className: checked
				? "mt-[4px] inline-flex size-3.5 shrink-0 items-center justify-center rounded-[4px] border border-primary bg-primary text-primary-foreground"
				: "mt-[4px] inline-flex size-3.5 shrink-0 items-center justify-center rounded-[4px] border border-input bg-background/60",
		},
		checked
			? createElement(
					"svg",
					{ viewBox: "0 0 12 12", className: "size-2.5", fill: "none", stroke: "currentColor", strokeWidth: 2 },
					createElement("path", { d: "M2.5 6.2L5 8.7L9.5 3.5", strokeLinecap: "round", strokeLinejoin: "round" }),
				)
			: null,
	);
}

function renderMathHtml(expr: string, displayMode: boolean): string | null {
	const trimmed = expr.trim();
	if (!trimmed || trimmed.length > MAX_MATH_LENGTH) return null;
	try {
		return katex.renderToString(trimmed, {
			displayMode,
			throwOnError: false,
			strict: false,
			trust: false,
			output: "htmlAndMathml",
			maxSize: 500,
			maxExpand: 200,
		});
	} catch {
		return null;
	}
}

function inlineNodes(tokens: InlineToken[], keyPrefix: string): ReactNode[] {
	return tokens.map((token, index): ReactNode => {
		const key = `${keyPrefix}-${index}`;
		switch (token.type) {
			case "text": return token.value;
			case "code": return createElement(
				"code",
				{
					key,
					className: "rounded bg-[var(--inline-code)] px-1.5 py-0.5 font-mono text-[0.85em] text-ink",
				},
				token.value,
			);
			case "math": {
				const html = renderMathHtml(token.value, false);
				if (!html) {
					return createElement("code", {
						key,
						"data-slot": "markdown-math-inline",
						className: "rounded bg-[var(--inline-code)] px-1.5 py-0.5 font-mono text-[0.85em] text-ink",
					}, `$${token.value}$`);
				}
				return createElement("span", {
					key,
					"data-slot": "markdown-math-inline",
					className: "text-ink align-baseline",
					dangerouslySetInnerHTML: { __html: html },
				});
			}
			case "strong": return createElement("strong", { key, className: "font-semibold text-ink" }, inlineNodes(token.children, key));
			case "em": return createElement("em", { key }, inlineNodes(token.children, key));
			case "del": return createElement("del", { key, className: "text-dim line-through" }, inlineNodes(token.children, key));
			case "link": return createElement("a", {
				key, href: token.href, target: "_blank", rel: "noreferrer",
				className: "text-link underline decoration-link/40 underline-offset-2 transition-colors hover:decoration-link",
			}, inlineNodes(token.children, key));
		}
	});
}

export function Markdown({ text }: { text: string }) {
	const blocks = parseMarkdown(text);
	return createElement("div", { className: "markdown min-w-0 space-y-1.5 text-sm leading-[1.7] text-ink" },
		blocks.map((block, index): ReactNode => {
			const key = `b${index}`;
			switch (block.type) {
				case "code":
					return createElement(CodeBlockView, { key, lang: block.lang, value: block.value });
				case "math": {
					const html = renderMathHtml(block.value, true);
					if (!html) {
						return createElement("pre", {
							key,
							"data-slot": "markdown-math-block",
							className: "my-2 max-w-full overflow-x-auto rounded-lg border border-border bg-[var(--surface-code)] px-3 py-2 font-mono text-[0.82em] text-ink",
						}, block.value);
					}
					return createElement("div", {
						key,
						"data-slot": "markdown-math-block",
						className: "my-2 max-w-full overflow-x-auto py-1 text-center text-ink",
						dangerouslySetInnerHTML: { __html: html },
					});
				}
				case "heading":
					return createElement(headingTag(block.level), { key, className: headingClass(block.level) }, inlineNodes(block.content, key));
				case "hr":
					return createElement("hr", { key, className: "my-3 border-0 border-t border-border" });
				case "table":
					return createElement(
						"div",
						{
							key,
							"data-slot": "markdown-table",
							className: "my-2 max-w-full overflow-x-auto rounded-lg border border-border",
						},
						createElement(
							"table",
							{ className: "w-full border-collapse text-[13px] leading-snug" },
							createElement(
								"thead",
								{ className: "border-b border-border bg-[var(--surface-subtle)]" },
								createElement(
									"tr",
									null,
									block.headers.map((cell, colIndex) =>
										createElement(
											"th",
											{
												key: colIndex,
												className: `px-3 py-1.5 font-medium text-ink ${alignClass(block.alignments[colIndex] ?? "left")}`,
											},
											inlineNodes(cell, `${key}-h-${colIndex}`),
										),
									),
								),
							),
							block.rows.length > 0
								? createElement(
										"tbody",
										{ className: "divide-y divide-border/60" },
										block.rows.map((row, rowIndex) =>
											createElement(
												"tr",
												{ key: rowIndex, className: "transition-colors hover:bg-[var(--surface-subtle)]" },
												row.map((cell, colIndex) =>
													createElement(
														"td",
														{
															key: colIndex,
															className: `px-3 py-1.5 align-top text-ink/90 ${alignClass(block.alignments[colIndex] ?? "left")}`,
														},
														inlineNodes(cell, `${key}-r${rowIndex}-c${colIndex}`),
													),
												),
											),
										),
									)
								: null,
						),
					);
				case "list": {
					const hasTasks = !block.ordered && block.items.some(item => item.checked !== undefined);
					const items = block.items.map((item, itemIndex) => {
						const body = inlineNodes(item.content, `${key}-${itemIndex}`);
						if (item.checked !== undefined) {
							return createElement(
								"li",
								{
									key: itemIndex,
									className: "flex list-none items-start gap-2 break-words [overflow-wrap:anywhere] pl-0.5",
								},
								createElement(TaskCheckIcon, { checked: item.checked }),
								createElement(
									"span",
									{ className: item.checked ? "min-w-0 flex-1 text-dim line-through" : "min-w-0 flex-1" },
									body,
								),
							);
						}
						return createElement(
							"li",
							{ key: itemIndex, className: "break-words [overflow-wrap:anywhere] pl-0.5" },
							body,
						);
					});
					return block.ordered
						? createElement("ol", { key, start: block.start, className: "my-1.5 list-decimal space-y-1 pl-5 marker:text-marker" }, items)
						: createElement(
								"ul",
								{
									key,
									className: hasTasks
										? "my-1.5 space-y-1 pl-1"
										: "my-1.5 list-disc space-y-1 pl-5 marker:text-marker",
								},
								items,
							);
				}
				case "quote":
					return createElement("blockquote", { key, className: "my-2 border-l-2 border-marker/50 pl-3 text-dim" },
						block.lines.map((entry, entryIndex) => createElement("p", {
							key: entryIndex, className: "whitespace-pre-wrap break-words [overflow-wrap:anywhere]",
						}, inlineNodes(entry, `${key}-${entryIndex}`))));
				case "paragraph":
					return createElement("p", { key, className: "whitespace-pre-wrap break-words [overflow-wrap:anywhere]" }, inlineNodes(block.content, key));
			}
		}));
}
