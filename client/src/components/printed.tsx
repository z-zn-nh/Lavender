/**
 * Lightweight output & diff presentation built on Pine's CodeBlock primitives
 * (https://github.com/pmndre/pine, commit 2f42823d).
 * MIT License, Copyright (c) 2026 Paul Henschel.
 * See client/THIRD_PARTY_NOTICES.md for the full license text.
 */
import { FileCodeIcon } from "lucide-react";
import {
	CodeBlock,
	CodeBlockActions,
	CodeBlockContent,
	CodeBlockCopyButton,
	CodeBlockHeader,
	CodeBlockLine,
	CodeBlockTitle,
} from "@/components/ai-elements/code-block";
import { cn } from "@/lib/utils";

export interface PrintedProps {
	text: string;
	title?: string;
	variant?: "default" | "destructive";
	copyable?: boolean;
	wrap?: boolean;
	className?: string;
	contentClassName?: string;
}

/**
 * Compact monospace output block for tool outputs, command transcripts, and logs.
 */
export function Printed({
	text,
	title,
	variant = "default",
	copyable = true,
	wrap = true,
	className,
	contentClassName,
}: PrintedProps) {
	return (
		<CodeBlock size="sm" variant={variant} className={className}>
			{title ? (
				<CodeBlockHeader>
					<CodeBlockTitle>{title}</CodeBlockTitle>
					{copyable ? (
						<CodeBlockActions>
							<CodeBlockCopyButton value={text} />
						</CodeBlockActions>
					) : null}
				</CodeBlockHeader>
			) : copyable ? (
				<CodeBlockActions>
					<CodeBlockCopyButton value={text} />
				</CodeBlockActions>
			) : null}
			<CodeBlockContent wrap={wrap} className={cn("max-h-64 select-text", contentClassName)}>
				{text}
			</CodeBlockContent>
		</CodeBlock>
	);
}

export interface DiffLine {
	kind: "context" | "added" | "removed" | "hunk";
	text: string;
}

/**
 * Computes a simple line-oriented diff between `before` and `after`, or parses a
 * unified diff string when passed directly via `unified`.
 */
export function buildDiffLines({
	unified,
	before,
	after,
}: {
	unified?: string;
	before?: string;
	after?: string;
}): DiffLine[] {
	if (typeof unified === "string") {
		return unified.replace(/\r\n/g, "\n").split("\n").map((line) => {
			if (line.startsWith("+") && !line.startsWith("+++")) return { kind: "added", text: line.slice(1) };
			if (line.startsWith("-") && !line.startsWith("---")) return { kind: "removed", text: line.slice(1) };
			if (line.startsWith("@@")) return { kind: "hunk", text: line };
			return { kind: "context", text: line.startsWith(" ") ? line.slice(1) : line };
		});
	}
	const oldLines = (before ?? "").replace(/\r\n/g, "\n").split("\n");
	const newLines = (after ?? "").replace(/\r\n/g, "\n").split("\n");
	const maxPrefix = Math.min(oldLines.length, newLines.length);
	let prefix = 0;
	while (prefix < maxPrefix && oldLines[prefix] === newLines[prefix]) prefix += 1;
	let oldEnd = oldLines.length - 1;
	let newEnd = newLines.length - 1;
	while (oldEnd >= prefix && newEnd >= prefix && oldLines[oldEnd] === newLines[newEnd]) {
		oldEnd -= 1;
		newEnd -= 1;
	}
	const result: DiffLine[] = [];
	const contextLead = Math.max(0, prefix - 2);
	if (contextLead > 0) result.push({ kind: "hunk", text: `@@ -${contextLead + 1} +${contextLead + 1} @@` });
	for (let i = contextLead; i < prefix; i += 1) {
		result.push({ kind: "context", text: oldLines[i] });
	}
	for (let i = prefix; i <= oldEnd; i += 1) {
		result.push({ kind: "removed", text: oldLines[i] });
	}
	for (let i = prefix; i <= newEnd; i += 1) {
		result.push({ kind: "added", text: newLines[i] });
	}
	const suffixTail = Math.min(oldLines.length, oldEnd + 3);
	for (let i = oldEnd + 1; i < suffixTail; i += 1) {
		result.push({ kind: "context", text: oldLines[i] });
	}
	return result;
}

export interface DiffViewProps {
	title?: string;
	unified?: string;
	before?: string;
	after?: string;
	className?: string;
	contentClassName?: string;
}

/**
 * Unified diff renderer built on CodeBlock size="sm" + Pine --add/--del line tokens.
 */
export function DiffView({
	title,
	unified,
	before,
	after,
	className,
	contentClassName,
}: DiffViewProps) {
	const lines = buildDiffLines({ unified, before, after });
	const rawCopy =
		unified ??
		lines
			.map((l) => (l.kind === "added" ? `+${l.text}` : l.kind === "removed" ? `-${l.text}` : ` ${l.text}`))
			.join("\n");
	return (
		<CodeBlock size="sm" className={className}>
			{title ? (
				<CodeBlockHeader>
					<CodeBlockTitle>
						<FileCodeIcon />
						{title}
					</CodeBlockTitle>
					<CodeBlockActions>
						<CodeBlockCopyButton value={rawCopy} />
					</CodeBlockActions>
				</CodeBlockHeader>
			) : (
				<CodeBlockActions>
					<CodeBlockCopyButton value={rawCopy} />
				</CodeBlockActions>
			)}
			<CodeBlockContent wrap className={cn("max-h-56 select-text", contentClassName)}>
				{lines.map((line, idx) => (
					<CodeBlockLine
						key={idx}
						variant={
							line.kind === "added"
								? "added"
								: line.kind === "removed"
									? "removed"
									: line.kind === "hunk"
										? "highlighted"
										: "default"
						}
					>
						{line.text}
					</CodeBlockLine>
				))}
			</CodeBlockContent>
		</CodeBlock>
	);
}
