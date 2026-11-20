# TASK-39 进展报告（交互反馈第二轮 UI 优化）

- **日期**：2026-11-14
- **范围**：Lavender 桌面端前端交互与布局精修（仅修改前端源码与测试，适配 Vite HMR 实时热更新，同时采用语义化颜色 Token 预留后续亮色主题兼容）。

## 本阶段完成内容

1. **聊天与 Task 会话统一居中，消除 320px 挤压与明显侧移**
   - [App.tsx](file:///D:/Lavender/client/src/App.tsx): 新增 `splitRightPanel = Boolean(panelContent && panelContent.kind !== "task")`，仅在打开文档、邮件详情或浏览器等侧栏面板时切分右侧 `320px` / `1.6fr` 轨道；在 Task 详情视图中主区保持 `grid-cols-[minmax(0,1fr)]` 与 `topBarRightReserve` 全宽居中，不再挤压底部输入框和消息列。
   - [index.css](file:///D:/Lavender/client/src/index.css): 为 `.task-detail` 设置容器查询 `container: task-detail / inline-size`，仅在主区域宽度 `< 1200px` 时让顶部 `.task-brief-card` 平滑避让右上角浮动进度卡片，保证会话流与输入栏居中轴与主聊天完全一致。

2. **右侧 Task 进度卡片悬浮下移，移除“任务进度”标题文字**
   - [RightPanel.tsx](file:///D:/Lavender/client/src/RightPanel.tsx) & [index.css](file:///D:/Lavender/client/src/index.css): 当 `content.kind === "task"` 时省略 `<header>` / `PanelTitle`（彻底移除“任务进度”标题及图标），通过 `.right-panel-enter[data-floating-task]` 在主区右上角以 `top: 56px; right: 12px; width: 220px;` 悬浮呈现，清晰避让标题栏、右上角 Router 小头像和窗口控制按钮。
   - 卡片样式统一采用 `border-border bg-sidebar/92 shadow-[0_6px_20px_rgba(0,0,0,0.22)] backdrop-blur-md`，减少对未来亮色主题的硬编码耦合。

3. **侧边栏列表视觉与间距重构（参考常规 Agent 侧边栏）**
   - [Sidebar.tsx](file:///D:/Lavender/client/src/Sidebar.tsx): 调整主导航（`mt-2.5 gap-0.5`、`px-2.5`）与 Task 列表（`mt-4 gap-1`）节奏；在存在活跃任务且侧栏展开时增加轻量分组微标题 `任务 · {activeTasks.length}`（无活跃任务或折叠时仍完全隐藏）。
   - 单条任务调整为更舒展的两行排布（`min-h-[50px] px-2.5 py-2 gap-2.5 rounded-[10px]`），搭配更精细的 `size={18}` 任务球与清晰主次字色对比（`text-ink/90` 标题 + `text-dim/85` 状态）。

4. **Task 会话顶部固定显示“任务布置”，明确左右协同流向**
   - [TaskDetail.tsx](file:///D:/Lavender/client/src/TaskDetail.tsx): 移除原本将消息推到底部的 `mt-auto`，改为在顶部锚定 `<article aria-label="任务布置" className="task-brief-card ...">`，展示初始 `brief`（目标、具体执行说明与验证条目），切换任务时默认从顶部开始阅读；协作流中剔除首条初始 `v1` brief，避免重复显示。
   - **左右分工对齐**：`Coordinator`（`coordinator`）与 `Worker`（`worker`）汇报统一居左展示（`items-start`）；`User`（`user`）追加指令与 `Router`（`router`）后续派单/修改统一居右展示（`justify-end` / `items-end`）。

5. **底部“连接器”按钮文字居中**
   - [Sidebar.tsx](file:///D:/Lavender/client/src/Sidebar.tsx): 为底部展开态 `flex-1` 连接器按钮补充 `justify-center px-2.5`，使图标与“连接器”标签在“设置”右侧剩余空间中居中对齐。

6. **第三轮细节与交互补充（侧栏时间右置、顶栏小球间距对齐、动态搜索 UI、聊天统一单胶囊）**
   - **侧栏列表右侧显示用时**：[Sidebar.tsx](file:///D:/Lavender/client/src/Sidebar.tsx) 将用时 `elapsed`（`tabular-nums`）移至每条 Task 第一行右侧，第二行仅保留中文状态文字。
   - **折叠态顶栏左侧对齐修复**：[App.tsx](file:///D:/Lavender/client/src/App.tsx) 为折叠态 `搜索` 按钮补充 `mr-1.5` 间距，并将 [TaskBallMenu.tsx](file:///D:/Lavender/client/src/TaskBallMenu.tsx) 球触发器由 `size-[22px] gap-0.5` 调整为 `size-6 gap-1`，消除外圈光环挤碰与搜索图标间距不均的视觉偏差，与折叠/搜索按钮保持一致的横向节奏。
   - **带动画的全局搜索 UI**：新增 [SearchDialog.tsx](file:///D:/Lavender/client/src/SearchDialog.tsx)（并在 [App.tsx](file:///D:/Lavender/client/src/App.tsx) 与 [Sidebar.tsx](file:///D:/Lavender/client/src/Sidebar.tsx) 接入侧栏/顶栏搜索按钮及 `Ctrl/Cmd + K` 快捷键），支持 `lav-search-in` / `lav-search-out` 弹性收放动画、行项渐入、`arrow/Enter/Esc` 键盘导航、清空按钮微动效以及 Task/聊天/自动化/页面快速跳转与高亮匹配。
   - **Chat 顶部单胶囊状态整合**：[App.tsx](file:///D:/Lavender/client/src/App.tsx) 将原先上下拆分的两个胶囊合并为一个整体胶囊（`.chat-status-capsule`），并在无工作内容时仅显示 `Lavender · 空闲`；有进行中任务或工作状态时隐藏 `Lavender` 名字，在同一胶囊内直接展示呼吸点、当前任务/状态与 `转后台` / `停止` 操作（点击任务名可直接进入 Task 详情）。

## 第四轮优化完成内容（窗口按钮、Muse 风格大胶囊与头像微调、CAD 左侧搜索 + 日期选择器、亮色模式）

7. **修复右上角窗口控制按钮遮挡**
   - [WindowControls.tsx](file:///D:/Lavender/client/src/WindowControls.tsx): 将根容器层级由 `z-30` 提升至 `z-[70]`（错误提示 `z-[75]`），确保在单栏布局中始终渲染于 `<main>` 顶部渐隐遮罩与标题栏之上，最小化/最大化/关闭按钮正常可见可点。

8. **Chat 大头像上移与 Muse 风格统一大胶囊**
   - [App.tsx](file:///D:/Lavender/client/src/App.tsx): 将聊天主视图 `48px` Router 头像由 `top: 26` 上移至 `top: 18`（对应 `<header>` `pt-[18px]`），视觉更紧凑且不贴顶；将 `.chat-status-capsule` 升级为 `min-h-[34px] px-4 py-1.5 text-[13px]` 的完整胶囊形态，采用主题化边框、表面底色与柔阴影（`var(--capsule-bg)` / `var(--capsule-border)` / `var(--capsule-shadow)`），保持“仅无工作内容时展示 `Lavender`，工作中展示呼吸点/任务名/状态与快捷操作”的统一单胶囊交互。

9. **重构左侧边栏式动态搜索 UI（严格对齐 CAD 原型）**
   - [SearchDialog.tsx](file:///D:/Lavender/client/src/SearchDialog.tsx)、[App.tsx](file:///D:/Lavender/client/src/App.tsx) & [index.css](file:///D:/Lavender/client/src/index.css): 移除居中模态弹窗与全屏暗色遮罩，改造成从左侧丝滑滑出的独立搜索抽屉（`.search-drawer`，支持 `lav-search-in` / `lav-search-out` 进出场动效，不遮挡右侧居中对话区）。
   - 顶部采用“横向圆角胶囊 `搜索框` + 右侧紧邻小圆形关闭按钮（`search-close-circle`）”排布；中部为支持关键词与日期联动过滤的可滚动结果区（Task / 聊天 / 自动化 / 导航）；左下角固定“日期选择器”月历卡片（含月份切换、活动日紫点标记与点击按日期筛选）。

10. **完整亮色模式与全组件文字对比度适配**
    - [index.css](file:///D:/Lavender/client/src/index.css)、[workspaceModel.ts](file:///D:/Lavender/client/src/workspaceModel.ts) & [main.tsx](file:///D:/Lavender/client/src/main.tsx): 定义 `:root[data-theme="light"]` 瓷白纸面微薰衣草配色（主背景 `#f6f6fa`、侧栏 `#ededf4`、卡片 `#ffffff`、高对比深灰文字 `#181820` / `#5c5c6b`、高对比薰衣草紫 `#5b43ad` / `#6d4ec4`），并在首屏渲染前读取 `lavender.theme` 应用主题，消除闪屏。
    - [SettingsDialog.tsx](file:///D:/Lavender/client/src/SettingsDialog.tsx): 将设置项“外观”升级为可实时切换的 `暗色` / `亮色` 分段控件。
    - 全量替换 [App.tsx](file:///D:/Lavender/client/src/App.tsx)、[Chat.tsx](file:///D:/Lavender/client/src/Chat.tsx)、[Sidebar.tsx](file:///D:/Lavender/client/src/Sidebar.tsx)、[RightPanel.tsx](file:///D:/Lavender/client/src/RightPanel.tsx)、[TaskDetail.tsx](file:///D:/Lavender/client/src/TaskDetail.tsx)、[PageView.tsx](file:///D:/Lavender/client/src/PageView.tsx)、[TaskBallMenu.tsx](file:///D:/Lavender/client/src/TaskBallMenu.tsx)、[SoulEditCard.tsx](file:///D:/Lavender/client/src/SoulEditCard.tsx)、[activityView.tsx](file:///D:/Lavender/client/src/activityView.tsx)、[Attention.tsx](file:///D:/Lavender/client/src/Attention.tsx) 与 [markdown.ts](file:///D:/Lavender/client/src/markdown.ts) 中的深色硬编码背景/遮罩/diff 色与 `bg-primary` 气泡文字色（用户消息气泡与主按钮改用 `text-primary-foreground` 保证亮暗模式白字可读）。

## 第五轮优化完成内容（多风格聊天背景试选、Rakazo 风格侧栏底栏与无卡片感平铺搜索区）

11. **使用用户去水印原图统一实现 ASCII 字符画与多套氛围风格（默认开启 + 顶栏试选）**
    - **唯一素材来源**：仅保留并清理用户提供的星球落日原图水印与星标输出至 [cosmos-horizon.jpg](file:///D:/Lavender/client/public/wallpapers/cosmos-horizon.jpg)，全量背景预设均基于同一张用户原图渲染。
    - **ASCII 字符画实时渲染器**：新增 [AsciiBackdrop.tsx](file:///D:/Lavender/client/src/AsciiBackdrop.tsx)，按窗口尺寸与高清 DPR 采样用户原图，将天际落日、四颗卫星及地面树影剪影按亮阶映射为彩色等宽 ASCII 字符矩阵（`" .·:-=+*#%@"`），自动兼容暗/亮双色主题。
    - [workspaceModel.ts](file:///D:/Lavender/client/src/workspaceModel.ts)、[SettingsDialog.tsx](file:///D:/Lavender/client/src/SettingsDialog.tsx)、[Chat.tsx](file:///D:/Lavender/client/src/Chat.tsx)、[App.tsx](file:///D:/Lavender/client/src/App.tsx) & [index.css](file:///D:/Lavender/client/src/index.css): `ChatBgPreset` 默认值设为 `"ascii"`（打开即见 ASCII 字符画版本原图），顶栏保留 `[data-chat-veil]` 平滑渐变区并集成风格试用条（`字符` / `原图` / `噪点` / `磨砂` / `聚光` / `关闭`），同步“设置 → 聊天背景”：
      - `ascii`（`ASCII 字符画`）：原图彩阶等宽字符矩阵背景 + 极客终端玻璃气泡与高对比像素描边。
      - `clear`（`原图清透`）：清晰锐利展示原图天际，配星海靛紫半透用户气泡与深空玻璃助手气泡。
      - `grain`（`噪点暗场`）：参考 MausBot，叠加 SVG 胶片噪点（`.chat-grain-overlay`），配翡翠绿渐层用户气泡与墨玉玻璃助手气泡。
      - `frosted`（`柔焦磨砂`）：参考 Hoplite，强柔焦晕影背景配暖暮渐层磨砂用户气泡与高透毛玻璃助手气泡。
      - `vignette`（`深邃聚光`）：径向暗角收敛边缘，配极简碳黑微边助手气泡与沉稳靛紫用户气泡。

12. **Rakazo 风格侧栏底部组合（增强暗/亮对比度）**
    - [App.tsx](file:///D:/Lavender/client/src/App.tsx) & [Sidebar.tsx](file:///D:/Lavender/client/src/Sidebar.tsx): 左下角圆形 `设置` 徽章与右侧 `连接器` 胶囊统一升级为高辨识度边框与填充（`border-foreground/[0.14] bg-foreground/[0.06]`），在暗色 `#121215` 侧栏上清晰分离；折叠态保持仅显示设置且零闪烁。

13. **消除搜索界面的“叠卡片感”，整合为无缝全高左侧导航轨**
    - [SearchDialog.tsx](file:///D:/Lavender/client/src/SearchDialog.tsx) & [index.css](file:///D:/Lavender/client/src/index.css): 将 `.search-drawer` 改为贴顶全高左侧导航轨（`inset-y-0 left-0 pt-[48px]`），去掉抽屉外层 `box-shadow` 与内部 `.search-pill`、`.search-close-circle`、`.search-date-picker` 的堆叠卡片阴影；折叠态打开搜索时（`.app.sidebar-collapsed.search-open`）自动隐藏重复 `.sidebar-top-search` 图标并右移顶栏内容避让。

## 验证记录

- `D:\Lavender\client\npm run typecheck` (`tsc --noEmit`): 退出码 `0`。
- `D:\Lavender\client\npm test` (`node --experimental-strip-types --test tests/*.test.mjs`): 全部 `107` 项通过（`pass 107 / fail 0 / skipped 0`，含 [task39.test.mjs](file:///D:/Lavender/client/tests/task39.test.mjs) 第五轮更新断言）。
- `D:\Lavender\client\npm run build` (`tsc && vite build`): 退出码 `0`，构建完成（`dist/assets/index-sItjzR24.css 80.78 kB`、`dist/assets/index-CIJFx0_e.js 492.02 kB`）。
