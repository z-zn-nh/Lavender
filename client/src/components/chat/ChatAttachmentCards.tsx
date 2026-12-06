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
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogHeader,
	DialogTitle,
} from "@/components/ui/dialog";
import { Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty";
import { Progress } from "@/components/ui/progress";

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
			className="relative h-16 w-52 max-w-full shrink-0 select-none"
		>
			<div
				className={`relative flex size-full items-center gap-2.5 overflow-hidden rounded-lg px-2.5 py-2 ring-1 transition-colors ${
					isError
						? "bg-destructive/10 ring-destructive/70"
						: mode === "draft"
							? "bg-card text-card-foreground ring-foreground/10"
							: "bg-muted/60 text-foreground ring-foreground/10"
				}`}
			>
				<div
					className={`flex size-10 shrink-0 flex-col items-center justify-center gap-0.5 rounded-md ${visual.iconTileClass} ${
						isError ? "opacity-55" : ""
					}`}
				>
					<CategoryLucideIcon category={visual.category} />
					<span className="max-w-9 truncate text-xs font-medium leading-none">
						{visual.extBadge}
					</span>
				</div>

				<div className="flex min-w-0 flex-1 flex-col justify-center gap-0.5 pr-1">
					<p
						data-slot="file-attachment-name"
						title={filename}
						className="flex min-w-0 items-baseline text-xs font-medium leading-snug text-foreground"
					>
						<span className="min-w-0 truncate">{stem}</span>
						{extension && <span className="shrink-0 whitespace-nowrap">{extension}</span>}
					</p>
					{isError ? (
						<p
							title={errorMessage ?? "上传失败"}
							className="truncate text-xs font-medium leading-tight text-destructive"
						>
							{errorMessage ?? "上传失败"}
						</p>
					) : isUploading ? (
						<p className="truncate text-xs tabular-nums leading-tight text-muted-foreground">
							{`读取中 ${Math.round(progress)}% · ${formatFileSize(size)}`}
						</p>
					) : (
						<p className="truncate text-xs leading-tight text-muted-foreground">
							{`${formatFileSize(size)} · ${visual.typeLabel}`}
						</p>
					)}
				</div>

				{isUploading && (
					<>
						<div className="shrink-0 text-primary">
							<UploadProgressRing progress={progress} />
						</div>
						<div aria-hidden="true" className="pointer-events-none absolute inset-x-0 bottom-0">
							<Progress value={Math.max(4, Math.min(100, progress))} className="h-0.5 rounded-none" />
						</div>
					</>
				)}

				{isError && onRetry && (
					<Button
						type="button"
						variant="ghost"
						size="icon-xs"
						onClick={onRetry}
						aria-label={`重试 ${filename}`}
						className="shrink-0 text-destructive hover:text-destructive"
					>
						<RotateCw />
					</Button>
				)}
			</div>

			{mode === "draft" && onRemove && (
				<Button
					type="button"
					variant="outline"
					size="icon-xs"
					onClick={(event) => {
						event.stopPropagation();
						onRemove();
					}}
					aria-label={`移除 ${filename}`}
					className="absolute -top-1.5 -right-1.5 z-20 size-5 bg-background text-muted-foreground hover:text-destructive"
				>
					<X className="size-3" />
				</Button>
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
			className="relative size-16 shrink-0 select-none"
		>
			<div
				className={`relative flex size-full items-center justify-center overflow-hidden rounded-lg ring-1 transition-colors ${
					isError ? "bg-destructive/10 ring-destructive/75" : "bg-card ring-foreground/10"
				}`}
			>
				<img
					src={attachment.url}
					alt={attachment.filename}
					className={`size-full object-cover ${isError || isUploading ? "opacity-55" : ""}`}
				/>

				{isDone && onPreviewImage && (
					<Button
						type="button"
						variant="ghost"
						onClick={onPreviewImage}
						aria-label={`放大预览 ${attachment.filename}`}
						className="absolute inset-0 z-10 h-full w-full p-0 opacity-0 hover:bg-transparent focus-visible:opacity-100"
					/>
				)}

				{isUploading && (
					<>
						<div className="absolute inset-0 z-10 flex flex-col items-center justify-center gap-0.5 rounded-lg bg-background/80 text-foreground">
							<UploadProgressRing progress={attachment.progress} />
							<span className="text-xs font-medium tabular-nums">
								{Math.round(attachment.progress)}%
							</span>
						</div>
						<div aria-hidden="true" className="pointer-events-none absolute inset-x-0 bottom-0 z-10">
							<Progress value={Math.max(4, Math.min(100, attachment.progress))} className="h-0.5 rounded-none" />
						</div>
					</>
				)}

				{isError && onRetry && (
					<Button
						type="button"
						variant="ghost"
						onClick={onRetry}
						aria-label={`重试 ${attachment.filename}`}
						className="absolute inset-0 z-10 flex h-full w-full flex-col items-center justify-center gap-0.5 rounded-lg bg-destructive/20 p-0 text-destructive hover:bg-destructive/30 hover:text-destructive"
					>
						<RotateCw className="size-4" />
						<span className="text-xs font-medium">重试</span>
					</Button>
				)}

				{isError && !onRetry && (
					<div className="absolute inset-0 z-10 flex flex-col items-center justify-center rounded-lg bg-destructive/20 px-1 text-center text-destructive">
						<span className="text-xs font-medium leading-tight">不支持</span>
					</div>
				)}
			</div>

			<Button
				type="button"
				variant="outline"
				size="icon-xs"
				onClick={(event) => {
					event.stopPropagation();
					onRemove();
				}}
				aria-label={`移除 ${attachment.filename}`}
				className="absolute -top-1.5 -right-1.5 z-20 size-5 bg-background text-muted-foreground hover:text-destructive"
			>
				<X className="size-3" />
			</Button>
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
			{attachments.map((item) => {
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

/**
 * Clean Pine-style horizontal image thumbnail strip (replaces angled polaroid fan).
 */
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

	return (
		<div
			data-slot="scattered-photo-stack"
			className="flex max-w-full flex-wrap items-center gap-2 py-1 select-none"
		>
			{visibleImages.map((img, idx) => {
				const isTopmost = idx === visibleImages.length - 1;
				return (
					<Button
						key={img.id}
						type="button"
						variant="ghost"
						onClick={() => onOpenImagePreview(images, idx)}
						aria-label={`预览图片 ${img.filename}（第 ${idx + 1} / ${images.length} 张）`}
						className="relative h-28 w-24 shrink-0 overflow-hidden rounded-lg bg-card p-0 ring-1 ring-foreground/10 hover:ring-foreground/30 sm:h-32 sm:w-28"
					>
						<img src={img.url} alt={img.filename} className="size-full object-cover" />
						{isTopmost && extraCount > 0 && (
							<Badge variant="secondary" className="absolute right-1.5 bottom-1.5">
								+{extraCount}
							</Badge>
						)}
					</Button>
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
		<Dialog open={Boolean(gallery)} onOpenChange={(open) => !open && onClose()}>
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
						<div className="relative flex items-center justify-center overflow-hidden rounded-lg bg-muted/40 p-2">
							<img
								src={current.url}
								alt={current.filename}
								className="max-h-96 w-auto max-w-full rounded-md object-contain"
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
									<Button
										key={img.id}
										type="button"
										variant="ghost"
										onClick={() => onSelectIndex(idx)}
										aria-label={`切换到第 ${idx + 1} 张图片 ${img.filename}`}
										aria-current={idx === currentIndex ? "true" : undefined}
										className={`size-12 shrink-0 overflow-hidden rounded-md p-0 ring-1 ${
											idx === currentIndex
												? "ring-primary opacity-100"
												: "ring-border opacity-60 hover:opacity-100"
										}`}
									>
										<img src={img.url} alt={img.filename} className="size-full object-cover" />
									</Button>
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
			<Empty className="max-w-sm flex-none border bg-card px-8 py-6">
				<EmptyHeader>
					<EmptyMedia variant="icon">
						<UploadCloud className="size-5 text-primary" aria-hidden="true" />
					</EmptyMedia>
					<EmptyTitle>松开即可添加附件</EmptyTitle>
					<EmptyDescription className="text-xs">支持图片与常用文档、表格、压缩包、代码文件</EmptyDescription>
				</EmptyHeader>
			</Empty>
		</div>,
		document.body,
	);
}
