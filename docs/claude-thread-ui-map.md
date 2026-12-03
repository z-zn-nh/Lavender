# Lavender 线程页 UI 对标 Claude Desktop 映射规范（C1 调研稿）

> **定位**：只读调研与映射规格，**不改动任何业务代码与 `docs/ui-unify-spec.md`**。
> **适用范围**：严格限定在 Lavender 线程页内部（[`ThreadView.tsx`](file:///D:/Lavender/client/src/ThreadView.tsx) 及其子组件：[`ThreadApprovalCard.tsx`](file:///D:/Lavender/client/src/ThreadApprovalCard.tsx)、[`Attention.tsx`](file:///D:/Lavender/client/src/Attention.tsx)、[`ThreadContextPanel.tsx`](file:///D:/Lavender/client/src/ThreadContextPanel.tsx)、线程内渲染的 [`markdown.ts`](file:///D:/Lavender/client/src/markdown.ts)、[`chatScroll.ts`](file:///D:/Lavender/client/src/chatScroll.ts)，以及作用域限定在 `[data-thread-view]` 的 [`index.css`](file:///D:/Lavender/client/src/index.css) 变量）。主聊天页、左侧栏、全局顶栏布局（40px 高）、线程消息列宽度（736px / `max-w-[46rem]`）与 `client/src/components/ui/*` 一律不动。

---

## 0. 权威来源优先级与作用域架构

### 0.1 对标资料优先级（本地镜像 `D:\Lavender\.pt-ocu`，来自 `Caho1/open-claude-ui`）

1. **现行卷（最高权威）**：`docs/v4.16336.0/01-总体架构与设计令牌体系.md`（`@ant/desktop 4.16336.0` 活体观测 + ASAR 静态取证）。
2. **v4 历史基线（核心样式表全量取证）**：`docs/v4.29.0-4.4212.0/`（`3.6556.2` 主样式表全量扫描 + `4.29.0`/`4.4212.0` 增量复核，含 `01`、`03`、`04`、`05`、`07` 卷与 `AGENTS.md`）。
3. **对齐后的主题样式表**：`code-examples/cds-theme.css`（已按 v4 审计修正核心暗色 token）。
4. **结构与交互参考（仅作结构/算法参考；数值若与 v4 冲突一律以 v4 为准）**：`docs/v1/01-设计哲学与设计令牌体系.md`、`docs/v1/03-会话核心流与指令交互引擎.md`、`docs/v1/06-系统级桌面架构与协作拓扑.md` §6.4，以及 `code-examples/*.tsx` / `useClaudeScrollPinning.ts`。

**典型版本冲突裁定（已全部按 v4 现行卷修正）**：
- `--cds-clay-emphasized`：采用 v4 实测 **`#c6613f`**（双模同值，无暗色覆盖，`v4.29.0-4.4212.0/04` §4.3.3、`05` §5.2.1、`v4.16336.0/01` §1.3），废弃 v1 的 `#cc5a36`。
- `--cds-radius-composer`：采用 v4 活体 **`12px`（默认）/ `14px`（`comfortable` 密度）**（`v4.16336.0/01` §1.4、`v4.29.0-4.4212.0/07` §7.3.1.1、`cds-theme.css:185`），废弃 v1 的 `20px`。
- `--cds-message-bubble-radius`：采用 v4 计算值 **`calc(8px + 4px) = 12px`**（因活体 `--cds-rem-scale` 从未赋值而走 fallback `1`，`v4.29.0-4.4212.0/07` §7.3.1.1、`cds-theme.css:218`），不采用 v1 大字号特例 `18px`。
- `--cds-skeleton-base` / `--cds-skeleton-sheen`（暗色）：采用 v4 实测 **`hsl(from var(--cds-neutral-900) h s l / 7.5%)`**（暗色下 `neutral-900` 翻转后为白 7.5%，base 与 sheen 同值，`v4.29.0-4.4212.0/04` §4.4.4、`05` §5.2.2、`cds-theme.css:512-513`）。
- 滚动渐隐遮罩：v4 实测由 `@property` + `animation-timeline: scroll()` 驱动，宽度 `--cds-scroll-fade-size: 28px`；v4 文档明确指出 3.6556.2 主表中**不存在** v2 声称的静态 7 停渐变（`v4.29.0-4.4212.0/03` §3.7.4、`07` §7.3.1.1）。

### 0.2 `[data-thread-view]` 作用域主题变量映射（暗色模式核心基线）

为满足「不改 `components/ui`、不写内联样式、不用 `!important`、不污染主聊天与侧栏」，在 [`ThreadView.tsx:962`](file:///D:/Lavender/client/src/ThreadView.tsx#L962) 的根 `<section>`（及线程状态抽屉）挂载 `data-thread-view` 属性，在 [`index.css`](file:///D:/Lavender/client/src/index.css) 中仅针对 `.dark [data-thread-view]`（与 `:root[data-theme="dark"] [data-thread-view]` / `:root[data-theme="black"] [data-thread-view]`）覆写现有 shadcn 语义 CSS 变量：

| shadcn 语义变量 | 现有暗色值 (`index.css:175-235`) | Claude 暗色对标值 | 权威出处 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `--background` | `#151517` | `#151515` (`--cds-surface-1` / `gray-850`) | `v4.16336.0/01` §1.6；`cds-theme.css:407` | 线程主画布（warm stone gray） |
| `--card` | `#1b1c20` | `#1a1a19` (`--cds-surface-2` / `gray-830`) | `v4.16336.0/01` §1.6；`cds-theme.css:408` | 审批卡 / 回执卡 / 内部卡片表面 |
| `--popover` | `#1c1d22` | `#2c2c2a` (`--cds-surface-popover` / `gray-750`)；注：`AGENTS.md` §1 记 `#262624` | `cds-theme.css:410`；`AGENTS.md` §1 | 模型/推理/更多菜单浮层（推荐取 `cds-theme.css:410` `#2c2c2a` 以拉开与 `#20201f` 输入框层级） |
| `--composer-bg`（及输入区底色变量） | `rgba(24, 24, 28, 0.84)` | `#20201f` (`--cds-surface-3` / `gray-800`) | `v4.16336.0/01` §1.6；`cds-theme.css:409`；`AGENTS.md` §1 | 输入框抬升表面 |
| `--foreground` | `#fafafa` | `#f0efec` (`--cds-text-primary` / `gray-50`) | `cds-theme.css:162,488`；`AGENTS.md` §1 | 主正文与标题（暖白防 OLED 刺眼） |
| `--secondary-foreground` | `var(--foreground)` | `#c3c2b7` (`--cds-text-secondary` / `gray-200`) | `cds-theme.css:162,489`；`AGENTS.md` §1 | 次级标签与辅助按钮文字 |
| `--muted-foreground` | `color-mix(foreground 70%, bg)` | `#898781` (`--cds-text-muted` / `gray-400`，明暗同值) | `cds-theme.css:162,490`；`AGENTS.md` §1 | 占位符、用量计数、次级说明 |
| `--primary` / `--primary-foreground` | `#fafafa` / `#151517` | `#c6613f` (`--cds-clay-emphasized` / `--brand`)；hover 提亮至 `#d97757` (`--cds-clay`)；文字 `#f0efec`（`--cds-oncolor` 暖白） | `v4.16336.0/01` §1.3；`v4.29.0-4.4212.0/04` §4.3.3、`05` §5.2.1；`cds-theme.css:291-296` | **需第 3 节规则 3 豁免批准**；仅用于发送键、批准主按钮、选中态与焦点环 |
| `--ring` | `color-mix(foreground 84%, bg)` | `#d97757`（按单强调色方案映射，替代 Claude 官方蓝 `#2a78d6`） | 强调色数值取自 `v4.16336.0/01` §1.3；角色替换见第 3 节规则 3 | 聚焦环（`components/ui` 消费 `ring-ring/50` + `border-ring`） |
| `--border` | `color-mix(foreground 9%, bg)` | `hsl(from var(--cds-neutral-900) h s l / 10%)`（`--cds-alpha-2`，暗色约白 10%） | `v4.16336.0/01` §1.3；`cds-theme.css:103,454` | 容器唯一闭合描边与单向细分割线 |
| `--input` | `color-mix(foreground 15%, bg)` | 常态白 10% (`--cds-alpha-2`)，强边框/hover 白 20% (`--cds-alpha-3`) | `v4.16336.0/01` §1.3；`cds-theme.css:103-104,454-455` | 输入框边框 |
| `--secondary` / `--muted` / `--accent` | `color-mix(foreground 8–10%, bg)` | ghost hover 白 5% (`--cds-alpha-1`)；secondary / ghost selected 白 10% (`--cds-alpha-2`)；secondary hover 白 14% | `cds-theme.css:102-103,483-486` | 卡片内无边框按钮填充与 hover 态 |
| `--bubble-user` | `color-mix(foreground 10%, bg)` | `--cds-alpha-1`（暗色白 5%，hover 白 10%） | `cds-theme.css:450-452`；`v1/03` §3.1.1 | 用户消息气泡底色（非 Personal 蓝） |
| `--status-running` | `var(--foreground)` | `#d97757` (`--cds-clay`) / `#c6613f` (`--cds-fill-brand`) | `cds-theme.css:750-756`；`v4.16336.0/01` §1.3 | 线程内运行状态指示点 |

> **工程实现提示（对接 `client/scripts/ui-lint.mjs`）**：`ui-lint.mjs:62-66` 拦截 `.css` 中的 `#hex` 与 `rgb()/rgba()`，而 `oklch(...)` 与 `hsl(...)` / `color-mix(...)` 可实现 0 违规通过（同 `index.css:191` 的 `--destructive: oklch(...)`）。后续实施阶段可将上述十六进制真值转为等价 `oklch(...)` / `hsl(...)` 写入 `[data-thread-view]` 变量块，确保 `lint:ui` 对改动文件保持 0 违规。

---

## 1. 线程页内部逐项映射表（12 大模块）

### 1.1 线程头（Thread Header）

| 我们现在的实现（文件:行） | Claude 的取值（暗色模式，颜色/间距/圆角/字号字重/边框/表面层级） | 出处（手册文件+小节，或 CSS 文件名） | 在我们这里怎么落地（仅用现有 shadcn 组件 + variant，数值经由作用域限定在 `[data-thread-view]` 的主题变量表达，不改 `components/ui`，不写内联样式，不用 `!important`） |
| :--- | :--- | :--- | :--- |
| 顶栏容器：`ThreadView.tsx:966-969`（`h-10` 40px、`border-b border-border bg-background`、左右 `px-4` 或窗口避让留白） | 背景 `--cds-surface-1` (`#151515`)；底部分割线 `border-b` 单向细线 `--cds-border`（白 10%，`--cds-ring-hairline` 在 2x 屏为 `0.5px`）；内边距 `px-4`（16px）。顶栏高度：Claude 桌面端 `45px`（本项**不搬**，锁定 40px） | `v4.16336.0/01` §1.2, §1.6；`cds-theme.css:108,391-400,407,454`；`ClaudeDesktopHeader.tsx:65` | 保持 `h-10` 布局与窗口避让逻辑不变；通过 `[data-thread-view]` 覆写 `--background` (`#151515`) 与 `--border`（白 10%），顶栏自动落入 Surface 1 与单向细线分割。 |
| 线程标题：`ThreadView.tsx:970-974`（`<h1 className="min-w-0 truncate text-sm font-semibold text-foreground">`） | 桌面顶栏对话标题：`truncate`、次级/主色文字（`--cds-text-primary: #f0efec` 或 `--cds-text-secondary: #c3c2b7`）；字号字重：主标题 `heading` 14px / 顶栏次级 `caption` 12px `font-medium`（按 anti-slop 规则 2 不采用 `font-medium`） | `v1/01` §1.5；`ClaudeDesktopHeader.tsx:82`；`cds-theme.css:488-489` | 沿用 `text-sm font-semibold text-foreground truncate`，通过 `[data-thread-view]` 将 `--foreground` 调暖为 `#f0efec`；不改为 `font-medium`。 |
| 顶栏「停止」按钮：`ThreadView.tsx:983-994`（`Button variant="outline" size="xs"`，`h-7` 28px、`rounded-md`） | 顶栏内控件高度 `24px–28px`（`--cds-h-control--xs/sm`）、圆角 `6px–8px`；单描边纪律：容器内次级操作优先 `secondary`（白 10% 底衬、无边框）或 `ghost`（透明、hover 白 5%） | `v4.16336.0/01` §1.2, §1.4；`CdsButton.tsx:9,32-33,40-54`；`cds-theme.css:483-486` | 改用现有 `Button variant="secondary" size="xs"`（去掉顶栏中的闭合外框感，由 `--secondary` 白 10% 底衬承接，不写 `border-0` 覆写）。 |
| 顶栏「更多」菜单触发器与弹层：`ThreadView.tsx:995-1055`（`Button variant="ghost" size="icon-xs"` + `DropdownMenuContent` + `DropdownMenuItem`） | 触发器：`ghost` 无边框，hover `--cds-fill-ghost-hover`（白 5%）；弹层表面 `--cds-surface-popover` (`#2c2c2a`)，圆角 `12px` (`--cds-radius-card`)，边框 `--cds-border`（白 10%），菜单项 hover 为 `4px` 圆角柔和亮底 | `v4.16336.0/01` §1.2, §1.4；`v1/01` §1.4.1；`cds-theme.css:410,454,483` | 保持 `Button variant="ghost" size="icon-xs"` 与 `DropdownMenu`；注意 `DropdownMenuContent` 通过 Radix Portal 挂载在 `body` 下，无法继承 `[data-thread-view]` 祖先变量——需在线程页调用处给 `DropdownMenuContent` 加 `data-thread-view` 属性（非样式覆写，不改 `components/ui`），使其自动继承 `--popover` (`#2c2c2a`)、`--border`、`--accent`。 |

---

### 1.2 消息列（Message Column / Stream Container）

| 我们现在的实现（文件:行） | Claude 的取值（暗色模式，颜色/间距/圆角/字号字重/边框/表面层级） | 出处（手册文件+小节，或 CSS 文件名） | 在我们这里怎么落地（仅用现有 shadcn 组件 + variant，数值经由作用域限定在 `[data-thread-view]` 的主题变量表达，不改 `components/ui`，不写内联样式，不用 `!important`） |
| :--- | :--- | :--- | :--- |
| 滚动视口：`ThreadView.tsx:1126-1130`（`thread-scroll min-h-0 flex-1 overflow-y-auto px-4 py-4`） | 表面层级：`--cds-surface-1` (`#151515`)，零外框；底部流式缓冲 `--chat-extra-space: 35vh`（可按需克制缩减或留白，见 1.11） | `v4.16336.0/01` §1.6；`v1/06` §6.4.1；`cds-theme.css:407` | 保持 `px-4 py-4` 与 `max-w-[46rem]`（736px 不变）；画布底色继承 `[data-thread-view]` 的 `--background: #151515`。 |
| 消息列容器与轮次间距：`ThreadView.tsx:1131`（`mx-auto flex min-h-full w-full max-w-[46rem] flex-col gap-4`，即 `16px`） | `--chat-body: 14px`、`--chat-leading: 1.42857` (20px)；轮次间距 `--chat-turn-gap: calc(14px * 1.42857 * 0.75) = 15px`；块间距 `--chat-item-gap: 10px`；栏宽 `672px–768px`（本项锁定现有 `736px`） | `v1/03` §3.1.2；`v1/01` §1.3.2；`cds-theme.css:231-235` | `gap-4` (16px) 与 Claude `15px` 仅差 1px，无需引入任意间距值 `gap-[15px]`，直接沿用标准 Tailwind `gap-4`；单条消息内部块间距沿用 `MessageContent` 的 `gap-2.5` (10px，[`message.tsx:50`](file:///D:/Lavender/client/src/components/ai-elements/message.tsx#L50))，与 `--chat-item-gap: 10px` 精确一致。 |

---

### 1.3 用户消息（User Message）

| 我们现在的实现（文件:行） | Claude 的取值（暗色模式，颜色/间距/圆角/字号字重/边框/表面层级） | 出处（手册文件+小节，或 CSS 文件名） | 在我们这里怎么落地（仅用现有 shadcn 组件 + variant，数值经由作用域限定在 `[data-thread-view]` 的主题变量表达，不改 `components/ui`，不写内联样式，不用 `!important`） |
| :--- | :--- | :--- | :--- |
| 右对齐气泡：`ThreadView.tsx:1159-1177`（`Message align="end"` → `Bubble variant="muted" align="end" className="max-w-[72%] ... bg-bubble-user"` → `BubbleContent`）及 `bubble.tsx:17,25-28,76`（`rounded-xl` 12px、`px-3 py-2`、`border-transparent`、`text-sm leading-relaxed`） | 对齐：右对齐 (`ms-auto items-end`)；最大宽度 `--cds-message-bubble-measure: 85%`；圆角：`--cds-message-bubble-radius: calc(8px + 4px) = 12px`；内边距：`pad-x: 16px` (`px-4`), `pad-y: 12px` (`py-3`)；背景：`--cds-bg-user-message: var(--cds-alpha-1)`（暗色白 5%，近似 `#212120` 叠在 `#151515` 上）；文字：`--cds-text-primary` (`#f0efec`)；**严格无边框**；字号 `14px` / 行高 `1.42857` / `font-normal` | `v1/01` §1.4.2；`v1/03` §3.1.1；`v4.29.0-4.4212.0/07` §7.3.1.1；`cds-theme.css:215,218-221,232-233,450-452,488` | 沿用现有 `Message` + `Bubble variant="tinted" align="end"`（[`bubble.tsx:27-28`](file:///D:/Lavender/client/src/components/ai-elements/bubble.tsx#L27-L28) 已内置 `bg-bubble-user text-foreground` 且 `rounded-xl` 即 12px、`border-transparent` 无边框，去掉 `ThreadView.tsx:1166` 手动覆写 `*:data-[slot=bubble-content]:bg-bubble-user`）；在 `[data-thread-view]` 内将 `--bubble-user` 设为 `color-mix(in srgb, var(--foreground) 6%, var(--background))`（等价白 5%–6% 微对比底色）；`BubbleContent` 可用标准 `px-4 py-3` 对齐 `16px / 12px`，`max-w-[85%]`（百分比不触犯 `ui-lint` `max-w-[Npx]`）或保留 `max-w-[72%]`。不搬 Personal 蓝底 `#193c5f`。 |
| 超长用户消息折叠：当前无折叠截断 | 超过 `300px` 应用 `max-h-[300px]` + `3rem` 底部 `mask-image` 渐变与「Show more / Show less」切换 | `v1/03` §3.1.1；`ChatMessageBubbles.tsx:152-172` | 暂不引入（含 `linear-gradient` 遮罩且线程指令多为中短文本；若后续需要，作为独立交互需求另评估）。 |

---

### 1.4 Harness 回复（Assistant Reply）

| 我们现在的实现（文件:行） | Claude 的取值（暗色模式，颜色/间距/圆角/字号字重/边框/表面层级） | 出处（手册文件+小节，或 CSS 文件名） | 在我们这里怎么落地（仅用现有 shadcn 组件 + variant，数值经由作用域限定在 `[data-thread-view]` 的主题变量表达，不改 `components/ui`，不写内联样式，不用 `!important`） |
| :--- | :--- | :--- | :--- |
| 回复容器：`ThreadView.tsx:1193-1212`（`Message align="start"` → `Bubble variant="ghost" align="start" className="w-full"` → `<Markdown text={item.text} />`） | **坚决无气泡、无底色、无边框**，直接浮于 Surface 1 (`#151515`)；文字微缩进 `--cds-assistant-message-text-inset: 4px`，当内部出现卡片/表格/代码块/提问卡时缩进归零为 `0px` | `v1/01` §1.4.2；`v1/03` §3.1.2；`cds-theme.css:227-228` | 沿用现有 `Bubble variant="ghost"`（已无气泡无边框，`p-0 bg-transparent`）；正文微缩进可直接在 `[data-thread-view] .markdown > p`（及列表）通过 CSS 规则加 `padding-inline-start: 4px`，而代码块/表格/引用块保持 `0px`，零 JSX 侵入、零内联样式。 |
| 正文排版：`markdown.ts:969`（`space-y-1.5 text-sm leading-[1.7] text-foreground`） | 正文字号 `--chat-body: 14px`，行高 `--chat-leading: 1.42857` (20px) / 长文 prose `14–16px` 行高 `1.43–1.50`；字重 `font-normal` (400)；主色 `#f0efec`；`text-wrap: pretty` 减少孤字 | `v1/01` §1.5；`cds-theme.css:232-233,488,539` | 保持 `text-sm` (14px) 与 `font-normal`；在 `[data-thread-view] .markdown` 作用域内将段落行高收紧至 `1.55–1.6`（中文比英文需略宽于 1.43，避免过挤）并加 `text-wrap: pretty`；正文色自动继承 `--foreground` (`#f0efec`)。 |
| 代码块与行内代码：`markdown.ts:834-864`（`rounded-lg border border-border bg-muted`，顶栏 `border-b border-border/70`，`pre` `text-[0.82em]`）与 `markdown.ts:932-939`（行内 `code` `bg-[var(--inline-code)]`） | 代码块外壳：`rounded-xl` (12px)、深色纯黑底 `#0d0d0c`（`gray-890` 附近）、`1px` 细边框 `--cds-border`（白 10%）；顶栏单向细线 `border-b`，复制按钮 ghost；代码字号 `12px` 等宽；行内代码：`12px` 等宽、`3–4px` 圆角、`1px` 轻底/细边 | `v1/01` §1.4.2, §1.5；`AGENTS.md` §1（code blocks `#0d0d0c`）；`CodeBlock.tsx:6,43-46` | 不改 `markdown.ts` 结构，在 `[data-thread-view]` 内将 `--inline-code` 设为白 6%–8% 暖灰，并通过 `[data-thread-view] [data-slot="markdown-code-block"]` 映射为 `var(--thread-code-bg)` (`#0d0d0c`)、圆角 `var(--radius-xl)` (12px)、边框 `var(--border)`，保持单向 `border-b` 顶栏分割。 |
| 表格/引用/链接：`markdown.ts:959-962, 995-1093` | 表格无嵌套冗余框，行间 `border-b` 细分割；链接在官方为蓝色 `--cds-text-accent: #6da7ec`（**不搬蓝色**，见第 3 节） | `v1/01` §1.4.1；`cds-theme.css:508` | 表格/引用块沿用现有 `markdown.ts`，通过 `[data-thread-view]` 的 `--border`（白 10%）和 `--muted-foreground` (`#898781`) 自动变暖；链接保留 `--link: var(--foreground)` + 下划线（不引入蓝色，也不大面积用陶土色文字）。 |
| 产物标签：`ThreadView.tsx:1201-1209`（`Badge variant="outline" className="font-mono"`） | 附件/产物标签：中性 Surface 2 底色或单描边徽章，`font-mono` 仅限路径/文件名 | `v1/01` §1.3.1, §1.5；`v4.16336.0/01` §1.2 | 保持 `Badge variant="outline" className="font-mono"`（路径/文件名符合规则 6），配色随 `[data-thread-view]` 自动统一。 |

---

### 1.5 思考 / 步骤折叠（Thinking / Step Collapsible）

| 我们现在的实现（文件:行） | Claude 的取值（暗色模式，颜色/间距/圆角/字号字重/边框/表面层级） | 出处（手册文件+小节，或 CSS 文件名） | 在我们这里怎么落地（仅用现有 shadcn 组件 + variant，数值经由作用域限定在 `[data-thread-view]` 的主题变量表达，不改 `components/ui`，不写内联样式，不用 `!important`） |
| :--- | :--- | :--- | :--- |
| 运行中步骤摘要行：`ThreadView.tsx:1218-1262`（`Item variant="muted" size="sm"`，`size-1.5` 脉冲点 + 最新一步中文标题 + 2 行详情；不可折叠） | 生成中互斥锁：运行期间禁止折叠以防视口跳动；图标/状态点位于左侧，文案 `12px`；Claude 另有 `.timeline-quiet-dots` 3 点跳跃与 `animate-pulse`（**装饰动效不搬**） | `v1/03` §3.2；`v1/06` §6.7.1；`ThinkingAccordion.tsx:42-49` | 沿用现有「运行中不可折叠、仅显最新一步」状态机（与 Claude 互斥锁思路一致）；`Item variant="muted"` 表面自动跟随 `[data-thread-view]` 的 `--muted`（白 5%–8% 微对比），状态点改用陶土色 `--status-running` (`#d97757`)，去掉标题上的 `animate-pulse-steps` 闪烁（或仅保留状态点轻脉冲，文字静态更稳重）。 |
| 完成后折叠触发器：`ThreadView.tsx:1264-1295`（`Collapsible defaultOpen={false}` → `CollapsibleTrigger`，`rounded-md px-2 py-1.5 text-xs text-muted-foreground hover:bg-muted/60 hover:text-foreground`，旋转 `ChevronRight`） | 触发器：`ghost` 无边框，`rounded-md`/`rounded-lg` (6–8px)，`text-xs` (12px)，常态 `--cds-text-secondary` / `--cds-text-muted`，hover `--cds-fill-ghost-hover`（白 5%）+ `--cds-text-primary` (`#f0efec`)；箭头 `transition-transform duration-200`；完成后默认交还用户折叠权 | `v1/01` §1.5；`v1/03` §3.2；`ChatMessageBubbles.tsx:298-331`；`cds-theme.css:483,488-490` | 沿用现有 shadcn `Collapsible` + `CollapsibleTrigger` + `ChevronRight` 旋转（200ms）；hover 背景与文字通过 `[data-thread-view]` 自动落到白 5% 与 `#f0efec`。 |
| 展开内容与折叠过渡：`ThreadView.tsx:1296-1336`（`CollapsibleContent className="pt-1 pl-4"` → `ItemGroup` `border-l border-border pl-2`，目前无展开高度过渡） | **核心功能性过渡（必须保留）**：`grid-template-rows: 0fr -> 1fr`，时长 `0.2s` (`--cds-dur-base`)，缓动 `cubic-bezier(.19, 1, .22, 1)` (`--cds-ease-expand`)；左侧细引导线 `border-l`；正文 `12px` 弱灰 `--cds-text-secondary` (`#c3c2b7`) / `--cds-text-muted` (`#898781`) | `v1/03` §3.2.3；`cds-theme.css:247,262,567-570,1024-1035`；`ThinkingAccordion.tsx:130-139` | 不改 `components/ui/collapsible.tsx`；在 `index.css` 中对 `[data-thread-view] [data-slot="collapsible-content"]` 挂接基于现有 `@keyframes accordion-down/up`（`index.css:358-374`）或 `timeline-expand` (`grid-template-rows` 0fr→1fr, `200ms cubic-bezier(0.19, 1, 0.22, 1)`) 的展开/收起过渡（同步受 `prefers-reduced-motion` 兜底）；步骤详情仅对命令/路径使用 `font-mono`，描述文案保持 `font-sans`（遵守规则 6）。 |

---

### 1.6 Harness 提问与审批卡（Harness Question & Approval Card）

| 我们现在的实现（文件:行） | Claude 的取值（暗色模式，颜色/间距/圆角/字号字重/边框/表面层级） | 出处（手册文件+小节，或 CSS 文件名） | 在我们这里怎么落地（仅用现有 shadcn 组件 + variant，数值经由作用域限定在 `[data-thread-view]` 的主题变量表达，不改 `components/ui`，不写内联样式，不用 `!important`） |
| :--- | :--- | :--- | :--- |
| Harness 提问（`kind=question` / `needs_you`）：`threadStreamModel.ts:110-120` 转为助手流条目 → `ThreadView.tsx:1179-1212` 用 `Bubble variant="ghost"` + `<Markdown />` 渲染于步骤摘要之后 | `v4` 存在 `[data-cds=AskUserQuestion]` 命名空间且在 `AssistantMessage` 内重置 `text-inset: 0px`，但**具体暗色配色/圆角/边框取值在手册与 `cds-theme.css` 中无出处，沿用现状** | `v4.29.0-4.4212.0/04` §4.2、`05` §5.3.2；`v1/03` §3.1.2（仅含 inset 重置，**视觉值无出处，沿用现状**） | 沿用现有做法：作为普通助手正文（无气泡 `Bubble variant="ghost"` + `text-sm`）紧跟在步骤摘要后渲染，底部输入框直接回复续跑；不强行套额外卡片框。 |
| 待审批卡（置顶于输入框上方）：`ThreadView.tsx:1399-1419`、`ThreadApprovalCard.tsx:240-379`（`Card` `gap-3 py-3`，内含 `Badge`、`ApprovalBody` `Attention.tsx:9-28`、`diff` `<pre>`、`CardFooter` 含「批准」`default` + 「拒绝」`outline` + 「问 R」`ghost`） | 表面：`--cds-surface-2` (`#1a1a19`)；圆角：`--cds-radius-card` = **`12px`**（`rounded-xl`，注：`McpToolDecisionCard.tsx:84` 的 `rounded-2xl` 为 v1/v2 demo，按 v4 卡片圆角取 `12px`）；外框：单闭合边框 `--cds-border`（白 10%），pending 态可用微暖陶土描边区分；内部分区用单向 `border-t`/`border-b` 细线；**单描边纪律**：卡片内部按钮严禁再加闭合边框——主操作「批准」用品牌陶土色 `--cds-fill-brand` (`#c6613f`，hover `#d97757`)，次操作用 `secondary` 无框填充或 `ghost`，拒绝用无框危险/幽灵按钮 | `v4.16336.0/01` §1.2, §1.3, §1.4, §1.6；`v1/01` §1.4.2；`v1/03` §3.5.2, §3.5.4；`cds-theme.css:188,291-296,408,454`；`McpToolDecisionCard.tsx:193-215` | 沿用 `Card`（本身即 `rounded-xl` 12px + `bg-card` `#1a1a19` + 单外框 `border`）；**落实单描边纪律**：将 `ThreadApprovalCard.tsx:310-319`「拒绝」按钮从 `variant="outline"` 改为 `variant="secondary"`（或 `variant="ghost"`，去双边框，零 `component-override` 违规）；「批准」保持 `Button variant="default" size="xs"`，经 `[data-thread-view]` 的 `--primary: #c6613f` 自动呈现陶土主色；不引入 `McpToolDecisionCard` 的 `animate-ping`、彩色发光阴影与 Emoji；`diff` `<pre>` 与 `ApprovalBody` 保持现状。 |
| 已审批回执卡（消息流内历史项）：`ThreadApprovalCard.tsx:171-238`（`Card` `gap-2 py-2.5 text-xs` + `Badge` + 可折叠代理原话） | 终态卡片退回低调中性 `--cds-surface-2` (`#1a1a19`) + `--cds-border`（白 10%），弱对比文字 `--cds-text-secondary` / `--cds-text-muted`（不搬翡翠绿/红描边） | `v1/03` §3.5.2；`v4.16336.0/01` §1.2, §1.6；`cds-theme.css:408,454,489-490` | 沿用现有 `Card` + `Badge` + `Collapsible`，通过 `[data-thread-view]` 变量自动落入 `#1a1a19` 暖暗面与 10% 白细边，克制不抢正文。 |
| 右栏紧凑审批卡：`ThreadApprovalCard.tsx:140-169`、`ThreadContextPanel.tsx:85-89` | 同上（单描边、`Surface 2`） | 同上 | 如右栏挂载 `data-thread-view`，同样将紧凑卡片「拒绝」从 `outline` 改为 `secondary`/`ghost`。 |

---

### 1.7 输入框（Composer / InputGroup）

| 我们现在的实现（文件:行） | Claude 的取值（暗色模式，颜色/间距/圆角/字号字重/边框/表面层级） | 出处（手册文件+小节，或 CSS 文件名） | 在我们这里怎么落地（仅用现有 shadcn 组件 + variant，数值经由作用域限定在 `[data-thread-view]` 的主题变量表达，不改 `components/ui`，不写内联样式，不用 `!important`） |
| :--- | :--- | :--- | :--- |
| 底部输入区外壳：`ThreadView.tsx:1379-1426`（`form` → `InputGroup`，[`input-group.tsx:17-27`](file:///D:/Lavender/client/src/components/ui/input-group.tsx#L17-L27) 默认 `rounded-md border border-input dark:bg-input/30 shadow-xs`，聚焦 `border-ring ring-[3px] ring-ring/50`） | 表面层级：**`--cds-surface-3: #20201f`**（`gray-800`，比 `#151515` 画布抬高 2 阶）；圆角：v4 活体 **`--cds-radius-composer: 12px`**（默认）/ **`14px`**（`comfortable` 密度，废弃 v1 的 `20px`）；边框：常态 `--cds-border`（白 10%），hover/focus `--cds-border-strong`（白 20%）；聚焦环：官方为蓝环+蓝晕，按我们单强调色方案收敛为陶土色聚焦环（无外扩发光晕，见第 3 节） | `v4.16336.0/01` §1.3, §1.4, §1.6；`v4.29.0-4.4212.0/07` §7.3.1.1；`cds-theme.css:185,409,454-455`；`AGENTS.md` §1 (`--cds-bg-input`) | 不改 `components/ui/input-group.tsx`；在 `index.css` 的 `[data-thread-view]` 作用域内，通过 `[data-thread-view] [data-slot="input-group"]` 绑定 `background-color: var(--thread-composer-bg)` (`#20201f`)、`border-color: var(--input)`（白 10%，hover 升至白 20%）、`border-radius: var(--radius-xl)` (12px，避免 `rounded-[14px]` 触发 `ui-lint`)；聚焦时由 `InputGroup` 自带 `border-ring ring-[3px] ring-ring/50` 消费 `[data-thread-view]` 的陶土 `--ring`。不加 `--cds-shadow-composer` 多层暗影（遵守规则 7）。 |
| 多行文本域：`ThreadView.tsx:1427-1450`（`InputGroupTextarea rows={1} className="min-h-10 max-h-40"`，内联 `border-0 bg-transparent` 已由 `input-group.tsx:155` 提供） | 文本域完全无边框透明底；字号 `14px`（`--chat-body`）、行高 `20px` (1.42857)、`font-normal`；文字 `#f0efec`、占位符 `--cds-text-muted` (`#898781`)；高度区间 `44px–384px` (`max-h-[min(40svh,24rem)]`)；CJK IME 合成守卫 | `v1/01` §1.4.2, §1.5；`v1/03` §3.3.2–3.3.3；`cds-theme.css:232-233,488,490` | 沿用 `InputGroupTextarea`（按 F4 要求保持 shadcn 默认间距，不加自定义外推空白）；颜色自动继承 `--foreground` (`#f0efec`) 与 `--muted-foreground` (`#898781`)；保留现有 CJK IME 守卫（`ThreadView.tsx:908-916`），可在 Batch 2 视需要补齐 WebKit 500ms `compositionend` 保护。 |
| 底部工具栏与发送/停止键：`ThreadView.tsx:1451-1536`（`InputGroupAddon align="block-end"`，左侧两个 `ghost` 选择器，右侧用量 + `InputGroupButton variant="default" size="icon-xs"` 发送/停止键） | 内部工具按钮严格 `ghost` 无边框；主发送键：品牌陶土底色 **`--cds-fill-brand: #c6613f`**，hover 提亮至 **`--cds-fill-brand-hover: #d97757`**，图标暖白 `#f0efec`，禁用态低透明（`opacity: 0.35`）；尺寸 `24–32px`、`6–8px` 圆角（不搬 `active:scale-95` 弹簧形变） | `v4.16336.0/01` §1.2, §1.3；`v4.29.0-4.4212.0/04` §4.3.3；`cds-theme.css:291-296`；`CdsButton.tsx:36,46-49,101` | 沿用 `InputGroupAddon align="block-end"` 与 `InputGroupButton variant="default" size="icon-xs"`；因 `[data-thread-view]` 将 `--primary` 映射为 `#c6613f`、`--primary-foreground` 映射为 `#f0efec`，发送键/停止键自动呈现陶土主色；hover 提亮可通过 `[data-thread-view] [data-slot="button"][data-variant="default"]:hover`（或现有 `hover:bg-primary/90`）表达，零 `components/ui` 改动。 |

---

### 1.8 模型 / 推理选择（Model / Reasoning Selectors）

| 我们现在的实现（文件:行） | Claude 的取值（暗色模式，颜色/间距/圆角/字号字重/边框/表面层级） | 出处（手册文件+小节，或 CSS 文件名） | 在我们这里怎么落地（仅用现有 shadcn 组件 + variant，数值经由作用域限定在 `[data-thread-view]` 的主题变量表达，不改 `components/ui`，不写内联样式，不用 `!important`） |
| :--- | :--- | :--- | :--- |
| 触发器：`ThreadView.tsx:1452-1504`（两个 `DropdownMenu` + `InputGroupButton variant="ghost" size="xs"`，`h-6` 24px、`text-xs` 语义） | 容器内单描边纪律：输入框内部的选择器必须 `ghost` 无边框（注：`ModelSelectorEffort.tsx:46` 与 `ModelSwitcherWithTokenGauge.tsx:133` 的带框药丸是独立 demo，与 v4 活体单描边原则冲突，以 v4 为准）；文字 `12px` `--cds-text-secondary` (`#c3c2b7`)，hover 背景 `--cds-fill-ghost-hover`（白 5%）、文字提亮为 `--cds-text-primary` (`#f0efec`) | `v4.16336.0/01` §1.2；`v1/01` §1.4.2, §1.5；`cds-theme.css:483,488-489` | 沿用 `InputGroupButton variant="ghost" size="xs"`（天然满足单描边无边框与 24px 紧凑高度）；通过 `[data-thread-view]` 的 `--muted-foreground` / `--accent` / `--foreground` 自动匹配暗色暖灰与 hover 提亮。 |
| 下拉菜单与选中项：`ThreadView.tsx:1465-1476, 1492-1503`（`DropdownMenuContent side="top" align="start"` + `DropdownMenuRadioGroup` + `DropdownMenuRadioItem`） | 浮层表面 `--cds-surface-popover` (`#2c2c2a`，`AGENTS.md` §1 记 `#262624`)；圆角 `12px` (`--cds-radius-card`)；边框 `--cds-border`（白 10%）；选中项左侧/右侧勾选指示可用品牌陶土色（`ChatComposer.tsx:222-231`），hover 行高亮 `4px` 圆角（`--radius-sm`）+ 白 5%–10% | `v4.16336.0/01` §1.2, §1.4；`v1/01` §1.4.1；`cds-theme.css:410,454,483-484`；`ChatComposer.tsx:221-232` | 在两个 `DropdownMenuContent` 上加 `data-thread-view` 属性以跨越 Radix Portal 继承暖暗浮层色 `--popover` (`#2c2c2a`) 与 `--border`（白 10%）；选中态通过 `[data-thread-view] [data-slot="dropdown-menu-radio-item"][data-state="checked"]` 将勾选图标着陶土强调色 `--primary`（规则 3 豁免范围内「选中态」），不添加多段眉题或 Emoji 警告条（遵守规则 5、8）。 |

---

### 1.9 Token / 费用（Token / Cost Usage Display）

| 我们现在的实现（文件:行） | Claude 的取值（暗色模式，颜色/间距/圆角/字号字重/边框/表面层级） | 出处（手册文件+小节，或 CSS 文件名） | 在我们这里怎么落地（仅用现有 shadcn 组件 + variant，数值经由作用域限定在 `[data-thread-view]` 的主题变量表达，不改 `components/ui`，不写内联样式，不用 `!important`） |
| :--- | :--- | :--- | :--- |
| 紧凑统计文本：`ThreadView.tsx:1506-1512`（`InputGroupText className="ml-auto text-xs tabular-nums"`，`title={usageSummary.detailLabel}`），格式化逻辑见 `threadComposerModel.ts:210-264`（如 `12.4k · $0.03`） | 排版要求：动态数字强制 `tabular-nums`，弱对比度文字 `--cds-text-muted` (`#898781`)，字阶 `caption` / `footnote`（11–12px）；Claude 另含四色缓存进度条（绿/蓝/橙/紫）与 SVG 环形仪表盘 + >80% 脉冲呼吸（**四色含紫与脉冲装饰均不搬**，见第 2、3 节） | `v4.16336.0/01` §1.4；`v1/01` §1.5；`v1/03` §3.4.2–3.4.3；`cds-theme.css:490,543-546` | 保持现有 `InputGroupText` 的 `ml-auto text-xs tabular-nums` 与原生 `title` 悬浮明细（不改 `font-mono`，遵守规则 6）；文字色自动继承 `[data-thread-view]` 的 `--muted-foreground` (`#898781`)，干净无多余图形噪音。 |

---

### 1.10 状态点（Status Dot / Indicator）

| 我们现在的实现（文件:行） | Claude 的取值（暗色模式，颜色/间距/圆角/字号字重/边框/表面层级） | 出处（手册文件+小节，或 CSS 文件名） | 在我们这里怎么落地（仅用现有 shadcn 组件 + variant，数值经由作用域限定在 `[data-thread-view]` 的主题变量表达，不改 `components/ui`，不写内联样式，不用 `!important`） |
| :--- | :--- | :--- | :--- |
| 线程内运行状态点：`ThreadView.tsx:1234-1237`（`size-1.5` = 6px，`rounded-full bg-status-running animate-pulse-steps motion-reduce:animate-none`）。注：左侧栏 `ThreadStatusBall` (`SidebarHelpers.tsx:70-116`) 位于侧栏，不在本次范围 | `.status-dot`：**`6px × 6px`**、`border-radius: 50%`；`ready` / `running`：`--cds-fill-brand` (`#c6613f`) / `--cds-clay` (`#d97757`)；`error`：`--cds-fill-danger` (`#ef4444`)；官方另带 `1.2s dframe-dot-blink` / `3s dframe-clay-breathe` 呼吸缩放（缩放呼吸动效**不搬**） | `cds-theme.css:297,743-768`；`StatusIndicators.tsx:8-12` | 尺寸 `size-1.5` (6px) 已与 Claude 精确一致；在 `[data-thread-view]` 内将 `--status-running` 映射到陶土色 `#d97757`（与 `--destructive` 区分明确），保留现有 `animate-pulse-steps motion-reduce:animate-none`（属于现有 loading 状态反馈，符合规则 7），不新增呼吸缩放或光晕。 |

---

### 1.11 滚动条与滚动渐隐（Scrollbar, Scroll Fade & Streaming Pinning）

| 我们现在的实现（文件:行） | Claude 的取值（暗色模式，颜色/间距/圆角/字号字重/边框/表面层级） | 出处（手册文件+小节，或 CSS 文件名） | 在我们这里怎么落地（仅用现有 shadcn 组件 + variant，数值经由作用域限定在 `[data-thread-view]` 的主题变量表达，不改 `components/ui`，不写内联样式，不用 `!important`） |
| :--- | :--- | :--- | :--- |
| 细滚动条：`index.css:259-285`（全局 `scrollbar-width: thin`、6px WebKit 细条、圆角滑块 `color-mix(foreground 18%, transparent)`，hover 30%）+ `index.css:806-808`（`.thread-scroll { scrollbar-gutter: stable; }`） | **无出处，沿用现状**（`v4.16336.0`、`v4.29.0-4.4212.0` 与 `cds-theme.css` 均未定义自定义滚动条样式） | **无出处，沿用现状** | 保持 F4 已落地的全局细滚动条与 `.thread-scroll { scrollbar-gutter: stable; }`；因 `[data-thread-view]` 将 `--foreground` 调暖为 `#f0efec`，滑块色彩自动同步为暖灰半透明，无需重写滚动条规则。 |
| 顶部/底部滚动渐隐遮罩：当前无 | `--cds-scroll-fade-size: 28px`，使用 17 个 `@property --cds-scroll-fade-*` + `animation-timeline: scroll(self)`，触顶/触底时对应边缘平滑归零为 `0px`；注：`cds-theme.css:1290,1381-1414` 用 `mask-image: linear-gradient(...)` 表达羽化 | `v4.29.0-4.4212.0/03` §3.7；`v4.29.0-4.4212.0/07` §7.3.1.1；`cds-theme.css:238-243,1258-1460` | **触发规则 4 与 `ui-lint.mjs` `gradient` 规则冲突（见第 3 节）**。默认先不加（保持 0 违规）；若用户明确批准规则 4 对 `mask-image` 的豁免，则在 `[data-thread-view] .thread-scroll` 上仅用 `@supports (animation-timeline: scroll())` 纯 CSS 落地 `28px` 顶部/底部渐隐（零 JS、无内联样式），同时给 `ui-lint.mjs` 豁免 `mask-image`。 |
| 流式自动贴底与「回到底部」按钮：`ThreadView.tsx:794-844, 1126-1129, 1363-1377`、`chatScroll.ts:1-51`（当前贴底阈值 `CHAT_NEAR_BOTTOM_PX = 100`，无用户滚轮冷却窗口；「回到底部」为 `Button variant="outline" size="sm"`） | **核心功能性行为（必须保留）**：底部吸附容差 **`40px`**；监听用户物理输入（`wheel`/`touchmove`/`keydown`/`mousedown`）立即释放锁定并设 **`150ms` 冷却窗**，冷却期内严禁程序化抢滚；贴底态使用 `behavior: "auto"` 防帧滞后；离底 **`> 120px`** 显示「回到底部」按钮；按钮在暗色下位于 Surface 2/3 上（无具体跳底按钮配色出处，按钮样式沿用 shadcn） | `v1/06` §6.4.1；`useClaudeScrollPinning.ts:14-71`；`AGENTS.md` §4 DON'T #4（注：跳底按钮外观**无出处，沿用现状**） | 保留现有 `Button variant="outline" size="sm"`（位于滚动区外画布上，单外框合理）；在线程页滚动控制逻辑中引入 `40px` 贴底容差、`150ms` 用户输入冷却时间戳（`onWheel`/`onTouchMove`/`onPointerDown` 触发释放）与 `> 120px` 按钮显现阈值（与主聊天的 `CHAT_NEAR_BOTTOM_PX = 100` 解耦，避免影响主聊天）；流式追加继续使用瞬时赋值 `scrollTop = scrollHeight`（等价 `behavior: "auto"`），点击按钮才 `behavior: "smooth"`。 |

---

### 1.12 空态 / 加载 / 出错（Empty / Loading / Error States）

| 我们现在的实现（文件:行） | Claude 的取值（暗色模式，颜色/间距/圆角/字号字重/边框/表面层级） | 出处（手册文件+小节，或 CSS 文件名） | 在我们这里怎么落地（仅用现有 shadcn 组件 + variant，数值经由作用域限定在 `[data-thread-view]` 的主题变量表达，不改 `components/ui`，不写内联样式，不用 `!important`） |
| :--- | :--- | :--- | :--- |
| 空态与初始加载：`ThreadView.tsx:1150-1155`（居中 `<p className="text-sm text-muted-foreground">`，区分「正在读取线程记录…」/「在下方输入开始」）；右栏加载骨架：`ThreadContextPanel.tsx:102`（`<Skeleton />`） | 空态文案/版式：**无出处，沿用现状**。暗色骨架屏权威值：`--cds-skeleton-base` = `--cds-skeleton-sheen` = **`hsl(from var(--cds-neutral-900) h s l / 7.5%)`**（暗色下白 7.5%，圆角默认 `4px`）；官方另含 `2s linear 105deg` 扫光与 `2s ease-in-out` 呼吸（**扫光/呼吸装饰动效不搬**） | `v4.29.0-4.4212.0/04` §4.4.4、`05` §5.2.2；`cds-theme.css:512-513,837-844`（空态版式**无出处，沿用现状**） | 空态保持现有极简居中 `text-sm text-muted-foreground`（颜色自动暖化为 `#898781`）；在 `[data-thread-view]` 下将 `Skeleton` 消费的 `--accent`（或 `[data-slot="skeleton"]` 底色）对齐至白 7.5%，并保持静态或组件库自带默认，不搬 105° 扫光。 |
| 顶部报错横幅 / 流内报错 / 输入区报错：`ThreadView.tsx:1061-1124, 1180-1192, 1391-1397`（`Alert variant="destructive"`，内含 `Button variant="outline" size="xs"` 重试/刷新）；分页提示 `ThreadView.tsx:1132-1148`（`Alert role="status"`）；取消/排队反馈 `ThreadView.tsx:1381-1390`（`p role="status" text-xs text-muted-foreground`） | 危险主色 `--cds-fill-danger: #ef4444`；卡片表面 `--cds-surface-2` (`#1a1a19`)；边框 `--cds-border`（白 10%）；容器内重试按钮遵循单描边纪律（无额外边框）。具体 inline Alert 暗色背景/文字组合在手册中**无出处，沿用现状**（仅 `v1/06` §6.7.1 记录 429/503 退避算法） | `cds-theme.css:297,408,454`；`v4.16336.0/01` §1.2（inline Alert 细节**无出处，沿用现状**） | 沿用现有 `Alert` / `Alert variant="destructive"`（[`alert.tsx:10-12`](file:///D:/Lavender/client/src/components/ui/alert.tsx#L10-L12) 已绑定 `bg-card` + `text-destructive`），在 `[data-thread-view]` 下自动落入 `#1a1a19` 暖暗底色与白 10% 外框；**落实单描边纪律**：将 `Alert` 内部的重试/刷新/继续加载 `Button`（`ThreadView.tsx:1069,1088,1113,1138`）从 `variant="outline"` 改为 `variant="secondary"`，消除框中框。 |

---

## 2. 不搬的东西与明确保留的功能性交互

### 2.1 明确不搬的东西（及理由）

| 类别 | Claude 中的具体项（出处） | 不搬的理由 |
| :--- | :--- | :--- |
| **布局与壳层改动** | 45–48px 桌面顶栏、`74px` macOS 红绿灯占位、288px 侧边栏、双层 `WebContentsView`、`672–768px` 列宽改动（`v1/01` §1.3.2、`v1/06` §6.1、`ClaudeDesktopHeader.tsx`） | 本次只做线程页内部视觉对齐；严格保持 Lavender 现有 40px 顶栏（`h-10`）、736px 消息列（`max-w-[46rem]`）、侧边栏与主聊天页完全不变。 |
| **装饰性动画与弹簧物理** | 4 套 Framer Motion 弹簧预设（`SPRING_BOUNCY/SNAPPY/GENTLE/HEAVY_SNAP`）、`.cds-btn-squish` 15 阶弹簧按压、`message-fade-up` 弹入、`_grapheme-reveal_1plog_1` 6px GPU 模糊消解、`.timeline-quiet-dots` 3 点波浪跳跃、`dframe-clay-breathe` 呼吸缩放、`cds-skeleton-sweep` 105° 扫光、`cds-pill-pop-up` 1.32x 过冲、`ReasoningAmbientGlow` 焦散光场（`AGENTS.md` §2、`v1/03` §3.2.1、`v1/06` §6.4.1、`cds-theme.css:553-618,730-778`） | 直接违反 `ui-unify-spec.md` §5 规则 7（无装饰动效与阴影），增加渲染负担且破坏工具型界面的克制感。 |
| **毛玻璃 / 材质与多层扩散阴影** | `backdrop-blur-md`、macOS `Vibrancy`、`onContent` 模糊按钮、`--cds-shadow-composer` 多层暗影、`--cds-shadow-popover` 倒角高光扩散阴影、焦点三层光晕（`v1/01` §1.4.1、`cds-theme.css:462-481`、`CdsButton.tsx:66-69`） | 违反规则 7 且在 Windows 桌面端质感割裂；我们改用 Surface 1/2/3 暖暗明度差 + 10%/20% 细边框建立层次。 |
| **音效系统** | `ClaudeAudioPlayer.ts` Web Audio 振荡器交互音效（`AGENTS.md` §3） | 非线程页必需功能，徒增噪音与复杂度。 |
| **专有字体与可变字体轴** | `anthropic-sans` / `anthropic-serif` / `anthropic-mono` 及暗色模式 `font-variation-settings: "wght" 360/460/550` 视网膜光渗逆补偿（`v1/01` §1.5、`cds-theme.css:520-530`） | 违反规则 9（系统字体栈）且涉及版权与系统字体缺少可变 `wght` 轴问题；沿用 `index.css:73-76` 现有中英文系统字体栈。 |
| **第二套强调色（蓝色）与四色用量条** | `--cds-fill-accent: #2a78d6`、`--cds-text-accent: #6da7ec`、`--cds-border-accent: #0d366b`、Personal 蓝底气泡 `#193c5f`、四色 Token 进度条（翡翠绿/天空蓝/陶土/紫罗兰）（`v4.16336.0/01` §1.3、`cds-theme.css:200-209,503-508`、`v1/03` §3.4.2） | 违反规则 3（禁止紫色、禁止引入除一个批准强调色与 `destructive` 外的多套彩色）。 |
| **眉题、Emoji 与非标字号/字重** | `uppercase tracking-wider` 眉题、输入框下方 `⌘ + Enter` 微缩提示、组件内 `⚙️`/`💡`/`⚠️`/`✦`、`text-[10px/11px/15px]`、`font-medium`/`font-bold`（`ModelSwitcherWithTokenGauge.tsx`、`McpToolDecisionCard.tsx`、`ChatComposerChin.tsx`） | 直接违反规则 1、2、5、8 与 `ui-lint.mjs` 静态门禁。 |

### 2.2 明确保留的功能性交互（附出处）

1. **思考 / 步骤折叠展开过渡与运行中互斥锁**：
   - **机制**：展开/收起采用 `grid-template-rows: 0fr -> 1fr`（或 Radix 高度动画），时长 **`200ms`**（`--cds-dur-base: .2s`），缓动 **`cubic-bezier(.19, 1, .22, 1)`**（`--cds-ease-expand`），配合 `prefers-reduced-motion: reduce` 瞬间切换；运行中强制展示实时进度行、结束后交还用户折叠权，防止流式输出抖动。
   - **出处**：`docs/v1/03-会话核心流与指令交互引擎.md` §3.2、§3.2.3；`docs/v1/06-系统级桌面架构与协作拓扑.md` §6.7.1；`code-examples/cds-theme.css:247, 262, 567-570, 1024-1035`；`code-examples/ThinkingAccordion.tsx:42-49, 130-139`。
2. **流式输出贴底与 150ms 防抢滚**：
   - **机制**：底部吸附容差 **`40px`**；用户触发物理滚动输入（`wheel` / `touchmove` / `keydown` / `mousedown`）时立即释放 `isPinned` 并记录 `lastUserInputAt`，**`150ms`** 冷却窗内严禁任何程序化滚动抢夺视口；锁定贴底态用 `behavior: "auto"` 即时对齐防帧滞后；离底超过 **`120px`** 时显示「回到底部」按钮。
   - **出处**：`docs/v1/06-系统级桌面架构与协作拓扑.md` §6.4.1；`code-examples/useClaudeScrollPinning.ts:14-71`；`AGENTS.md` §4 DON'T #4。
3. **CJK 输入法合成防误发守卫**（已有基础，可按需补强）：
   - **机制**：除现有 `isComposing || keyCode === 229` 外，WebKit/Safari 环境下可在 `compositionend` 后保留 `500ms` 尾随 Enter 拦截保护（`ThreadView.tsx:908-916` 已有第一阶防护，Windows Chromium/WebView2 风险较低，按需补齐）。
   - **出处**：`docs/v1/03-会话核心流与指令交互引擎.md` §3.3.1–3.3.2。

---

## 3. 与 `docs/ui-unify-spec.md` 第 5 节（anti-slop 1–10 条）逐条冲突核查

> 本节仅做事实比对与修订建议，**不修改 [`docs/ui-unify-spec.md`](file:///D:/Lavender/docs/ui-unify-spec.md)**；所有涉及规则放宽的条目均列出选项，待用户拍板后再进入代码实施。

| 规则编号 | `ui-unify-spec.md` §5 原文要点（L398–407） | 与 Claude 映射的冲突判定 | 具体冲突点与建议方案（不自行决定） |
| :--- | :--- | :--- | :--- |
| **规则 1** | 字号最多 4 级（`text-xs` / `text-sm` / `text-base` / `text-xl`）；禁 `text-[Npx]` | **有冲突（建议不改规则）** | Claude v1 使用 7 阶字号与 `10.5px/11px/15px`。**建议**：不改规则 1，所有线程页文字严格收口回 `text-xs` (12px) 与 `text-sm` (14px)。 |
| **规则 2** | 字重只用 2 种：`font-normal` 与 `font-semibold`（`components/ui` 内部默认不算） | **有冲突（建议不改规则）** | Claude 按钮、触发器与菜单大量使用 `font-medium` (500) 及 `font-bold` (660)。**建议**：不改规则 2，线程页业务代码严格只用 `font-normal` / `font-semibold`。 |
| **规则 3** | 颜色只用 `index.css` 中性色主题变量；禁废弃别名；除 `destructive` 外不引入第二种彩色；禁紫/薰衣草色 | **核心冲突（需用户确认修订）** | 涉及 3 个子项：<br>1. **陶土品牌强调色（`#c6613f` / `#d97757`）**：直接冲突。**建议修订案**：「*只放开这一个强调色，仅用于主要按钮/发送键、选中态与焦点环，不用于大面积背景或文字*」。同时说明：写入 `index.css` 时采用等价 `oklch(...)` / `hsl(...)` 表达，避免触发 `ui-lint.mjs` 的 `hardcoded-color` 检查。<br>2. **暖暗灰阶梯（`#151515 / #1a1a19 / #20201f / #2c2c2a / #f0efec / #c3c2b7 / #898781`）**：属低饱和中性灰，通过覆写标准 `--background`/`--card` 等变量落地（无废弃别名）；需确认是否接受线程页暖暗灰与侧栏/主聊现有冷暗灰 Zinc 的轻微色温差。<br>3. **Claude 蓝色 accent (`#2a78d6`/`#6da7ec`) 与四色 Token 条**：明确不放开。 |
| **规则 4** | 禁止装饰性渐变；滚动淡出遮罩如必须保留，须在报告列出理由 | **潜在冲突（待用户二选一）** | Claude 28px 滚动渐隐使用 `mask-image: linear-gradient(...)`，且 `client/scripts/ui-lint.mjs:44-48` 对 `.css` 中的 `linear-gradient` 无条件报错。<br>- **选项 A（推荐，最稳妥）**：不做滚动渐隐遮罩，零规则豁免、零 lint 改动。<br>- **选项 B**：在规则 4 登记保留理由（仅用于 `mask-image` 软化滚动裁切边界，非装饰背景渐变）并同步豁免 `ui-lint.mjs` 对 `mask-image` 的误报。 |
| **规则 5** | 界面可见文字禁用 Emoji 与破折号「`—`」 | **无冲突（严格执行）** | 剔除 Claude `code-examples` 中的 `⚙️`/`💡`/`⚠️`/`✦` 与破折号，统一使用 Lucide 图标与简洁中文文案。 |
| **规则 6** | 等宽字体（`font-mono`）只用于代码、命令、路径、ID | **有冲突（建议不改规则）** | Claude 将时间戳、Token 计数、思考链正文全部设为 `font-mono`。**建议**：不改规则 6；Token/费用与时间戳用 `font-sans tabular-nums`，仅代码块、工具名、产物路径与命令片段保留 `font-mono`。 |
| **规则 7** | 无装饰动效与阴影；保留组件库自带过渡和 loading | **有冲突（建议不改规则）** | Claude 的输入框三态双环阴影（`--cds-shadow-composer`）、浮层倒角阴影（`--cds-shadow-popover`）、卡片悬停抬升、焦点扩散光晕、按钮弹簧、扫光/呼吸灯均冲突。<br>**建议**：不改规则 7——全面放弃自定义阴影与装饰动效，仅保留两类功能性过渡：① `components/ui` 自带过渡/微阴影与 `focus-visible:ring-[3px]`；② 思考/步骤折叠的 `200ms` 高度/网格展开过渡（属于功能性状态切换，类似 `accordion-down/up`）。 |
| **规则 8** | 克制排版装饰（无眉题、无装饰分隔线、无底部微缩说明） | **无冲突（严格执行）** | 不搬 Claude 的 `uppercase tracking-wider` 分组眉题与 `⌘ + Enter` 输入框底注。 |
| **规则 9** | 去掉 `Inter`，改用系统字体栈 | **无冲突（严格执行）** | 不搬 Claude 专有字体与可变字体轴，沿用 `index.css:73-76` 系统字体栈。 |
| **规则 10** | 保留 Lucide 图标、`Badge`、`Separator` 组件库默认 | **无冲突（附 `ui-lint` 配套提醒）** | 补充说明 `ui-lint.mjs` 的 `arbitrary-radius`（禁 `rounded-[..]`/`rounded-2xl`）与 `component-override`（禁在 `Card`/`Button`/`InputGroup*` 上写 `border-0`/`shadow-none`/`ring-0`/`rounded-full`）：所有圆角调整与单描边统一通过 `[data-thread-view]` CSS 变量及切换合法 `variant`（如 `outline` → `secondary`/`ghost`）实现，确保 0 违规。 |

---

## 4. 分期实施计划（3 批）

每批变更范围独立、可单独跑 `typecheck` + `npm test` + `vite build` + `npm run lint:ui`（改动文件 0 违规）并真机截图验收：

### 第 1 批：作用域主题变量、表面层级、消息流与正文排版

- **前置确认**：确认第 3 节规则 3 修订案（单陶土强调色 `#c6613f` / `#d97757` + 线程页 `[data-thread-view]` 暖暗灰表面）。
- **涉及文件**：
  - [`client/src/index.css`](file:///D:/Lavender/client/src/index.css)：新增 `[data-thread-view]` 暗色变量块（`--background` `#151515`、`--card` `#1a1a19`、`--popover` `#2c2c2a`、`--foreground` `#f0efec`、`--muted-foreground` `#898781`、`--border` 白 10%、`--input` 白 10%/20%、`--bubble-user` 白 6%、`--primary` `#c6613f`、`--ring` `#d97757`、`--status-running` `#d97757`，全部以 `oklch`/`hsl`/`color-mix` 书写）；定义 `[data-thread-view]` 作用域内 `.markdown` 段落 `4px` 微缩进与代码块 `#0d0d0c` / `12px` 圆角。
  - [`client/src/ThreadView.tsx`](file:///D:/Lavender/client/src/ThreadView.tsx)：根 `<section>` 添加 `data-thread-view`；顶栏「停止」按钮改为 `variant="secondary"`；用户气泡切回 `Bubble variant="tinted" align="end"`（移除手动 `*:data-[slot=bubble-content]:bg-bubble-user` 覆写）并调整内边距 `px-4 py-3`；顶栏「更多」`DropdownMenuContent` 添加 `data-thread-view`。
- **验收截图重点**：
  1. 暗色模式下线程页与左侧栏/主聊天页同屏对比：主聊天与侧栏像素级零变化，线程页呈温润暖暗灰而非刺眼冷白。
  2. 多轮对话流：用户气泡 12px 圆角无边框柔和底色，助手回复无气泡直接落画布，代码块深黑底 12px 圆角与单向顶栏细线清晰。
  3. 线程顶栏保持 40px 高度，标题截断正常，「停止」按钮与「更多」菜单无冗余边框。

### 第 2 批：输入框、模型/推理选择器、用量、状态点与流式防抢滚

- **前置确认**：确认第 3 节规则 4 选项（A 不加渐隐遮罩 / B 批准 `mask-image` 28px 渐隐）。
- **涉及文件**：
  - [`client/src/index.css`](file:///D:/Lavender/client/src/index.css)：补充 `[data-thread-view] [data-slot="input-group"]` 的 Surface 3 底色（`#20201f`）、`12px` 圆角、hover 强边框（白 20%）、主按钮 hover 提亮（`#d97757`）以及下拉菜单选中项陶土勾选态；如选项 B 获批，补充 `@supports (animation-timeline: scroll())` 的 `28px` 滚动渐隐。
  - [`client/src/ThreadView.tsx`](file:///D:/Lavender/client/src/ThreadView.tsx)：模型与推理两个 `DropdownMenuContent` 添加 `data-thread-view`；滚动容器挂载用户输入监听（`onWheel` / `onTouchMove` / `onPointerDown`），接入 `40px` 贴底容差、`150ms` 冷却锁与 `> 120px` 回到底部阈值。
  - [`client/src/chatScroll.ts`](file:///D:/Lavender/client/src/chatScroll.ts)：新增线程页可用的冷却判定辅助函数与可配置阈值参数（保持 `CHAT_NEAR_BOTTOM_PX = 100` 默认值不变，避免影响主聊天），并补充对应单元测试。
- **验收截图与交互重点**：
  1. 输入框常态（`#20201f` + 白 10% 边）、hover 态（白 20% 边）、聚焦态（陶土聚焦环）；发送键在有文本时呈现 `#c6613f` 陶土底色，hover 提亮至 `#d97757`，空态禁用清晰。
  2. 模型与推理下拉菜单浮层表面 `#2c2c2a` 高于输入框，当前选中项带陶土勾选；右侧 Token/费用 `tabular-nums` 不跳动。
  3. 流式输出长文本期间向上滚轮不被抢回底部；滚离底部 `> 120px` 出现「回到底部」按钮，点击平滑回底并重新锁底。

### 第 3 批：思考/步骤折叠过渡、审批与提问卡单描边、空态/加载/出错态

- **涉及文件**：
  - [`client/src/index.css`](file:///D:/Lavender/client/src/index.css)：为 `[data-thread-view] [data-slot="collapsible-content"]` 绑定 `200ms cubic-bezier(0.19, 1, 0.22, 1)` 展开/收起过渡（含 `prefers-reduced-motion` 兜底）；设置 `[data-thread-view]` 暗色骨架屏 `7.5%` 表面变量。
  - [`client/src/ThreadView.tsx`](file:///D:/Lavender/client/src/ThreadView.tsx)：运行中步骤行状态点使用陶土 `--status-running`（去除标题闪烁，保留点位轻量提示）；所有 `Alert` 内部操作按钮（重试/刷新/继续加载）由 `variant="outline"` 改为 `variant="secondary"` 落实单描边纪律。
  - [`client/src/ThreadApprovalCard.tsx`](file:///D:/Lavender/client/src/ThreadApprovalCard.tsx)：待审批卡（全宽与紧凑模式）中的「拒绝」按钮由 `variant="outline"` 改为 `variant="secondary"`（消除带框 `Card` 内的套娃边框），确认「批准」主按钮自动消费陶土 `--primary`。
  - [`client/src/ThreadContextPanel.tsx`](file:///D:/Lavender/client/src/ThreadContextPanel.tsx)：在线程状态侧栏/抽屉根节点添加 `data-thread-view`，统一骨架屏与紧凑审批卡表面。
- **验收截图重点**：
  1. 运行中单行步骤摘要（陶土 6px 状态点 + 人话标题）与完成后「已完成 N 步」折叠/展开过渡顺滑无高度跳变。
  2. `needs_you` 状态：提问正文紧随步骤摘要后清晰展示，输入框占位符提示明确。
  3. 审批卡置顶于输入框上方：单闭合外框 `#1a1a19`、批准按钮陶土突出、拒绝/问 R 无冗余线框；审批完成后流内回执卡低调收口。
  4. 空态、加载中、报错 `Alert` 对比度与层次清晰；全量验证 `typecheck`、`npm test`、`vite build`、`lint:ui`（改动文件 0 违规）。
