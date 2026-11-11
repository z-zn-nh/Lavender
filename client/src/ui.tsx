import {
	ArrowUp,
	Check,
	ChevronLeft,
	Clock,
	Copy,
	Ellipsis,
	FileText,
	Inbox,
	Minus,
	PanelLeft,
	PanelLeftClose,
	PanelLeftOpen,
	Plug,
	Plus,
	SendHorizontal,
	Settings,
	Square,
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
	| "minimize"
	| "maximize"
	| "restore";

const icons: Record<IconName, ComponentType<SVGProps<SVGSVGElement>>> = {
	inbox: Inbox,
	clock: Clock,
	plug: Plug,
	settings: Settings,
	panel: PanelLeft,
	collapse: PanelLeftClose,
	expand: PanelLeftOpen,
	more: Ellipsis,
	arrow: ArrowUp,
	send: SendHorizontal,
	plus: Plus,
	close: X,
	check: Check,
	back: ChevronLeft,
	file: FileText,
	minimize: Minus,
	maximize: Square,
	restore: Copy,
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

export function Avatar({ state, size = 32, badge = 0 }: { state: BotState; size?: number; badge?: number }) {
	return <span className={`avatar avatar-${state} ${size >= 40 ? "avatar-glow" : ""}`} style={{
		"--avatar-size": `${size}px`, "--ring-width": `${Math.max(1, size * .016)}px`,
		"--ring-gap": `${Math.max(2.5, size * .07)}px`, "--badge-size": `${Math.max(16, size * .22)}px`,
	} as CSSProperties} aria-hidden="true">
		<span className="avatar-ring" />
		{state === "thinking" && <><span className="avatar-ring avatar-ripple-two" /><span className="avatar-ring avatar-ripple-three" /></>}
		<svg viewBox="0 0 100 100"><circle className="avatar-face" cx="50" cy="50" r="50" />
			<g className="avatar-gaze">{state === "stuck" ? <path className="avatar-eyes" d="M30 48h13M57 48h13" strokeWidth="5.5" strokeLinecap="round" />
				: <g className="avatar-eyes"><ellipse cx="36.5" cy="47" rx="5.5" ry="8.5" /><ellipse cx="63.5" cy="47" rx="5.5" ry="8.5" /></g>}</g>
		</svg>
		{badge > 0 && <span className="avatar-badge">{badge}</span>}
	</span>;
}
