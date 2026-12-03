import assert from "node:assert/strict";
import test from "node:test";

import {
	CHAT_NEAR_BOTTOM_PX,
	THREAD_JUMP_BUTTON_PX,
	THREAD_NEAR_BOTTOM_PX,
	THREAD_USER_INPUT_COOLDOWN_MS,
	isNearChatBottom,
	isThreadScrollInUserCooldown,
	reduceChatAutoFollow,
	reduceThreadAutoFollow,
	shouldThreadAutoScroll,
} from "../src/chatScroll.ts";

test("main chat scroll constants and CHAT_NEAR_BOTTOM_PX=100 behavior remain unchanged", () => {
	assert.equal(CHAT_NEAR_BOTTOM_PX, 100);
	assert.equal(
		isNearChatBottom({ scrollTop: 900, scrollHeight: 1500, clientHeight: 500 }),
		true,
	);
	assert.equal(
		isNearChatBottom({ scrollTop: 899, scrollHeight: 1500, clientHeight: 500 }),
		false,
	);

	const scrolledAway = reduceChatAutoFollow(
		{ autoFollow: true, showScrollToBottom: false },
		{ scrollTop: 899, scrollHeight: 1500, clientHeight: 500 },
		"scroll",
	);
	assert.deepEqual(scrolledAway, { autoFollow: false, showScrollToBottom: true });

	const nearBottom = reduceChatAutoFollow(
		{ autoFollow: false, showScrollToBottom: true },
		{ scrollTop: 900, scrollHeight: 1500, clientHeight: 500 },
		"scroll",
	);
	assert.deepEqual(nearBottom, { autoFollow: true, showScrollToBottom: false });
});

test("thread scroll pinning uses 40px snap tolerance, 150ms user cooldown, and >120px jump button threshold", () => {
	assert.equal(THREAD_NEAR_BOTTOM_PX, 40);
	assert.equal(THREAD_JUMP_BUTTON_PX, 120);
	assert.equal(THREAD_USER_INPUT_COOLDOWN_MS, 150);

	// Cooldown boundary checks
	assert.equal(isThreadScrollInUserCooldown(0, 100), false);
	assert.equal(isThreadScrollInUserCooldown(1000, 1000), true);
	assert.equal(isThreadScrollInUserCooldown(1000, 1150), true);
	assert.equal(isThreadScrollInUserCooldown(1000, 1151), false);
	assert.equal(isThreadScrollInUserCooldown(1000, 999), false);

	assert.equal(shouldThreadAutoScroll(true, 1000, 1150), false);
	assert.equal(shouldThreadAutoScroll(true, 1000, 1151), true);
	assert.equal(shouldThreadAutoScroll(false, 0, 2000), false);
});

test("reduceThreadAutoFollow honors 40px snap and >120px jump button hysteresis", () => {
	// distance = 40px -> pinned, no jump button
	const atSnapEdge = reduceThreadAutoFollow(
		{ autoFollow: false, showScrollToBottom: true },
		{ scrollTop: 960, scrollHeight: 1500, clientHeight: 500 },
		"scroll",
		{ lastUserInputAt: 0, now: 1000 },
	);
	assert.deepEqual(atSnapEdge, { autoFollow: true, showScrollToBottom: false });

	// distance = 41px -> unpinned, still <= 120px so jump button stays hidden
	const deadZone = reduceThreadAutoFollow(
		{ autoFollow: true, showScrollToBottom: false },
		{ scrollTop: 959, scrollHeight: 1500, clientHeight: 500 },
		"scroll",
		{ lastUserInputAt: 0, now: 1000 },
	);
	assert.deepEqual(deadZone, { autoFollow: false, showScrollToBottom: false });

	// distance = 120px -> still not > 120px
	const atJumpEdge = reduceThreadAutoFollow(
		{ autoFollow: false, showScrollToBottom: false },
		{ scrollTop: 880, scrollHeight: 1500, clientHeight: 500 },
		"scroll",
		{ lastUserInputAt: 0, now: 1000 },
	);
	assert.deepEqual(atJumpEdge, { autoFollow: false, showScrollToBottom: false });

	// distance = 121px -> shows jump button
	const pastJumpEdge = reduceThreadAutoFollow(
		{ autoFollow: false, showScrollToBottom: false },
		{ scrollTop: 879, scrollHeight: 1500, clientHeight: 500 },
		"scroll",
		{ lastUserInputAt: 0, now: 1000 },
	);
	assert.deepEqual(pastJumpEdge, { autoFollow: false, showScrollToBottom: true });
});

test("reduceThreadAutoFollow prevents scroll stealing during 150ms user input cooldown and re-pins on send/jump", () => {
	// User just wheeled up while still 10px from bottom: within 150ms cooldown, neither scroll nor content may re-pin
	const duringCooldownScroll = reduceThreadAutoFollow(
		{ autoFollow: false, showScrollToBottom: false },
		{ scrollTop: 990, scrollHeight: 1500, clientHeight: 500 },
		"scroll",
		{ lastUserInputAt: 1000, now: 1100 },
	);
	assert.deepEqual(duringCooldownScroll, { autoFollow: false, showScrollToBottom: false });

	const duringCooldownContent = reduceThreadAutoFollow(
		{ autoFollow: true, showScrollToBottom: false },
		{ scrollTop: 800, scrollHeight: 1500, clientHeight: 500 },
		"content",
		{ lastUserInputAt: 1000, now: 1150 },
	);
	assert.deepEqual(duringCooldownContent, { autoFollow: false, showScrollToBottom: true });

	// After cooldown expires (>150ms), pinned content update keeps following bottom
	const afterCooldownContent = reduceThreadAutoFollow(
		{ autoFollow: true, showScrollToBottom: false },
		{ scrollTop: 980, scrollHeight: 1500, clientHeight: 500 },
		"content",
		{ lastUserInputAt: 1000, now: 1151 },
	);
	assert.deepEqual(afterCooldownContent, { autoFollow: true, showScrollToBottom: false });

	// Explicit send or jump always re-pins immediately
	assert.deepEqual(
		reduceThreadAutoFollow(
			{ autoFollow: false, showScrollToBottom: true },
			{ scrollTop: 200, scrollHeight: 1500, clientHeight: 500 },
			"send",
			{ lastUserInputAt: 1000, now: 1010 },
		),
		{ autoFollow: true, showScrollToBottom: false },
	);
	assert.deepEqual(
		reduceThreadAutoFollow(
			{ autoFollow: false, showScrollToBottom: true },
			{ scrollTop: 200, scrollHeight: 1500, clientHeight: 500 },
			"jump",
			{ lastUserInputAt: 1000, now: 1010 },
		),
		{ autoFollow: true, showScrollToBottom: false },
	);
});
