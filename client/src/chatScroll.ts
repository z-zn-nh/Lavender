export const CHAT_NEAR_BOTTOM_PX = 100;

export interface ChatScrollMetrics {
	scrollTop: number;
	scrollHeight: number;
	clientHeight: number;
}

export function chatDistanceFromBottom(metrics: ChatScrollMetrics): number {
	return Math.max(0, metrics.scrollHeight - metrics.scrollTop - metrics.clientHeight);
}

export function isNearChatBottom(metrics: ChatScrollMetrics, threshold = CHAT_NEAR_BOTTOM_PX): boolean {
	return chatDistanceFromBottom(metrics) <= threshold;
}

export function canScrollChat(metrics: ChatScrollMetrics, minOverflowPx = 24): boolean {
	return metrics.scrollHeight - metrics.clientHeight > minOverflowPx;
}

export type ChatScrollUpdateReason = "send" | "content" | "resize" | "scroll" | "jump";

export interface ChatAutoFollowState {
	autoFollow: boolean;
	showScrollToBottom: boolean;
}

export function reduceChatAutoFollow(
	prev: ChatAutoFollowState,
	metrics: ChatScrollMetrics,
	reason: ChatScrollUpdateReason,
	threshold = CHAT_NEAR_BOTTOM_PX,
): ChatAutoFollowState {
	if (reason === "send" || reason === "jump") {
		return { autoFollow: true, showScrollToBottom: false };
	}
	if (reason === "scroll") {
		const near = isNearChatBottom(metrics, threshold);
		return {
			autoFollow: near,
			showScrollToBottom: !near && canScrollChat(metrics),
		};
	}
	if (prev.autoFollow) {
		return { autoFollow: true, showScrollToBottom: false };
	}
	return {
		autoFollow: false,
		showScrollToBottom: canScrollChat(metrics),
	};
}

export const THREAD_NEAR_BOTTOM_PX = 40;
export const THREAD_JUMP_BUTTON_PX = 120;
export const THREAD_USER_INPUT_COOLDOWN_MS = 150;

export interface ThreadAutoFollowOptions {
	lastUserInputAt?: number;
	now?: number;
	nearBottomPx?: number;
	jumpButtonPx?: number;
	cooldownMs?: number;
}

export function isThreadScrollInUserCooldown(
	lastUserInputAt: number,
	now: number,
	cooldownMs = THREAD_USER_INPUT_COOLDOWN_MS,
): boolean {
	if (lastUserInputAt <= 0 || now < lastUserInputAt) {
		return false;
	}
	return now - lastUserInputAt <= cooldownMs;
}

export function shouldThreadAutoScroll(
	autoFollow: boolean,
	lastUserInputAt: number,
	now: number,
	cooldownMs = THREAD_USER_INPUT_COOLDOWN_MS,
): boolean {
	return autoFollow && !isThreadScrollInUserCooldown(lastUserInputAt, now, cooldownMs);
}

export function reduceThreadAutoFollow(
	prev: ChatAutoFollowState,
	metrics: ChatScrollMetrics,
	reason: ChatScrollUpdateReason,
	options: ThreadAutoFollowOptions = {},
): ChatAutoFollowState {
	const nearBottomPx = options.nearBottomPx ?? THREAD_NEAR_BOTTOM_PX;
	const jumpButtonPx = options.jumpButtonPx ?? THREAD_JUMP_BUTTON_PX;
	const cooldownMs = options.cooldownMs ?? THREAD_USER_INPUT_COOLDOWN_MS;
	const lastUserInputAt = options.lastUserInputAt ?? 0;
	const now = options.now ?? 0;

	if (reason === "send" || reason === "jump") {
		return { autoFollow: true, showScrollToBottom: false };
	}

	const dist = chatDistanceFromBottom(metrics);
	const showJump = dist > jumpButtonPx && canScrollChat(metrics);
	const inCooldown = isThreadScrollInUserCooldown(lastUserInputAt, now, cooldownMs);

	if (reason === "scroll") {
		const near = dist <= nearBottomPx;
		return {
			autoFollow: inCooldown ? false : near,
			showScrollToBottom: showJump,
		};
	}

	if (inCooldown) {
		return {
			autoFollow: false,
			showScrollToBottom: showJump,
		};
	}

	if (prev.autoFollow) {
		return { autoFollow: true, showScrollToBottom: false };
	}

	return {
		autoFollow: false,
		showScrollToBottom: showJump,
	};
}
