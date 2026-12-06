import { parseMarkdown } from "./markdown.ts";

export const BUBBLE_CONTENT_PILL_CLASS = "rounded-2xl px-3.5 py-2";
export const BUBBLE_CONTENT_MULTILINE_CLASS = "rounded-2xl px-3.5 py-2";

export function isBubbleTextPillCandidate(options: {
	text?: string;
	hasAttachments: boolean;
	isMarkdown: boolean;
}): boolean {
	if (options.hasAttachments) return false;
	const text = options.text;
	if (!text || !text.trim()) return false;
	if (/[\r\n]/.test(text)) return false;

	if (options.isMarkdown) {
		const blocks = parseMarkdown(text);
		if (blocks.length !== 1 || blocks[0]?.type !== "paragraph") {
			return false;
		}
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
