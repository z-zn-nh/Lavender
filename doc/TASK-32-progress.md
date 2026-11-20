# TASK-32 进展记录

## 完成概况
已完成 `TASK-32` 返工单的 6 项界面与后端修复、测试更新与新增验证。

## 核心改动摘要
1. **间距收回与顶底对称**：将窗口控制、折叠按钮、搜索/新建按钮、侧栏与页面/聊天底栏的外边距由 `16px` 收回至紧凑尺寸（顶部/底部 `8px`，左/右 `12px`，顶部栏行高 `32px` 位于 `8px..40px` 内；导航项高 `32px`、零间距），并保留 `TASK-31` 全部功能。
2. **页面标题移入顶部栏**：将 `Library`、`自动化`、`连接器` 页面标题（`15px semibold`）从 `PageView` 正文移入顶部控制栏同一水平中线（展开侧栏时位于主区左起 `12px`，折叠态紧随搜索按钮右侧），筛选条紧跟顶部栏下方居中展示。
3. **连接器移入侧栏导航**：`Sidebar.tsx` `<nav>` 新增 `连接器` 导航项（Lucide `Plug` 图标，与其他两项一致），侧栏底部与折叠态左下角均只保留 `设置` 按钮。
4. **聊天页大头像防贴顶与右上角垂直居中**：聊天大头像尺寸调整为 `48px`、`top: 26px`（外发光半径 `13.36px`，上沿距窗口顶边 `12.64px >= 12px`），右上角收拢状态位于 `top: 10px`、`28x28`，与窗口控制按钮（`top-2 h-8`，中线 `24px`）严格垂直居中。
5. **Router 错误提示统一中文与 429 额度解析**：`src/lavender/router/text.py` 新增 `format_router_error`，`src/lavender/router/core.py` 失败回复统一返回中文，遇 `429` + `INFERENCE_CAP_ERROR` / `limit` / `quota` / `额度` 时提示模型额度用完并解析 `resets in Xd Yh` 输出“约 X 天 Y 小时后恢复”。
6. **设置内“演示 Task 动画”开关**：`SettingsDialog.tsx`、`useWorkspace.ts` 与 `demoTasks.ts` 新增纯前端开关（写入/清除 `localStorage["lavender.demo"]`），即开即用，保留 URL `?demo=tasks` 与 `localStorage` 触发方式。

## 验证结果
- 前端：`cd D:\Lavender\client; npm run typecheck; npm test; npm run build` → `tsc --noEmit` 通过，`72 pass / 0 fail`，`vite build` 通过。
- 后端：`.venv\Scripts\python -m pytest -q -p no:cacheprovider --basetemp=D:\Lavender\.pt-gemini-10 tests\test_task14.py tests\test_task28_a.py tests\test_task28_b.py tests\test_task28_c.py tests\test_task28_d.py tests\test_task28_e.py tests\test_db.py tests\test_server.py tests\test_openai_compat.py tests\test_router.py` → `148 passed, 2 warnings`。
