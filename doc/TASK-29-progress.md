# TASK-29 进展文档

- 日期：2026-11-13
- 状态：已完成复审、修复与验证

## 阶段总结
1. **Spec 与改动通读**：完成 TASK-26、TASK-27、TASK-28（A–E）、TASK-28F、design-v3 核对，确认后端新增模块与前端组件的实现情况。
2. **问题修复与测试补充**：
   - 修复聊天顶部 Router 头像角标未过滤为仅审批卡的问题（`client/src/App.tsx`、`client/tests/fix3.test.mjs`）。
   - 修复 `legacy_entries` 未过滤已取消/一次性/已归档 Task 的问题（`src/lavender/automations.py`、`tests/test_task28_c.py`）。
   - 修复 Coordinator `parse_decision` 在 `REVISE` 无目标内容时仍覆盖 Brief 的问题（`src/lavender/coordinator.py`、`tests/test_task28_e.py`）。
   - 修复 RSS `poll` 在异步函数中同步阻塞请求的问题（`src/lavender/events/sources/rss.py`）。
3. **验证与报告**：前端 `typecheck`、`test`（54/54）、`build` 全过；后端 `test_task28_a..e`、`test_db`、`test_server`（70/70）全过。最终报告已写入 `.gemini-review/TASK-29-report.md`。
