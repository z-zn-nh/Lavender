import type { WheelEvent } from "react";
import { useEffect, useRef } from "react";
import { createPortal } from "react-dom";
import {
	ChevronLeft,
	ChevronRight,
	File as FileIcon,
	FileArchive,
	FileAudio,
	FileCode,
	FileSpreadsheet,
	FileText,
	FileVideo,
	RotateCw,
	UploadCloud,
	X,
} from "lucide-react";

import {
	classifyFileVisual,
	formatFileSize,
	isImageMediaType,
	splitFilenameForDisplay,
	type ChatAttachment,
	type DraftAttachmentItem,
	type FileCategory,
} from "@/chatAttachments";
import { Button } from "@/components/ui/button";
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogHeader,
	DialogTitle,
} from "@/components/ui/dialog";

function CategoryLucideIcon({ category }: { category: FileCategory }) {
	switch (category) {
		case "pdf":
		case "document":
			return <FileText className="size-4" aria-hidden="true" />;
		case "spreadsheet":
			return <FileSpreadsheet className="size-4" aria-hidden="true" />;
		case "archive":
			return <FileArchive className="size-4" aria-hidden="true" />;
		case "code":
			return <FileCode className="size-4" aria-hidden="true" />;
		case "audio":
			return <FileAudio className="size-4" aria-hidden="true" />;
		case "video":
			return <FileVideo className="size-4" aria-hidden="true" />;
		default:
			return <FileIcon className="size-4" aria-hidden="true" />;
	}
}

export function UploadProgressRing({ progress }: { progress: number }) {
	const clamped = Math.max(0, Math.min(100, progress));
	const r = 10;
	const c = 2 * Math.PI * r;
	const offset = c - (clamped / 100) * c;

	return (
		<svg className="size-6 -rotate-90" viewBox="0 0 24 24" aria-hidden="true">
			<circle
				cx="12"
				cy="12"
				r={r}
				fill="none"
				stroke="currentColor"
				strokeOpacity="0.24"
				strokeWidth="2.5"
			/>
			<circle
				cx="12"
				cy="12"
				r={r}
				fill="none"
				stroke="currentColor"
				strokeWidth="2.5"
				strokeLinecap="round"
				strokeDasharray={c}
				strokeDashoffset={offset}
				className="transition-[stroke-dashoffset] duration-150"
			/>
		</svg>
	);
}

export function FileAttachmentCard({
	filename,
	mediaType,
	size,
	mode = "message",
	status = "done",
	progress = 100,
	errorMessage,
	onRetry,
	onRemove,
}: {
	filename: string;
	mediaType?: string;
	size: number;
	mode?: "draft" | "message";
	status?: "uploading" | "done" | "error";
	progress?: number;
	errorMessage?: string;
	onRetry?: () => void;
	onRemove?: () => void;
}) {
	const visual = classifyFileVisual(mediaType, filename);
	const { stem, extension } = splitFilenameForDisplay(filename);
	const isUploading = status === "uploading";
	const isError = status === "error";

	return (
		<div
			data-slot="file-attachment-card"
			data-mode={mode}
			data-state={status}
			className={`relative h-[64px] shrink-0 select-none ${
				mode === "draft" ? "w-[204px]" : "w-[208px] max-w-full"
			}`}
		>
			<div
				className={`relative flex size-full items-center gap-2.5 overflow-hidden rounded-2xl border px-2.5 py-2 transition-colors ${
					isError
						? "border-destructive bg-destructive/10 ring-1 ring-destructive/70"
						: mode === "draft"
							? "border-border bg-card/95 text-card-foreground shadow-xs"
							: "border-border/70 bg-background/60 text-foreground"
				}`}
			>
				<div
					className={`flex size-10 shrink-0 flex-col items-center justify-center gap-0.5 rounded-xl ${visual.iconTileClass} ${
						isError ? "opacity-55" : ""
					}`}
				>
					<CategoryLucideIcon category={visual.category} />
					<span className="max-w-[36px] truncate text-[9px] font-bold leading-none tracking-tight uppercase">
						{visual.extBadge}
					</span>
				</div>

				<div className="flex min-w-0 flex-1 flex-col justify-center gap-0.5 pr-1">
					<p
						data-slot="file-attachment-name"
						title={filename}
						className="flex min-w-0 items-baseline text-[12px] font-medium leading-[1.3] text-foreground"
					>
						<span className="min-w-0 truncate">{stem}</span>
						{extension && <span className="shrink-0 whitespace-nowrap">{extension}</span>}
					</p>
					{isError ? (
						<p
							title={errorMessage ?? "上传失败"}
							className="truncate text-[11px] font-medium leading-tight text-destructive"
						>
							{errorMessage ?? "上传失败"}
						</p>
					) : isUploading ? (
						<p className="truncate text-[11px] tabular-nums leading-tight text-muted-foreground">
							{`读取中 ${Math.round(progress)}% · ${formatFileSize(size)}`}
						</p>
					) : (
						<p className="truncate text-[11px] leading-tight text-muted-foreground">
							{`${formatFileSize(size)} · ${visual.typeLabel}`}
						</p>
					)}
				</div>

				{isUploading && (
					<>
						<div className="shrink-0 text-primary">
							<UploadProgressRing progress={progress} />
						</div>
						<div
							aria-hidden="true"
							className="pointer-events-none absolute inset-x-0 bottom-0 h-[2.5px] bg-border/50"
						>
							<div
								className="h-full bg-primary transition-[width] duration-150"
								style={{ width: `${Math.max(4, Math.min(100, progress))}%` }}
							/>
						</div>
					</>
				)}

				{isError && onRetry && (
					<button
						type="button"
						onClick={onRetry}
						aria-label={`重试 ${filename}`}
						className="flex size-7 shrink-0 items-center justify-center rounded-full bg-destructive/15 text-destructive transition-colors hover:bg-destructive hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-destructive"
					>
						<RotateCw className="size-3.5" />
					</button>
				)}
			</div>

			{mode === "draft" && onRemove && (
				<button
					type="button"
					onClick={event => {
						event.stopPropagation();
						onRemove();
					}}
					aria-label={`移除 ${filename}`}
					className="absolute -top-1.5 -right-1.5 z-20 flex size-[18px] items-center justify-center rounded-full border border-border bg-background/95 text-foreground/80 shadow-xs transition-colors hover:border-destructive hover:bg-destructive hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
				>
					<X className="size-2.5" strokeWidth={2.5} />
				</button>
			)}
		</div>
	);
}

export function DraftImageCard({
	attachment,
	onPreviewImage,
	onRetry,
	onRemove,
}: {
	attachment: DraftAttachmentItem;
	onPreviewImage?: () => void;
	onRetry?: () => void;
	onRemove: () => void;
}) {
	const isUploading = attachment.status === "uploading";
	const isError = attachment.status === "error";
	const isDone = attachment.status === "done";

	return (
		<div
			data-slot="composer-image-card"
			data-state={attachment.status}
			className="relative size-[68px] shrink-0 select-none"
		>
			<div
				className={`relative flex size-full items-center justify-center overflow-hidden rounded-2xl border transition-colors ${
					isError
						? "border-destructive bg-destructive/10 ring-1 ring-destructive/75"
						: "border-border bg-card shadow-xs"
				}`}
			>
				<img
					src={attachment.url}
					alt={attachment.filename}
					className={`size-full object-cover ${isError || isUploading ? "opacity-55" : ""}`}
				/>

				{isDone && onPreviewImage && (
					<button
						type="button"
						onClick={onPreviewImage}
						aria-label={`放大预览 ${attachment.filename}`}
						className="absolute inset-0 z-10 cursor-pointer rounded-2xl outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset"
					/>
				)}

				{isUploading && (
					<>
						<div className="absolute inset-0 z-10 flex flex-col items-center justify-center gap-0.5 rounded-2xl bg-black/50 text-white">
							<UploadProgressRing progress={attachment.progress} />
							<span className="text-[9px] font-medium tabular-nums">
								{Math.round(attachment.progress)}%
							</span>
						</div>
						<div
							aria-hidden="true"
							className="pointer-events-none absolute inset-x-0 bottom-0 z-10 h-[2.5px] bg-white/25"
						>
							<div
								className="h-full bg-white transition-[width] duration-150"
								style={{ width: `${Math.max(4, Math.min(100, attachment.progress))}%` }}
							/>
						</div>
					</>
				)}

				{isError && onRetry && (
					<button
						type="button"
						onClick={onRetry}
						aria-label={`重试 ${attachment.filename}`}
						title={attachment.errorMessage ? `${attachment.filename}：${attachment.errorMessage}` : attachment.filename}
						className="absolute inset-0 z-10 flex cursor-pointer flex-col items-center justify-center gap-0.5 rounded-2xl bg-destructive/20 text-destructive transition-colors hover:bg-destructive/30 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-destructive focus-visible:ring-inset"
					>
						<RotateCw className="size-4" />
						<span className="text-[10px] font-medium">重试</span>
					</button>
				)}

				{isError && !onRetry && (
					<div
						title={attachment.errorMessage ? `${attachment.filename}：${attachment.errorMessage}` : attachment.filename}
						className="absolute inset-0 z-10 flex flex-col items-center justify-center px-1 text-center rounded-2xl bg-destructive/20 text-destructive"
					>
						<span className="text-[10px] font-medium leading-tight">不支持</span>
					</div>
				)}
			</div>

			<button
				type="button"
				onClick={event => {
					event.stopPropagation();
					onRemove();
				}}
				aria-label={`移除 ${attachment.filename}`}
				className="absolute -top-1.5 -right-1.5 z-20 flex size-[18px] items-center justify-center rounded-full border border-border bg-background/95 text-foreground/80 shadow-xs transition-colors hover:border-destructive hover:bg-destructive hover:text-white focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
			>
				<X className="size-2.5" strokeWidth={2.5} />
			</button>
		</div>
	);
}

export function DraftAttachmentStrip({
	attachments,
	onPreviewImage,
	onRetry,
	onRemove,
}: {
	attachments: readonly DraftAttachmentItem[];
	onPreviewImage: (attachment: DraftAttachmentItem) => void;
	onRetry: (id: string) => void;
	onRemove: (id: string) => void;
}) {
	const stripRef = useRef<HTMLDivElement | null>(null);

	if (attachments.length === 0) return null;

	function handleWheel(event: WheelEvent<HTMLDivElement>) {
		const el = stripRef.current;
		if (!el || el.scrollWidth <= el.clientWidth) return;
		if (Math.abs(event.deltaY) > Math.abs(event.deltaX)) {
			event.preventDefault();
			el.scrollLeft += event.deltaY;
		}
	}

	return (
		<div
			ref={stripRef}
			data-slot="composer-attachment-strip"
			onWheel={handleWheel}
			className="scrollbar-none flex w-full items-center gap-2 overflow-x-auto px-1 pt-2 pb-1"
		>
			{attachments.map(item => {
				const retryHandler = item.retryable === false ? undefined : () => onRetry(item.id);
				return isImageMediaType(item.mediaType, item.filename) ? (
					<DraftImageCard
						key={item.id}
						attachment={item}
						onPreviewImage={() => onPreviewImage(item)}
						onRetry={retryHandler}
						onRemove={() => onRemove(item.id)}
					/>
				) : (
					<FileAttachmentCard
						key={item.id}
						filename={item.filename}
						mediaType={item.mediaType}
						size={item.size}
						mode="draft"
						status={item.status}
						progress={item.progress}
						errorMessage={item.errorMessage}
						onRetry={retryHandler}
						onRemove={() => onRemove(item.id)}
					/>
				);
			})}
		</div>
	);
}

const PHOTO_STACK_PRESETS: Record<
	number,
	Array<{ rotate: number; translateY: number; zIndex: number }>
> = {
	2: [
		{ rotate: -6, translateY: 4, zIndex: 1 },
		{ rotate: 5, translateY: -6, zIndex: 2 },
	],
	3: [
		{ rotate: -7, translateY: 6, zIndex: 1 },
		{ rotate: 3, translateY: -7, zIndex: 2 },
		{ rotate: 8, translateY: 5, zIndex: 3 },
	],
	4: [
		{ rotate: -7, translateY: 8, zIndex: 1 },
		{ rotate: 3, translateY: -8, zIndex: 2 },
		{ rotate: -3, translateY: 6, zIndex: 3 },
		{ rotate: 8, translateY: -4, zIndex: 4 },
	],
};

export function ScatteredPhotoStack({
	images,
	onOpenImagePreview,
}: {
	images: ChatAttachment[];
	onOpenImagePreview: (images: ChatAttachment[], index: number) => void;
}) {
	if (images.length === 0) return null;
	const visibleImages = images.slice(0, 4);
	const extraCount = images.length > 4 ? images.length - 4 : 0;
	const layout = PHOTO_STACK_PRESETS[visibleImages.length] ?? PHOTO_STACK_PRESETS[4];
	const overlapClass =
		visibleImages.length === 2
			? "-ml-9 sm:-ml-10"
			: visibleImages.length === 3
				? "-ml-10 sm:-ml-12"
				: "-ml-12 sm:-ml-14";

	return (
		<div
			data-slot="scattered-photo-stack"
			className="flex max-w-full items-center px-2 py-3.5 select-none"
		>
			{visibleImages.map((img, idx) => {
				const pose = layout[idx] ?? { rotate: 0, translateY: 0, zIndex: idx + 1 };
				const isTopmost = idx === visibleImages.length - 1;
				return (
					<button
						key={img.id}
						type="button"
						onClick={() => onOpenImagePreview(images, idx)}
						aria-label={`预览图片 ${img.filename}（第 ${idx + 1} / ${images.length} 张）`}
						style={{
							transform: `translateY(${pose.translateY}px) rotate(${pose.rotate}deg)`,
							zIndex: pose.zIndex,
						}}
						className={`group relative h-[148px] w-[104px] shrink-0 cursor-pointer overflow-hidden rounded-[20px] bg-card shadow-[0_10px_28px_-6px_rgba(0,0,0,0.28),0_4px_12px_-4px_rgba(0,0,0,0.14)] ring-1 ring-black/10 transition-[transform,box-shadow] duration-200 outline-none hover:z-20! hover:-translate-y-1.5 hover:scale-[1.03] hover:shadow-[0_16px_36px_-6px_rgba(0,0,0,0.34)] focus-visible:z-20! focus-visible:ring-2 focus-visible:ring-ring dark:shadow-[0_14px_32px_-6px_rgba(0,0,0,0.65)] dark:ring-white/15 sm:h-[170px] sm:w-[120px] ${
							idx > 0 ? overlapClass : ""
						}`}
					>
						<img
							src={img.url}
							alt={img.filename}
							className="size-full object-cover"
						/>
						{isTopmost && extraCount > 0 && (
							<span className="absolute right-2.5 bottom-2.5 rounded-full bg-black/65 px-2.5 py-0.5 text-xs font-semibold text-white shadow-sm ring-1 ring-white/25 backdrop-blur-md">
								+{extraCount}
							</span>
						)}
					</button>
				);
			})}
		</div>
	);
}

export function ImagePreviewDialog({
	gallery,
	onClose,
	onSelectIndex,
}: {
	gallery: { images: ChatAttachment[]; index: number } | null;
	onClose: () => void;
	onSelectIndex: (nextIndex: number) => void;
}) {
	const images = gallery?.images ?? [];
	const currentIndex = gallery
		? Math.min(Math.max(gallery.index, 0), Math.max(0, images.length - 1))
		: 0;
	const current = images[currentIndex];

	useEffect(() => {
		if (!gallery || images.length <= 1) return;
		const onKeyDown = (event: KeyboardEvent) => {
			if (event.key === "ArrowLeft") {
				onSelectIndex((currentIndex - 1 + images.length) % images.length);
			} else if (event.key === "ArrowRight") {
				onSelectIndex((currentIndex + 1) % images.length);
			}
		};
		window.addEventListener("keydown", onKeyDown);
		return () => window.removeEventListener("keydown", onKeyDown);
	}, [gallery, images.length, currentIndex, onSelectIndex]);

	return (
		<Dialog open={Boolean(gallery)} onOpenChange={open => !open && onClose()}>
			<DialogContent className="max-w-3xl border-border bg-popover p-4 sm:max-w-3xl">
				<DialogHeader className="pr-8 text-left">
					<DialogTitle className="truncate text-sm font-medium">
						{current?.filename ?? "图片预览"}
					</DialogTitle>
					<DialogDescription className="text-xs">
						{current
							? `${formatFileSize(current.size)}${images.length > 1 ? ` · ${currentIndex + 1} / ${images.length}` : ""}`
							: ""}
					</DialogDescription>
				</DialogHeader>

				{current && (
					<div className="flex flex-col gap-3">
						<div className="relative flex items-center justify-center overflow-hidden rounded-xl bg-muted/40 p-2">
							<img
								src={current.url}
								alt={current.filename}
								className="max-h-[70vh] w-auto max-w-full rounded-lg object-contain"
							/>
							{images.length > 1 && (
								<>
									<Button
										type="button"
										variant="secondary"
										size="icon-sm"
										aria-label="上一张"
										onClick={() => onSelectIndex((currentIndex - 1 + images.length) % images.length)}
										className="absolute top-1/2 left-3 -translate-y-1/2"
									>
										<ChevronLeft />
									</Button>
									<Button
										type="button"
										variant="secondary"
										size="icon-sm"
										aria-label="下一张"
										onClick={() => onSelectIndex((currentIndex + 1) % images.length)}
										className="absolute top-1/2 right-3 -translate-y-1/2"
									>
										<ChevronRight />
									</Button>
								</>
							)}
						</div>

						{images.length > 1 && (
							<div
								data-slot="image-preview-thumbnails"
								className="scrollbar-none flex items-center gap-2 overflow-x-auto pb-0.5"
							>
								{images.map((img, idx) => (
									<button
										key={img.id}
										type="button"
										onClick={() => onSelectIndex(idx)}
										aria-label={`切换到第 ${idx + 1} 张图片 ${img.filename}`}
										aria-current={idx === currentIndex ? "true" : undefined}
										className={`size-12 shrink-0 cursor-pointer overflow-hidden rounded-lg border transition-all outline-none focus-visible:ring-2 focus-visible:ring-ring ${
											idx === currentIndex
												? "border-primary ring-2 ring-primary/40"
												: "border-border opacity-60 hover:opacity-100"
										}`}
									>
										<img src={img.url} alt={img.filename} className="size-full object-cover" />
									</button>
								))}
							</div>
						)}
					</div>
				)}
			</DialogContent>
		</Dialog>
	);
}

export function DragDropOverlay({ active }: { active: boolean }) {
	if (!active || typeof document === "undefined") return null;
	return createPortal(
		<div
			data-slot="prompt-input-drop-overlay"
			className="pointer-events-none fixed inset-0 z-50 flex items-center justify-center bg-background/80 p-6"
		>
			<div className="flex flex-col items-center gap-2 rounded-2xl border border-dashed border-border bg-card px-8 py-6 text-center shadow-lg">
				<UploadCloud className="size-7 text-primary" aria-hidden="true" />
				<p className="text-sm font-medium text-foreground">松开即可添加附件</p>
				<p className="text-xs text-muted-foreground">支持图片与常用文档、表格、压缩包、代码文件</p>
			</div>
		</div>,
		document.body,
	);
}
