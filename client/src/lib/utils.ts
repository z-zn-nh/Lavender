/**
 * Vendored from Paradev (https://github.com/ParadevAI/Paradev), packages/ui.
 * MIT License, Copyright (c) 2025-2026 Superset Inc.
 * See client/THIRD_PARTY_NOTICES.md for the full license text.
 */
import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
	return twMerge(clsx(inputs));
}
