export type AttachmentUploadState = "uploading" | "done" | "error";

export interface ChatAttachment {
	id: string;
	filename: string;
	mediaType: string;
	size: number;
	url: string;
	sha256?: string;
	createdAt?: string;
}

export interface DraftAttachmentItem extends ChatAttachment {
	status: AttachmentUploadState;
	progress: number;
	serverId?: string;
	errorMessage?: string;
	retryable?: boolean;
	isBlobUrl?: boolean;
	file?: File;
}

export type FileCategory =
	| "pdf"
	| "spreadsheet"
	| "document"
	| "archive"
	| "code"
	| "audio"
	| "video"
	| "other";

export interface FileVisualSpec {
	category: FileCategory;
	extBadge: string;
	typeLabel: string;
	iconTileClass: string;
}

export const MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024;
export const ATTACHMENT_TOUCH_INTERVAL_MS = 60 * 60 * 1000;

export function formatFileSize(bytes: number): string {
	if (!Number.isFinite(bytes) || bytes <= 0) return "0 B";
	if (bytes < 1024) return `${bytes} B`;
	const kb = bytes / 1024;
	if (kb < 1024) return `${kb < 10 ? kb.toFixed(1) : Math.round(kb)} KB`;
	const mb = kb / 1024;
	return `${mb < 10 ? mb.toFixed(1) : Math.round(mb)} MB`;
}

export function extractFileExtension(filename: string): string {
	const trimmed = filename.trim();
	const dotIdx = trimmed.lastIndexOf(".");
	if (dotIdx <= 0 || dotIdx === trimmed.length - 1) return "";
	const ext = trimmed.slice(dotIdx + 1).replace(/[^a-zA-Z0-9]/g, "");
	if (!ext || ext.length > 6) return "";
	return ext.toUpperCase();
}

const COMPOUND_EXTENSIONS = [".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst"];

export function splitFilenameForDisplay(filename: string): { stem: string; extension: string } {
	const lower = filename.toLowerCase();
	for (const compound of COMPOUND_EXTENSIONS) {
		if (lower.endsWith(compound) && filename.length > compound.length) {
			return {
				stem: filename.slice(0, -compound.length),
				extension: filename.slice(-compound.length),
			};
		}
	}
	const dotIdx = filename.lastIndexOf(".");
	if (dotIdx <= 0 || dotIdx === filename.length - 1) {
		return { stem: filename, extension: "" };
	}
	const ext = filename.slice(dotIdx);
	if (ext.length > 12 || !/^\.[A-Za-z0-9][A-Za-z0-9_-]*$/.test(ext)) {
		return { stem: filename, extension: "" };
	}
	return { stem: filename.slice(0, dotIdx), extension: ext };
}

export function isImageMediaType(mediaType?: string, filename?: string): boolean {
	const mime = (mediaType ?? "").toLowerCase();
	if (mime.startsWith("image/")) return true;
	const name = (filename ?? "").toLowerCase();
	return /\.(png|jpe?g|gif|webp|svg|bmp|ico|avif)$/.test(name);
}

export function classifyFileVisual(mediaType?: string, filename?: string): FileVisualSpec {
	const mime = (mediaType ?? "").toLowerCase();
	const name = (filename ?? "").toLowerCase();
	const ext = extractFileExtension(filename ?? "");

	if (mime.includes("pdf") || name.endsWith(".pdf")) {
		return {
			category: "pdf",
			extBadge: ext || "PDF",
			typeLabel: "PDF 文档",
			iconTileClass: "bg-red-500/14 text-red-600 dark:bg-red-500/20 dark:text-red-300",
		};
	}

	if (
		mime.includes("spreadsheet")
		|| mime.includes("excel")
		|| mime === "text/csv"
		|| /\.(xlsx|xls|csv|numbers|ods)$/.test(name)
	) {
		return {
			category: "spreadsheet",
			extBadge: ext || "XLS",
			typeLabel: "表格",
			iconTileClass: "bg-emerald-500/14 text-emerald-700 dark:bg-emerald-500/20 dark:text-emerald-300",
		};
	}

	if (
		mime.includes("zip")
		|| mime.includes("compressed")
		|| mime.includes("tar")
		|| mime.includes("archive")
		|| /\.(zip|tar|gz|tgz|rar|7z|bz2|xz)$/.test(name)
	) {
		return {
			category: "archive",
			extBadge: ext || "ZIP",
			typeLabel: "压缩包",
			iconTileClass: "bg-amber-500/15 text-amber-700 dark:bg-amber-500/20 dark:text-amber-300",
		};
	}

	if (
		mime.includes("javascript")
		|| mime.includes("typescript")
		|| mime.includes("json")
		|| mime === "application/xml"
		|| mime === "text/xml"
		|| /\.(ts|tsx|js|jsx|mjs|cjs|py|rs|go|java|c|cpp|h|hpp|cs|rb|php|swift|kt|json|yaml|yml|toml|md|html|css|scss|sh|bash|zsh|sql|xml)$/.test(name)
	) {
		return {
			category: "code",
			extBadge: ext || "CODE",
			typeLabel: "代码",
			iconTileClass: "bg-violet-500/12 text-violet-700 dark:bg-violet-400/20 dark:text-violet-300",
		};
	}

	if (
		mime.includes("word")
		|| mime.includes("document")
		|| mime.includes("presentation")
		|| mime.includes("powerpoint")
		|| mime.startsWith("text/")
		|| /\.(doc|docx|txt|rtf|pages|odt|ppt|pptx|key)$/.test(name)
	) {
		return {
			category: "document",
			extBadge: ext || "DOC",
			typeLabel: "文档",
			iconTileClass: "bg-blue-500/14 text-blue-600 dark:bg-blue-500/20 dark:text-blue-300",
		};
	}

	if (mime.startsWith("audio/") || /\.(mp3|wav|m4a|flac|ogg|aac)$/.test(name)) {
		return {
			category: "audio",
			extBadge: ext || "AUDIO",
			typeLabel: "音频",
			iconTileClass: "bg-cyan-500/14 text-cyan-700 dark:bg-cyan-500/20 dark:text-cyan-300",
		};
	}

	if (mime.startsWith("video/") || /\.(mp4|mov|webm|mkv|avi)$/.test(name)) {
		return {
			category: "video",
			extBadge: ext || "VIDEO",
			typeLabel: "视频",
			iconTileClass: "bg-pink-500/14 text-pink-600 dark:bg-pink-500/20 dark:text-pink-300",
		};
	}

	return {
		category: "other",
		extBadge: ext || "FILE",
		typeLabel: "文件",
		iconTileClass: "bg-muted text-foreground/80 dark:bg-white/12 dark:text-foreground",
	};
}

export function isAttachmentUploadRetryable(error: unknown): boolean {
	if (error && typeof error === "object" && "status" in error) {
		const status = (error as { status?: unknown }).status;
		if (status === 415) return false;
	}
	return true;
}

export function canSendComposerPayload(params: {
	text: string;
	attachments: readonly (Pick<DraftAttachmentItem, "status"> & Partial<Pick<DraftAttachmentItem, "errorMessage" | "retryable">>)[];
	sending: boolean;
}): {
	canSend: boolean;
	reason: "sending" | "uploading" | "error" | "empty" | null;
	hint: string | null;
} {
	if (params.sending) {
		return { canSend: false, reason: "sending", hint: null };
	}
	const firstError = params.attachments.find(item => item.status === "error");
	if (firstError) {
		const detail = firstError.errorMessage?.trim();
		const actionHint = firstError.retryable === false ? "请移除后再发送" : "请重试或移除后再发送";
		return {
			canSend: false,
			reason: "error",
			hint: detail ? `${detail}，${actionHint}` : `有附件处理失败，${actionHint}`,
		};
	}
	const hasUploading = params.attachments.some(item => item.status === "uploading");
	if (hasUploading) {
		return {
			canSend: false,
			reason: "uploading",
			hint: "附件正在上传中，请稍候再发送",
		};
	}
	const hasText = params.text.trim().length > 0;
	const hasAttachments = params.attachments.length > 0;
	if (!hasText && !hasAttachments) {
		return { canSend: false, reason: "empty", hint: null };
	}
	return { canSend: true, reason: null, hint: null };
}

export function buildMessagePayloadWithAttachments(
	trimmedText: string,
	attachments: readonly ChatAttachment[],
): {
	wireContent: string;
	displayText: string | undefined;
} {
	if (attachments.length === 0) {
		return { wireContent: trimmedText, displayText: trimmedText || undefined };
	}
	const names = attachments.map(item => item.filename).join(", ");
	if (!trimmedText) {
		return {
			wireContent: `[附件: ${names}]`,
			displayText: undefined,
		};
	}
	return {
		wireContent: `${trimmedText}\n\n[附件: ${names}]`,
		displayText: trimmedText,
	};
}

export function extractClipboardFiles(clipboardData: DataTransfer | null): File[] {
	if (!clipboardData) return [];
	const files: File[] = [];
	if (clipboardData.items) {
		for (const item of Array.from(clipboardData.items)) {
			if (item.kind === "file") {
				const file = item.getAsFile();
				if (file) files.push(file);
			}
		}
	} else if (clipboardData.files) {
		files.push(...Array.from(clipboardData.files));
	}
	return files;
}

export function resolveAttachmentFilename(file: Pick<File, "name" | "type">, index: number): string {
	const rawName = file.name?.trim();
	if (rawName) return rawName;
	const ext = file.type?.startsWith("image/")
		? file.type.split("/")[1]?.split("+")[0] || "png"
		: "bin";
	return `pasted-${Date.now()}-${index + 1}.${ext}`;
}

export const EXPIRED_ATTACHMENT_MESSAGE = "附件已失效，请重传";

export function isAttachmentNotFoundError(exc: unknown): boolean {
	return (
		typeof exc === "object"
		&& exc !== null
		&& "status" in exc
		&& (exc as { status?: unknown }).status === 404
	);
}

export function markDraftAttachmentExpired(
	items: readonly DraftAttachmentItem[],
	targetId: string,
	serverId: string,
	message = EXPIRED_ATTACHMENT_MESSAGE,
): DraftAttachmentItem[] {
	let changed = false;
	const next = items.map(item => {
		if (item.id !== targetId || item.serverId !== serverId || item.status !== "done") {
			return item;
		}
		changed = true;
		return {
			...item,
			status: "error" as const,
			progress: 0,
			serverId: undefined,
			errorMessage: message,
		};
	});
	return changed ? next : (items as DraftAttachmentItem[]);
}

export async function renewDraftAttachmentLeases(params: {
	items: readonly DraftAttachmentItem[];
	touch: (serverId: string) => Promise<unknown>;
	onExpired: (targetId: string, serverId: string) => void;
	inFlightServerIds?: Set<string>;
}): Promise<void> {
	const targets = params.items.filter(
		(item): item is DraftAttachmentItem & { serverId: string } =>
			item.status === "done" && Boolean(item.serverId),
	);
	await Promise.all(
		targets.map(async item => {
			const serverId = item.serverId;
			if (params.inFlightServerIds?.has(serverId)) return;
			params.inFlightServerIds?.add(serverId);
			try {
				await params.touch(serverId);
			} catch (exc) {
				if (isAttachmentNotFoundError(exc)) {
					params.onExpired(item.id, serverId);
				}
			} finally {
				params.inFlightServerIds?.delete(serverId);
			}
		}),
	);
}

export interface LeaseRenewalWindowTarget {
	setInterval: (cb: () => void, ms: number) => number;
	clearInterval: (id: number) => void;
	addEventListener: (type: "focus", listener: () => void) => void;
	removeEventListener: (type: "focus", listener: () => void) => void;
}

export interface LeaseRenewalDocumentTarget {
	readonly visibilityState?: string;
	addEventListener: (type: "visibilitychange", listener: () => void) => void;
	removeEventListener: (type: "visibilitychange", listener: () => void) => void;
}

export function subscribeDraftLeaseRenewal(
	renew: () => void,
	intervalMs = ATTACHMENT_TOUCH_INTERVAL_MS,
	win: LeaseRenewalWindowTarget = window,
	doc: LeaseRenewalDocumentTarget | undefined = typeof document === "undefined" ? undefined : document,
): () => void {
	const onFocus = () => renew();
	const onVisibilityChange = () => {
		if (!doc || doc.visibilityState === "visible") {
			renew();
		}
	};
	const timer = win.setInterval(renew, intervalMs);
	win.addEventListener("focus", onFocus);
	doc?.addEventListener("visibilitychange", onVisibilityChange);
	return () => {
		win.clearInterval(timer);
		win.removeEventListener("focus", onFocus);
		doc?.removeEventListener("visibilitychange", onVisibilityChange);
	};
}
