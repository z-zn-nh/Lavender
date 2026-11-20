# TASK-37 进展记录

## 完成状态
已完成 TASK-37 全部前端实现与自动化验证（`typecheck`、`npm test` 97/97、`npm run build` 均退出码 0）。

## 核心改动摘要
1. **展开态侧边栏 Task 列表回归（`client/src/Sidebar.tsx`）**：
   - 在 `<nav aria-label="导航">`（`Library` / `自动化`）正下方渲染 `{!collapsed && activeTasks.length > 0 && <section aria-label="Task">}`。
   - 行高 `h-8`（32px）与侧栏导航行风格一致，无边框、卡片或分隔线；左侧 14px `TaskBall`，中间单行截断任务标题，右侧小号灰字显示 `等你处理` 或经过时长（`elapsedText`）。
   - 选中项（`view === "task" && selectedTaskId === item.task.id`）高亮为 `bg-white/[0.08] text-ink` 并带 `aria-current="page"`。
   - 当 `activeTasks.length === 0` 时整块省略，不保留标题或占位符；超过 6 条时默认展示前 6 条并提供 `"还有 N 个"` 行内展开按钮。
2. **折叠态与顶栏彩色球互斥淡入淡出（`client/src/App.tsx`、`client/src/index.css`）**：
   - 顶栏 `TaskBallMenu` 严格以 `topBallsVisible = collapsed && activeTasks.length > 0` 控制可见性，并通过 `renderTopBalls` + 150ms 退出定时器配合 `.task-balls-fade-in` 与 `transition-opacity duration-150 ease-out` 实现平滑淡入淡出，同时在顶栏容器启用 `transition-[padding] duration-200 ease-out`。
3. **侧边栏宽度收敛为 200–300px、默认 240px（`client/src/Sidebar.tsx`、`client/src/workspaceModel.ts`、`client/src/App.tsx`、`client/src/index.css`）**：
   - `SIDEBAR_DEFAULT_WIDTH = 240`、`SIDEBAR_MIN_WIDTH = 200`、`SIDEBAR_MAX_WIDTH = 300`，`--left-w: 240px`。
   - 复用 `workspaceModel.ts` 导出的 `clampSidebarWidth` / `readSidebarWidth`，自动将 `localStorage["lavender.sidebarWidth"]` 中的越界旧值收敛到 200–300px。
4. **测试与文档更新**：
   - 更新受 TASK-37 规格变更影响的测试断言：`layout.test.mjs`、`task23.test.mjs`、`task30.test.mjs`、`task33.test.mjs`、`task34.test.mjs`、`task35.test.mjs`、`task36.test.mjs`。
   - 新增 `client/tests/task37.test.mjs`，覆盖展开态紧凑列表、折叠态顶栏彩球与 150ms 淡入淡出、空列表省略、RightPanel 单 Task 路由隔离以及 `clampSidebarWidth` / `readSidebarWidth` 运行时边界单测。

## 验证结果
- `npm run typecheck` (`tsc --noEmit`): 通过（exit code 0）
- `npm test` (`node --experimental-strip-types --test tests/*.test.mjs`): 97 passed, 0 failed（exit code 0）
- `npm run build` (`tsc && vite build`): 2180 modules transformed, built in 278ms（exit code 0）
