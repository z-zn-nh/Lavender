import type { CSSProperties } from "react";
import type { BotState } from "./workspaceModel";

export type IconName = "inbox" | "clock" | "plug" | "settings" | "panel" | "more" | "arrow" | "close" | "check" | "back" | "file" | "minimize" | "maximize" | "restore";
const paths: Record<IconName, string> = {
  inbox: "M4 4h16v15H4z M4 12h5l2 3h2l2-3h5",
  clock: "M12 8v5l3 2 M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0",
  plug: "M9 3v5m6-5v5M7 8h10v4a5 5 0 0 1-10 0V8zm5 9v4",
  settings: "m9 3-1 3-3 1-2 3 2 2v3l3 2 1 3h6l1-3 3-2v-3l2-2-2-3-3-1-1-3z M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0",
  panel: "M4 4h16v16H4z M9 4v16",
  more: "M5 12h.01M12 12h.01M19 12h.01",
  arrow: "M12 19V5m-6 6 6-6 6 6",
  close: "m6 6 12 12M6 18 18 6",
  check: "m5 12 4 4L19 6",
  back: "M19 12H5m6-6-6 6 6 6",
  file: "M14 3H5v18h14V8zm0 0v5h5M8 12h8m-8 4h6",
  minimize: "M5 12h14",
  maximize: "M5 5h14v14H5z",
  restore: "M8 8h11v11H8z M5 16V5h11",
};
export function Icon({ name, size = 18 }: { name: IconName; size?: number }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
    strokeWidth={name === "more" ? 3.5 : 1.6} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d={paths[name]} />
  </svg>;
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
