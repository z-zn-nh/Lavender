/**
 * Prose LaTeX math delimiter splitter and currency-exclusion classifier used by
 * `StreamdownMarkdown`'s post-sanitize rehype plugin (`mathAndRestoreDollars`).
 *
 * Kept as a standalone pure `.ts` module (no React/JSX) so both the rehype
 * pipeline and unit/scaling tests can invoke it directly in O(n) linear time.
 */

const MAX_MATH_LENGTH = 4096;

const CJK_OR_FULLWIDTH_RE = /[\u4e00-\u9fff\u3000-\u303f\uff00-\uffef，。、；：！？（）【】《》]/;
const PROSE_WORD_PAIR_RE = /\b[A-Za-z]{2,}(?:_[A-Za-z0-9]+)*\s+[A-Za-z]{2,}/;
const TRAILING_WORD_RE = /[A-Za-z]{2}$/;
const TRAILING_PROSE_PUNCT_RE = /[,;:?]$/;
const WINDOWS_PATH_RE =
	/(?:^|[^A-Za-z0-9_\\])(?:[A-Za-z]:\\|\\\\[A-Za-z0-9._-]+\\|\.{1,2}\\)[^\s${}，。、；：！？（）【】《》]*/g;
const EXPLICIT_TEX_RE = /\\(?:[A-Za-z]+|\\(?!$)|[{},;:!|%&#_ ])/;

/**
 * Decides whether a digit-led single-dollar candidate `$<inner>$` is actually
 * a currency amount bleeding into prose rather than a genuine inline formula.
 */
export function isCurrencyAmountOpening(inner: string, afterClose: string): boolean {
	if (!/^\d/.test(inner)) {
		return false;
	}
	let hasWindowsPath = false;
	if (inner.includes("\\")) {
		const withoutPaths = inner.replace(WINDOWS_PATH_RE, " ");
		if (EXPLICIT_TEX_RE.test(withoutPaths)) {
			return false;
		}
		hasWindowsPath = withoutPaths !== inner;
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

function indexDollarRuns(source: string): {
	runs: DollarRun[];
	nextDouble: Int32Array;
} {
	if (!source.includes("$")) {
		return { runs: [], nextDouble: new Int32Array(0) };
	}
	const runs: DollarRun[] = [];
	let segId = 0;
	let nextNewline = source.indexOf("\n", 0);
	let cursor = 0;

	while (cursor < source.length) {
		const idx = source.indexOf("$", cursor);
		if (idx === -1) break;

		if (nextNewline !== -1 && nextNewline < idx) {
			segId += 1;
			nextNewline = source.indexOf("\n", idx + 1);
		}

		let runLen = 1;
		while (idx + runLen < source.length && source[idx + runLen] === "$") {
			runLen += 1;
		}

		let bs = 0;
		while (idx - 1 - bs >= 0 && source[idx - 1 - bs] === "\\") {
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

export type ProseMathSegment =
	| { type: "text"; value: string }
	| { type: "math-inline"; value: string }
	| { type: "math-block"; value: string };

/**
 * Splits a prose text node (outside code spans/blocks) into plain text, inline
 * math (`$...$`), and display math (`$$...$$`) segments while excluding
 * currency amounts and escaped `\$` sequences.
 */
export function splitProseMath(source: string): ProseMathSegment[] {
	if (!source) return [];
	if (!source.includes("$")) return [{ type: "text", value: source }];

	const { runs, nextDouble } = indexDollarRuns(source);
	if (runs.length === 0) return [{ type: "text", value: source }];

	const nextDoubleAny = new Int32Array(runs.length).fill(-1);
	let lastDoubleAny = -1;
	for (let i = runs.length - 1; i >= 0; i -= 1) {
		nextDoubleAny[i] = lastDoubleAny;
		if (runs[i].len === 2) {
			lastDoubleAny = i;
		}
	}

	const segments: ProseMathSegment[] = [];
	const pushText = (text: string) => {
		if (!text) return;
		const prev = segments[segments.length - 1];
		if (prev && prev.type === "text") {
			prev.value += text;
		} else {
			segments.push({ type: "text", value: text });
		}
	};

	let pos = 0;
	let runIdx = 0;
	const firstNl = source.indexOf("\n", 0);
	let lineEnd = firstNl === -1 ? source.length : firstNl;

	while (pos < source.length) {
		while (runIdx < runs.length && runs[runIdx].start < pos) {
			runIdx += 1;
		}
		if (runIdx >= runs.length) {
			pushText(source.slice(pos));
			break;
		}

		const run = runs[runIdx];
		if (run.start > pos) {
			pushText(source.slice(pos, run.start));
			pos = run.start;
		}

		while (pos > lineEnd) {
			const nextNl = source.indexOf("\n", pos);
			lineEnd = nextNl === -1 ? source.length : nextNl;
		}

		if (run.len === 2) {
			const singleLine = matchIndexedInlineMath(source, pos, lineEnd, runs, runIdx, nextDouble);
			if (singleLine) {
				segments.push({ type: "math-block", value: singleLine.value });
				pos = singleLine.end;
				continue;
			}
			const closeIdx = nextDoubleAny[runIdx];
			if (closeIdx !== -1 && runs[closeIdx].segId > run.segId) {
				const openEnd = pos + 2;
				const closeStart = runs[closeIdx].start;
				const nextChar = source[openEnd];
				const afterCloseNl = source.indexOf("\n", closeStart + 2);
				const closeLineTail = source.slice(closeStart + 2, afterCloseNl === -1 ? source.length : afterCloseNl);
				const inner = source.slice(openEnd, closeStart).trim();
				if (
					(nextChar === "\n" || nextChar === "\r") &&
					closeLineTail.trim() === "" &&
					inner.length > 0 &&
					closeStart - openEnd <= MAX_MATH_LENGTH
				) {
					segments.push({ type: "math-block", value: inner });
					pos = closeStart + 2;
					continue;
				}
			}
			pushText(source.slice(pos, run.start + run.len));
			pos = run.start + run.len;
			continue;
		}

		if (run.len === 1) {
			const inline = matchIndexedInlineMath(source, pos, lineEnd, runs, runIdx, nextDouble);
			if (inline) {
				segments.push({ type: "math-inline", value: inline.value });
				pos = inline.end;
				continue;
			}
		}

		pushText(source.slice(pos, run.start + run.len));
		pos = run.start + run.len;
	}

	return segments;
}
