import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import {
	ATTACHMENT_TOUCH_INTERVAL_MS,
	buildMessagePayloadWithAttachments,
	canSendComposerPayload,
	classifyFileVisual,
	extractFileExtension,
	formatFileSize,
	isImageMediaType,
	MAX_ATTACHMENT_BYTES,
	resolveAttachmentFilename,
} from "../src/chatAttachments.ts";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const api = read("../src/api.ts");
const chat = read("../src/Chat.tsx");
const css = read("../src/index.css");
const cards = read("../src/components/chat/ChatAttachmentCards.tsx");
const tauriConf = JSON.parse(read("../src-tauri/tauri.conf.json"));

test("classifyFileVisual assigns distinct colored icon tiles, extensions, and type labels for non-image files", () => {
	const pdf = classifyFileVisual("application/pdf", "Q4财报.pdf");
	assert.equal(pdf.category, "pdf");
	assert.equal(pdf.extBadge, "PDF");
	assert.equal(pdf.typeLabel, "PDF 文档");
	assert.match(pdf.iconTileClass, /red-/);

	const sheet = classifyFileVisual("", "预算表.xlsx");
	assert.equal(sheet.category, "spreadsheet");
	assert.equal(sheet.extBadge, "XLSX");
	assert.equal(sheet.typeLabel, "表格");
	assert.match(sheet.iconTileClass, /emerald-/);

	const doc = classifyFileVisual("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "方案.docx");
	assert.equal(doc.category, "document");
	assert.equal(doc.extBadge, "DOCX");
	assert.equal(doc.typeLabel, "文档");
	assert.match(doc.iconTileClass, /blue-/);

	const zip = classifyFileVisual("application/zip", "release-bundle.tar.gz");
	assert.equal(zip.category, "archive");
	assert.equal(zip.typeLabel, "压缩包");
	assert.match(zip.iconTileClass, /amber-/);

	const code = classifyFileVisual("text/plain", "markdown.ts");
	assert.equal(code.category, "code");
	assert.equal(code.extBadge, "TS");
	assert.equal(code.typeLabel, "代码");
	assert.match(code.iconTileClass, /violet-/);

	const other = classifyFileVisual("application/octet-stream", "archive_data.bin");
	assert.equal(other.category, "other");
	assert.equal(other.extBadge, "BIN");
	assert.equal(other.typeLabel, "文件");
});

test("formatFileSize and extension/image helpers format cleanly", () => {
	assert.equal(formatFileSize(0), "0 B");
	assert.equal(formatFileSize(512), "512 B");
	assert.equal(formatFileSize(2048), "2.0 KB");
	assert.equal(formatFileSize(15360), "15 KB");
	assert.equal(formatFileSize(2.4 * 1024 * 1024), "2.4 MB");

	assert.equal(extractFileExtension("README.md"), "MD");
	assert.equal(extractFileExtension(".gitignore"), "");
	assert.equal(isImageMediaType("image/png", "photo"), true);
	assert.equal(isImageMediaType("", "cover.webp"), true);
	assert.equal(isImageMediaType("application/pdf", "paper.pdf"), false);

	assert.match(resolveAttachmentFilename({ name: "", type: "image/png" }, 0), /^pasted-.*-1\.png$/);
	assert.equal(resolveAttachmentFilename({ name: "  spec.pdf ", type: "application/pdf" }, 0), "spec.pdf");
});

test("canSendComposerPayload enforces attachment upload/error states and allows attachment-only messages", () => {
	assert.deepEqual(
		canSendComposerPayload({ text: "   ", attachments: [], sending: false }),
		{ canSend: false, reason: "empty", hint: null },
	);

	assert.deepEqual(
		canSendComposerPayload({ text: "", attachments: [{ status: "done" }], sending: false }),
		{ canSend: true, reason: null, hint: null },
	);

	const uploading = canSendComposerPayload({
		text: "看下这个文件",
		attachments: [{ status: "done" }, { status: "uploading" }],
		sending: false,
	});
	assert.equal(uploading.canSend, false);
	assert.equal(uploading.reason, "uploading");
	assert.ok(uploading.hint);

	const errored = canSendComposerPayload({
		text: "发送",
		attachments: [{ status: "error" }],
		sending: false,
	});
	assert.equal(errored.canSend, false);
	assert.equal(errored.reason, "error");
	assert.ok(errored.hint);

	const busy = canSendComposerPayload({
		text: "hello",
		attachments: [{ status: "done" }],
		sending: true,
	});
	assert.equal(busy.canSend, false);
	assert.equal(busy.reason, "sending");
});

test("buildMessagePayloadWithAttachments separates clean UI displayText from wireContent fallback", () => {
	const att = [
		{ id: "1", filename: "设计稿.png", mediaType: "image/png", size: 1024, url: "data:image/png;base64,AA==" },
		{ id: "2", filename: "预算.xlsx", mediaType: "application/vnd.ms-excel", size: 2048, url: "data:text/plain," },
	];

	const attachmentOnly = buildMessagePayloadWithAttachments("", att);
	assert.equal(attachmentOnly.displayText, undefined);
	assert.equal(attachmentOnly.wireContent, "[附件: 设计稿.png, 预算.xlsx]");

	const withText = buildMessagePayloadWithAttachments("请帮我看一下这两份材料", att);
	assert.equal(withText.displayText, "请帮我看一下这两份材料");
	assert.equal(withText.wireContent, "请帮我看一下这两份材料\n\n[附件: 设计稿.png, 预算.xlsx]");
});

test("ChatAttachmentCards renders horizontal 204x68 file cards, 68px image cards, progress ring, and no title hints", () => {
	assert.match(cards, /h-\[68px\][\s\S]*?w-\[204px\][\s\S]*?w-\[208px\]/);
	assert.match(cards, /rounded-2xl/);
	assert.match(cards, /size-\[68px\]/);
	assert.match(cards, /line-clamp-2/);
	assert.match(cards, /UploadProgressRing/);
	assert.match(cards, /ImagePreviewDialog/);
	assert.doesNotMatch(cards, /\stitle=/, "Attachment cards must use aria-label instead of title attributes");
});

test("Composer uses capsule pill shape at single line, smooth 24px on multiline, strip above composer, paste/drop, and Backspace delete", () => {
	assert.match(css, /\.composer\s*\{[^}]*border-radius:\s*9999px;/);
	assert.match(css, /\.composer\[data-multiline="true"\]\s*\{[^}]*border-radius:\s*24px;/);
	assert.match(css, /transition:[\s\S]*?border-radius\s+180ms\s+ease-out/);

	assert.match(chat, /data-multiline=\{isMultiline \? "true" : "false"\}/);
	assert.match(chat, /<DraftAttachmentStrip[\s\S]*?<form[\s\S]*?className=\{`composer /);
	assert.match(chat, /onPaste=\{handleTextareaPaste\}/);
	assert.match(chat, /document\.addEventListener\("paste", onDocumentPaste\)/);
	assert.match(chat, /document\.addEventListener\("drop", onDrop\)/);
	assert.match(chat, /event\.key === "Backspace" && draft === "" && draftAttachments\.length > 0/);
	assert.match(cards, /data-slot="prompt-input-drop-overlay"/);
	assert.match(chat, /<DragDropOverlay active=\{isDraggingOver\} \/>/);
	assert.match(chat, /<ImagePreviewDialog/);
});

test("Attachments enforce 25 MB limit, disable native Tauri drag interception, upload via XHR, persist in history, and renew draft leases hourly", () => {
	assert.equal(MAX_ATTACHMENT_BYTES, 25 * 1024 * 1024);
	assert.equal(ATTACHMENT_TOUCH_INTERVAL_MS, 60 * 60 * 1000);
	assert.equal(tauriConf.app?.windows?.[0]?.dragDropEnabled, false);

	assert.match(api, /export function uploadAttachment\(/);
	assert.match(api, /xhr\.upload\.onprogress/);
	assert.match(api, /export function touchAttachment\(/);
	assert.match(api, /\/attachments\/\$\{encodeURIComponent\(id\)\}\/touch/);
	assert.match(api, /export function postMessage\([\s\S]*?attachments\?: string\[\]/);

	assert.match(chat, /超过 25 MB 限制/);
	assert.match(chat, /uploadAttachment\(/);
	assert.match(chat, /window\.setInterval\(renew,\s*ATTACHMENT_TOUCH_INTERVAL_MS\)/);
	assert.match(chat, /touchAttachment\(item\.serverId\)/);
	assert.match(chat, /function parseMessageAttachments\(/);
	assert.match(chat, /if \(!content && \(!attachments \|\| attachments\.length === 0\)\) continue;/);
	assert.match(chat, /postMessage\(\s*trimmed,\s*attachmentIds && attachmentIds\.length > 0 \? attachmentIds : undefined,?\s*\)/);
});
