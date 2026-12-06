/**
 * Adapted from Pine (https://github.com/pmndre/pine, commit 2f42823d), desktop/src/components/ui/skeleton.tsx.
 * MIT License, Copyright (c) 2026 Paul Henschel.
 * See client/THIRD_PARTY_NOTICES.md for the full license text.
 */
import { cn } from "@/lib/utils"

function Skeleton({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      data-slot="skeleton"
      className={cn("h-4 w-full animate-pulse rounded-md bg-muted", className)}
      {...props}
    />
  )
}

export { Skeleton }
