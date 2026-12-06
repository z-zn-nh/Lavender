export const BUBBLE_CONTENT_PILL_CLASS = "rounded-2xl px-3.5 py-2";
export const BUBBLE_CONTENT_MULTILINE_CLASS = "rounded-2xl px-3.5 py-2";

const SINGLE_LINE_BLOCK_MARKDOWN_RE =
	/^\s{0,3}(?:#{1,6}(?:\s|$)|[-*+]\s+|\d+\.\s+|>|(?:-\s*){3,}$|(?:\*\s*){3,}$|(?:_\s*){3,}$|`{3,}|~{3,})|^\s*\$\$[\s\S]*\$\$\s*$/;

export function isBubbleTextPillCandidate(options: {
	text?: string;
	hasAttachments: boolean;
	isMarkdown: boolean;
}): boolean {
	if (options.hasAttachments) return false;
	const text = options.text;
	if (!text || !text.trim()) return false;
	if (/[\r\n]/.test(text)) return false;

	if (options.isMarkdown && SINGLE_LINE_BLOCK_MARKDOWN_RE.test(text)) {
		return false;
	}

	return true;
}

export function measureSingleLineHeight(measuredHeight: number, lineHeight: number): boolean {
	if (!Number.isFinite(measuredHeight) || !Number.isFinite(lineHeight)) return false;
	if (measuredHeight <= 0 || lineHeight <= 0) return false;
	return measuredHeight <= lineHeight * 1.55;
}

export function resolveBubbleContentClass(isSingleLinePill: boolean): string {
	return isSingleLinePill ? BUBBLE_CONTENT_PILL_CLASS : BUBBLE_CONTENT_MULTILINE_CLASS;
}
