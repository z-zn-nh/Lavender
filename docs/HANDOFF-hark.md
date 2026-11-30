# Lavender 开发交接（Hark 编排）

更新：2026-11-30 15:30 CST（本 Hark 接手；上一位 Hark 额度用完，重置后可能回来）

## 运行模式
- 编排者：Hark（不直接改代码），通过 Pi 云端网关 pi.txlan.top 在 PI-Desktop 开会话，cwd `D:\Lavender`，分支 `feat/ui-polish`。
- 循环：Hark 写任务/修复说明 → 实现会话（gpt-6.2-sol，备用 Opus 5.5）完成并提交**单个 commit** → 新开审稿会话（gpt-6.2-sol）审该 commit，输出「结论：通过 / 需修」+ Blocking / Non-blocking + 验证摘要 → 需修则进入下一轮。
- 会话命名：`<阶段> 实现/阻断修复（模型）`、`<阶段> 复审-N（6.2sol 审核 <sha>）`。
- 早期 W5/W6 阶段用 T3 网关（t3.txlan.top，sol 实现、gemini-neon 审稿）；Gemini 额度已用完。
- 设计依据：`docs/design-v5.md`（定稿）、`docs/schema.md`、`docs/v5-design-tokens.md`、`docs/v5-sidebar-spec.md`。

## 当前进度
- V5-1a … V5-4a 已完成并提交（见 git log 11-29 00:00 起）。
- V5-4b/4c（侧栏切换、顶栏审批、Workers 抽屉、只读面板、ThreadView、共享审批卡、工作区同步）：已过 8 轮审稿，最新 HEAD `4bf6ec26`。
- 复审-8 结论：需修。
  - 阻断：服务端时钟领先时，分批 WS 回放被误判为实时帧，触发详情扇出（`client/src/v5WorkspaceModel.ts` 约 1603/1624 行：用 `created_at - 接收时刻` 估算偏差并当作回放上限；`seenLiveEvent` 一旦置位后续帧都按实时处理）。复现：服务端 +1s、HTTP catch-up 503、16 线程 32 帧建连前产生，分两批（0ms/510ms）送达，第二批触发 8 次详情读取。
  - 审稿建议：以服务端回放游标或结束标记区分历史与实时帧，不要用客户端推算的时钟偏差。
  - 非阻断：`client/tests/v5WorkspaceModel.test.mjs` ~2975 对原阻断 1 只做源码字样检查；~2947 迟到帧断言偶发失败。

## 下一步（第 9 轮）
- 修复：服务端 WS 回放显式标记（每帧 `replay: true` 或回放结束帧 `replay_complete`/游标），客户端据此判定历史/实时，删除基于时钟偏差的推断。
- 测试：用实际 hook + 模拟 HTTP/WS + 确定性时钟覆盖分批回放、服务端时钟领先/落后、恢复与重试耗尽、断线取消；把源码字样检查换成行为测试；修掉偶发失败。
- 然后 6.2sol 复审-9。

## 日志
- 2026-11-30 15:30 本 Hark 接手，派发第 9 轮修复。
- 2026-11-30 15:53 +0800｜SHA：本提交（基线 `4bf6ec26`）｜复审-8 第 1 步：`/ws` 固定回放上界，历史帧后发送一次 `replay_complete`，再按序发送实时事件；补齐空回放及跨页并发帧顺序测试，客户端未改｜8 个后端模块：98 通过、1 排除；排除的附件 worker 用例在基线同样失败。
- 2026-11-30 16:07 +0800｜SHA：本提交（基线 `c5022e78`）｜复审-8 第 2 步：客户端以 `replay_complete` 划分历史与实时帧，删除时钟偏差推断，仅保留旧后端 2000ms 兜底；实际 hook 的确定性测试覆盖分批回放及 HTTP 503 重试生命周期｜`pnpm typecheck` 通过，`pnpm test` 239 通过、0 失败。
