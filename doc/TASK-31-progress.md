# TASK-31 进展记录

## 完成概况
已完成 `TASK-31` 用户 16 条反馈及后端审批默认转述规范的全部改造与测试验证。

## 核心改动摘要
1. **聊天头部与 Router 头像平滑移位**：`client/src/App.tsx` 改为“大头像在上 + 名字/状态胶囊在下”的竖排布局（干活时保留 `Lavender` 名称），并通过单个持久化头像容器配合 `useLayoutEffect` FLIP 动画在聊天页居中与右上角标题栏居中位置之间平滑移动缩放（250ms）。
2. **持久不闪烁折叠按钮与顶底 16px 对称布局**：折叠切换按钮从 `Sidebar.tsx` 移至 `App.tsx` 顶部左侧固定挂载，切换 `PanelLeft` / `PanelLeftOpen` 不卸载重挂；窗口控制、顶部按钮与侧栏/聊天/页面底边距统一对齐 16px，侧栏底部设置与连接器并排靠左 `gap-1.5`（折叠态同步水平并排）。
3. **页面规范与无悬浮提示**：`PageView.tsx` 新增 `connectors`（连接器）页并移除 `SettingsDialog` 内连接器视图；标题左边缘 `px-6` 对齐折叠图标，筛选条水平居中，`+` 新建入口统一收拢到顶部栏并在点击时切换回聊天把模板（`client/src/promptTemplates.ts`）写入输入框且光标落在首个 `【...】` 空位；旧弹窗 `CreateAutomationDialog.tsx` 移入 `D:\Lavender\.trash\2026-11-13\`；全界面移除按钮 `title` 与 Radix `Tooltip`（保留 `aria-label`），减少非必要的卡片边框与阴影。
4. **移除执行模式与审批默认转述**：移除 `Chat.tsx` 中的 `Auto / 需确认` 执行模式状态与菜单，补全聊天流内通用审批卡片（`ActionApprovalCard`）；更新 `src/lavender/model/openai_compat.py` 的 `SYSTEM` 提示词及 `src/lavender/router/approvals.py` 的 `approve_on_behalf` 描述，明确默认由 Router 在聊天里转述审批卡片、仅当用户明确授权且非 `user_only` 档位时才代为确认，并保留 TASK-22 安全分级逻辑。
5. **Task 小球跳动动画与前端演示模式**：`client/src/ui.tsx` 与 `client/src/index.css` 新增彩色 `TaskBall` 与交错相位的 `lav-ball-bounce`（遵守 `prefers-reduced-motion`），折叠顶部栏最多展示 4 个球并以 `+N` 显示超出数量；新增 `client/src/demoTasks.ts` 与 `client/src/useWorkspace.ts` 纯前端演示模式（URL `?demo=tasks` 或 `localStorage["lavender.demo"]="tasks"` 注入 6 个运行中 Task 与 1 条待审批）。

## 验证结果
- 后端：`.venv\Scripts\python -m pytest -q -p no:cacheprovider --basetemp=D:\Lavender\.pt-gemini-7 tests\test_task28_a.py tests\test_task28_b.py tests\test_task28_c.py tests\test_task28_d.py tests\test_task28_e.py tests\test_db.py tests\test_server.py tests\test_openai_compat.py tests\test_router.py` → `108 passed, 2 warnings`。
- 前端：`cd D:\Lavender\client; npm run typecheck; npm test; npm run build` → `66 pass / 0 fail`，`tsc --noEmit` 与 `vite build` 均退出码 `0`。
