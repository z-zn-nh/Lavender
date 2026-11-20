# TASK-38 进展记录（UI 细化调整与 release 热更新）

## 完成状态
已完成本次 UI 调整、前端自动化验证，并已重新编译并重启 `release` 客户端窗口。

## 核心改动摘要
1. **左下角连接器占满剩余宽度 & 折叠仅保留不闪烁设置按钮（`client/src/App.tsx`、`client/src/Sidebar.tsx`、`client/src/index.css`）**：
   - 将 `设置` 按钮改为 `App.tsx` 中持久挂载的 `.sidebar-settings-toggle`（`absolute bottom-2 left-3 z-50`），侧栏展开/收起时不卸载不淡入淡出，彻底消除闪烁。
   - 折叠状态下底部左侧只保留 `设置` 图标，不显示 `连接器`；同时将折叠态窄列左侧避让从 `72px` 收敛为 `48px`。
   - 展开状态下 `Sidebar.tsx` 底部左侧保留 `size-8 shrink-0` 占位，右侧 `连接器` 按钮使用 `min-w-0 flex-1` 占据设置右侧全部剩余宽度。
2. **左侧 Task 列表放大并改为头像右侧上下两行（`client/src/Sidebar.tsx`）**：
   - `TaskBall` 从 `14px` 放大至 `22px`，行最小高度调整为 `min-h-[46px]`（`py-1.5`、`gap-2.5`）。
   - 头像右侧采用纵向 `flex-col gap-0.5`：上行为单行截断标题（`text-[13px] font-medium leading-tight`），下行为状态（`等你处理` 或 `状态 · 用时`，`text-[11px]`）。
3. **右侧进度面板改版为精简卡片（`client/src/RightPanel.tsx`）**：
   - `PanelTitle` 简化为 `[clock] 任务进度`，缓解顶部栏拥挤。
   - 去掉原分割线（`border-t`）与重复任务大标题，改为统一圆角微暗卡片（`<article className="rounded-[12px] border border-white/[0.06] bg-white/[0.025] p-3">`）：
     - 概览进度卡（`aria-label="运行记录"`）：状态圆点 + 状态文 + 用时 + 进度条 + 单行运行次数摘要；
     - 关键步骤卡（`aria-label="步骤"`）：最多保留最近 4 条关键步骤，`line-clamp-2` 紧凑展示；
     - 待审批卡（`aria-label="待审批"`）：统一卡片样式。
4. **测试与运行验证**：
   - 更新受影响测试文件（`task30/31/32/33/34/35/36/37.test.mjs`），新增 `client/tests/task38.test.mjs`。

## 验证结果
- `npm run typecheck` (`tsc --noEmit`): 通过（exit code 0）
- `npm test` (`node --experimental-strip-types --test tests/*.test.mjs`): `100` passed, `0` failed（exit code 0）
- `npm run build` (`tsc && vite build`): 通过（`2180 modules transformed`, built in `247ms` / `494ms`）
- `pnpm tauri build --no-bundle` + 重启 `D:\Lavender\client\src-tauri\target\release\client.exe`: 成功构建并启动
