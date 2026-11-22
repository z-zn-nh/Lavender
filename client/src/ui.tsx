import {
	ArrowUp,
	Check,
	ChevronDown,
	ChevronLeft,
	Clock,
	Copy,
	Ellipsis,
	FileText,
	Globe,
	Image as ImageIcon,
	Inbox,
	MessageSquare,
	Minus,
	PanelLeft,
	PanelLeftOpen,
	Paperclip,
	PenLine,
	Plug,
	Plus,
	Search,
	SendHorizontal,
	Settings,
	Sparkles,
	Square,
	Terminal,
	X,
} from "lucide-react";
import type { ComponentType, CSSProperties, SVGProps } from "react";
import type { BotState } from "./workspaceModel";

export type IconName =
	| "inbox"
	| "clock"
	| "plug"
	| "settings"
	| "panel"
	| "collapse"
	| "expand"
	| "more"
	| "arrow"
	| "send"
	| "plus"
	| "close"
	| "check"
	| "back"
	| "file"
	| "search"
	| "chevron"
	| "clip"
	| "minimize"
	| "maximize"
	| "restore"
	| "terminal"
	| "globe"
	| "pencil"
	| "sparkle"
	| "image"
	| "chat";

const icons: Record<IconName, ComponentType<SVGProps<SVGSVGElement>>> = {
	inbox: Inbox,
	clock: Clock,
	plug: Plug,
	settings: Settings,
	panel: PanelLeft,
	collapse: PanelLeft,
	expand: PanelLeftOpen,
	more: Ellipsis,
	arrow: ArrowUp,
	send: SendHorizontal,
	plus: Plus,
	close: X,
	check: Check,
	back: ChevronLeft,
	file: FileText,
	search: Search,
	chevron: ChevronDown,
	clip: Paperclip,
	minimize: Minus,
	maximize: Square,
	restore: Copy,
	terminal: Terminal,
	globe: Globe,
	pencil: PenLine,
	sparkle: Sparkles,
	image: ImageIcon,
	chat: MessageSquare,
};

export function Icon({ name, size = 16, className, strokeWidth }: {
	name: IconName;
	size?: number;
	className?: string;
	strokeWidth?: number;
}) {
	const Glyph = icons[name];
	return <Glyph className={className} width={size} height={size} strokeWidth={strokeWidth ?? 1.75} aria-hidden="true" />;
}

export function Avatar({ state, size = 32, badge = 0, dot = false, color, className }: {
	state: BotState;
	size?: number;
	badge?: number;
	dot?: boolean;
	color?: string;
	className?: string;
}) {
	return <span className={`avatar avatar-${state} ${size >= 40 ? "avatar-glow" : ""}${className ? ` ${className}` : ""}`} style={{
		"--avatar-size": `${size}px`, "--ring-width": `${Math.max(1, size * .016)}px`,
		"--ring-gap": `${Math.max(2.5, size * .07)}px`, "--badge-size": `${Math.max(16, size * .22)}px`,
		...(color ? { "--avatar-color": color } : {}),
	} as CSSProperties} aria-hidden="true">
		<span className="avatar-ring" />
		{state === "thinking" && <><span className="avatar-ring avatar-ripple-two" /><span className="avatar-ring avatar-ripple-three" /></>}
		<svg viewBox="0 0 100 100"><circle className="avatar-face" cx="50" cy="50" r="50" />
			<g className="avatar-gaze">{state === "stuck" ? <path className="avatar-eyes" d="M30 48h13M57 48h13" strokeWidth="5.5" strokeLinecap="round" />
				: <g className="avatar-eyes"><ellipse cx="36.5" cy="47" rx="5.5" ry="8.5" /><ellipse cx="63.5" cy="47" rx="5.5" ry="8.5" /></g>}</g>
		</svg>
		{badge > 0 ? <span className="avatar-badge">{badge}</span>
			: dot && state === "waiting" && <span className="absolute right-0 top-0 size-2 rounded-full bg-lav ring-1 ring-background" />}
	</span>;
}

/** Running/waiting Task ball (TASK-31): bounces softly when working, stays calm when waiting. */
export function TaskBall({ working, color, size = 18, index = 0 }: {
	working: boolean;
	color: string;
	size?: number;
	index?: number;
}) {
	return <span
		className={`inline-flex shrink-0 ${working ? "task-ball-bounce" : ""}`}
		style={working ? { animationDelay: `${(index % 4) * 180}ms` } : undefined}>
		<Avatar state={working ? "working" : "waiting"} size={size} color={color} />
	</span>;
}
