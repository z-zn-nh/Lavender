# TASK-36 进展总结

已完成 `TASK-36`（对照 `ui/fb36.webp` 理清 Task 显示状态，主聊天页及非 Task 页面彻底移除右侧任务列表）的全部 5 项要求（未改动任何后端文件及数据库文件）：

1. **明确路由状态控制 RightPanel 显示**：在 `App.tsx` 引入显式 `AppRoute` 与 `route` 状态（`view === "task" && selectedTaskId ? { kind: "task", taskId: selectedTaskId } : { kind: view === "task" ? "chat" : view }`），移除 `: activeTasks.length > 0 ? { kind: "work" }` 兜底分支与 `panelTasks`。仅当 `route.kind === "task"` 时通过 `panelContent` 挂载单 Task 进度面板；Chat、Library、自动化、连接器与设置页均不再自动渲染右侧任务面板，离开 Task 详情页时面板立即卸载，主聊天区占满居中宽度。顶部栏 `TaskBallMenu` 仅在 `activeTasks.length > 0` 时渲染。
2. **删掉 RightPanel 多 Task 列表模式**：移除 `RightPanel.tsx` 中的 `"任务 · N 个进行中"` 标题及多任务 `WorkPanel`（`tasks.map(...)`），改为单任务 `{ kind: "task", taskId }` 模式的 `TaskProgressPanel`，仅展示当前 `taskId` 对应 Task 的目标/用时/进度条、Run 列表、步骤与进度事件，以及该 Task 下的待审批项（`同意`/`拒绝` 直接调用 `onDecide`）；保留单文档预览、邮件详情与浏览器面板，未产生死代码文件。
3. **清理左侧边栏残留空白块与 Task 文案**：移除 `Sidebar.tsx` 导航与底部按钮之间的 `<div className="min-h-0 flex-1" aria-hidden="true" />` 空占位块，改由底部容器自身 `mt-auto` 贴底；将 `taskStatusLabels` 移至 `workspaceModel.ts`、路由类型收窄为 `NavTarget`，确保 `Sidebar.tsx` 内无任何 `Task` 文本、类型或组件残留。
4. **测试补充与更新**：同步更新 `task23.test.mjs`、`task31.test.mjs`、`task32.test.mjs`、`task33.test.mjs`，新增 `client/tests/task36.test.mjs`（4 条专项断言覆盖所有路由面板控制、单任务进度、无多任务列表、无侧栏占位及 TaskBallMenu 空状态收敛）。
5. **溯源汇报**：查明 `RightPanel` 在主页自动显示多任务列表源于 **`TASK-23`（`TASK-23 D / fix-3`）** 引入 `App.tsx` 的 `activeTasks.length > 0 ? { kind: "work" }` 自动弹出逻辑，**`TASK-25`** 将其重构为“任务 · N 个进行中”多任务卡片列表，**`TASK-33`** 增加 `view === "task"` 分支却保留了 `activeTasks.length > 0` 兜底，最终与 TASK-34 撤掉侧栏 Task 列表冲突。

## 验证结果

- `npm run typecheck`：通过（exit code 0）
- `npm test`：`93/93` 全部通过（含新增 `client/tests/task36.test.mjs`）
- `npm run build`：`tsc && vite build` 通过（exit code 0）
