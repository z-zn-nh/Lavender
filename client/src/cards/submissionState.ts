import type { CardSubmission, CardValues } from "./types.ts"

/**
 * Composite freeze key tying a card submission to its specific chat message entry.
 * Never use a bare card_id, which would collide if the same card ID is reused.
 */
export function cardFreezeKey(entryId: string, cardId?: string): string {
	return cardId ? `${entryId}::${cardId}` : entryId
}

/**
 * Check whether a card click/submit can proceed.
 * Cards stay unfrozen until a send succeeds; concurrent sends or sendLock rejections
 * block submission without freezing the card so the user can retry.
 */
export function canSubmitCard(params: {
	freezeKey: string
	submittedCards: Record<string, CardSubmission>
	inFlightKeys: ReadonlySet<string>
	sendLocked: boolean
}): boolean {
	if (params.submittedCards[params.freezeKey]) return false
	if (params.inFlightKeys.has(params.freezeKey)) return false
	if (params.sendLocked) return false
	return true
}

export type CardSubmitHandler = (
	submission: CardSubmission,
) => boolean | void | Promise<boolean | void>

export interface CardPendingSubmitResult {
	accepted: boolean
	values: CardValues
	failedSubmission: CardSubmission | null
}

/**
 * Execute an async card submission without committing `nextValues` until `onSubmit`
 * confirms success. On `false` or rejection (e.g. sendLock rejection or HTTP error),
 * `previousValues` is preserved/restored and `failedSubmission` is returned for retry.
 */
export async function runCardSubmitWithRollback(params: {
	previousValues: CardValues
	nextValues: CardValues
	submission: CardSubmission
	onSubmit?: CardSubmitHandler
}): Promise<CardPendingSubmitResult> {
	if (!params.onSubmit) {
		return {
			accepted: true,
			values: params.nextValues,
			failedSubmission: null,
		}
	}
	try {
		const result = await params.onSubmit(params.submission)
		if (result === false) {
			return {
				accepted: false,
				values: params.previousValues,
				failedSubmission: params.submission,
			}
		}
		return {
			accepted: true,
			values: params.nextValues,
			failedSubmission: null,
		}
	} catch {
		return {
			accepted: false,
			values: params.previousValues,
			failedSubmission: params.submission,
		}
	}
}

/**
 * Merge locally confirmed card submissions with event-replayed card replies.
 *
 * Note: until the backend wire protocol supports `reply_to` and `card_reply` on
 * `POST /messages` (currently plain-text only), cross-reload card state degrades
 * to plain text and only local/event-supplied composite keys are matched.
 */
export function resolveSubmittedCards(
	localSubmitted: Record<string, CardSubmission>,
	entries: ReadonlyArray<{
		replyTo?: { message_id: string }
		cardReply?: CardSubmission
	}>,
): Record<string, CardSubmission> {
	const merged: Record<string, CardSubmission> = { ...localSubmitted }
	for (const entry of entries) {
		if (entry.cardReply && entry.replyTo?.message_id) {
			const key = cardFreezeKey(entry.replyTo.message_id, entry.cardReply.card_id)
			merged[key] = entry.cardReply
		}
	}
	return merged
}
