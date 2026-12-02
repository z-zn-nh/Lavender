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
import { avatarEyeMetrics, pickContrastEyeColor } from "./avatarMetrics";
import type { BotState } from "./workspaceModel";

export { pickContrastEyeColor };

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

const HEXAGON_FACE_PATH =
	"M42.64 6.25 Q50 2 57.36 6.25 L84.21 21.75 Q91.57 26 91.57 34.5 L91.57 65.5 Q91.57 74 84.21 78.25 L57.36 93.75 Q50 98 42.64 93.75 L15.79 78.25 Q8.43 74 8.43 65.5 L8.43 34.5 Q8.43 26 15.79 21.75 Z";

function AvatarRing({ className, working }: { className?: string; working?: boolean }) {
	return <span className={className ? `avatar-ring ${className}` : "avatar-ring"}>
		<svg className="avatar-ring-svg" viewBox="0 0 100 100" aria-hidden="true">
			<path className="avatar-ring-track" d={HEXAGON_FACE_PATH} pathLength={100} vectorEffect="non-scaling-stroke" />
			{working && (
				<path className="avatar-ring-orbit" d={HEXAGON_FACE_PATH} pathLength={100} vectorEffect="non-scaling-stroke" />
			)}
		</svg>
	</span>;
}

export function Avatar({ state, size = 32, badge = 0, dot = false, color, className }: {
	state: BotState;
	size?: number;
	badge?: number;
	dot?: boolean;
	color?: string;
	className?: string;
}) {
	const {
		eyeWidth,
		eyeHeight,
		eyeY,
		leftEyeX,
		rightEyeX,
		eyeRx,
		stuckStrokeWidth,
	} = avatarEyeMetrics(size);
	const eyeColor = color ? pickContrastEyeColor(color) : undefined;

	return <span className={`avatar avatar-${state} ${size >= 40 ? "avatar-glow" : ""}${className ? ` ${className}` : ""}`} style={{
		"--avatar-size": `${size}px`, "--ring-width": `${Math.max(1, size * .016)}px`,
		"--ring-gap": `${Math.max(2.5, size * .07)}px`, "--badge-size": `${Math.max(16, size * .22)}px`,
		...(color ? { "--avatar-color": color, "--avatar-eyes": eyeColor } : {}),
	} as CSSProperties} aria-hidden="true">
		{size >= 40 && (
			<svg className="avatar-glow-svg" viewBox="0 0 100 100" aria-hidden="true">
				<path className="avatar-glow-halo" d={HEXAGON_FACE_PATH} vectorEffect="non-scaling-stroke" />
			</svg>
		)}
		<AvatarRing working={state === "working"} />
		{state === "thinking" && <>
			<AvatarRing className="avatar-ripple-two" />
			<AvatarRing className="avatar-ripple-three" />
		</>}
		<svg viewBox="0 0 100 100">
			<path className="avatar-face" d={HEXAGON_FACE_PATH} />
			<g className="avatar-gaze">
				{state === "stuck"
					? <path className="avatar-eyes" d="M31 49.5h13M56 49.5h13" fill="none" strokeWidth={stuckStrokeWidth} strokeLinecap="round" />
					: <g className="avatar-eyes" stroke="none">
						<rect x={leftEyeX} y={eyeY} width={eyeWidth} height={eyeHeight} rx={eyeRx} />
						<rect x={rightEyeX} y={eyeY} width={eyeWidth} height={eyeHeight} rx={eyeRx} />
					</g>}
			</g>
		</svg>
		{badge > 0 ? <span className="avatar-badge">{badge}</span>
			: dot && state === "waiting" && <span className="absolute right-0 top-0 size-2 rounded-full bg-status-attention ring-1 ring-background" />}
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
