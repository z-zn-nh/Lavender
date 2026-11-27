import type * as React from "react"
import { cn } from "@/lib/utils"

/**
 * Shared inner surface classes for all preset cards rendered inside `CardTray`.
 * Keeps 20px rounded corners concentric with the 7px outer tray (`27px`), uses
 * theme-derived `--card-tray-surface-bg` (elevated above bubbles & tray in dark
 * mode), crisp `--card-tray-surface-border`, and `--card-tray-shadow` (top 1px
 * inner highlight + depth shadow in dark mode).
 */
export const CARD_TRAY_SURFACE_CLASS =
  "gap-4 rounded-[20px] border-[color:var(--card-tray-surface-border)] bg-[var(--card-tray-surface-bg)] py-5 text-card-foreground [box-shadow:var(--card-tray-shadow)]"

export function CardTray({
  className,
  children,
  ...props
}: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="card-tray"
      className={cn("card-tray", className)}
      {...props}
    >
      {children}
    </div>
  )
}
