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
