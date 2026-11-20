import { createElement, type ReactNode } from "react";

/**
 * Minimal Markdown renderer for Lavender chat replies.
 *
 * The client has no Markdown dependency (the design keeps the dependency list
 * small), so this renders the subset the Router actually emits: headings,
 * paragraphs, ordered/unordered lists, fenced and inline code, blockquotes,
 * bold/italic emphasis and links. Everything is built from data structures, so
 * no untrusted HTML is ever injected.
 *
 * This module is deliberately a plain `.ts` file (element trees via
 * `createElement`, no JSX) so the parse + render path can be unit-tested under
 * `node --experimental-strip-types` — see `tests/markdown.test.mjs`.
 *
 * TASK-18c: the previous `.tsx` version shared one module-level `/g` regex
 * across recursive `inline()` calls. A recursive call reset the shared
 * `lastIndex` to 0, so the outer loop matched the same token again forever and
 * the WebView ran out of memory on the first `**bold**`/link reply.
 */

export type InlineToken =
	| { type: "text"; value: string }
	| { type: "code"; value: string }
	| { type: "strong"; children: InlineToken[] }
	| { type: "em"; value: string }
	| { type: "link"; href: string; children: InlineToken[] };

export type MarkdownBlock =
	| { type: "code"; value: string }
	| { type: "heading"; level: number; content: InlineToken[] }
	| { type: "list"; ordered: boolean; start: number; items: InlineToken[][] }
	| { type: "quote"; lines: InlineToken[][] }
	| { type: "paragraph"; content: InlineToken[] };

const INLINE_SOURCE =
	"(`[^`\\n]+`|\\*\\*[^*\\n]+\\*\\*|\\*[^*\\n]+\\*|__[^_\\n]+__|_[^_\\n]+_|\\[[^\\]\\n]+\\]\\((?:https?:\\/\\/|\\/)[^)\\s]+\\))";
const LINK = /^\[([^\]\n]+)\]\(([^)\s]+)\)$/;

/** Splits one line/paragraph into inline tokens. */
export function parseInline(source: string): InlineToken[] {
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
		} else if (token.startsWith("**") || token.startsWith("__")) {
			tokens.push({ type: "strong", children: parseInline(token.slice(2, -2)) });
		} else if (token.startsWith("[")) {
			const link = LINK.exec(token);
			if (link) tokens.push({ type: "link", href: link[2], children: parseInline(link[1]) });
			else tokens.push({ type: "text", value: token });
		} else {
			tokens.push({ type: "em", value: token.slice(1, -1) });
		}
		cursor = match.index + token.length;
	}
	if (cursor < source.length) tokens.push({ type: "text", value: source.slice(cursor) });
	return tokens;
}

const isFence = (line: string) => /^\s*```/.test(line);
const isHeading = (line: string) => /^#{1,6}\s+/.test(line);
const isBullet = (line: string) => /^\s*[-*+]\s+/.test(line);
const isOrdered = (line: string) => /^\s*\d+[.)]\s+/.test(line);
const isQuote = (line: string) => /^\s*>\s?/.test(line);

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
			const value: string[] = [];
			i += 1;
			while (i < lines.length && !isFence(lines[i])) { value.push(lines[i]); i += 1; }
			if (i < lines.length) i += 1;
			blocks.push({ type: "code", value: value.join("\n") });
			continue;
		}

		const heading = /^(#{1,6})\s+(.*)$/.exec(line);
		if (heading) {
			blocks.push({ type: "heading", level: heading[1].length, content: parseInline(heading[2]) });
			i += 1;
			continue;
		}

		if (isBullet(line)) {
			const items: InlineToken[][] = [];
			while (i < lines.length && isBullet(lines[i])) {
				items.push(parseInline(lines[i].replace(/^\s*[-*+]\s+/, "")));
				i += 1;
			}
			blocks.push({ type: "list", ordered: false, start: 1, items });
			continue;
		}

		if (isOrdered(line)) {
			const items: InlineToken[][] = [];
			let start = Number.parseInt(/^\s*(\d+)/.exec(line)?.[1] ?? "1", 10);
			if (!Number.isFinite(start)) start = 1;
			while (i < lines.length && isOrdered(lines[i])) {
				items.push(parseInline(lines[i].replace(/^\s*\d+[.)]\s+/, "")));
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
		while (i < lines.length && lines[i].trim() !== "" && !isFence(lines[i]) && !isHeading(lines[i])
			&& !isBullet(lines[i]) && !isOrdered(lines[i]) && !isQuote(lines[i])) {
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

const headingClass = (level: number): string => level <= 2
	? "mt-3 mb-1 text-[15px] font-semibold leading-snug text-ink first:mt-0"
	: "mt-3 mb-1 text-sm font-semibold leading-snug text-ink first:mt-0";

function inlineNodes(tokens: InlineToken[], keyPrefix: string): ReactNode[] {
	return tokens.map((token, index): ReactNode => {
		const key = `${keyPrefix}-${index}`;
		switch (token.type) {
			case "text": return token.value;
			case "code": return createElement("code", { key, className: "rounded bg-foreground/[0.08] px-1 py-0.5 font-mono text-[0.85em] text-ink" }, token.value);
			case "strong": return createElement("strong", { key, className: "font-semibold text-ink" }, inlineNodes(token.children, key));
			case "em": return createElement("em", { key }, token.value);
			case "link": return createElement("a", {
				key, href: token.href, target: "_blank", rel: "noreferrer",
				className: "text-bot underline underline-offset-2 hover:text-ink",
			}, inlineNodes(token.children, key));
		}
	});
}

export function Markdown({ text }: { text: string }) {
	const blocks = parseMarkdown(text);
	return createElement("div", { className: "markdown text-sm leading-[1.7] text-ink" },
		blocks.map((block, index): ReactNode => {
			const key = `b${index}`;
			switch (block.type) {
				case "code":
					return createElement("pre", { key, className: "my-2 overflow-x-auto rounded-md bg-foreground/[0.06] px-3 py-2 text-[0.82em] leading-relaxed" },
						createElement("code", { className: "font-mono whitespace-pre" }, block.value));
				case "heading":
					return createElement("p", { key, className: headingClass(block.level) }, inlineNodes(block.content, key));
				case "list": {
					const items = block.items.map((item, itemIndex) =>
						createElement("li", { key: itemIndex, className: "break-words [overflow-wrap:anywhere] pl-0.5" }, inlineNodes(item, `${key}-${itemIndex}`)));
					return block.ordered
						? createElement("ol", { key, start: block.start, className: "my-1.5 list-decimal space-y-0.5 pl-5 marker:text-dim" }, items)
						: createElement("ul", { key, className: "my-1.5 list-disc space-y-0.5 pl-5 marker:text-dim" }, items);
				}
				case "quote":
					return createElement("blockquote", { key, className: "my-1.5 border-l-2 border-foreground/[0.16] pl-3 text-dim" },
						block.lines.map((entry, entryIndex) => createElement("p", {
							key: entryIndex, className: "whitespace-pre-wrap break-words [overflow-wrap:anywhere]",
						}, inlineNodes(entry, `${key}-${entryIndex}`))));
				case "paragraph":
					return createElement("p", { key, className: "whitespace-pre-wrap break-words [overflow-wrap:anywhere]" }, inlineNodes(block.content, key));
			}
		}));
}
