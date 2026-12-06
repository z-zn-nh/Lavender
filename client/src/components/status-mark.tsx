/**
 * Adapted from Pine (https://github.com/pmndre/pine, commit 2f42823d),
 * desktop/src/components/status-mark.tsx.
 * MIT License, Copyright (c) 2026 Paul Henschel.
 * See client/THIRD_PARTY_NOTICES.md for the full license text.
 */
import type { ComponentProps } from "react";
import { XIcon } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Pulse } from "@/components/pulse";
import { cn } from "@/lib/utils";

export type Standing = "waits" | "failed" | "working" | "unread" | "idle";

export const STANDING_WORD: Record<Standing, string> = {
	waits: "待处理",
	failed: "出错",
	working: "运行中",
	unread: "有新结果",
	idle: "空闲",
};

/**
 * Unified column-aligned status mark for sidebar rows and headers:
 * one round mark inside the same `size-4` square box for every state.
 */
export function StatusMark({
	standing,
	label,
	className,
	...props
}: { standing?: Standing; label?: string } & ComponentProps<"span">) {
	if (!standing) return null;
	const ariaLabel = label ?? STANDING_WORD[standing];
	return (
		<span
			data-slot="status-mark"
			data-standing={standing}
			className={cn("grid size-4 shrink-0 place-items-center", className)}
			{...props}
		>
			{standing === "waits" ? (
				<Badge variant="destructive" aria-label={ariaLabel} className="size-4 p-0">
					!
				</Badge>
			) : standing === "failed" ? (
				<Badge variant="destructive" aria-label={ariaLabel} className="size-4 p-0">
					<XIcon />
				</Badge>
			) : standing === "working" ? (
				<Pulse label={ariaLabel} />
			) : standing === "unread" ? (
				<Badge aria-label={ariaLabel} className="size-2 p-0" />
			) : (
				<span aria-hidden="true" className="size-1.5 rounded-full bg-status-idle" />
			)}
		</span>
	);
}
