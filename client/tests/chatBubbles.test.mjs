import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";

import {
	BUBBLE_CONTENT_MULTILINE_CLASS,
	BUBBLE_CONTENT_PILL_CLASS,
	isBubbleTextPillCandidate,
	measureSingleLineHeight,
	resolveBubbleContentClass,
} from "../src/chatBubbles.ts";

const __dirname = dirname(fileURLToPath(import.meta.url));
const chatSource = readFileSync(resolve(__dirname, "../src/Chat.tsx"), "utf8");

test("【H】单行纯文本与单段行内 Markdown 具备胶囊气泡资格", () => {
	assert.equal(
		isBubbleTextPillCandidate({
			text: "收到，马上处理。",
			hasAttachments: false,
			isMarkdown: false,
		}),
		true,
	);
	assert.equal(
		isBubbleTextPillCandidate({
			text: "请查看 [文档](https://example.com) 或 **重点** 与 `code`。",
			hasAttachments: false,
			isMarkdown: true,
		}),
		true,
	);
	assert.equal(
		isBubbleTextPillCandidate({
			text: "行内公式 $E = mc^2$ 没问题",
			hasAttachments: false,
			isMarkdown: true,
		}),
		true,
	);
});

test("【H】含附件、换行或块级 Markdown 元素时退回常规圆角", () => {
	assert.equal(
		isBubbleTextPillCandidate({
			text: "带单个图片或文件",
			hasAttachments: true,
			isMarkdown: false,
		}),
		false,
	);
	assert.equal(
		isBubbleTextPillCandidate({
			text: "第一行\n第二行",
			hasAttachments: false,
			isMarkdown: false,
		}),
		false,
	);
	assert.equal(
		isBubbleTextPillCandidate({
			text: "   ",
			hasAttachments: false,
			isMarkdown: false,
		}),
		false,
	);

	const blockSamples = [
		"# 标题",
		"- 列表项",
		"1. 有序列表",
		"> 引用块",
		"---",
		"```ts\nconst a = 1;\n```",
		"$$x^2 + y^2 = z^2$$",
		"| a | b |\n|---|---|\n| 1 | 2 |",
	];
	for (const sample of blockSamples) {
		assert.equal(
			isBubbleTextPillCandidate({
				text: sample,
				hasAttachments: false,
				isMarkdown: true,
			}),
			false,
			`Expected block markdown to disallow pill: ${sample}`,
		);
	}
});

test("【H】高度测量区分单行与折行多行气泡并采用 Pine rounded-2xl 圆角", () => {
	assert.equal(measureSingleLineHeight(23, 23.8), true);
	assert.equal(measureSingleLineHeight(28, 22.75), true);
	assert.equal(measureSingleLineHeight(46, 23.8), false);
	assert.equal(measureSingleLineHeight(0, 23.8), false);
	assert.equal(measureSingleLineHeight(Number.NaN, 23.8), false);

	assert.equal(resolveBubbleContentClass(true), BUBBLE_CONTENT_PILL_CLASS);
	assert.match(resolveBubbleContentClass(true), /\brounded-2xl\b/);
	assert.equal(resolveBubbleContentClass(false), BUBBLE_CONTENT_MULTILINE_CLASS);
	assert.match(resolveBubbleContentClass(false), /\brounded-2xl\b/);
});

test("【H】Chat.tsx 通过 useLayoutEffect + ResizeObserver 同步判定并保持助手扁平化与用户气泡不变量", () => {
	assert.match(chatSource, /function useSingleLineBubblePill\(/);
	assert.match(chatSource, /useLayoutEffect\(\(\) => \{/);
	assert.match(chatSource, /new ResizeObserver\(measure\)/);
	assert.match(chatSource, /data-single-line=\{isSingleLinePill \? "true" : "false"\}/);
	assert.match(chatSource, /className=\{isUser \? resolveBubbleContentClass\(isSingleLinePill\) : undefined\}/);
	assert.match(chatSource, /data-single-line=\{optimisticSingleLinePill \? "true" : "false"\}/);
	assert.match(chatSource, /className=\{resolveBubbleContentClass\(optimisticSingleLinePill\)\}/);
	assert.match(chatSource, /variant=\{isUser \? "muted" : "ghost"\}/);
	assert.match(
		chatSource,
		/export const ASSISTANT_BUBBLE_SURFACE =\s*"w-full max-w-full min-w-0";/,
	);
	assert.ok(chatSource.includes("export const USER_BUBBLE_SURFACE ="));
});
