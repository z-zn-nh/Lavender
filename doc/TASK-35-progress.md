# TASK-35 进展总结

已完成 `TASK-35`（对照 `ui/fb35.webp` 紧急修复 TASK-34 导致的整体布局破坏）的全部 6 项要求（未改动任何后端文件及数据库文件）：

1. **撤掉 56px `.collapsed-rail` 方案并恢复单行网格**：
   - 删除 `index.css` 中的 `--rail-w` 与 `App.tsx` 中的 `.collapsed-rail` 侧栏节点。
   - `.app` 显式声明 `grid-template-rows: minmax(0, 1fr);`，`.app.sidebar-collapsed` 与移动端 `@media (max-width: 760px)` 恢复为 `grid-template-columns: 0 minmax(0, 1fr);`；`Sidebar` 指定 `col-start-1 row-start-1`（移除会压过 `@layer components` 的 `relative` utility class，将 `position: relative` 放进 `.sidebar`），`<main>` 明确绑定 `col-start-2 row-start-1`，确保收起/展开下主区与右侧面板始终从窗口最顶部起算并占满全高。
   - 收起态结构恢复为：左上角 `left-3 top-2` 持久化折叠按钮、`pl-12` 后紧跟顶栏同一水平行（`pt-2 h-10`，中心 `y = 24px`）的 `搜索` 按钮与 `TaskBallMenu` 球；左下角 `bottom-2 left-3 z-40 flex h-8 items-center gap-1.5` 横向并排 `设置` 与 `连接器`。
2. **以最小非网格改动解决左下角遮挡**：
   - 在 `index.css` 为 `.app.sidebar-collapsed .chat-log` 与 `.app.sidebar-collapsed .chat-log + div` 增加 `padding-left: clamp(0px, calc(920px - 100%), 72px);`（结合 `.chat-column` 自身 `24px` 内边距，窄列下左缘净起算 `96px`，清出左下角横向 `设置 + 连接器` 占用的 `12..82px` 区域及 `14px` 富余；宽屏列不受偏心影响且不改动 grid 结构），同时为 `.app.sidebar-collapsed .pageview-list` 增加 `padding-bottom: 48px;`。
3. **完整保留 TASK-34 其他成果**：保留侧栏无 `Task` 分组、共享顶栏 `TaskBallMenu`（点击球/`+N` 切换卡片、悬停 `120ms` 展开 / `150ms` 延迟关闭、仅点击行项跳转 Task 详情页）、中间空余 `flex-1` 独占 `data-tauri-drag-region`，以及 `RightPanel` 顶部 `mt-2 h-8` 对齐桌面窗口按钮。
4. **去掉分割线**：删除 TASK-34 在 `.collapsed-rail` 新增的 `border-r border-white/[0.06]` 与 `RightPanel.tsx` 的 `border-l border-white/[0.04]`。
5. **修复消息流顶部 Task 胶囊与气泡重叠**：
   - 将 Chat 浮动胶囊容器从 `top-[calc(var(--chat-header-h)+16px)]`（`136px`）移至 `top-[var(--chat-header-h)] z-50`（`120px`，位于 `104px` 结束的 `Lavender · 工作中` 胶囊下方 `16px`），并将 `--chat-fade-h` 从 `24px` 调整为 `44px`（`--chat-content-top = 164px`），使 `chatVeil` 在 `120..164px` 自然淡出并在第一条消息上方留出 `18px` 净空；同时将浮动胶囊背景从半透明 `bg-white/[0.06]` 改为不透明 `bg-[#17171c]`，防止滚动气泡文字透叠。
6. **测试同步与新增**：同步更新 `task30.test.mjs`、`task31.test.mjs`、`task32.test.mjs`、`task33.test.mjs`、`task34.test.mjs`，新增 `client/tests/task35.test.mjs`。

## 验证结果

- `npm run typecheck`：通过
- `npm test`：`89/89` 全部通过（含新增 `task35.test.mjs` 4 条专项断言）
- `npm run build`：`tsc && vite build` 通过
