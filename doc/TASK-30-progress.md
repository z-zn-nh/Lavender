# TASK-30 进展记录

## 完成概况
已完成 `TASK-30` 全部后端与前端改造，通过后端 pytest 定向测试及前端 `typecheck`、`test`、`build` 验证。

## 核心改动
1. **手动恢复归档的 Task 不被自动回档**：
   - `src/lavender/db/schema.py` 新增 Migration 14（`tasks.unarchived_at`），重新生成 `docs/schema.md`。
   - `src/lavender/models/rows.py`、`src/lavender/models/api.py`、`src/lavender/db/repository.py`、`src/lavender/tasks/archive.py`、`src/lavender/server.py` 协同支持 `unarchive_task` 写入 `unarchived_at`、`archive_due` 跳过已手动恢复任务、状态发生变更时清除 `unarchived_at`。
2. **新版自动化新建弹窗与列表/暂停开关**：
   - 新增 `client/src/CreateAutomationDialog.tsx` 对接 `POST /automations`（支持 `time` / `event` 触发，与 `remind` / `router_work` 动作，去除一次性非定时 Task 选项）。
   - `client/src/api.ts`、`client/src/useWorkspace.ts`、`client/src/PageView.tsx`、`client/src/App.tsx` 接入 `/automations` 列表与 `PATCH /automations/{id}` 暂停/启用切换。
3. **Library 合并已归档 Task 与侧边栏过滤后台任务**：
   - `client/src/useWorkspace.ts` 增加 `GET /tasks?archived=1` 拉取并在 `client/src/PageView.tsx` 合并至 Library。
   - `client/src/Sidebar.tsx` 在 `sidebarTasks` 中过滤 `kind === "background"`。
4. **遗留文件清理与测试更新**：
   - `RightPanel.tsx` 内联 `MailDetail` 相关实现后，将 `client/src/Inbox.tsx` 与 `client/src/CreateSubscriptionDialog.tsx` 移入 `D:\Lavender\.trash\2026-11-13\`。
   - 更新 `client/tests/{layout,task24,fix3,task23}.test.mjs` 并新增 `client/tests/task30.test.mjs`。
5. **UI 打磨与轻量动效**：
   - 去除侧边栏底部分割线、`SettingsDialog` 无关分割线及过时 Inbox 文案，对齐底栏高度与 `bottom-4`（16px 边距）。
   - `Chat.tsx` 与 `index.css` 将输入区改为单行全圆角胶囊（`border-radius: 22px`，`min-h-[44px]`），左侧 `+` 提供 Radix `DropdownMenu`（附件占位与 `Auto / 需确认` 执行模式切换），右侧发送按钮垂直居中，取消底部快捷键文字并移入 `textarea` 的 `title`。
   - 去掉折叠顶栏重复 `+`（保留在自动化页右上角），补齐视图切换、Router 头像、PageView 过滤条滑动胶囊、RightPanel、Dialog/DropdownMenu 轻量过渡及 `prefers-reduced-motion` 支持。

## 验证结果
- 后端：`.venv\Scripts\python -m pytest -q -p no:cacheprovider --basetemp=D:\Lavender\.pt-gemini-6 tests\test_task28_a.py tests\test_task28_b.py tests\test_task28_c.py tests\test_task28_d.py tests\test_task28_e.py tests\test_db.py tests\test_server.py` → `70 passed, 2 warnings`。
- 前端：`cd D:\Lavender\client; npm run typecheck; npm test; npm run build` → `60 pass / 0 fail`，`tsc` 与 `vite build` 均退出码 `0`。
