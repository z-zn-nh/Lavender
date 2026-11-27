import katex from "katex";
import { createElement, Fragment, useEffect, useRef, useState, type ReactNode } from "react";
import { splitTaskMentions } from "./chatMentions.ts";

export const MENTION_CHIP_CLASS =
	"mx-0.5 inline-flex items-center rounded-md bg-[var(--selection-bg)] px-1.5 py-0.5 text-[13px] font-medium text-foreground ring-1 ring-primary/20";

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
const LINK_RE = /^\[([^\]\n]+)\]\(((?:https?:\/\/|\/)[^)\s]+)\)/;

interface CodeSpan {
	start: number;
	end: number;
	value: string;
}

function findCodeSpans(source: string): CodeSpan[] {
	if (!source.includes("`")) return [];
	const runs: Array<{ start: number; len: number }> = [];
	const byLen = new Map<number, number[]>();
	let i = 0;
	while (i < source.length) {
		if (source[i] !== "`") {
			i += 1;
			continue;
		}
		let tickLen = 1;
		while (i + tickLen < source.length && source[i + tickLen] === "`") {
			tickLen += 1;
		}
		const runIdx = runs.length;
		runs.push({ start: i, len: tickLen });
		let list = byLen.get(tickLen);
		if (!list) {
			list = [];
			byLen.set(tickLen, list);
		}
		list.push(runIdx);
		i += tickLen;
	}

	const spans: CodeSpan[] = [];
	const nextPtr = new Map<number, number>();
	let r = 0;
	while (r < runs.length) {
		const open = runs[r];
		const list = byLen.get(open.len)!;
		let ptr = nextPtr.get(open.len) ?? 0;
		while (ptr < list.length && list[ptr] <= r) {
			ptr += 1;
		}
		nextPtr.set(open.len, ptr);
		if (ptr >= list.length) {
			r += 1;
			continue;
		}
		const close = runs[list[ptr]];
		const matchedEnd = close.start + close.len;
		let value = source.slice(open.start + open.len, close.start);
		if (value.length >= 2 && value.startsWith(" ") && value.endsWith(" ") && /[^ ]/.test(value)) {
			value = value.slice(1, -1);
		}
		spans.push({ start: open.start, end: matchedEnd, value });
		r = list[ptr] + 1;
	}
	return spans;
}

const CJK_OR_FULLWIDTH_RE = /[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef，。、；：！？（）【】《》]/;
const PROSE_WORD_PAIR_RE = /\b[A-Za-z]{2,}(?:_[A-Za-z0-9]+)*\s+[A-Za-z]{2,}/;
const TRAILING_WORD_RE = /[A-Za-z]{2}$/;
const TRAILING_PROSE_PUNCT_RE = /[,;:?]$/;
const EXPLICIT_TEX_RE = /\\(?:[A-Za-z]+|\\(?!$)|[{},;:!|%&#_ ])/;
const WINDOWS_PATH_STOP_RE = /[\s`*{}\[\]<>"'，。、；：！？（）【】《》]/;

interface TextSpan {
	start: number;
	end: number;
}

function isAsciiLetter(ch: string): boolean {
	const code = ch.charCodeAt(0);
	return (code >= 65 && code <= 90) || (code >= 97 && code <= 122);
}

function isPathBoundaryBlocked(ch: string | undefined, blockDot = false): boolean {
	if (!ch) return false;
	if (ch === "\\" || ch === "_") return true;
	if (blockDot && ch === ".") return true;
	const code = ch.charCodeAt(0);
	return (
		(code >= 48 && code <= 57) ||
		(code >= 65 && code <= 90) ||
		(code >= 97 && code <= 122)
	);
}

function isUncHostChar(ch: string): boolean {
	if (ch === "." || ch === "_" || ch === "-") return true;
	const code = ch.charCodeAt(0);
	return (
		(code >= 48 && code <= 57) ||
		(code >= 65 && code <= 90) ||
		(code >= 97 && code <= 122)
	);
}

function hasRawCjkOutsideBraces(text: string): boolean {
	let depth = 0;
	for (let i = 0; i < text.length; i += 1) {
		const ch = text[i];
		if (ch === "\\" && i + 1 < text.length) {
			const next = text[i + 1];
			if (next === "{") {
				depth += 1;
				i += 1;
				continue;
			}
			if (next === "}") {
				if (depth > 0) depth -= 1;
				i += 1;
				continue;
			}
			if (next === "\\") {
				i += 1;
				continue;
			}
		}
		if (ch === "{") {
			depth += 1;
			continue;
		}
		if (ch === "}") {
			if (depth > 0) depth -= 1;
			continue;
		}
		if (depth === 0 && CJK_OR_FULLWIDTH_RE.test(ch)) {
			return true;
		}
	}
	return false;
}

/**
 * Finds Windows filesystem paths (`C:\...`, `\\server\share\...`, `.\...`, `..\...`)
 * outside code spans in linear time. Allows `$` starting a path component (preceded by a
 * single `\`, e.g. `C:\$Recycle.Bin`) or ending a path component (followed by `\` or path
 * end, e.g. `\\server\c$\share` and `\\server\IPC$`) only when it does not form a closed
 * `$...$` inline formula (so `C:\temp$\alpha$目录` and `C:\temp$x$` still render math).
 */
function findWindowsPathSpans(
	source: string,
	codeSpans: CodeSpan[],
	checkInlineMath = true,
): TextSpan[] {
	if (!source.includes("\\")) return [];
	const spans: TextSpan[] = [];
	const rawDollars =
		checkInlineMath && source.includes("$") ? indexDollarRuns(source, codeSpans) : null;
	let rawDollarIdx = 0;
	let codeIdx = 0;
	let i = 0;

	const startsClosedInlineMathAt = (idx: number, limit: number): boolean => {
		if (!rawDollars) return false;
		const { runs, nextDouble } = rawDollars;
		while (rawDollarIdx < runs.length && runs[rawDollarIdx].start + runs[rawDollarIdx].len <= idx) {
			rawDollarIdx += 1;
		}
		const run = rawDollarIdx < runs.length ? runs[rawDollarIdx] : null;
		if (!run || run.start !== idx) return false;

		if (run.len === 2) {
			const openEnd = idx + 2;
			if (openEnd >= limit) return false;
			const firstChar = source[openEnd];
			if (!firstChar || firstChar === "$" || /\s/.test(firstChar)) return false;
			const closeIdx = nextDouble[rawDollarIdx];
			if (closeIdx === -1) return false;
			const k = runs[closeIdx].start;
			return k > openEnd && k < limit && !/\s/.test(source[k - 1]) && k - openEnd <= MAX_MATH_LENGTH;
		}

		if (run.len === 1) {
			const openEnd = idx + 1;
			if (openEnd >= limit) return false;
			const firstChar = source[openEnd];
			if (!firstChar || firstChar === "$" || /\s/.test(firstChar)) return false;
			const closeRun = rawDollarIdx + 1 < runs.length ? runs[rawDollarIdx + 1] : null;
			if (!closeRun || closeRun.segId !== run.segId || closeRun.len !== 1) return false;
			const k = closeRun.start;
			if (k <= openEnd || k >= limit || k - openEnd > MAX_MATH_LENGTH) return false;
			if (/\s/.test(source[k - 1])) return false;
			const afterClose = source[k + 1] ?? "";
			if (afterClose === "$" || /\d/.test(afterClose) || afterClose === "\\") return false;
			const inner = source.slice(openEnd, k);
			if (hasRawCjkOutsideBraces(inner)) return false;
			if (inner.includes("\\") && stripWindowsPaths(inner).hadPath) return false;
			if (TRAILING_PROSE_PUNCT_RE.test(inner) && /[A-Za-z\\]/.test(afterClose)) return false;
			if (isCurrencyAmountOpening(inner, afterClose)) return false;
			return true;
		}

		return false;
	};

	const isBodyChar = (idx: number, limit: number): boolean => {
		if (idx >= limit) return false;
		const ch = source[idx];
		if (ch === "$") {
			// Component starting with `$` after a single `\` (e.g. `C:\$Recycle.Bin`):
			// single `\` escapes `$` in Markdown, so it cannot open inline math.
			if (idx > 0 && source[idx - 1] === "\\" && (idx < 2 || source[idx - 2] !== "\\")) {
				return true;
			}
			// Component ending with `$` (e.g. `\\server\c$\share`, `\\server\IPC$`):
			// only treat as part of the path when followed by `\` or path end AND not
			// opening a closed `$...$` formula (e.g. `C:\temp$\alpha$目录`).
			const nextIsSepOrEnd =
				idx + 1 >= limit ||
				source[idx + 1] === "\\" ||
				WINDOWS_PATH_STOP_RE.test(source[idx + 1]);
			if (!nextIsSepOrEnd) return false;
			if (startsClosedInlineMathAt(idx, limit)) return false;
			return true;
		}
		return !WINDOWS_PATH_STOP_RE.test(ch);
	};

	while (i < source.length) {
		while (codeIdx < codeSpans.length && codeSpans[codeIdx].end <= i) {
			codeIdx += 1;
		}
		const nextCode = codeIdx < codeSpans.length ? codeSpans[codeIdx] : null;
		if (nextCode && i >= nextCode.start) {
			i = nextCode.end;
			continue;
		}
		const limit = nextCode ? nextCode.start : source.length;
		const ch = source[i];
		let bodyStart = -1;

		if (
			isAsciiLetter(ch) &&
			i + 2 < limit &&
			source[i + 1] === ":" &&
			source[i + 2] === "\\" &&
			!isPathBoundaryBlocked(i > 0 ? source[i - 1] : undefined)
		) {
			bodyStart = i + 3;
		} else if (
			ch === "\\" &&
			i + 1 < limit &&
			source[i + 1] === "\\" &&
			!isPathBoundaryBlocked(i > 0 ? source[i - 1] : undefined)
		) {
			let hostEnd = i + 2;
			while (hostEnd < limit && isUncHostChar(source[hostEnd])) {
				hostEnd += 1;
			}
			if (
				hostEnd > i + 2 &&
				hostEnd < limit &&
				source[hostEnd] === "\\" &&
				isBodyChar(hostEnd + 1, limit)
			) {
				bodyStart = hostEnd + 1;
			} else {
				i = hostEnd > i + 2 ? hostEnd : i + 2;
				continue;
			}
		} else if (ch === "." && !isPathBoundaryBlocked(i > 0 ? source[i - 1] : undefined, true)) {
			if (
				i + 2 < limit &&
				source[i + 1] === "." &&
				source[i + 2] === "\\" &&
				isBodyChar(i + 3, limit)
			) {
				bodyStart = i + 3;
			} else if (
				i + 1 < limit &&
				source[i + 1] === "\\" &&
				isBodyChar(i + 2, limit)
			) {
				bodyStart = i + 2;
			}
		}

		if (bodyStart !== -1) {
			let end = bodyStart;
			while (end < limit && isBodyChar(end, limit)) {
				end += 1;
			}
			spans.push({ start: i, end });
			i = end;
			continue;
		}

		i += 1;
	}

	return spans;
}

function stripWindowsPaths(text: string): { stripped: string; hadPath: boolean } {
	const spans = findWindowsPathSpans(text, [], false);
	if (spans.length === 0) {
		return { stripped: text, hadPath: false };
	}
	let out = "";
	let cursor = 0;
	for (const span of spans) {
		out += text.slice(cursor, span.start) + " ";
		cursor = span.end;
	}
	out += text.slice(cursor);
	return { stripped: out, hadPath: true };
}

/**
 * Decides whether a digit-led single-dollar candidate `$<inner>$` is actually
 * a currency amount bleeding into prose rather than a genuine inline formula.
 *
 * Preconditions already enforced by `matchIndexedInlineMath`:
 * - `inner` is non-empty, <= `MAX_MATH_LENGTH`, single-line, contains no code
 *   spans, and has neither leading nor trailing whitespace.
 * - `afterClose` is neither `$` nor a digit (which already rejects `$5-$10`,
 *   `$5 and $10`, and `$5 和 $10`).
 *
 * Explicit TeX rule: after ignoring Windows filesystem paths (`C:\temp`,
 * `C:\$Recycle.Bin`, `\\server\share`, `.\dir`), if `inner` contains an explicit
 * TeX structure — `\<letters>` (such as `\text`, `\frac`, `\quad`, `\begin`), a
 * TeX line break `\\`, or a TeX control symbol (`\{`, `\}`, `\,`, `\;`, `\:`,
 * `\!`, `\|`, `\%`, `\&`, `\#`, `\_`, or control space `\ `) — it is treated as a
 * formula and skips all currency checks. Escaped `\$` (e.g. `\$OFF`) and Windows
 * path backslashes do NOT count as TeX evidence.
 *
 * Otherwise, reject digit-led `inner` as currency if any of 4 rules holds:
 * 1. It contains a Windows filesystem path (e.g. `$5 C:\temp$x$`).
 * 2. Raw CJK/fullwidth characters appear
 *    (rejects `$10，按$`, `$10元，按$x$`, `花了 $5+税，然后按$\alpha$计算`,
 *     `费用 $5，折扣码 \$OFF，按$x$计算`).
 * 3. Two adjacent multi-letter ASCII words are separated by whitespace
 *    (rejects `cost $5+tax and$\alpha$`, `cost $5×tax and$\alpha$`,
 *     `cost $5+tax_rate and$\alpha$`; keeps `$2 mm$`, `$2 + sin(x)$`, `$2 x$`).
 * 4. `inner` ends with prose punctuation (`[,;:?]`), or ends with a
 *    multi-letter word while `afterClose` starts a letter or `\` (meaning the
 *    closing `$` is actually the opening `$` of the next formula, as in
 *    `cost $5 and$x$` and `cost $5 and$\alpha$`; keeps `$2+3$kg` and `$2 mm$`).
 */
function isCurrencyAmountOpening(inner: string, afterClose: string): boolean {
	if (!/^\d/.test(inner)) {
		return false;
	}
	let hasWindowsPath = false;
	if (inner.includes("\\")) {
		const { stripped: withoutPaths, hadPath } = stripWindowsPaths(inner);
		if (EXPLICIT_TEX_RE.test(withoutPaths)) {
			return false;
		}
		hasWindowsPath = hadPath;
	}
	// Rule 1: Windows filesystem path without explicit TeX structure.
	if (hasWindowsPath) {
		return true;
	}
	// Rule 2: raw CJK/fullwidth text.
	if (CJK_OR_FULLWIDTH_RE.test(inner)) {
		return true;
	}
	// Rule 3: two adjacent multi-letter words separated by whitespace (English prose).
	if (PROSE_WORD_PAIR_RE.test(inner)) {
		return true;
	}
	// Rule 4: trailing prose punctuation, or trailing word glued to the next `$formula`.
	if (TRAILING_PROSE_PUNCT_RE.test(inner)) {
		return true;
	}
	if (TRAILING_WORD_RE.test(inner) && /[A-Za-z\\]/.test(afterClose)) {
		return true;
	}
	return false;
}

interface DollarRun {
	start: number;
	len: number;
	segId: number;
}

function indexDollarRuns(
	source: string,
	codeSpans: CodeSpan[],
	winPathSpans: TextSpan[] = [],
): {
	runs: DollarRun[];
	nextDouble: Int32Array;
} {
	if (!source.includes("$")) {
		return { runs: [], nextDouble: new Int32Array(0) };
	}
	const runs: DollarRun[] = [];
	let codeIdx = 0;
	let winIdx = 0;
	let segId = 0;
	let nextNewline = source.indexOf("\n", 0);
	let cursor = 0;

	while (cursor < source.length) {
		const idx = source.indexOf("$", cursor);
		if (idx === -1) break;

		while (codeIdx < codeSpans.length && codeSpans[codeIdx].end <= idx) {
			codeIdx += 1;
			segId += 1;
		}
		const nextCode = codeIdx < codeSpans.length ? codeSpans[codeIdx] : null;
		if (nextCode && idx >= nextCode.start) {
			cursor = nextCode.end;
			codeIdx += 1;
			segId += 1;
			continue;
		}

		while (winIdx < winPathSpans.length && winPathSpans[winIdx].end <= idx) {
			winIdx += 1;
		}
		const nextWin = winIdx < winPathSpans.length ? winPathSpans[winIdx] : null;
		if (nextWin && idx >= nextWin.start) {
			cursor = nextWin.end;
			winIdx += 1;
			continue;
		}

		if (nextNewline !== -1 && nextNewline < idx) {
			segId += 1;
			nextNewline = source.indexOf("\n", idx + 1);
		}

		let runLen = 1;
		while (idx + runLen < source.length && source[idx + runLen] === "$") {
			if (nextCode && idx + runLen >= nextCode.start) break;
			if (nextWin && idx + runLen >= nextWin.start) break;
			runLen += 1;
		}

		const prevCodeEnd = codeIdx > 0 ? codeSpans[codeIdx - 1].end : 0;
		const prevWinEnd = winIdx > 0 ? winPathSpans[winIdx - 1].end : 0;
		const prevStop = Math.max(prevCodeEnd, prevWinEnd);
		let bs = 0;
		while (idx - 1 - bs >= prevStop && source[idx - 1 - bs] === "\\") {
			bs += 1;
		}

		if (bs % 2 === 1) {
			if (runLen > 1) {
				runs.push({ start: idx + 1, len: runLen - 1, segId });
			}
		} else {
			runs.push({ start: idx, len: runLen, segId });
		}
		cursor = idx + runLen;
	}

	const nextDouble = new Int32Array(runs.length).fill(-1);
	let lastDoubleIdx = -1;
	let lastSegId = -1;
	for (let i = runs.length - 1; i >= 0; i -= 1) {
		const run = runs[i];
		if (run.segId !== lastSegId) {
			lastDoubleIdx = -1;
			lastSegId = run.segId;
		}
		nextDouble[i] = lastDoubleIdx;
		if (run.len >= 2) {
			lastDoubleIdx = i;
		}
	}
	return { runs, nextDouble };
}

function matchIndexedInlineMath(
	source: string,
	pos: number,
	limit: number,
	runs: DollarRun[],
	runIdx: number,
	nextDouble: Int32Array,
): { value: string; end: number } | null {
	const run = runs[runIdx];
	if (run.start !== pos) return null;

	if (run.len === 2) {
		const openEnd = pos + 2;
		if (openEnd >= limit) return null;
		const firstChar = source[openEnd];
		if (!firstChar || firstChar === "$" || /\s/.test(firstChar)) return null;
		const closeIdx = nextDouble[runIdx];
		if (closeIdx === -1) return null;
		const k = runs[closeIdx].start;
		if (k > openEnd && !/\s/.test(source[k - 1]) && k - openEnd <= MAX_MATH_LENGTH) {
			return { value: source.slice(openEnd, k).trim(), end: k + 2 };
		}
		return null;
	}

	if (run.len === 1) {
		const openEnd = pos + 1;
		if (openEnd >= limit) return null;
		const firstChar = source[openEnd];
		if (!firstChar || firstChar === "$" || /\s/.test(firstChar)) return null;
		const closeRun = runIdx + 1 < runs.length ? runs[runIdx + 1] : null;
		if (!closeRun || closeRun.segId !== run.segId || closeRun.len !== 1) return null;
		const k = closeRun.start;
		if (k <= openEnd || k - openEnd > MAX_MATH_LENGTH) return null;
		if (/\s/.test(source[k - 1])) return null;
		const afterClose = source[k + 1] ?? "";
		if (afterClose === "$" || /\d/.test(afterClose)) return null;
		const inner = source.slice(openEnd, k);
		if (isCurrencyAmountOpening(inner, afterClose)) return null;
		return { value: inner, end: k + 1 };
	}

	return null;
}

function pushTextToken(tokens: InlineToken[], text: string) {
	if (!text) return;
	const prev = tokens[tokens.length - 1];
	if (prev && prev.type === "text") {
		prev.value += text;
	} else {
		tokens.push({ type: "text", value: text });
	}
}

function findClosingDelimiter(
	source: string,
	start: number,
	delimiter: string,
	codeSpans: CodeSpan[],
	lineEnd: number,
	wordBoundary = false,
	startCodeIdx = 0,
): number {
	const dLen = delimiter.length;
	let codeIdx = startCodeIdx;
	while (codeIdx < codeSpans.length && codeSpans[codeIdx].end <= start) {
		codeIdx += 1;
	}
	let k = start;
	while (k + dLen <= lineEnd) {
		while (codeIdx < codeSpans.length && codeSpans[codeIdx].end <= k) {
			codeIdx += 1;
		}
		const nextCode = codeIdx < codeSpans.length ? codeSpans[codeIdx] : null;
		if (nextCode && k >= nextCode.start && k < nextCode.end) {
			k = nextCode.end;
			continue;
		}
		if (source.startsWith(delimiter, k)) {
			if (k > start) {
				if (!wordBoundary || !/[A-Za-z0-9_]/.test(source[k + dLen] ?? "")) {
					return k;
				}
			}
		}
		k += 1;
	}
	return -1;
}

/** Splits one line/paragraph into inline tokens. */
export function parseInline(source: string, depth = 0): InlineToken[] {
	if (!source) return [];
	if (depth >= MAX_INLINE_DEPTH) {
		return [{ type: "text", value: source }];
	}
	const codeSpans = findCodeSpans(source);
	const winPathSpans = findWindowsPathSpans(source, codeSpans);
	const { runs: dollarRuns, nextDouble } = indexDollarRuns(source, codeSpans, winPathSpans);
	const tokens: InlineToken[] = [];
	const deadMarkerUntil: Record<string, number> = {};
	let codeIdx = 0;
	let winPathIdx = 0;
	let dollarIdx = 0;
	let pos = 0;
	const firstNl = source.indexOf("\n", 0);
	let lineEnd = firstNl === -1 ? source.length : firstNl;

	while (pos < source.length) {
		while (codeIdx < codeSpans.length && codeSpans[codeIdx].end <= pos) {
			codeIdx += 1;
		}
		const nextCode = codeIdx < codeSpans.length ? codeSpans[codeIdx] : null;
		if (nextCode && pos === nextCode.start) {
			tokens.push({ type: "code", value: nextCode.value });
			pos = nextCode.end;
			continue;
		}

		while (winPathIdx < winPathSpans.length && winPathSpans[winPathIdx].end <= pos) {
			winPathIdx += 1;
		}
		const nextWinPath = winPathIdx < winPathSpans.length ? winPathSpans[winPathIdx] : null;
		if (nextWinPath && pos === nextWinPath.start) {
			pushTextToken(tokens, source.slice(nextWinPath.start, nextWinPath.end));
			pos = nextWinPath.end;
			continue;
		}

		if (pos > lineEnd) {
			const nextNl = source.indexOf("\n", pos);
			lineEnd = nextNl === -1 ? source.length : nextNl;
		}
		const mathLimit = nextCode ? Math.min(nextCode.start, lineEnd) : lineEnd;
		const ch = source[pos];

		if (ch === "\\") {
			let bsEnd = pos;
			while (bsEnd < mathLimit && source[bsEnd] === "\\") {
				bsEnd += 1;
			}
			const bsCount = bsEnd - pos;
			if (bsEnd < mathLimit && source[bsEnd] === "$" && bsCount % 2 === 1) {
				if (bsCount > 1) {
					pushTextToken(tokens, "\\".repeat(bsCount - 1));
				}
				pushTextToken(tokens, "$");
				pos = bsEnd + 1;
				continue;
			}
			pushTextToken(tokens, source.slice(pos, bsEnd));
			pos = bsEnd;
			continue;
		}

		if (ch === "$") {
			while (dollarIdx < dollarRuns.length && dollarRuns[dollarIdx].start + dollarRuns[dollarIdx].len <= pos) {
				dollarIdx += 1;
			}
			const run = dollarIdx < dollarRuns.length ? dollarRuns[dollarIdx] : null;
			if (run && run.start === pos) {
				const math = matchIndexedInlineMath(source, pos, mathLimit, dollarRuns, dollarIdx, nextDouble);
				if (math) {
					tokens.push({ type: "math", value: math.value });
					pos = math.end;
					continue;
				}
				const runEnd = Math.min(run.start + run.len, mathLimit);
				pushTextToken(tokens, source.slice(pos, runEnd));
				pos = runEnd;
				continue;
			}
			if (run && pos > run.start && pos < run.start + run.len) {
				const runEnd = Math.min(run.start + run.len, mathLimit);
				pushTextToken(tokens, source.slice(pos, runEnd));
				pos = runEnd;
				continue;
			}
			pushTextToken(tokens, "$");
			pos += 1;
			continue;
		}

		if (ch === "*" || ch === "_" || ch === "~") {
			const isDouble = source[pos + 1] === ch;
			if (ch === "~" && !isDouble) {
				pushTextToken(tokens, "~");
				pos += 1;
				continue;
			}
			if (ch === "_" && !isDouble && pos > 0 && /[A-Za-z0-9_]/.test(source[pos - 1])) {
				pushTextToken(tokens, "_");
				pos += 1;
				continue;
			}
			const marker = isDouble ? ch + ch : ch;
			if ((deadMarkerUntil[marker] ?? -1) < lineEnd) {
				const closeIdx = findClosingDelimiter(
					source,
					pos + marker.length,
					marker,
					codeSpans,
					lineEnd,
					ch === "_" && !isDouble,
					codeIdx,
				);
				if (closeIdx !== -1) {
					const inner = source.slice(pos + marker.length, closeIdx);
					const children = parseInline(inner, depth + 1);
					if (marker === "**" || marker === "__") {
						tokens.push({ type: "strong", children });
					} else if (marker === "~~") {
						tokens.push({ type: "del", children });
					} else {
						tokens.push({ type: "em", children });
					}
					pos = closeIdx + marker.length;
					continue;
				}
				deadMarkerUntil[marker] = lineEnd;
			}
		}

		if (ch === "[") {
			const subLimit = Math.min(lineEnd, pos + 2048);
			const linkMatch = LINK_RE.exec(source.slice(pos, subLimit));
			if (linkMatch) {
				const linkEnd = pos + linkMatch[0].length;
				let crossesCode = false;
				for (let j = codeIdx; j < codeSpans.length && codeSpans[j].start < linkEnd; j += 1) {
					const span = codeSpans[j];
					if ((pos > span.start && pos < span.end) || (linkEnd > span.start && linkEnd < span.end)) {
						crossesCode = true;
						break;
					}
				}
				if (!crossesCode) {
					tokens.push({
						type: "link",
						href: linkMatch[2],
						children: parseInline(linkMatch[1], depth + 1),
					});
					pos = linkEnd;
					continue;
				}
			}
		}

		// Consume a run of plain characters up to the next inline trigger, code span, or Windows path.
		let nextStop = nextCode ? nextCode.start : source.length;
		if (nextWinPath && nextWinPath.start < nextStop) {
			nextStop = nextWinPath.start;
		}
		for (let scan = pos + 1; scan < nextStop; scan += 1) {
			const sc = source[scan];
			if (sc === "`" || sc === "\\" || sc === "$" || sc === "*" || sc === "_" || sc === "~" || sc === "[") {
				nextStop = scan;
				break;
			}
		}
		pushTextToken(tokens, source.slice(pos, nextStop));
		pos = nextStop;
	}

	return tokens;
}

const isFence = (line: string) => /^\s*```/.test(line);

function computeBlockMathEnds(lines: string[]): Int32Array {
	const ends = new Int32Array(lines.length).fill(-1);
	let openIdx = -1;
	let inFence = false;

	for (let k = 0; k < lines.length; k += 1) {
		const line = lines[k];
		if (isFence(line)) {
			openIdx = -1;
			inFence = !inFence;
			continue;
		}
		if (inFence) continue;

		const trimmed = line.trim();
		if (openIdx !== -1) {
			if (trimmed.endsWith("$$")) {
				ends[openIdx] = k;
				openIdx = -1;
			}
			continue;
		}

		if (!trimmed.startsWith("$$")) continue;
		const afterOpen = trimmed.slice(2);
		if (afterOpen.includes("$$")) {
			if (afterOpen.endsWith("$$") && afterOpen.length >= 2 && !afterOpen.slice(0, -2).includes("$$")) {
				ends[k] = k;
			}
			continue;
		}
		if (afterOpen.endsWith("$") && !afterOpen.endsWith("\\$")) continue;
		openIdx = k;
	}

	return ends;
}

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
	const blockMathEnds = computeBlockMathEnds(lines);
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

		const blockMathEnd = blockMathEnds[i];
		if (blockMathEnd !== -1) {
			if (blockMathEnd === i) {
				blocks.push({ type: "math", value: line.trim().slice(2, -2).trim() });
				i += 1;
				continue;
			}
			const mathLines: string[] = [];
			const afterOpen = line.trim().slice(2);
			if (afterOpen.trim() !== "") mathLines.push(afterOpen);
			for (let k = i + 1; k < blockMathEnd; k += 1) {
				mathLines.push(lines[k]);
			}
			const closeBefore = lines[blockMathEnd].trim().slice(0, -2).trim();
			if (closeBefore !== "") mathLines.push(closeBefore);
			blocks.push({ type: "math", value: mathLines.join("\n").trim() });
			i = blockMathEnd + 1;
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
				&& blockMathEnds[i] === -1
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
			&& blockMathEnds[i] === -1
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

function renderMentionText(text: string, keyPrefix: string, mentionTitles?: readonly string[]): ReactNode {
	if (!mentionTitles || mentionTitles.length === 0) return text;
	const segments = splitTaskMentions(text, mentionTitles);
	if (segments.length <= 1 && !segments[0]?.isMention) return text;
	return createElement(
		Fragment,
		{ key: keyPrefix },
		segments.map((seg, idx) =>
			seg.isMention
				? createElement(
						"span",
						{
							key: `${keyPrefix}-m-${idx}`,
							"data-slot": "task-mention-chip",
							className: MENTION_CHIP_CLASS,
						},
						seg.text,
					)
				: createElement(Fragment, { key: `${keyPrefix}-t-${idx}` }, seg.text),
		),
	);
}

function inlineNodes(tokens: InlineToken[], keyPrefix: string, mentionTitles?: readonly string[]): ReactNode[] {
	return tokens.map((token, index): ReactNode => {
		const key = `${keyPrefix}-${index}`;
		switch (token.type) {
			case "text": return renderMentionText(token.value, key, mentionTitles);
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
			case "strong": return createElement("strong", { key, className: "font-semibold text-ink" }, inlineNodes(token.children, key, mentionTitles));
			case "em": return createElement("em", { key }, inlineNodes(token.children, key, mentionTitles));
			case "del": return createElement("del", { key, className: "text-dim line-through" }, inlineNodes(token.children, key, mentionTitles));
			case "link": return createElement("a", {
				key, href: token.href, target: "_blank", rel: "noreferrer",
				className: "text-link underline decoration-link/40 underline-offset-2 transition-colors hover:decoration-link",
			}, inlineNodes(token.children, key, mentionTitles));
		}
	});
}

export function Markdown({ text, mentionTitles }: { text: string; mentionTitles?: readonly string[] }) {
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
					return createElement(headingTag(block.level), { key, className: headingClass(block.level) }, inlineNodes(block.content, key, mentionTitles));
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
											inlineNodes(cell, `${key}-h-${colIndex}`, mentionTitles),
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
														inlineNodes(cell, `${key}-r${rowIndex}-c${colIndex}`, mentionTitles),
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
						const body = inlineNodes(item.content, `${key}-${itemIndex}`, mentionTitles);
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
						}, inlineNodes(entry, `${key}-${entryIndex}`, mentionTitles))));
				case "paragraph":
					return createElement("p", { key, className: "whitespace-pre-wrap break-words [overflow-wrap:anywhere]" }, inlineNodes(block.content, key, mentionTitles));
			}
		}));
}
