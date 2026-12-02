import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { ApiError, deleteAttachment, touchAttachment } from "../src/api.ts";
import {
	ATTACHMENT_TOUCH_INTERVAL_MS,
	buildMessagePayloadWithAttachments,
	canSendComposerPayload,
	classifyFileVisual,
	EXPIRED_ATTACHMENT_MESSAGE,
	extractFileExtension,
	formatFileSize,
	isAttachmentUploadRetryable,
	isImageMediaType,
	markDraftAttachmentExpired,
	MAX_ATTACHMENT_BYTES,
	renewDraftAttachmentLeases,
	resolveAttachmentFilename,
	splitFilenameForDisplay,
	subscribeDraftLeaseRenewal,
} from "../src/chatAttachments.ts";

const read = (rel) => readFileSync(new URL(rel, import.meta.url), "utf8");
const api = read("../src/api.ts");
const chat = read("../src/Chat.tsx");
const css = read("../src/index.css");
const cards = read("../src/components/chat/ChatAttachmentCards.tsx");
const tauriConf = JSON.parse(read("../src-tauri/tauri.conf.json"));

test("classifyFileVisual assigns neutral theme icon tiles, extensions, and type labels for non-image files", () => {
	const pdf = classifyFileVisual("application/pdf", "Q4财报.pdf");
	assert.equal(pdf.category, "pdf");
	assert.equal(pdf.extBadge, "PDF");
	assert.equal(pdf.typeLabel, "PDF 文档");
	assert.equal(pdf.iconTileClass, "bg-muted text-foreground/80");

	const sheet = classifyFileVisual("", "预算表.xlsx");
	assert.equal(sheet.category, "spreadsheet");
	assert.equal(sheet.extBadge, "XLSX");
	assert.equal(sheet.typeLabel, "表格");
	assert.equal(sheet.iconTileClass, "bg-muted text-foreground/80");

	const doc = classifyFileVisual("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "方案.docx");
	assert.equal(doc.category, "document");
	assert.equal(doc.extBadge, "DOCX");
	assert.equal(doc.typeLabel, "文档");
	assert.equal(doc.iconTileClass, "bg-muted text-foreground/80");

	const zip = classifyFileVisual("application/zip", "release-bundle.tar.gz");
	assert.equal(zip.category, "archive");
	assert.equal(zip.typeLabel, "压缩包");
	assert.equal(zip.iconTileClass, "bg-muted text-foreground/80");

	const code = classifyFileVisual("text/plain", "markdown.ts");
	assert.equal(code.category, "code");
	assert.equal(code.extBadge, "TS");
	assert.equal(code.typeLabel, "代码");
	assert.equal(code.iconTileClass, "bg-muted text-foreground/80");

	const other = classifyFileVisual("application/octet-stream", "archive_data.bin");
	assert.equal(other.category, "other");
	assert.equal(other.extBadge, "BIN");
	assert.equal(other.typeLabel, "文件");
	assert.equal(other.iconTileClass, "bg-muted text-foreground/80");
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

	assert.deepEqual(splitFilenameForDisplay("upload-fail-test-very-long.txt"), {
		stem: "upload-fail-test-very-long",
		extension: ".txt",
	});
	assert.deepEqual(splitFilenameForDisplay("release-bundle-v2.tar.gz"), {
		stem: "release-bundle-v2",
		extension: ".tar.gz",
	});
	assert.deepEqual(splitFilenameForDisplay(".gitignore"), {
		stem: ".gitignore",
		extension: "",
	});
	assert.deepEqual(splitFilenameForDisplay("Makefile"), {
		stem: "Makefile",
		extension: "",
	});
	assert.deepEqual(splitFilenameForDisplay("report v2.0 final"), {
		stem: "report v2.0 final",
		extension: "",
	});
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

	const rejected415 = canSendComposerPayload({
		text: "带非法附件",
		attachments: [{ status: "error", errorMessage: "不支持的文件类型：.exe", retryable: false }],
		sending: false,
	});
	assert.equal(rejected415.canSend, false);
	assert.equal(rejected415.reason, "error");
	assert.match(rejected415.hint ?? "", /不支持的文件类型：\.exe/);
	assert.match(rejected415.hint ?? "", /请移除后再发送/);
	assert.doesNotMatch(rejected415.hint ?? "", /请重试/);

	assert.equal(isAttachmentUploadRetryable(new ApiError(415, "不支持的文件类型：.exe")), false);
	assert.equal(isAttachmentUploadRetryable({ status: 415 }), false);
	assert.equal(isAttachmentUploadRetryable(new ApiError(500, "Server error")), true);
	assert.equal(isAttachmentUploadRetryable(new ApiError(0, "网络错误，上传失败")), true);
	assert.equal(isAttachmentUploadRetryable(new Error("transient")), true);

	assert.match(chat, /isAttachmentUploadRetryable\(exc\)/);
	assert.match(chat, /if \(!target\?\.file \|\| target\.retryable === false\) return;/);
	assert.match(cards, /item\.retryable === false \? undefined : \(\) => onRetry\(item\.id\)/);
	assert.match(cards, /\{isError && onRetry && \(/);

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

test("ChatAttachmentCards renders horizontal 204x64 file cards, single-line extension-preserving filename truncation with hover title, and 68px image cards", () => {
	assert.match(cards, /h-\[64px\][\s\S]*?w-\[204px\][\s\S]*?w-\[208px\]/);
	assert.match(cards, /rounded-2xl/);
	assert.match(cards, /size-\[68px\]/);
	assert.doesNotMatch(cards, /line-clamp-2/);
	assert.doesNotMatch(cards, /break-all/);
	assert.match(cards, /splitFilenameForDisplay\(filename\)/);
	assert.match(cards, /data-slot="file-attachment-name"[\s\S]*?title=\{filename\}/);
	assert.match(cards, /<span className="min-w-0 truncate">\{stem\}<\/span>/);
	assert.match(cards, /<span className="shrink-0 whitespace-nowrap">\{extension\}<\/span>/);
	assert.match(cards, /UploadProgressRing/);
	assert.match(cards, /ImagePreviewDialog/);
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

test("Attachments enforce 25 MB limit, disable native Tauri drag interception, upload via XHR, persist in history, and renew draft leases hourly and on foreground", () => {
	assert.equal(MAX_ATTACHMENT_BYTES, 25 * 1024 * 1024);
	assert.equal(ATTACHMENT_TOUCH_INTERVAL_MS, 60 * 60 * 1000);
	assert.equal(tauriConf.app?.windows?.[0]?.dragDropEnabled, false);
	assert.equal(typeof deleteAttachment, "function");

	assert.match(api, /export function uploadAttachment\(/);
	assert.match(api, /xhr\.upload\.onprogress/);
	assert.match(api, /export function touchAttachment\(/);
	assert.match(api, /export function deleteAttachment\(/);
	assert.match(api, /\/attachments\/\$\{encodeURIComponent\(id\)\}\/touch/);
	assert.match(api, /export function postMessage\([\s\S]*?attachments\?: string\[\]/);

	assert.match(chat, /超过 25 MB 限制/);
	assert.match(chat, /uploadAttachment\(/);
	assert.match(chat, /subscribeDraftLeaseRenewal\(renew,\s*ATTACHMENT_TOUCH_INTERVAL_MS\)/);
	assert.match(chat, /renewDraftAttachmentLeases\(/);
	assert.match(chat, /touch:\s*touchAttachment/);
	assert.match(chat, /markDraftAttachmentExpired/);
	const projection = read("../src/chatBlocks.ts");
	assert.match(projection, /function parseMessageAttachments\(/);
	assert.match(projection, /if \(!content && \(!attachments \|\| attachments\.length === 0\)\) continue;/);
	assert.match(chat, /postMessage\(\s*trimmed,\s*attachmentIds && attachmentIds\.length > 0 \? attachmentIds : undefined,?\s*\)/);
});

test("subscribeDraftLeaseRenewal renews immediately on focus and visible visibilitychange, and 404 invalidates the draft attachment and blocks sending", async () => {
	let renewCalls = 0;
	let clearedTimer = null;
	const winListeners = new Map();
	const docListeners = new Map();
	const fakeDoc = {
		visibilityState: "hidden",
		addEventListener(type, listener) {
			docListeners.set(type, listener);
		},
		removeEventListener(type, listener) {
			if (docListeners.get(type) === listener) docListeners.delete(type);
		},
	};
	const fakeWin = {
		setInterval(_cb, ms) {
			assert.equal(ms, ATTACHMENT_TOUCH_INTERVAL_MS);
			return 42;
		},
		clearInterval(id) {
			clearedTimer = id;
		},
		addEventListener(type, listener) {
			winListeners.set(type, listener);
		},
		removeEventListener(type, listener) {
			if (winListeners.get(type) === listener) winListeners.delete(type);
		},
	};

	const unsubscribe = subscribeDraftLeaseRenewal(() => {
		renewCalls += 1;
	}, ATTACHMENT_TOUCH_INTERVAL_MS, fakeWin, fakeDoc);

	// Hidden visibilitychange does not renew
	docListeners.get("visibilitychange")?.();
	assert.equal(renewCalls, 0);

	// Returning visible triggers immediate renewal
	fakeDoc.visibilityState = "visible";
	docListeners.get("visibilitychange")?.();
	assert.equal(renewCalls, 1);

	// Window focus triggers immediate renewal
	winListeners.get("focus")?.();
	assert.equal(renewCalls, 2);

	unsubscribe();
	assert.equal(clearedTimer, 42);
	assert.equal(winListeners.size, 0);
	assert.equal(docListeners.size, 0);

	// 404 from touchAttachment expires only the matching attachment and blocks sending via canSendComposerPayload
	let draftItems = [
		{
			id: "local-1",
			serverId: "srv-expired",
			filename: "old.pdf",
			mediaType: "application/pdf",
			size: 100,
			url: "blob:1",
			status: "done",
			progress: 100,
		},
		{
			id: "local-2",
			serverId: "srv-transient",
			filename: "keep.txt",
			mediaType: "text/plain",
			size: 50,
			url: "blob:2",
			status: "done",
			progress: 100,
		},
	];

	await renewDraftAttachmentLeases({
		items: draftItems,
		touch: async (serverId) => {
			if (serverId === "srv-expired") {
				throw { status: 404, message: "Not Found" };
			}
			throw { status: 503, message: "Transient" };
		},
		onExpired: (targetId, serverId) => {
			draftItems = markDraftAttachmentExpired(draftItems, targetId, serverId);
		},
	});

	assert.equal(draftItems[0].status, "error");
	assert.equal(draftItems[0].serverId, undefined);
	assert.equal(draftItems[0].progress, 0);
	assert.equal(draftItems[0].errorMessage, EXPIRED_ATTACHMENT_MESSAGE);

	// Transient non-404 errors keep the attachment valid
	assert.equal(draftItems[1].status, "done");
	assert.equal(draftItems[1].serverId, "srv-transient");

	// Existing send gate blocks sending while expired attachment is present
	const gate = canSendComposerPayload({
		text: "请查收",
		attachments: draftItems,
		sending: false,
	});
	assert.equal(gate.canSend, false);
	assert.equal(gate.reason, "error");
	assert.ok(gate.hint);
});

test("touchAttachment aborts hanging fetch on timeout, releases inFlightServerIds in finally, and succeeds on next retry", async () => {
	assert.match(api, /AbortController/);
	assert.match(api, /ATTACHMENT_TOUCH_TIMEOUT_MS/);

	const originalFetch = globalThis.fetch;
	let fetchCalls = 0;
	let firstAborted = false;

	globalThis.fetch = (_url, init) => {
		fetchCalls += 1;
		const attempt = fetchCalls;
		if (attempt === 1) {
			return new Promise((_resolve, reject) => {
				init?.signal?.addEventListener(
					"abort",
					() => {
						firstAborted = true;
						reject(new DOMException("Aborted", "AbortError"));
					},
					{ once: true },
				);
			});
		}
		return Promise.resolve({
			ok: true,
			status: 200,
			statusText: "OK",
			json: async () => ({ id: "srv-hang", last_touched: "2026-11-27T08:00:00Z" }),
		});
	};

	try {
		const draftItems = [
			{
				id: "local-hang",
				serverId: "srv-hang",
				filename: "spec.pdf",
				mediaType: "application/pdf",
				size: 128,
				url: "blob:hang",
				status: "done",
				progress: 100,
			},
		];
		const inFlightServerIds = new Set();
		let expiredCalls = 0;

		const firstRenewal = renewDraftAttachmentLeases({
			items: draftItems,
			touch: serverId => touchAttachment(serverId, { timeoutMs: 25 }),
			onExpired: () => {
				expiredCalls += 1;
			},
			inFlightServerIds,
		});

		// While the first touch request is still in-flight, duplicate renewals are skipped
		assert.equal(inFlightServerIds.has("srv-hang"), true);
		await renewDraftAttachmentLeases({
			items: draftItems,
			touch: serverId => touchAttachment(serverId, { timeoutMs: 25 }),
			onExpired: () => {
				expiredCalls += 1;
			},
			inFlightServerIds,
		});
		assert.equal(fetchCalls, 1);

		// Wait for timeout to abort the hanging fetch and settle the first renewal
		await firstRenewal;
		assert.equal(firstAborted, true);
		assert.equal(inFlightServerIds.has("srv-hang"), false, "inFlightServerIds must be cleared after timeout");
		assert.equal(expiredCalls, 0, "timeout must not falsely mark attachment expired");

		// Next renewal must not be wedged and succeeds on retry
		await renewDraftAttachmentLeases({
			items: draftItems,
			touch: serverId => touchAttachment(serverId, { timeoutMs: 100 }),
			onExpired: () => {
				expiredCalls += 1;
			},
			inFlightServerIds,
		});
		assert.equal(fetchCalls, 2);
		assert.equal(inFlightServerIds.has("srv-hang"), false);

		// Standalone touchAttachment rejects with ApiError on timeout even if fetch ignores signal
		globalThis.fetch = () => new Promise(() => {});
		await assert.rejects(
			() => touchAttachment("srv-hang", { timeoutMs: 20 }),
			err => err instanceof ApiError && err.status === 0,
		);
	} finally {
		globalThis.fetch = originalFetch;
	}
});

