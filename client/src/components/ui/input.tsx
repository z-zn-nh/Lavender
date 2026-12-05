/**
 * Vendored from Paradev (https://github.com/ParadevAI/Paradev), packages/ui.
 * MIT License, Copyright (c) 2025-2026 Superset Inc.
 *
 * Styles adapted from Pine (https://github.com/pmndre/pine, commit 2f42823d), desktop/src/components/ui/input.tsx.
 * MIT License, Copyright (c) 2026 Paul Henschel.
 * See client/THIRD_PARTY_NOTICES.md for the full license text.
 */
import type * as React from "react"

import { cn } from "@/lib/utils"

const inputVariants = {
  default:
    "h-8 w-full min-w-0 rounded-lg border border-input bg-transparent px-2.5 py-1 text-base transition-colors outline-none file:inline-flex file:h-6 file:border-0 file:bg-transparent file:text-sm file:font-medium file:text-foreground placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:pointer-events-none disabled:cursor-not-allowed disabled:bg-input/50 disabled:opacity-50 aria-invalid:border-destructive aria-invalid:ring-3 aria-invalid:ring-destructive/20 md:text-sm dark:bg-input/30 dark:disabled:bg-input/80 dark:aria-invalid:border-destructive/50 dark:aria-invalid:ring-destructive/40",
  ghost: "bg-transparent outline-none text-sm",
}

interface InputProps extends React.ComponentProps<"input"> {
  variant?: keyof typeof inputVariants
}

function Input({ className, type, variant = "default", ...props }: InputProps) {
  return (
    <input
      type={type}
      data-slot="input"
      className={cn(inputVariants[variant], className)}
      {...props}
    />
  )
}

export { Input }
