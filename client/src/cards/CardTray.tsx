import type * as React from "react"
import { cn } from "@/lib/utils"

/**
 * Retired 27px double-shell tray per Pine UI unification: preset cards render
 * directly with standard shadcn Card surface & ring-1 ring-foreground/10.
 */
export const CARD_TRAY_SURFACE_CLASS = ""

export function CardTray({
  className,
  children,
  ...props
}: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="card-tray"
      className={cn("min-w-0", className)}
      {...props}
    >
      {children}
    </div>
  )
}
