# TASK-34 进展总结

已完成 `TASK-34` 的全部 4 项前端改造与验证（未修改任何后端代码及数据库文件）：

1. **移除侧边栏 Task 列表，统一放进主区顶栏**：移除 `Sidebar.tsx` 中的 `Task` 分组与空状态提示；展开态侧边栏仅保留顶部折叠预留位/搜索、导航栏（`Library`、`自动化`）、底部并排左对齐的 `设置` + `连接器`，以及右缘 `200–420px` 宽度拖拽手柄。在 `App.tsx` 主区共享顶栏统一渲染 `TaskBallMenu`（最多 4 颗彩色弹跳 Task 球 + `+N`，展开态位于顶栏左侧，收起态位于顶栏 `搜索` 右侧）。
2. **Task 球改为点击切换 & 悬浮下拉卡片（`TaskBallMenu.tsx`）并排查 release 不展示原因**：
   - **根因排查**：TASK-33 中（a）Task 球 `<button>` 直接绑定 `onClick={() => openTask(...)}` 会直接跳走而不展开卡片；（b）收起态顶栏自带 `z-40` 且应用了含 `transform` 的 `.bar-fade-enter`，形成独立堆叠上下文，导致下拉卡片被后续 `z-40`/`z-50` 的页面遮罩与顶栏头像层压住；（c）`<main>` 与 `.conversation` 内全宽 `inset-x-0 top-0 h-10 data-tauri-drag-region` 覆盖了左上角 Task 球与标题区域，在 Tauri release/WebView2 中拦截了点击与悬停命中，且 `top-9`（`36px`）与 `28px` 按钮底部存在悬停缝隙导致滑入卡片时提前触发 `onMouseLeave`。
   - **改造方案**：抽离独立组件 `TaskBallMenu.tsx`，点击球或 `+N` 仅切换卡片开合（再点或点外部 `pointerdown` 关闭）；悬停 `120ms`（`POPOVER_OPEN_DELAY_MS`）打开、离开 `150ms`（`POPOVER_CLOSE_DELAY_MS`）关闭，通过 `top-full pt-1.5` 透明过渡桥消除鼠标从球移向卡片的间隙；支持 `ArrowDown` / `ArrowUp` / `Enter` / `Escape` 键盘交互与 `prefers-reduced-motion`；卡片固定 `300px` 宽、浅边框轻阴影、最大高 `340px` 滚动，展示全部活跃 Task 的 `TaskBall`、标题、状态标签（`等你处理` 高亮）、已运行时长（复用 `workspaceModel.ts` 的 `elapsedText`）与最新进度摘要（`taskLatestProgress`）；仅点击卡片内列表项 `[role="menuitem"]` 时跳转对应 Task 详情页并关闭卡片。同时移除全宽拖拽覆盖层，仅在顶栏中间空余 `flex-1` 占位块设置 `data-tauri-drag-region`。
3. **修复 `fb34-1.webp` 收起态左下角遮挡及窄窗（~`900px`）防重叠**：
   - 新增 `--rail-w: 56px`，将 `.app.sidebar-collapsed` 改为 `grid-template-columns: var(--rail-w) minmax(0, 1fr)`，在 `col-start-1` 渲染 `56px` 竖向快捷栏 `.collapsed-rail` 专门承载底部的 `设置` 与 `连接器` 图标，使主内容区严格从 `col-start-2` 起算，不再遮挡 Chat 审批卡或底部输入框。
   - 顶栏通过 `topBarRightReserve` 动态扣减右侧 `Router` 头像、`+` 新建按钮、`WindowControls` 或打开态 `RightPanel`（`320px` / 最大化 `61.5%`）宽度，结合 `min-w-0 truncate` 标题约束，确保 ~`900px` 窄窗与各视图均无互压。
4. **RightPanel 顶栏对齐窗口控制按钮**：
   - 将 `RightPanel.tsx` 的 `<header>` 调整为 `mt-2 flex h-8 shrink-0 items-center gap-1.5 pl-3`，与右上角 `- □ ×` 同处 `top-2 h-8` 标题行，并通过动态 `headerRightReserve`（桌面端 `136px` + 视图内 `Router`/`+` 预留）预留右侧间距，防止 `"任务 6 个进行中"` 或面板控制按钮与系统窗口按钮拥挤重叠。

## 验证结果

- `npm run typecheck`（`tsc --noEmit`）：通过（exit code 0）
- `npm test`：`85/85` 全部通过（更新 `fix3.test.mjs`、`task23.test.mjs`、`task30.test.mjs`、`task31.test.mjs`、`task32.test.mjs`、`task33.test.mjs`，新增 `client/tests/task34.test.mjs`）
- `npm run build`（`tsc && vite build`）：通过（exit code 0）
